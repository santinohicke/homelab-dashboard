#!/usr/bin/env python3
"""
=============================================================================
Homelab Telemetry & Operations Micro-API
=============================================================================
A zero-dependency, high-efficiency REST micro-API for Lenovo Homelab.
Directly interfaces with Linux kernel (/proc, /sys), Docker daemon,
Fail2ban, Network ARP/dev, and local SQLite metrics store.
=============================================================================
"""

import os
import sys
import json
import time
import socket
import sqlite3
import subprocess
import threading
import urllib.request
import urllib.error
import base64
import gzip
import hashlib
import hmac
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from bisect import bisect_left
from html import unescape as html_unescape, escape as html_escape
from html.parser import HTMLParser
from http.server import HTTPServer, ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, urljoin
from datetime import datetime, timezone, timedelta

# Radar de eventos (paquete event_radar/): import protegido; si falla, el resto de la API sigue.
try:
    from event_radar import engine as er_engine, routes as er_routes, schema as er_schema, timeutil as er_timeutil
    AR_TZ = er_timeutil.AR
    EVENT_RADAR_ERROR = None
except Exception as _er_exc:
    er_engine = er_routes = er_schema = er_timeutil = None
    AR_TZ = timezone(timedelta(hours=-3))
    EVENT_RADAR_ERROR = "import: %s: %s" % (type(_er_exc).__name__, _er_exc)
    print("[radar-eventos] deshabilitado: " + EVENT_RADAR_ERROR, file=sys.stderr, flush=True)


PORT = 8088
ENV_FILE = "/home/santino/infra/.env"
DATA_DIR = "/home/santino/infra/data"
BACKUP_DIR = os.path.join(DATA_DIR, "backups")
DROPZONE_DIR = os.path.join(DATA_DIR, "dropzone")
DB_PATH = os.path.join(DATA_DIR, "metrics.db")
KNOWN_DEVICES_PATH = os.path.join(DATA_DIR, "known_devices.json")
MAINTENANCE_FLAG = os.path.join(DATA_DIR, "maintenance.flag")
DROPZONE_MAX_BYTES = 25 * 1024 * 1024
CONTAINER_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")
_DEFAULT_ORIGIN_RE = re.compile(
    r"^https?://(localhost|127\.0\.0\.1|([a-z0-9-]+\.)?santino\.lab|lenovo-server(\.[a-z0-9-]+\.ts\.net)?)(:\d{1,5})?$",
    re.I
)

os.makedirs(BACKUP_DIR, exist_ok=True)
os.makedirs(DROPZONE_DIR, exist_ok=True)


def _load_env_var(name, default=""):
    val = os.environ.get(name)
    if val is not None and val.strip() != "":
        return val.strip()
    if os.path.exists(ENV_FILE):
        try:
            prefix = f"{name}="
            with open(ENV_FILE, "r", encoding="utf-8") as f:
                for line in f:
                    s = line.strip()
                    if s.startswith(prefix):
                        return s.split("=", 1)[1].strip().strip('"\'')
        except Exception as exc:
            print(f"[Env Load Error] {name}: {exc}", file=sys.stderr)
    return default


def load_ha_token():
    return _load_env_var("HA_TOKEN", "")


def load_api_token():
    return _load_env_var("HOMELAB_API_TOKEN", "")


def _is_allowed_origin(origin):
    if not origin:
        return False
    origin = origin.strip()
    configured = _load_env_var("DASHBOARD_ALLOWED_ORIGINS", "")
    if configured:
        for entry in configured.split(","):
            pattern = entry.strip()
            if not pattern:
                continue
            if pattern == origin:
                return True
            if pattern.startswith("https://*.") or pattern.startswith("http://*."):
                scheme, rest = pattern.split("://*.", 1)
                if origin.startswith(f"{scheme}://") and origin.endswith(f".{rest}"):
                    return True
        return False
    return bool(_DEFAULT_ORIGIN_RE.match(origin))


def load_known_devices():
    if not os.path.exists(KNOWN_DEVICES_PATH):
        return {}
    try:
        with open(KNOWN_DEVICES_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {str(k).lower(): v for k, v in data.items() if isinstance(v, dict)}
    except Exception as exc:
        print(f"[Known Devices Error] {KNOWN_DEVICES_PATH}: {exc}", file=sys.stderr)
    return {}


def now_ar():
    return datetime.now(AR_TZ)


def fromtimestamp_ar(ts):
    return datetime.fromtimestamp(ts, tz=AR_TZ)


def db_connect(timeout=60):
    return sqlite3.connect(DB_PATH, timeout=timeout)


def _get_latest_backup_info():
    """Devuelve (count, latest_mtime_ts, latest_filename) de snapshots reales en BACKUP_DIR."""
    if not os.path.exists(BACKUP_DIR):
        return 0, None, None
    files = [f for f in os.listdir(BACKUP_DIR) if f.startswith("snapshot_") and f.endswith(".tar.gz")]
    if not files:
        return 0, None, None
    latest_mtime = None
    latest_name = None
    for fn in files:
        try:
            mt = os.path.getmtime(os.path.join(BACKUP_DIR, fn))
            if latest_mtime is None or mt > latest_mtime:
                latest_mtime = mt
                latest_name = fn
        except Exception as exc:
            print(f"[Backup Stat Error] {fn}: {exc}", file=sys.stderr)
    return len(files), latest_mtime, latest_name


# -------------------------------------------------------------
# GRANDFATHER-FATHER-SON (GFS) BACKUP RETENTION ENGINE
# -------------------------------------------------------------
_gfs_lock = threading.Lock()
_last_gfs_date = None
_last_gfs_ts = None
_action_last_runs = {}


def apply_gfs_retention_policy(force=False):
    """
    Política de Retención GFS (Grandfather-Father-Son):
    - 7 respaldos diarios (1 por día de los últimos 7 días con snapshot).
    - 4 respaldos semanales (1 por cada semana de los últimos 28 días).
    - 1 respaldo mensual (el más antiguo o representativo de cada mes).
    Elimina físicamente snapshots redundantes para no saturar el SSD de 150 GB.
    """
    global _last_gfs_date, _last_gfs_ts
    today_str = now_ar().strftime("%Y-%m-%d")
    with _gfs_lock:
        if not force and _last_gfs_date == today_str:
            return {"kept": 0, "deleted": 0, "files_deleted": [], "skipped": True}
        try:
            if not os.path.exists(BACKUP_DIR):
                _last_gfs_date = today_str
                _last_gfs_ts = int(time.time())
                return {"kept": 0, "deleted": 0, "files_deleted": []}

            all_files = [f for f in os.listdir(BACKUP_DIR) if f.startswith("snapshot_") and f.endswith(".tar.gz")]
            if not all_files:
                _last_gfs_date = today_str
                _last_gfs_ts = int(time.time())
                return {"kept": 0, "deleted": 0, "files_deleted": []}

            # Parsear fecha de cada archivo: snapshot_YYYY-MM-DD_HHMMSS.tar.gz
            file_dates = []
            for fn in all_files:
                m = re.search(r"snapshot_(\d{4})-(\d{2})-(\d{2})_(\d{2})(\d{2})(\d{2})\.tar\.gz", fn)
                if m:
                    dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                                  int(m.group(4)), int(m.group(5)), int(m.group(6)), tzinfo=AR_TZ)
                    file_dates.append((dt, fn))
                else:
                    try:
                        f_mtime = fromtimestamp_ar(os.path.getmtime(os.path.join(BACKUP_DIR, fn)))
                        file_dates.append((f_mtime, fn))
                    except Exception as exc:
                        print(f"[GFS Mtime Error] {fn}: {exc}", file=sys.stderr)

            # Ordenar más recientes primero
            file_dates.sort(key=lambda x: x[0], reverse=True)

            keep = set()
            daily_seen = set()
            weekly_seen = set()
            monthly_seen = set()

            for dt, fn in file_dates:
                day_str = dt.strftime("%Y-%m-%d")
                # Semana del año: YYYY-WW
                week_str = f"{dt.year}-W{dt.isocalendar()[1]:02d}"
                month_str = dt.strftime("%Y-%m")

                # 1. 7 diarios (hijo - son)
                if len(daily_seen) < 7 and day_str not in daily_seen:
                    daily_seen.add(day_str)
                    keep.add(fn)
                    continue

                # 2. 4 semanales (padre - father)
                if len(weekly_seen) < 4 and week_str not in weekly_seen:
                    weekly_seen.add(week_str)
                    keep.add(fn)
                    continue

                # 3. 1 mensual (abuelo - grandfather)
                if len(monthly_seen) < 1 and month_str not in monthly_seen:
                    monthly_seen.add(month_str)
                    keep.add(fn)
                    continue

            # Siempre conservar al menos los 3 archivos más recientes por seguridad
            for dt, fn in file_dates[:3]:
                keep.add(fn)

            deleted = []
            for dt, fn in file_dates:
                if fn not in keep:
                    full_p = os.path.join(BACKUP_DIR, fn)
                    sha_p = full_p + ".sha256"
                    try:
                        if os.path.exists(full_p):
                            os.remove(full_p)
                        if os.path.exists(sha_p):
                            os.remove(sha_p)
                        deleted.append(fn)
                    except Exception as ex:
                        print(f"[GFS Purge Error] {fn}: {ex}", file=sys.stderr)

            _last_gfs_date = today_str
            _last_gfs_ts = int(time.time())
            return {"kept": len(keep), "deleted": len(deleted), "files_deleted": deleted}
        except Exception as e:
            print(f"[GFS Error] {e}", file=sys.stderr)
            return {"kept": 0, "deleted": 0, "error": str(e)}

# Global background scanner state
_agent_is_scanning = False
_agent_scan_lock = threading.Lock()
_agent_last_result = {"status": "idle", "new_findings": 0, "timestamp": int(time.time()), "message": "Listo"}

def sanitize_utf8_accents(text):
    if not text or not isinstance(text, str):
        return ""
    return (text
        .replace("Pasant?as", "Pasantías")
        .replace("Pasant?a", "Pasantía")
        .replace("Ingenier?a", "Ingeniería")
        .replace("tecnolog?a", "tecnología")
        .replace("electr?nica", "electrónica")
        .replace("Electr?nica", "Electrónica")
        .replace("t?cnico", "técnico")
        .replace("inform?tica", "informática")
        .replace("gesti?n", "gestión")
        .replace("atenci?n", "atención")
        .replace("pr?ctica", "práctica"))

# -------------------------------------------------------------
# 1. DATABASE & TELEMETRY COLLECTION
# -------------------------------------------------------------
def init_db():
    conn = db_connect()
    try:
        _init_db_conn(conn)
    finally:
        conn.close()
    global EVENT_RADAR_ERROR
    if EVENT_RADAR_ERROR is None:
        try:  # tablas event_* (aditivas) y contexto del radar; no arranca hilos ni hace red
            er_schema.ensure_schema(DB_PATH)
            er_engine.configure(DB_PATH, dispatch_ha_alert)
        except Exception as exc:
            EVENT_RADAR_ERROR = "esquema: %s: %s" % (type(exc).__name__, exc)
            print("[radar-eventos] deshabilitado: " + EVENT_RADAR_ERROR, file=sys.stderr, flush=True)


def _init_db_conn(conn):
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except Exception as exc:
        print(f"[DB WAL Error] {exc}", file=sys.stderr)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS metrics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp INTEGER NOT NULL,
            cpu_percent REAL,
            ram_used_mb REAL,
            ram_total_mb REAL,
            temp_c REAL,
            disk_used_gb REAL,
            disk_total_gb REAL
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_timestamp ON metrics(timestamp)")
    conn.commit()

    # Dynamic migrations for new real metrics columns
    cur.execute("PRAGMA table_info(metrics)")
    cols = [col[1] for col in cur.fetchall()]
    for col_name, col_ddl in [
        ("net_rx_kbps", "REAL DEFAULT 0.0"),
        ("net_tx_kbps", "REAL DEFAULT 0.0"),
        ("ping_ms", "REAL DEFAULT NULL"),
    ]:
        if col_name not in cols:
            try:
                cur.execute(f"ALTER TABLE metrics ADD COLUMN {col_name} {col_ddl}")
            except Exception as exc:
                print(f"[DB Migration Error] metrics.{col_name}: {exc}", file=sys.stderr)
    conn.commit()

    # Agent tables: autonomous web research targets & findings
    cur.execute("""
        CREATE TABLE IF NOT EXISTS agent_targets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            url TEXT NOT NULL,
            category TEXT DEFAULT 'Pasantías / IT',
            criteria TEXT NOT NULL,
            interval_hours INTEGER DEFAULT 6,
            last_checked INTEGER DEFAULT 0,
            last_hash TEXT DEFAULT '',
            active INTEGER DEFAULT 1
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS agent_findings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            target_id INTEGER,
            timestamp INTEGER NOT NULL,
            title TEXT NOT NULL,
            company TEXT NOT NULL,
            modality TEXT NOT NULL,
            summary TEXT NOT NULL,
            link TEXT NOT NULL,
            is_read INTEGER DEFAULT 0,
            is_archived INTEGER DEFAULT 0,
            is_applied INTEGER DEFAULT 0
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_findings_ts ON agent_findings(timestamp)")
    conn.commit()

    # Dynamic migrations for agent_findings
    cur.execute("PRAGMA table_info(agent_findings)")
    af_cols = [c[1] for c in cur.fetchall()]
    new_findings_cols = [
        ("is_applied", "INTEGER DEFAULT 0"),
        ("is_rejected", "INTEGER DEFAULT 0"),
        ("match_score", "INTEGER DEFAULT 0"),
        ("match_reason", "TEXT DEFAULT ''"),
        ("missing_skills", "TEXT DEFAULT ''"),
        ("language", "TEXT DEFAULT 'es'"),
        ("generated_cv", "TEXT DEFAULT ''"),
        ("generated_cover_letter", "TEXT DEFAULT ''"),
        ("generated_cv_pdf", "TEXT DEFAULT ''"),
        ("generated_cover_letter_pdf", "TEXT DEFAULT ''"),
        ("location", "TEXT DEFAULT ''"),
        ("verify_status", "TEXT DEFAULT ''"),
        ("verify_reason", "TEXT DEFAULT ''"),
        ("verified_at", "INTEGER DEFAULT 0")
    ]
    for col, col_type in new_findings_cols:
        if col not in af_cols:
            try:
                cur.execute(f"ALTER TABLE agent_findings ADD COLUMN {col} {col_type}")
                conn.commit()
            except Exception:
                pass

    # AI usage and token telemetry tracking
    cur.execute("""
        CREATE TABLE IF NOT EXISTS ai_usage_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp INTEGER NOT NULL,
            model TEXT NOT NULL,
            prompt_tokens INTEGER DEFAULT 0,
            completion_tokens INTEGER DEFAULT 0,
            total_tokens INTEGER DEFAULT 0,
            purpose TEXT DEFAULT 'Scraper Radar IT',
            latency_ms INTEGER DEFAULT 0,
            status TEXT DEFAULT 'ok'
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_ai_usage_ts ON ai_usage_logs(timestamp)")
    conn.commit()

    # Network latency and speedtest historical samples
    cur.execute("""
        CREATE TABLE IF NOT EXISTS network_speed_tests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp INTEGER NOT NULL,
            ping_gw_ms REAL DEFAULT 0.0,
            ping_cf_ms REAL DEFAULT 0.0,
            ping_google_ms REAL DEFAULT 0.0,
            dns_ms REAL DEFAULT 0.0,
            download_mbps REAL DEFAULT 0.0,
            upload_mbps REAL DEFAULT 0.0,
            source TEXT DEFAULT 'auto'
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_speed_ts ON network_speed_tests(timestamp)")
    conn.commit()

    # System alert logs
    cur.execute("""
        CREATE TABLE IF NOT EXISTS system_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp INTEGER NOT NULL,
            alert_type TEXT NOT NULL,
            severity TEXT NOT NULL,
            message TEXT NOT NULL,
            metric_val REAL DEFAULT 0.0,
            notified_ha INTEGER DEFAULT 0
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_alerts_ts ON system_alerts(timestamp)")
    conn.commit()

    # DropZone & Universal Clipboard Shared Store
    cur.execute("""
        CREATE TABLE IF NOT EXISTS dropzone_clipboard (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp INTEGER NOT NULL,
            content_type TEXT NOT NULL,
            title TEXT DEFAULT '',
            text_content TEXT DEFAULT '',
            file_name TEXT DEFAULT '',
            file_size INTEGER DEFAULT 0,
            file_path TEXT DEFAULT '',
            sender_device TEXT DEFAULT 'Unknown'
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_clip_ts ON dropzone_clipboard(timestamp)")
    conn.commit()

    # Seed default targets if none exist
    targets_seed = [
        (
            "Work Search Argentina (Tech Jobs API)",
            "https://work-search-ten.vercel.app/api/jobs?country=AR&area=tecnologia&limit=50",
            "Work Search Tech",
            "API oficial de empleos tech en Argentina (Mercado Libre, PedidosYa, BBVA, etc.) buscando pasantías, intern, trainee y part-time.",
            6
        ),
        (
            "CaféDev - Empleos Tech & Remotos",
            "https://cafedev.co/empleos/",
            "CaféDev",
            "Pasantías, internships, trainee y part-time de desarrollo de software, backend e infraestructura.",
            6
        ),
        (
            "UCA - Bolsa de Empleo Campus",
            "https://ucaecono.hiringroomcampus.com/jobs",
            "UCA Oficial",
            "Bolsa oficial de la facultad. Pasantías y empleos part-time en tecnología, redes, telecomunicaciones, cloud o sistemas en CABA.",
            6
        ),
        (
            "Universidad de Belgrano - Bolsa Campus CABA",
            "https://ub.hiringroomcampus.com/jobs",
            "Bolsa Universitaria",
            "Pasantías formales bajo ley de pasantías educativas en sistemas, redes, telecomunicaciones, cloud y desarrollo en CABA.",
            6
        ),
        (
            "LinkedIn Jobs - Pasantías & Part-Time IT",
            "https://www.linkedin.com/jobs/search?keywords=pasantia%20sistemas&location=Buenos%20Aires%2C%20Argentina&f_TPR=r604800",
            "LinkedIn Argentina",
            "Pasantías y empleos part-time en Buenos Aires de sistemas, redes, hardware, firmware o infraestructura.",
            6
        ),
        (
            "LinkedIn Jobs - Redes, Telecomunicaciones & Electrónica",
            "https://www.linkedin.com/jobs/search?keywords=pasantia%20redes%20OR%20pasantia%20telecomunicaciones%20OR%20pasantia%20electronica&location=Buenos%20Aires%2C%20Argentina&f_TPR=r604800",
            "LinkedIn Redes/Hardware",
            "Pasantías y medio tiempo en redes, telecomunicaciones, electrónica, microcontroladores, firmware o IoT en CABA.",
            6
        ),
        (
            "LinkedIn Jobs - Pasantías Ingeniería & Tecnología",
            "https://www.linkedin.com/jobs/search?keywords=intern%20software%20OR%20internship%20engineering%20OR%20intern%20IT&location=Buenos%20Aires%2C%20Argentina&f_TPR=r604800",
            "LinkedIn Pasantías",
            "Pasantías universitarias de ingeniería informática, telecomunicaciones, cloud y arquitectura de sistemas en CABA.",
            6
        ),
        (
            "LinkedIn Jobs - Trainee & Part-Time Infraestructura & DevOps",
            "https://www.linkedin.com/jobs/search?keywords=trainee%20OR%20part%20time%20infraestructura%20OR%20cloud%20OR%20devops&location=Buenos%20Aires%2C%20Argentina&f_TPR=r604800",
            "LinkedIn Infra/Cloud",
            "Programas trainee sin experiencia o part-time de Linux, redes, administración de servidores y cloud en CABA.",
            6
        ),
        (
            "LinkedIn Jobs - Programación Embebida, Firmware & IoT",
            "https://www.linkedin.com/jobs/search?keywords=pasantia%20OR%20intern%20embebidos%20OR%20firmware%20OR%20iot&location=Buenos%20Aires%2C%20Argentina&f_TPR=r604800",
            "LinkedIn Hardware/Embebidos",
            "Oportunidades de electrónica, firmware, microcontroladores y programación de bajo nivel C/C++ en Buenos Aires.",
            6
        ),
        (
            "Get on Board - Pasantías & Part-Time IT",
            "https://www.getonbrd.com/empleos-part-time",
            "Get on Board",
            "Busca empleos part-time o medio tiempo compatibles con cursada universitaria en desarrollo, redes y sistemas.",
            6
        ),
        (
            "Get on Board - Sysadmin, DevOps & Cloud",
            "https://www.getonbrd.com/empleos-sysadmin-devops",
            "Get on Board DevOps",
            "Administración de servidores Linux, redes, DevOps e ingeniería de infraestructura en empresas auditadas.",
            6
        ),
        (
            "Get on Board - Programación & Desarrollo (Pasantes / Sin experiencia)",
            "https://www.getonbrd.com/empleos-programacion",
            "Get on Board Dev",
            "Ofertas de desarrollo de software, backend Python/C/Go y sistemas para pasantes o perfiles sin experiencia.",
            6
        ),
        (
            "Universidad de Palermo - Bolsa Campus",
            "https://up.hiringroomcampus.com/jobs",
            "Bolsa Universitaria",
            "Pasantías universitarias de sistemas, desarrollo, datos e IT publicadas en la bolsa de la UP.",
            6
        ),
        (
            "LinkedIn Jobs - Pasantías IA, Automatización & Data",
            "https://www.linkedin.com/jobs/search?keywords=pasantia%20inteligencia%20artificial%20OR%20pasantia%20automatizacion%20OR%20pasantia%20data%20OR%20pasante%20IA&location=Argentina&f_TPR=r604800",
            "LinkedIn IA/Automation",
            "Pasantías de inteligencia artificial, automatización (RPA, n8n, LLMs) y datos en Argentina o remoto.",
            6
        ),
        (
            "LinkedIn Jobs - AI / Automation / Data Intern",
            "https://www.linkedin.com/jobs/search?keywords=AI%20intern%20OR%20automation%20intern%20OR%20data%20intern%20OR%20machine%20learning%20intern&location=Argentina&f_TPR=r604800",
            "LinkedIn AI Intern",
            "Internships de AI, automation, machine learning y data en Argentina o remoto LATAM.",
            6
        ),
        (
            "Computrabajo - Pasante Sistemas",
            "https://ar.computrabajo.com/trabajo-de-pasante-sistemas",
            "Computrabajo",
            "Pasantías de sistemas, IT y desarrollo publicadas en Computrabajo Argentina.",
            6
        ),
        (
            "Computrabajo - Pasante IT / Programador",
            "https://ar.computrabajo.com/trabajo-de-pasante-programador",
            "Computrabajo Dev",
            "Pasantías de programación y desarrollo de software en Computrabajo Argentina.",
            6
        ),
        (
            "Computrabajo - Programador Part-Time",
            "https://ar.computrabajo.com/trabajo-de-programador-part-time",
            "Computrabajo Part-Time",
            "Empleos part-time de programación compatibles con la cursada universitaria.",
            6
        ),
        (
            "AD-CAP - Búsquedas",
            "https://www.ad-cap.com.ar/carreras/busquedas",
            "AD-CAP",
            "Búsquedas del portal de carreras de AD-CAP (sociedad de bolsa): pasantías de tecnología, IA y automatización.",
            6
        )
    ]
    # Migrate old LinkedIn targets: guest search ignores f_JT=I/P, so those URLs returned
    # Jr / Ssr / Analyst full-time roles. Rewrite them in place to the pasantia/intern keyword versions.
    legacy_target_urls = {
        "https://www.linkedin.com/jobs/search?keywords=sistemas&location=Buenos%20Aires%2C%20Argentina&f_JT=P&f_JT=I&f_TPR=r604800": 4,
        "https://www.linkedin.com/jobs/search?keywords=redes%20o%20telecomunicaciones%20o%20electronica&location=Buenos%20Aires%2C%20Argentina&f_JT=P&f_JT=I&f_TPR=r604800": 5,
        "https://www.linkedin.com/jobs/search?keywords=pasantia%20tecnologia%20o%20ingenieria&location=Buenos%20Aires%2C%20Argentina&f_JT=I&f_TPR=r604800": 6,
        "https://www.linkedin.com/jobs/search?keywords=trainee%20o%20junior%20infraestructura%20o%20cloud&location=Buenos%20Aires%2C%20Argentina&f_JT=P&f_JT=I&f_TPR=r604800": 7,
        "https://www.linkedin.com/jobs/search?keywords=embebidos%20o%20firmware%20o%20iot&location=Buenos%20Aires%2C%20Argentina&f_JT=P&f_JT=I&f_TPR=r604800": 8,
    }
    for old_url, seed_idx in legacy_target_urls.items():
        name, url, cat, crit, _ = targets_seed[seed_idx]
        cur.execute("SELECT id FROM agent_targets WHERE url = ?", (url,))
        if cur.fetchone():
            cur.execute("DELETE FROM agent_targets WHERE url = ?", (old_url,))
        else:
            cur.execute("UPDATE agent_targets SET name = ?, url = ?, category = ?, criteria = ? WHERE url = ?",
                        (name, url, cat, crit, old_url))

    for name, url, cat, crit, int_h in targets_seed:
        cur.execute("SELECT id FROM agent_targets WHERE url = ?", (url,))
        if not cur.fetchone():
            cur.execute("""
                INSERT INTO agent_targets (name, url, category, criteria, interval_hours, last_checked, active)
                VALUES (?, ?, ?, ?, ?, 0, 1)
            """, (name, url, cat, crit, int_h))
    conn.commit()

# CPU deltas
_cpu_lock = threading.Lock()
last_cpu_time = 0
last_cpu_idle = 0
_last_cpu_percent = None


def _read_proc_stat_totals():
    with open("/proc/stat", "r") as f:
        line = f.readline()
    parts = [float(x) for x in line.strip().split()[1:]]
    idle = parts[3] + (parts[4] if len(parts) > 4 else 0.0)
    return sum(parts), idle


def read_cpu_percent():
    global last_cpu_time, last_cpu_idle, _last_cpu_percent
    with _cpu_lock:
        try:
            total, idle = _read_proc_stat_totals()
            if last_cpu_time == 0:
                last_cpu_time = total
                last_cpu_idle = idle
                time.sleep(0.05)
                total, idle = _read_proc_stat_totals()

            diff_total = total - last_cpu_time
            diff_idle = idle - last_cpu_idle
            last_cpu_time = total
            last_cpu_idle = idle

            if diff_total <= 0:
                return _last_cpu_percent
            usage = round(max(0.0, min(100.0, 100.0 * (1.0 - (diff_idle / diff_total)))), 1)
            _last_cpu_percent = usage
            return usage
        except Exception as exc:
            print(f"[Metrics CPU Error] {exc}", file=sys.stderr)
            return None


def read_memory():
    try:
        mem = {}
        with open("/proc/meminfo", "r") as f:
            for line in f:
                parts = line.split(":")
                if len(parts) == 2:
                    key = parts[0].strip()
                    val = int(parts[1].strip().split()[0])
                    mem[key] = val
        if "MemTotal" not in mem or mem["MemTotal"] <= 0:
            return None
        total_mb = round(mem["MemTotal"] / 1024, 1)
        avail_kb = mem.get("MemAvailable", mem.get("MemFree"))
        if avail_kb is None:
            return None
        avail_mb = round(avail_kb / 1024, 1)
        used_mb = round(max(0.0, total_mb - avail_mb), 1)
        percent = round((used_mb / total_mb) * 100, 1)
        return {
            "total_mb": total_mb,
            "used_mb": used_mb,
            "avail_mb": avail_mb,
            "percent": percent
        }
    except Exception as exc:
        print(f"[Metrics Memory Error] {exc}", file=sys.stderr)
        return None


def read_temperature():
    try:
        for zone in ["thermal_zone0", "thermal_zone1"]:
            p = f"/sys/class/thermal/{zone}/temp"
            if os.path.exists(p):
                with open(p, "r") as f:
                    return round(float(f.read().strip()) / 1000.0, 1)
        return None
    except Exception as exc:
        print(f"[Metrics Temp Error] {exc}", file=sys.stderr)
        return None


def read_disk():
    try:
        st = os.statvfs("/")
        total_gb = round((st.f_blocks * st.f_frsize) / (1024**3), 1)
        if total_gb <= 0:
            return None
        free_gb = round((st.f_bavail * st.f_frsize) / (1024**3), 1)
        used_gb = round(max(0.0, total_gb - free_gb), 1)
        percent = round((used_gb / total_gb) * 100, 1)
        return {
            "total_gb": total_gb,
            "used_gb": used_gb,
            "free_gb": free_gb,
            "percent": percent
        }
    except Exception as exc:
        print(f"[Metrics Disk Error] {exc}", file=sys.stderr)
        return None


def read_uptime():
    try:
        with open("/proc/uptime", "r") as f:
            secs = int(float(f.readline().split()[0]))
        days = secs // 86400
        hours = (secs % 86400) // 3600
        mins = (secs % 3600) // 60
        return {
            "seconds": secs,
            "formatted": f"{days}d {hours}h {mins}m"
        }
    except Exception as exc:
        print(f"[Metrics Uptime Error] {exc}", file=sys.stderr)
        return None


# Network rate calculation
_net_lock = threading.Lock()
last_net_time = 0
last_rx_bytes = 0
last_tx_bytes = 0


def read_network_rates():
    global last_net_time, last_rx_bytes, last_tx_bytes
    with _net_lock:
        try:
            rx = 0
            tx = 0
            with open("/proc/net/dev", "r") as f:
                for line in f:
                    if ":" not in line:
                        continue
                    iface, data = line.split(":", 1)
                    iface = iface.strip()
                    if iface == "lo" or iface.startswith("veth") or iface.startswith("br-"):
                        continue
                    parts = data.strip().split()
                    rx += int(parts[0])
                    tx += int(parts[8])
            now = time.time()
            if last_net_time == 0:
                last_net_time = now
                last_rx_bytes = rx
                last_tx_bytes = tx
                return {
                    "rx_kbps": None,
                    "tx_kbps": None,
                    "rx_total_mb": round(rx / (1024 * 1024), 1),
                    "tx_total_mb": round(tx / (1024 * 1024), 1)
                }
            dt = now - last_net_time
            if dt <= 0:
                return {
                    "rx_kbps": None,
                    "tx_kbps": None,
                    "rx_total_mb": round(rx / (1024 * 1024), 1),
                    "tx_total_mb": round(tx / (1024 * 1024), 1)
                }
            rx_kbps = max(0.0, round(((rx - last_rx_bytes) / dt) / 1024.0, 1))
            tx_kbps = max(0.0, round(((tx - last_tx_bytes) / dt) / 1024.0, 1))
            last_net_time = now
            last_rx_bytes = rx
            last_tx_bytes = tx
            return {
                "rx_kbps": rx_kbps,
                "tx_kbps": tx_kbps,
                "rx_total_mb": round(rx / (1024 * 1024), 1),
                "tx_total_mb": round(tx / (1024 * 1024), 1)
            }
        except Exception as exc:
            print(f"[Metrics Net Error] {exc}", file=sys.stderr)
            return None


def read_ping_ms(host="1.1.1.1"):
    try:
        res = subprocess.run(["ping", "-c", "1", "-W", "1", host], capture_output=True, text=True, timeout=2)
        if res.returncode == 0:
            for line in res.stdout.split("\n"):
                if "time=" in line:
                    part = line.split("time=")[1].split()[0]
                    return round(float(part), 1)
        return None
    except Exception as exc:
        print(f"[Metrics Ping Error] {host}: {exc}", file=sys.stderr)
        return None


def measure_dns_latency(domain="cloudflare.com"):
    try:
        t0 = time.time()
        socket.gethostbyname(domain)
        return round((time.time() - t0) * 1000.0, 1)
    except Exception as exc:
        print(f"[Metrics DNS Error] {domain}: {exc}", file=sys.stderr)
        return None

# -------------------------------------------------------------
# ZERO-PIP REAL NETWORK SPEED & LATENCY TRACKER
# -------------------------------------------------------------
_speedtest_lock = threading.Lock()
_speedtest_running = False
_last_speedtest_result = None


def run_zero_pip_speedtest(source="manual"):
    global _speedtest_running, _last_speedtest_result
    with _speedtest_lock:
        if _speedtest_running:
            return _last_speedtest_result or {"status": "running"}
        _speedtest_running = True

    try:
        now = int(time.time())
        # 1. Pings ICMP reales a Gateway, Cloudflare y Google
        p_gw = read_ping_ms("192.168.1.1")
        p_cf = read_ping_ms("1.1.1.1")
        p_goog = read_ping_ms("8.8.8.8")
        dns_lat = measure_dns_latency("cloudflare.com")

        # 2. Medición real de descarga usando bloque estándar HTTP (3 MB)
        dl_mbps = None
        dl_error = None
        try:
            t0 = time.time()
            req = urllib.request.Request(
                "https://speed.cloudflare.com/__down?bytes=3000000",
                headers={"User-Agent": "curl/7.81.0"}
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                data_len = len(resp.read())
            dur = max(0.1, time.time() - t0)
            dl_mbps = round((data_len * 8) / (dur * 1000000.0), 2)
        except Exception as exc:
            dl_error = f"{type(exc).__name__}: {exc}"
            print(f"[Speedtest Download Error] {dl_error}", file=sys.stderr)

        # Subida no medida en modo zero-pip (nunca inventar dl * 0.28)
        ul_mbps = None

        res = {
            "status": "ok" if dl_mbps is not None else "error",
            "timestamp": now,
            "ping_gw_ms": p_gw,
            "ping_cf_ms": p_cf,
            "ping_google_ms": p_goog,
            "dns_ms": dns_lat,
            "download_mbps": dl_mbps,
            "upload_mbps": ul_mbps,
            "source": source
        }
        if dl_error:
            res["error"] = dl_error

        # Guardar en SQLite histórico
        conn = None
        try:
            conn = db_connect()
            cur = conn.cursor()
            cur.execute("""
                INSERT INTO network_speed_tests (timestamp, ping_gw_ms, ping_cf_ms, ping_google_ms, dns_ms, download_mbps, upload_mbps, source)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (now, p_gw, p_cf, p_goog, dns_lat, dl_mbps, ul_mbps, source))
            conn.commit()
        except Exception as e:
            print(f"[Speedtest DB Error] {e}", file=sys.stderr)
        finally:
            if conn is not None:
                conn.close()

        _last_speedtest_result = res
        return res
    finally:
        with _speedtest_lock:
            _speedtest_running = False

# -------------------------------------------------------------
# HOME ASSISTANT & REAL-TIME ALERTS DISPATCHER
# -------------------------------------------------------------
_alerts_lock = threading.Lock()
_last_alert_times = {}


def dispatch_ha_alert(title, message, alert_type="system", severity="warning", metric_val=0.0):
    now = int(time.time())
    with _alerts_lock:
        last_sent = _last_alert_times.get(alert_type, 0)
        # Cooldown anti-spam de 10 minutos por tipo de alerta
        if (now - last_sent) < 600:
            return False

    notified = False
    ntfy_topic = _load_env_var("NTFY_TOPIC")
    ntfy_url = _load_env_var("NTFY_URL", "https://ntfy.sh").rstrip("/")
    if not ntfy_topic:
        print("[Alert Dispatch Warning] NTFY_TOPIC no configurado en entorno/.env; alerta no enviada.", file=sys.stderr)
    else:
        prio_map = {"critical": 5, "high": 4, "warning": 3, "info": 3, "low": 2}
        payload = {
            "topic": ntfy_topic,
            "title": str(title or "Homelab"),
            "message": str(message or ""),
            "priority": prio_map.get(str(severity).lower(), 3),
        }
        try:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                ntfy_url,
                data=data,
                headers={"Content-Type": "application/json; charset=utf-8"},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                if 200 <= resp.status < 300:
                    notified = True
                else:
                    print(f"[Alert Dispatch Error] {ntfy_url}: HTTP {resp.status}", file=sys.stderr)
        except Exception as exc:
            print(f"[Alert Dispatch Error] {ntfy_url}: {type(exc).__name__}: {exc}", file=sys.stderr)

    if notified:
        with _alerts_lock:
            _last_alert_times[alert_type] = now

    # 2. Registrar en SQLite tabla system_alerts
    conn = None
    try:
        conn = db_connect()
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO system_alerts (timestamp, alert_type, severity, message, metric_val, notified_ha)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (now, alert_type, severity, message, metric_val, 1 if notified else 0))
        conn.commit()
    except Exception as e:
        print(f"[Alert DB Error] {e}", file=sys.stderr)
    finally:
        if conn is not None:
            conn.close()

    return bool(notified)

# -------------------------------------------------------------
# EXECUTIVE MORNING BRIEFING (08:00 AM) VIA PUSH & AI
# -------------------------------------------------------------
_briefing_lock = threading.Lock()
_last_briefing_date = None
_last_briefing_ts = None
_briefing_running = False


def generate_and_dispatch_morning_briefing(force=False):
    """
    Genera un reporte diario de 3 líneas a las 08:00 AM con:
    1. Salud de hardware (temperatura, RAM, uptime).
    2. Estado de backups y retención GFS de la madrugada.
    3. Nuevas pasantías detectadas por el radar IT.
    """
    global _last_briefing_date, _last_briefing_ts, _briefing_running
    today_str = now_ar().strftime("%Y-%m-%d")
    with _briefing_lock:
        if _briefing_running:
            return False
        if not force and _last_briefing_date == today_str:
            return False
        _briefing_running = True

    try:
        now = int(time.time())
        temp = read_temperature()
        mem = read_memory()
        uptime = read_uptime()

        conn = db_connect()
        try:
            cur = conn.cursor()
            last24 = now - 86400
            cur.execute("SELECT COUNT(*) FROM agent_findings WHERE timestamp >= ? AND is_read = 0", (last24,))
            new_jobs_today = cur.fetchone()[0]
            cur.execute("SELECT title, company, match_score FROM agent_findings WHERE is_applied = 0 ORDER BY match_score DESC, id DESC LIMIT 1")
            top_job = cur.fetchone()
        finally:
            conn.close()

        # Estado real de backups (verifica mtime < 24h en BACKUP_DIR)
        backup_count, latest_mtime, latest_name = _get_latest_backup_info()
        if latest_mtime is not None and (now - latest_mtime) <= 86400:
            latest_str = fromtimestamp_ar(latest_mtime).strftime("%d/%m %H:%M")
            backup_status = f"Backup reciente OK ({latest_str} AR)"
        elif latest_mtime is not None:
            age_days = round((now - latest_mtime) / 86400.0, 1)
            latest_str = fromtimestamp_ar(latest_mtime).strftime("%d/%m %H:%M")
            backup_status = f"ALERTA: sin backup en las últimas 24h (último: {latest_str}, hace {age_days} días)"
        else:
            backup_status = "ALERTA: sin backups en disco"

        temp_str = f"{temp}°C" if temp is not None else "N/D"
        ram_str = f"{mem['percent']}%" if mem and mem.get("percent") is not None else "N/D"
        uptime_str = uptime["formatted"] if uptime and uptime.get("formatted") else "N/D"
        top_job_str = f"Top vacante: {top_job[0]} en {top_job[1]} ({top_job[2]}% match)" if top_job else "Radar al día sin nuevas ofertas"

        prompt = f"""Genera un Resumen Matutino Ejecutivo ultra-conciso de exactamente 3 líneas para Santino Hickethier (Homelab Pro):
Línea 1: Hardware: Temp {temp_str}, RAM {ram_str} usada, Uptime {uptime_str}.
Línea 2: Respaldos: {backup_status}. Total snapshots preservados: {backup_count}.
Línea 3: Radar IT: {new_jobs_today} ofertas nuevas detectadas. {top_job_str}.

Mantén tono profesional, sin preámbulos, exactamente 3 líneas de texto plano."""

        ai_res = execute_hybrid_ai(prompt, purpose="Resumen Matutino 08:00", temperature=0.2, max_tokens=180, timeout=25, mime="text/plain")
        if ai_res.get("status") == "ok":
            briefing_text = ai_res.get("text", "").strip()
        else:
            briefing_text = f"Hardware: Temp {temp_str}, RAM {ram_str}, Uptime {uptime_str}.\nRespaldos: {backup_status} ({backup_count} snapshots).\nRadar IT: {new_jobs_today} nuevas vacantes. {top_job_str}."

        # Despachar como notificación proactiva a Home Assistant / iPhone
        sent = dispatch_ha_alert(
            title="Resumen Matutino Homelab",
            message=briefing_text,
            alert_type="morning_briefing",
            severity="info"
        )

        with _briefing_lock:
            _last_briefing_date = today_str
            _last_briefing_ts = int(time.time())
        print(f"[Morning Briefing] Procesado a las {now_ar().strftime('%H:%M:%S')} (notified_ha={sent})", file=sys.stderr)
        return {"status": "ok", "date": today_str, "briefing": briefing_text, "notified_ha": sent}
    finally:
        with _briefing_lock:
            _briefing_running = False

# -------------------------------------------------------------
# DOCKER RECOVERY WATCHDOG DAEMON
# -------------------------------------------------------------
CRITICAL_CONTAINERS = [
    "dashboard",
    "fail2ban",
    "vaultwarden",
    "uptime-kuma",
    "nginx-proxy-manager",
    "portainer",
    "homeassistant"
]

_watchdog_last_action = {}


def run_docker_watchdog_iteration():
    """Vigila el estado de salud de los contenedores Docker y reinicia automaticamente los caidos."""
    now = int(time.time())
    try:
        res = subprocess.run(
            ["docker", "ps", "-a", "--format", "{{.Names}}\t{{.Status}}\t{{.State}}"],
            capture_output=True,
            text=True,
            timeout=8
        )
        if res.returncode != 0:
            print(f"[Watchdog Error] docker ps exit {res.returncode}: {res.stderr.strip()}", file=sys.stderr)
            return

        for line in res.stdout.strip().split("\n"):
            if not line or "\t" not in line:
                continue
            parts = line.split("\t")
            c_name = parts[0].strip()
            c_status = parts[1].strip().lower()
            c_state = parts[2].strip().lower() if len(parts) > 2 else ""

            if c_name not in CRITICAL_CONTAINERS:
                continue

            is_unhealthy = "unhealthy" in c_status
            is_dead_or_exited = c_state in ["exited", "dead"] or "exited" in c_status

            if is_unhealthy or is_dead_or_exited:
                last_restart = _watchdog_last_action.get(c_name, 0)
                # Cooldown de 3 minutos por contenedor para no generar bucles infinitos
                if (now - last_restart) >= 180:
                    _watchdog_last_action[c_name] = now
                    reason = "unhealthy" if is_unhealthy else "detenido (exited)"
                    print(f"[Watchdog] Contenedor {c_name} detectado en estado {reason}. Auto-reparando...", file=sys.stderr)

                    restart_res = subprocess.run(["docker", "restart", c_name], capture_output=True, text=True, timeout=25)
                    if restart_res.returncode == 0:
                        title = f"Watchdog: {c_name} Auto-Restaurado"
                        action_msg = f"Watchdog auto-restauró el contenedor {c_name} (estado previo: {reason})."
                        sev = "warning"
                    else:
                        err_txt = (restart_res.stderr or restart_res.stdout or "").strip()[:200]
                        print(f"[Watchdog Error] docker restart {c_name} exit {restart_res.returncode}: {err_txt}", file=sys.stderr)
                        title = f"Watchdog: fallo al reiniciar {c_name}"
                        action_msg = f"Watchdog no pudo reiniciar {c_name} (estado previo: {reason}, exit {restart_res.returncode}): {err_txt}"
                        sev = "danger"

                    dispatch_ha_alert(
                        title=title,
                        message=action_msg,
                        alert_type=f"watchdog_recovery_{c_name}",
                        severity=sev
                    )
    except Exception as e:
        print(f"[Watchdog Error] {e}", file=sys.stderr)

def get_fail2ban_status():
    banned_ips = []
    total_banned = None
    currently_banned = None
    active = False
    error = None
    try:
        res = subprocess.run(["docker", "exec", "fail2ban", "fail2ban-client", "status", "sshd"], capture_output=True, text=True, timeout=5)
        if res.returncode == 0:
            active = True
            currently_banned = 0
            total_banned = 0
            for line in res.stdout.split("\n"):
                if "Currently banned:" in line:
                    currently_banned = int(line.split("Currently banned:")[1].strip())
                elif "Total banned:" in line:
                    total_banned = int(line.split("Total banned:")[1].strip())
                elif "Banned IP list:" in line:
                    ips = line.split("Banned IP list:")[1].strip().split()
                    for ip in ips:
                        banned_ips.append({
                            "ip": ip,
                            "jail": "sshd"
                        })
        else:
            error = (res.stderr or res.stdout or f"exit {res.returncode}").strip()[:200]
            print(f"[Fail2ban Error] exit {res.returncode}: {error}", file=sys.stderr)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        print(f"[Fail2ban Error] {error}", file=sys.stderr)
    out = {
        "active": active,
        "jail": "sshd",
        "currently_banned": currently_banned,
        "total_banned": total_banned,
        "banned_ips": banned_ips
    }
    if error:
        out["error"] = error
    return out


def get_docker_storage():
    containers = []
    errors = []
    try:
        res = subprocess.run(["docker", "ps", "--size", "--format", "{{.Names}}\t{{.Size}}"], capture_output=True, text=True, timeout=5)
        if res.returncode == 0:
            for line in res.stdout.strip().split("\n"):
                if "\t" in line:
                    name, sz = line.split("\t", 1)
                    virt = sz
                    layer = "0 B"
                    if "(virtual " in sz:
                        layer = sz.split("(virtual ")[0].strip()
                        virt = sz.split("(virtual ")[1].rstrip(")")
                    containers.append({
                        "name": name,
                        "writable_layer": layer,
                        "virtual_size": virt
                    })
        else:
            err = (res.stderr or f"exit {res.returncode}").strip()[:150]
            errors.append(f"docker ps: {err}")
            print(f"[Docker Storage Error] docker ps: {err}", file=sys.stderr)
    except Exception as exc:
        errors.append(f"docker ps: {type(exc).__name__}: {exc}")
        print(f"[Docker Storage Error] docker ps: {exc}", file=sys.stderr)

    total_images = None
    reclaimable = None
    reclaimable_pct = None
    try:
        res2 = subprocess.run(["docker", "system", "df"], capture_output=True, text=True, timeout=5)
        if res2.returncode == 0:
            for line in res2.stdout.split("\n"):
                if line.startswith("Images"):
                    parts = line.split()
                    if len(parts) >= 5:
                        total_images = parts[3]
                        reclaimable = parts[4]
                        if len(parts) >= 6:
                            reclaimable_pct = parts[5].strip("()")
        else:
            err = (res2.stderr or f"exit {res2.returncode}").strip()[:150]
            errors.append(f"docker df: {err}")
            print(f"[Docker Storage Error] docker df: {err}", file=sys.stderr)
    except Exception as exc:
        errors.append(f"docker df: {type(exc).__name__}: {exc}")
        print(f"[Docker Storage Error] docker df: {exc}", file=sys.stderr)

    out = {
        "containers": containers,
        "total_images_size": total_images,
        "reclaimable_images": reclaimable,
        "reclaimable_percent": reclaimable_pct
    }
    if errors:
        out["error"] = "; ".join(errors)
    return out


ALLOWED_RESTART_CONTAINERS = frozenset(CRITICAL_CONTAINERS)


def get_docker_containers():
    """Lista real de contenedores Docker via `docker ps -a --format '{{json .}}'`."""
    try:
        res = subprocess.run(
            ["docker", "ps", "-a", "--format", "{{json .}}"],
            capture_output=True,
            text=True,
            timeout=5
        )
        if res.returncode != 0:
            err = (res.stderr or res.stdout or f"exit {res.returncode}").strip()[:200]
            print(f"[Docker Containers Error] {err}", file=sys.stderr)
            return None, err
        containers = []
        for line in res.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except ValueError as exc:
                print(f"[Docker Containers JSON Error] {exc}", file=sys.stderr)
                continue
            containers.append({
                "id": item.get("ID", ""),
                "name": item.get("Names", ""),
                "image": item.get("Image", ""),
                "state": (item.get("State") or "").lower(),
                "status": item.get("Status", ""),
                "ports": item.get("Ports", "")
            })
        return containers, None
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        print(f"[Docker Containers Error] {err}", file=sys.stderr)
        return None, err


_WMO_WEATHER_MAP = {
    0: "Despejado", 1: "Mayormente despejado", 2: "Parcialmente nublado", 3: "Nublado",
    45: "Niebla", 48: "Niebla con escarcha",
    51: "Llovizna leve", 53: "Llovizna", 55: "Llovizna intensa",
    61: "Lluvia leve", 63: "Lluvia", 65: "Lluvia fuerte",
    80: "Chaparrones leves", 81: "Chaparrones", 82: "Chaparrones fuertes",
    95: "Tormenta", 96: "Tormenta con granizo", 99: "Tormenta fuerte",
}


def get_ha_weather(entity_id="open-meteo-ba"):
    """Lee clima real de Buenos Aires via Open-Meteo (gratis, sin API key)."""
    lat = _load_env_var("WEATHER_LAT", "-34.6037")
    lon = _load_env_var("WEATHER_LON", "-58.3816")
    url = (
        f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
        "&current=temperature_2m,relative_humidity_2m,weather_code&timezone=America%2FArgentina%2FBuenos_Aires"
    )
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "Homelab-API/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            if not (200 <= resp.status < 300):
                err = f"HTTP {resp.status}"
                print(f"[Weather Error] {err}", file=sys.stderr)
                return None, err
            data = json.loads(resp.read().decode("utf-8"))
        cur = data.get("current") if isinstance(data.get("current"), dict) else {}
        code = cur.get("weather_code")
        return {
            "temp": cur.get("temperature_2m"),
            "condition": _WMO_WEATHER_MAP.get(code, "Variable"),
            "humidity": cur.get("relative_humidity_2m"),
            "updated_at": cur.get("time"),
            "entity_id": entity_id,
        }, None
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        print(f"[Weather Error] {err}", file=sys.stderr)
        return None, err


def get_network_devices():
    known_devices = load_known_devices()
    devices = []
    seen_ips = set()
    try:
        with open("/proc/net/arp", "r") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 6:
                    ip = parts[0]
                    mac = parts[3].lower()
                    flags = parts[2]
                    dev = parts[5]
                    if dev not in ("wlp3s0", "enp8s0"):
                        continue
                    if mac == "00:00:00:00:00:00" or ip in seen_ips:
                        continue
                    seen_ips.add(ip)
                    meta = known_devices.get(mac, {
                        "hostname": f"device-{ip.split('.')[-1]}",
                        "type": "Dispositivo LAN",
                        "vendor": None
                    })
                    is_online = (flags == "0x2")
                    devices.append({
                        "hostname": meta.get("hostname", f"device-{ip.split('.')[-1]}"),
                        "ip": ip,
                        "mac": mac.upper(),
                        "type": meta.get("type", "Dispositivo LAN"),
                        "lease": None,
                        "iface": dev,
                        "vendor": meta.get("vendor"),
                        "speed": None,
                        "status": "online" if is_online else "idle"
                    })
    except Exception as exc:
        print(f"[Network Devices Error] /proc/net/arp: {exc}", file=sys.stderr)
    return devices

# -------------------------------------------------------------
# PI-HOLE FTL & GRAVITY REAL METRICS
# -------------------------------------------------------------
def get_pihole_live_stats():
    res = {
        "status": "offline",
        "blocking_enabled": None,
        "domains_being_blocked": None,
        "queries_today": None,
        "blocked_today": None,
        "percent_blocked": None,
        "dns_ip": "192.168.1.100"
    }
    errors = []

    # 1. Check status from pihole CLI
    try:
        proc = subprocess.run(["pihole", "status"], capture_output=True, text=True, timeout=3)
        out_txt = (proc.stdout or "").lower()
        if "blocking is enabled" in out_txt:
            res["blocking_enabled"] = True
            res["status"] = "active"
        elif "blocking is disabled" in out_txt:
            res["blocking_enabled"] = False
            res["status"] = "paused"
        elif proc.returncode == 0:
            res["status"] = "running"
        else:
            err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:150]
            errors.append(f"pihole status: {err}")
            print(f"[Pi-hole CLI Error] {err}", file=sys.stderr)
    except Exception as exc:
        errors.append(f"pihole status: {type(exc).__name__}: {exc}")
        print(f"[Pi-hole CLI Error] {exc}", file=sys.stderr)

    # 2. Gravity DB (domains blocked)
    c = None
    try:
        c = sqlite3.connect("file:/etc/pihole/gravity.db?mode=ro", uri=True, timeout=5.0)
        cur = c.cursor()
        cur.execute("SELECT COUNT(*) FROM gravity")
        res["domains_being_blocked"] = cur.fetchone()[0]
    except Exception as exc:
        errors.append(f"gravity.db: {type(exc).__name__}: {exc}")
        print(f"[Pi-hole Gravity Error] {exc}", file=sys.stderr)
    finally:
        if c is not None:
            c.close()

    # 3. FTL DB (queries today en hora Argentina)
    c = None
    try:
        c = sqlite3.connect("file:/etc/pihole/pihole-FTL.db?mode=ro", uri=True, timeout=5.0)
        cur = c.cursor()
        midnight = int(now_ar().replace(hour=0, minute=0, second=0, microsecond=0).timestamp())

        cur.execute("SELECT COUNT(id) FROM queries WHERE timestamp >= ?", (midnight,))
        today_total = cur.fetchone()[0]

        cur.execute("SELECT COUNT(id) FROM queries WHERE timestamp >= ? AND status IN (1, 4, 5, 6, 7, 8, 9, 10, 11, 15, 16)", (midnight,))
        today_blocked = cur.fetchone()[0]

        if today_total == 0:
            last24h = int(time.time()) - 86400
            cur.execute("SELECT COUNT(id) FROM queries WHERE timestamp >= ?", (last24h,))
            today_total = cur.fetchone()[0]
            cur.execute("SELECT COUNT(id) FROM queries WHERE timestamp >= ? AND status IN (1, 4, 5, 6, 7, 8, 9, 10, 11, 15, 16)", (last24h,))
            today_blocked = cur.fetchone()[0]

        res["queries_today"] = today_total
        res["blocked_today"] = today_blocked
        res["percent_blocked"] = round((today_blocked / today_total * 100), 1) if today_total > 0 else 0.0
    except Exception as exc:
        errors.append(f"pihole-FTL.db: {type(exc).__name__}: {exc}")
        print(f"[Pi-hole FTL Error] {exc}", file=sys.stderr)
    finally:
        if c is not None:
            c.close()

    if errors:
        res["error"] = "; ".join(errors)
    return res

# -------------------------------------------------------------
# AUTONOMOUS WEB INTELLIGENCE & RESEARCH AGENT
# -------------------------------------------------------------
class JobPageExtractor(HTMLParser):
    def __init__(self, base_url):
        super().__init__()
        self.base_url = base_url
        self.lines = []
        self.current_href = None
        self.ignore = False

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style', 'nav', 'footer', 'noscript', 'header'):
            self.ignore = True
            return
        if tag == 'a':
            for k, v in attrs:
                if k == 'href' and v:
                    self.current_href = urljoin(self.base_url, v)

    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'nav', 'footer', 'noscript', 'header'):
            self.ignore = False
            return
        if tag == 'a':
            self.current_href = None

    def handle_data(self, data):
        if not self.ignore and data.strip():
            txt = data.strip()
            if self.current_href and ('/jobs' in self.current_href or '/empleos' in self.current_href or '/vacantes' in self.current_href or 'hiringroomcampus' in self.current_href or 'linkedin.com/jobs' in self.current_href):
                self.lines.append(f"{txt} [LINK: {self.current_href}]")
            else:
                self.lines.append(txt)

    def get_content(self):
        return '\n'.join(self.lines)

def load_gemini_key():
    env_file = "/home/santino/infra/.env"
    if os.path.exists(env_file):
        try:
            with open(env_file, "r") as f:
                for line in f:
                    if line.startswith("GEMINI_API_KEY="):
                        return line.strip().split("=", 1)[1].strip('"\'')
        except Exception:
            pass
    return os.environ.get("GEMINI_API_KEY", "")

PC_BRIDGE_URL = "http://100.64.0.20:8099"
PC_BRIDGE_FALLBACK_LAN = "http://192.168.1.50:8099"

def check_pc_bridge_online():
    for base_url in [PC_BRIDGE_URL, PC_BRIDGE_FALLBACK_LAN]:
        try:
            req = urllib.request.Request(f"{base_url}/health")
            with urllib.request.urlopen(req, timeout=0.8) as resp:
                if resp.status == 200:
                    d = json.loads(resp.read().decode())
                    if d.get("status") == "online":
                        return base_url
        except Exception:
            pass
    return None

GEMINI_CLOUD_MODELS = ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash", "gemini-flash-lite-latest"]

def _gemini_single_call(model, key, prompt, temperature, max_tokens, timeout, mime="application/json"):
    t0 = time.time()
    payload = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens, "responseMimeType": mime}
    }).encode("utf-8")
    req = urllib.request.Request(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}",
                                 data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        res = json.loads(resp.read().decode("utf-8"))
    usage = res.get("usageMetadata", {})
    p_tokens = usage.get("promptTokenCount", len(prompt) // 4)
    c_tokens = usage.get("candidatesTokenCount", 0)
    return {
        "status": "ok",
        "model": f"{model} [Cloud]",
        "engine": "cloud-api",
        "text": res["candidates"][0]["content"]["parts"][0]["text"],
        "prompt_tokens": p_tokens,
        "completion_tokens": c_tokens,
        "total_tokens": usage.get("totalTokenCount", p_tokens + c_tokens),
        "latency_ms": int((time.time() - t0) * 1000)
    }

def _log_ai_usage(ts, model, prompt_tokens, completion_tokens, total_tokens, purpose, latency_ms, status):
    conn = None
    try:
        conn = db_connect()
        conn.execute("""
            INSERT INTO ai_usage_logs (timestamp, model, prompt_tokens, completion_tokens, total_tokens, purpose, latency_ms, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (int(ts), model, int(prompt_tokens or 0), int(completion_tokens or 0), int(total_tokens or 0), purpose, int(latency_ms or 0), status))
        conn.commit()
    except Exception as exc:
        print(f"[AI Usage Log Error] {exc}", file=sys.stderr)
    finally:
        if conn is not None:
            conn.close()


def _gemini_cloud_cascade(prompt, purpose, temperature, max_tokens, grace=4, hard_timeout=45, mime="application/json"):
    """
    Cascada secuencial contra la API directa de Google (cuota gratuita).
    Evita disparar 4 modelos en paralelo (ahorra 4x de cuota) y registra cada intento en ai_usage_logs.
    `grace` se mantiene en la firma por compatibilidad con llamadores existentes.
    """
    key = load_gemini_key()
    if not key:
        return {"status": "error", "message": "API Key de Google no configurada"}
    t0 = time.time()
    errors = {}
    for idx, model in enumerate(GEMINI_CLOUD_MODELS):
        elapsed = time.time() - t0
        remaining = hard_timeout - elapsed
        if remaining <= 1:
            errors[model] = "timeout global agotado"
            break
        models_left = len(GEMINI_CLOUD_MODELS) - idx
        per_call_timeout = max(5, min(25, remaining if models_left == 1 else remaining / max(1, min(models_left, 2))))
        call_t0 = time.time()
        try:
            out = _gemini_single_call(model, key, prompt, temperature, max_tokens, per_call_timeout, mime)
            call_ms = int((time.time() - call_t0) * 1000)
            _log_ai_usage(call_t0, out["model"], out["prompt_tokens"], out["completion_tokens"], out["total_tokens"], purpose, call_ms, "ok")
            out["latency_ms"] = int((time.time() - t0) * 1000)
            return out
        except Exception as exc:
            call_ms = int((time.time() - call_t0) * 1000)
            err_msg = f"{type(exc).__name__}: {exc}"
            errors[model] = err_msg
            print(f"[Gemini Cascade Error] {model}: {err_msg}", file=sys.stderr)
            _log_ai_usage(call_t0, f"{model} [Cloud]", 0, 0, 0, purpose, call_ms, "error")
    return {"status": "error", "message": f"Inferencia fallida: {'; '.join(f'{m}: {e[:60]}' for m, e in errors.items()) or 'timeout'}"}


def execute_hybrid_ai(prompt, purpose="General", temperature=0.1, max_tokens=800, timeout=40, prefer_cloud=True, mime="application/json"):
    """
    Motor de IA: SIEMPRE la API directa de Google (cascada con API key, la ruta soportada por los ToS).
    Ya no delega a 'agy -p' del PC Bridge: los procesos automaticos (resumen matutino, verificador,
    rastreo) no deben usar el login personal de Antigravity. `prefer_cloud` se conserva por
    compatibilidad con los llamadores y se ignora.
    """
    return _gemini_cloud_cascade(prompt, purpose, temperature, max_tokens, hard_timeout=max(45, timeout), mime=mime)


def load_santino_profile():
    paths = [
        "/home/santino/infra/santino_profile.json",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "configs", "santino_profile.json"),
        r"c:\Users\santi\Desktop\Homelab\configs\santino_profile.json"
    ]
    for p in paths:
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
    return {}


def generate_document_hybrid(finding, doc_type="cv", language="auto"):
    """
    CV / Cover Letter en 2 pasos (rapido y consistente):
    1. La IA solo ELIGE y ORDENA contenido del perfil real (JSON chico: ~600 tokens de salida)
       -> proyectos a destacar, tagline, resumen, skills / parrafos de la carta.
    2. Una plantilla fija arma el HTML (mismo diseno que los CVs hechos a mano) y el PC Bridge lo
       convierte a PDF con Edge si esta online. Si la IA falla, se usa un orden por defecto.
    """
    t0 = time.time()
    profile = load_santino_profile()
    lang = _doc_language(finding, language)
    plan, model_used = _doc_ai_plan(profile, finding, doc_type, lang)
    if doc_type == "cv":
        doc_html = _render_cv_html(profile, finding, lang, plan)
    else:
        doc_html = _render_cover_letter_html(profile, finding, lang, plan)

    pdf_b64 = ""
    bridge_url = check_pc_bridge_online()
    if bridge_url:
        try:
            req = urllib.request.Request(f"{bridge_url}/api/v1/render-pdf",
                                         data=json.dumps({"html": doc_html}).encode("utf-8"),
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=40) as resp:
                pdf_b64 = json.loads(resp.read().decode("utf-8")).get("pdf_base64", "")
        except Exception as e:
            print(f"[Document Engine] PDF via PC Bridge fallo: {e}", file=sys.stderr)

    safe_company = "".join(c for c in finding.get("company", "") if c.isalnum() or c in ['-', '_']) or "Job"
    doc_prefix = "CV" if doc_type == "cv" else "CoverLetter"
    return {
        "status": "ok",
        "doc_type": doc_type,
        "language": lang,
        "filename": f"{doc_prefix}_Santino_Hickethier_{safe_company}_{lang.upper()}.pdf",
        "html": doc_html,
        "pdf_base64": pdf_b64,
        "has_pdf": bool(pdf_b64),
        "model_used": model_used,
        "latency_ms": int((time.time() - t0) * 1000)
    }


def _doc_language(finding, language):
    if language in ("en", "english"):
        return "en"
    if language in ("es", "spanish", "espanol"):
        return "es"
    text = _norm_text(finding.get("title", ""), finding.get("summary", ""))
    en_hits = len(re.findall(r"\b(intern|internship|engineer|developer|remote|software|skills|experience|program|students|the|and|for|with)\b", text))
    es_hits = len(re.findall(r"\b(pasante|pasantia|desarrollador|ingeniero|estudiante|para|con|del|los|las|y)\b", text))
    return "en" if en_hits > es_hits else "es"


def _doc_ai_plan(profile, finding, doc_type, lang):
    """Pide a la IA un plan JSON chico. Devuelve (plan_dict, modelo) o ({}, 'plantilla') si falla."""
    projects = profile.get("projects", [])
    catalog = "\n".join(f"- {p['id']}: {p['name_en']} | {p['stack']} | tags: {', '.join(p.get('tags', []))}" for p in projects)
    skills = profile.get("technical_skills_en" if lang == "en" else "technical_skills") or profile.get("technical_skills", {})
    skill_pool = "; ".join(f"{_skill_label(k, lang)}: {', '.join(v)}" for k, v in skills.items())
    job = (f"Puesto: {finding.get('title', '')}\nEmpresa: {finding.get('company', '')}\n"
           f"Modalidad: {finding.get('modality', '')}\nDescripcion: {finding.get('summary', '')}")
    idioma = "INGLES" if lang == "en" else "ESPANOL (rioplatense neutro, sin voseo)"
    hechos = json.dumps({"summary": profile.get("summary_en" if lang == "en" else "summary", ""),
                         "projects": [{"id": p["id"], "bullets": p["bullets_en" if lang == "en" else "bullets_es"]} for p in projects]},
                        ensure_ascii=False)

    if doc_type == "cv":
        instruction = f"""Sos un reclutador tecnico. Elegi y ordena contenido REAL del candidato para su CV hacia esta oferta.
OFERTA:
{job}

PROYECTOS DISPONIBLES (id: nombre | stack | tags):
{catalog}

SKILLS DISPONIBLES (usa solo estas, no agregues ninguna): {skill_pool}

Responde SOLO un JSON valido en {idioma}:
{{
  "tagline": "Estudiante de Ingeniería en Informática | 2 o 3 áreas relevantes para la oferta (máx. 70 caracteres)",
  "summary": "2 frases en primera persona. Qué construye el candidato y qué aporta a ESTE puesto. Solo hechos de los proyectos. Prohibido: 'encajo perfectamente', 'perfect fit', 'apasionado', adjetivos vacíos.",
  "projects": ["id", "id", "id"],
  "also": ["id"],
  "skills": [["Categoria", "skill, skill, skill"], ["Categoria", "..."], ["Categoria", "..."]]
}}
Reglas: "projects" = los 3 proyectos más relevantes en orden; "also" = el resto. 3 categorías de skills priorizando lo que pide la oferta, usando los nombres de categoría de la lista. Ortografía y tildes correctas. Prohibido inventar experiencia, empresas, métricas o tecnologías."""
    else:
        instruction = f"""Sos un redactor de cartas de presentacion para pasantias. Escribi la carta del candidato para esta oferta.
OFERTA:
{job}

HECHOS REALES DEL CANDIDATO (usa SOLO estos; no inventes metricas, empresas ni tecnologias):
{hechos}

Responde SOLO un JSON valido en {idioma}:
{{
  "recipient": "Equipo de seleccion o equipo del area, en la empresa",
  "salutation": "Saludo formal",
  "opening": "3 frases: que puesto, por que esta empresa/puesto, quien es (estudiante de Ingenieria en Informatica en la UCA).",
  "points": [{{"title": "Habilidad que pide la oferta", "text": "2 frases en prosa normal: qué construyó en un proyecto concreto, para qué problema y cómo (sin etiquetas tipo Problema:/Solución:)"}}, {{"title": "...", "text": "..."}}, {{"title": "...", "text": "..."}}],
  "closing": "1 o 2 frases: invitación a una entrevista y agradecimiento. NO menciones horarios, carga horaria ni disponibilidad."
}}
Tono: directo, profesional, sin frases cliché. Máximo 300 palabras en total.
Redacción: primera persona en pasado para lo que hizo (construí, programé, publiqué), ortografía y tildes correctas, nombrá los proyectos (Tex AI, UCA MCP, Homelab, AlertAR)."""

    ai_res = execute_hybrid_ai(instruction, purpose=f"DocGen: {doc_type} {finding.get('company', '')}",
                               temperature=0.3, max_tokens=1600, timeout=45, prefer_cloud=True)
    if ai_res.get("status") != "ok":
        return {}, "plantilla (IA no disponible)"
    raw = ai_res.get("text", "")
    try:
        start, end = raw.find("{"), raw.rfind("}")
        plan = json.loads(raw[start:end + 1]) if start != -1 and end > start else {}
    except Exception:
        plan = {}
    return (plan if isinstance(plan, dict) else {}), ai_res.get("model", "IA")


_DOC_CSS = """
  @page { size: A4; margin: 0; }
  * { box-sizing: border-box; -webkit-print-color-adjust: exact; }
  html, body { margin: 0; padding: 0; background: #ffffff; }
  body { font-family: Arial, Helvetica, sans-serif; color: #1a1a1a; width: 210mm; padding: __PAD__; }
  a { color: inherit; text-decoration: none; }
  .name { font-size: 22pt; font-weight: 700; letter-spacing: 0.5px; text-align: center; color: #0b1f3a; }
  .tagline { text-align: center; font-size: 10pt; color: #3a4a63; margin-top: 3px; letter-spacing: 0.2px; }
  .contact { text-align: center; font-size: 8.8pt; color: #333; margin-top: 6px; line-height: 1.5; }
  .rule { border: 0; border-top: 1.6px solid #0b1f3a; margin: 10px 0 0 0; }
  .section { font-size: 10.2pt; font-weight: 700; text-transform: uppercase; letter-spacing: 0.9px; color: #0b1f3a;
             border-bottom: 0.8px solid #8d99ad; padding-bottom: 2px; margin: 13px 0 7px 0; }
  .summary { font-size: 9.5pt; line-height: 1.5; text-align: justify; margin-top: 12px; }
  .row { display: flex; justify-content: space-between; align-items: baseline; }
  .title { font-weight: 700; font-size: 9.9pt; }
  .meta { font-size: 9pt; color: #444; white-space: nowrap; margin-left: 12px; }
  .sub { font-style: italic; font-size: 9pt; color: #3a4a63; margin-top: 2px; }
  .entry { margin-bottom: 9px; }
  ul { margin: 5px 0 0 0; padding-left: 16px; }
  li { font-size: 9.2pt; line-height: 1.4; margin-bottom: 2.5px; text-align: justify; }
  .skill { font-size: 9.3pt; line-height: 1.5; margin-bottom: 4px; }
  .meta-row { display: flex; justify-content: space-between; font-size: 9.8pt; margin-top: 18px; }
  .re { font-weight: 700; font-size: 10.6pt; margin-top: 16px; color: #0b1f3a; }
  p { font-size: 10.4pt; line-height: 1.6; margin: 0 0 11px 0; text-align: justify; }
  .salute { font-size: 10.4pt; margin-top: 16px; margin-bottom: 11px; }
  .bul { margin: 0 0 11px 0; padding-left: 18px; }
  .bul li { font-size: 10.4pt; line-height: 1.55; margin-bottom: 7px; }
  .sig { font-size: 10.4pt; margin-top: 18px; line-height: 1.7; }
  .sig b { font-size: 11pt; color: #0b1f3a; }
"""

_SKILL_LABELS = {
    "programming_languages": ("Lenguajes", "Languages"),
    "web_and_backend": ("Web y Backend", "Web & Backend"),
    "ai_and_automation": ("IA y Automatización", "AI & Automation"),
    "data": ("Datos", "Data"),
    "systems_and_devops": ("Sistemas y DevOps", "Systems & DevOps"),
    "networks": ("Redes", "Networks"),
    "iot": ("IoT y Embebidos", "IoT & Embedded"),
    "methodologies": ("Metodologías", "Methodologies"),
}

def _skill_label(key, lang):
    k = str(key).strip().lower().replace(" ", "_")
    if k in _SKILL_LABELS:
        return _SKILL_LABELS[k][1 if lang == "en" else 0]
    return str(key).strip()

def _e(s):
    return html_escape(str(s or ""), quote=False)

def _doc_bullet(text):
    return f"<li>{_e(text)}</li>"

def _doc_header(profile, tagline):
    p = profile.get("personal", {})
    return f"""<div class="name">{_e(p.get('full_name', 'Santino Hickethier')).upper()}</div>
<div class="tagline">{_e(tagline)}</div>
<div class="contact">{_e(p.get('location', ''))} &nbsp;|&nbsp; {_e(p.get('phone', ''))} &nbsp;|&nbsp; {_e(p.get('email', ''))}<br>
{_e(p.get('linkedin', ''))} &nbsp;|&nbsp; {_e(p.get('github', ''))}</div>
<hr class="rule">"""

def _default_project_order(profile, finding):
    """Orden por coincidencia de tags con la oferta (respaldo si la IA no responde)."""
    text = _norm_text(finding.get("title", ""), finding.get("summary", ""))
    def score(p):
        return sum(1 for t in p.get("tags", []) if t in text) + (0.5 if p["id"] in ("tex_ai", "uca_mcp", "homelab") else 0)
    return [p["id"] for p in sorted(profile.get("projects", []), key=score, reverse=True)]

def _render_cv_html(profile, finding, lang, plan):
    en = lang == "en"
    projects = {p["id"]: p for p in profile.get("projects", [])}
    order = list(dict.fromkeys(i for i in plan.get("projects", []) if i in projects))[:4]
    for pid in _default_project_order(profile, finding):
        if len(order) >= 3:
            break
        if pid not in order:
            order.append(pid)
    also = [i for i in projects if i not in order]

    degree = "Informatics Engineering Student" if en else "Estudiante de Ingeniería en Informática"
    areas = str(plan.get("tagline", "")).split("|")[-1].strip() if "|" in str(plan.get("tagline", "")) else ""
    tagline = f"{degree} | {areas or ('AI, Backend & Infrastructure' if en else 'IA, Backend e Infraestructura')}"
    summary = plan.get("summary") or profile.get("summary_en" if en else "summary", "")

    edu = ""
    for ed in profile.get("education", []):
        edu += f"""<div class="entry"><div class="row"><span class="title">{_e(ed['institution_en' if en else 'institution'])}</span>
<span class="meta">{_e(ed['dates_en' if en else 'dates'])}</span></div><div class="sub">{_e(ed['degree_en' if en else 'degree'])}</div></div>"""

    proj = ""
    for pid in order:
        p = projects[pid]
        link = f" &nbsp;·&nbsp; {_e(p['link'])}" if p.get("link") else ""
        bullets = "".join(_doc_bullet(b) for b in p["bullets_en" if en else "bullets_es"])
        proj += f"""<div class="entry"><div class="row"><span class="title">{_e(p['name_en' if en else 'name'])}</span>
<span class="meta">{_e(p['dates_en' if en else 'dates'])}</span></div><div class="sub">{_e(p['stack'])}{link}</div><ul>{bullets}</ul></div>"""
    if also:
        items = "; ".join(f"{_e((projects[i]['name_en' if en else 'name']).split(' – ')[0])} ({_e(projects[i]['dates_en' if en else 'dates'])})" for i in also)
        proj += f"""<div class="entry"><ul><li><b>{'Also' if en else 'Además'}:</b> {items}.</li></ul></div>"""

    skill_src = profile.get("technical_skills_en" if en else "technical_skills") or profile.get("technical_skills", {})
    allowed = {s.lower() for v in skill_src.values() for s in v}
    skills_rows = []
    for row in plan.get("skills", [])[:4]:
        if isinstance(row, (list, tuple)) and len(row) == 2:
            kept = [s.strip() for s in str(row[1]).split(",") if s.strip().lower() in allowed or any(s.strip().lower() in a for a in allowed)]
            if kept:
                skills_rows.append((_skill_label(row[0], lang), ", ".join(kept)))
    if not skills_rows:
        ts = skill_src
        skills_rows = [("AI & Data" if en else "IA y Datos", ", ".join(ts.get("ai_and_automation", [])[:5] + ts.get("data", [])[:2])),
                       ("Engineering" if en else "Desarrollo", ", ".join(ts.get("programming_languages", [])[:6] + ts.get("web_and_backend", [])[:4])),
                       ("Systems" if en else "Sistemas", ", ".join(ts.get("systems_and_devops", [])[:6]))]
    skills = "".join(f"<div class=\"skill\"><b>{_e(k)}:</b> {_e(v)}</div>" for k, v in skills_rows)

    langs = " &nbsp;|&nbsp; ".join(f"<b>{_e(l['language_en' if en else 'language'])}:</b> {_e(l['level_en' if en else 'level'])}" for l in profile.get("languages", []))
    awards = "".join(f"<div class=\"skill\">{_e(a['name_en' if en else 'name'])}</div>" for a in profile.get("awards", []))
    s = (("Profile", "Education", "Technical Projects", "Skills", "Languages & Recognition") if en
         else ("Perfil", "Educación", "Proyectos", "Habilidades", "Idiomas y Reconocimientos"))
    css = _DOC_CSS.replace("__PAD__", "13mm 16mm 8mm 16mm")
    return f"""<!DOCTYPE html><html lang="{lang}"><head><meta charset="utf-8">
<title>Santino Hickethier - CV - {_e(finding.get('company', ''))}</title><style>{css}</style></head><body>
{_doc_header(profile, tagline)}
<div class="summary">{_e(summary)}</div>
<div class="section">{s[1]}</div>{edu}
<div class="section">{s[2]}</div>{proj}
<div class="section">{s[3]}</div>{skills}
<div class="section">{s[4]}</div><div class="skill">{langs}</div>{awards}
</body></html>"""

def _render_cover_letter_html(profile, finding, lang, plan):
    en = lang == "en"
    company = finding.get("company", "") or ("the company" if en else "la empresa")
    title = finding.get("title", "")
    months_es = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
    today = datetime.now()
    date_str = today.strftime("%B %d, %Y") if en else f"{today.day} de {months_es[today.month - 1]} de {today.year}"
    recipient = plan.get("recipient") or (f"Hiring Team, {company}" if en else f"Equipo de Selección, {company}")
    subject = f"Application for {title}" if en else f"Postulación: {title}"
    salutation = plan.get("salutation") or ("Dear Hiring Team," if en else "Estimado equipo de selección:")
    opening = plan.get("opening") or (
        f"I am applying for the {title} position at {company}. I am an Informatics Engineering student at UCA and I build and ship real software." if en
        else f"Me postulo a la posición de {title} en {company}. Soy estudiante de Ingeniería en Informática en la UCA y construyo y publico software real.")
    points = [pt for pt in plan.get("points", []) if isinstance(pt, dict) and pt.get("text")][:3]
    if not points:
        by_id = {p["id"]: p for p in profile.get("projects", [])}
        for pid in _default_project_order(profile, finding)[:3]:
            b = by_id[pid]["bullets_en" if en else "bullets_es"]
            text = str(b[0])
            points.append({"title": by_id[pid]["name_en" if en else "name"].split(" – ")[0], "text": text[:1].upper() + text[1:]})
    closing = plan.get("closing") or (
        "I would be glad to discuss the role in an interview. Thank you for your time and consideration." if en
        else "Me encantaría conversar sobre la posición en una entrevista. Muchas gracias por su tiempo.")
    bullets = "".join(f"<li><b>{_e(pt.get('title', ''))}:</b> {_e(pt['text'])}</li>" for pt in points)
    p = profile.get("personal", {})
    tagline = "Informatics Engineering Student" if en else "Estudiante de Ingeniería en Informática"
    css = _DOC_CSS.replace("__PAD__", "17mm 20mm 14mm 20mm")
    return f"""<!DOCTYPE html><html lang="{lang}"><head><meta charset="utf-8">
<title>Santino Hickethier - Cover Letter - {_e(company)}</title><style>{css}</style></head><body>
{_doc_header(profile, tagline)}
<div class="meta-row"><span><b>{'To' if en else 'Para'}:</b> {_e(recipient)}</span><span>{_e(date_str)}</span></div>
<div class="re">{_e(subject)}</div>
<div class="salute">{_e(salutation)}</div>
<p>{_e(opening)}</p>
<ul class="bul">{bullets}</ul>
<p>{_e(closing)}</p>
<div class="sig">{'Sincerely' if en else 'Saludos cordiales'},<br><b>{_e(p.get('full_name', 'Santino Hickethier'))}</b></div>
</body></html>"""


def parse_agent_findings_json(raw_text):
    if not raw_text:
        return []
    
    text = raw_text.strip()
    if "```json" in text:
        text = text.split("```json", 1)[1]
        if "```" in text:
            text = text.split("```", 1)[0]
    elif "```" in text:
        text = text.split("```", 1)[1]
        if "```" in text:
            text = text.split("```", 1)[0]

    f_idx = text.find('{')
    l_idx = text.rfind('}')
    if f_idx != -1 and l_idx != -1 and l_idx > f_idx:
        candidate = text[f_idx:l_idx+1]
        try:
            d = json.loads(candidate)
            if isinstance(d, dict) and "encontrados" in d:
                return d["encontrados"]
            elif isinstance(d, list):
                return d
        except Exception:
            pass

    items = []
    pattern = re.compile(r'\{[^{}]*?"titulo"\s*:\s*"([^"]+)"[^{}]*?"empresa"\s*:\s*"([^"]+)"[^{}]*?\}', re.DOTALL)
    for m in pattern.finditer(raw_text):
        chunk = m.group(0)
        try:
            obj = json.loads(chunk)
            items.append(obj)
        except Exception:
            t_m = re.search(r'"titulo"\s*:\s*"([^"]+)"', chunk)
            e_m = re.search(r'"empresa"\s*:\s*"([^"]+)"', chunk)
            mod_m = re.search(r'"modalidad"\s*:\s*"([^"]+)"', chunk)
            res_m = re.search(r'"resumen"\s*:\s*"([^"]+)"', chunk)
            lnk_m = re.search(r'"link"\s*:\s*"([^"]+)"', chunk)
            sc_m = re.search(r'"match_score"\s*:\s*(\d+)', chunk)
            rea_m = re.search(r'"match_reason"\s*:\s*"([^"]+)"', chunk)
            if t_m and e_m:
                items.append({
                    "titulo": t_m.group(1),
                    "empresa": e_m.group(1),
                    "modalidad": mod_m.group(1) if mod_m else "Part-Time / CABA",
                    "resumen": res_m.group(1) if res_m else "",
                    "link": lnk_m.group(1) if lnk_m else "",
                    "match_score": int(sc_m.group(1)) if sc_m else 80,
                    "match_reason": rea_m.group(1) if rea_m else "",
                    "missing_skills": [],
                    "language": "es"
                })

    # Fallback for Markdown bullet points (e.g. Selected Candidate / **PUESTO**: ... **EMPRESA**: ...)
    if not items and ("PUESTO" in raw_text or "Puesto" in raw_text or "Candidate" in raw_text):
        blocks = re.split(r'(?:\n\s*#{1,4}\s*|\n\s*Selected Candidate|\n\s*Candidato|\n\s*-\s*\*\*PUESTO)', raw_text, flags=re.IGNORECASE)
        for b in blocks:
            if not b.strip():
                continue
            t_m = re.search(r'(?:PUESTO|Puesto|Titulo|Título|Title)\s*[:\*]+\s*`?([^\n`\*]+)`?', b, re.IGNORECASE)
            e_m = re.search(r'(?:EMPRESA|Empresa|Company)\s*[:\*]+\s*`?([^\n`\*]+)`?', b, re.IGNORECASE)
            l_m = re.search(r'(?:LINK|Link|URL|url)\s*[:\*]+\s*`?([^\n`\*\s]+)`?', b, re.IGNORECASE)
            m_m = re.search(r'(?:MODALIDAD|Modalidad|Modality)\s*[:\*]+\s*`?([^\n`\*]+)`?', b, re.IGNORECASE)
            s_m = re.search(r'(?:Score|Puntaje|Match|Afinidad)\s*[:\*]+\s*(\d{1,3})%?', b, re.IGNORECASE)
            r_m = re.search(r'(?:Match Reason|Razon|Razón|Motivo|Justificacion)\s*[:\*]+\s*`?([^\n`\*]+)`?', b, re.IGNORECASE)
            if t_m and (e_m or l_m):
                items.append({
                    "titulo": t_m.group(1).strip(),
                    "empresa": e_m.group(1).strip() if e_m else "Tech Company",
                    "modalidad": m_m.group(1).strip() if m_m else "Part-Time / Remoto",
                    "resumen": r_m.group(1).strip() if r_m else t_m.group(1).strip(),
                    "link": l_m.group(1).strip() if l_m else "",
                    "match_score": int(s_m.group(1)) if s_m else 85,
                    "match_reason": r_m.group(1).strip() if r_m else "Afinidad con perfil de ingenieria y redes",
                    "missing_skills": [],
                    "language": "es"
                })

    return items


JUNK_TITLE_PATTERNS = [
    'sign in', 'iniciar sesion', 'iniciar sesión', 'privacy', 'privacidad', 'terminos', 'términos',
    'policy', 'politica', 'política', 'cookie', 'agree', 'open roles', 'jobs in', 'alerta', 'alert',
    'search jobs', 'buscar empleo', 'ver mas', 'ver más', 'facebook', 'twitter', 'instagram',
    'todos los derechos', 'all rights', 'magic link', 'password', 'contraseña', 'condiciones',
    'postularse', 'inscribirme', 'solicitud enviada', 'subir cv', 'enviar cv', 'ver oferta',
    'skip to', 'main content', 'past week', 'past month', 'past 24 hours', 'any time', 'filter by',
    'sort by', 'reset', 'clear all', 'show more', 'show less', 'experience level', 'job type', 'on-site/remote'
]

NON_TECH_BLACKLIST = [
    'agro-ganadero', 'ejecutiva', 'secretaria', 'abogado', 'abogada', 'contador', 'contadora',
    'finanzas', 'supply chain', 'comercial', 'recepcionista', 'enfermer', 'medico', 'médico',
    'psicolog', 'ventas', 'cajero', 'cajera', 'mozo', 'limpieza', 'chofer', 'logistica',
    'logística', 'abastecimiento', 'marketing', 'community manager', 'disenador', 'diseñador',
    'rrhh', 'recursos humanos', 'seleccion', 'selección', 'liquidación', 'liquidacion',
    'gastronomia', 'gastronomía', 'ventas telefónicas', 'atención al cliente', 'atencion al cliente',
    'soporte tecnico', 'help desk', 'service desk', 'mesa de ayuda',
    'auditoria contable', 'tax', 'impuestos', 'payroll', 'liquidaciones', 'call center',
    'docente', 'profesor', 'profesora', 'maestro', 'maestra', 'pedagog', 'colegio', 'escuela',
    'administracion', 'administración', 'asistente administrativo'
]

def canonicalize_job_url(url):
    if not url:
        return ""
    m = re.search(r'linkedin\.com/jobs/view/(?:[^/?#]*-)?(\d+)', url)
    if m:
        return f"https://www.linkedin.com/jobs/view/{m.group(1)}"
    p = urllib.parse.urlparse(url)
    clean_params = []
    if p.query:
        for q in p.query.split("&"):
            k = q.split("=")[0].lower()
            if k not in ['ref', 'refid', 'trackingid', 'position', 'pagenum', 'utmsource', 'utm_source', 'utm_medium', 'utm_campaign']:
                clean_params.append(q)
    new_query = "&".join(clean_params)
    return urllib.parse.urlunparse((p.scheme, p.netloc, p.path.rstrip('/'), p.params, new_query, ""))

def normalize_job_key(title, company):
    t = re.sub(r'\(.*?\)|\[.*?\]', '', (title or "").lower()).strip()
    t = re.sub(r'[^a-z0-9\s]', ' ', t)
    t = re.sub(r'\s+', ' ', t).strip()
    c = (company or "").lower().replace("argentina", "").replace("sa", "").replace("s.a.", "").strip()
    c = re.sub(r'[^a-z0-9\s]', ' ', c)
    c = re.sub(r'\s+', ' ', c).strip()
    return (t, c)

def _norm_text(*parts):
    """Lowercase + strip accents so 'pasantía' == 'pasantia'."""
    raw = " ".join(str(p) for p in parts if p)
    return "".join(c for c in unicodedata.normalize("NFKD", raw.lower()) if not unicodedata.combining(c))

# Solo cuentan como "primera oportunidad": pasantia, intern, practicante, part-time/media jornada,
# trainee o declaracion explicita de "sin experiencia / primer empleo". Junior/Jr/Analyst NO alcanzan.
# Todos con limites de palabra: 'intern' ya no matchea 'internal'/'international'/'internet'.
# 'pasant' va sin \b final para tolerar tildes corruptas ('Pasant?a' y otros mojibake).
ENTRY_LEVEL_SIGNALS = [
    ("Pasantía", re.compile(r"\bpasant|\bbecari[oa]s?\b|\bpracticas? (?:profesional|rentada|universitaria)|\bpracticantes?\b")),
    ("Intern", re.compile(r"\binterns?\b|\binternships?\b|\bsummer students?\b|\bworking students?\b")),
    ("Part-Time", re.compile(r"\bpart[\s\-]?time\b|\bmedia jornada\b|\bmedio tiempo\b|\bjornada (?:reducida|parcial)\b")),
    ("Trainee", re.compile(r"\btrainees?\b|\bprograma de jovenes profesionales\b|\bgraduate program\b")),
    ("Primer empleo", re.compile(r"\bsin experiencia\b|\bno experience\b|\bprimer (?:empleo|trabajo)\b|\bprimera (?:experiencia|oportunidad)\b|\bfirst job\b|\bentry[\s\-]?level\b|\bestudiantes?\b|\bstudents?\b")),
]

# Anios de experiencia exigidos (>=2) o experiencia previa explicita.
EXPERIENCE_REQUIRED_RE = re.compile(
    r"\b(?:[2-9]|1\d)\s*\+?\s*(?:anos?|years?|yrs?)\b"
    r"|\bexperiencia (?:previa|comprobable|minima|laboral previa|demostrable)\b"
    r"|\bproven experience\b|\bprevious experience\b|\bminimum (?:of )?\d"
)

FULL_TIME_RE = re.compile(
    r"\bjornada completa\b|\bfull[\s\-]?time\b|\btiempo completo\b|\bdedicacion exclusiva\b|\b(?:40|45|48) ?(?:hs|horas)\b"
)
# Pasantias / intern / part-time pueden mencionar 'full time' (ej. summer internship) y siguen valiendo.
# Trainee NO esta aca: un "Programa Trainee full-time" se descarta porque no es compatible con la cursada.
PART_TIME_OR_INTERN_RE = re.compile(
    r"\bpasant|\binterns?\b|\binternships?\b|\bpracticantes?\b|\bpart[\s\-]?time\b|\bmedia jornada\b|\bmedio tiempo\b"
)

def entry_level_label(*parts):
    """Devuelve 'Pasantía' / 'Intern' / 'Part-Time' / 'Trainee' / 'Primer empleo' o None si no es primera oportunidad."""
    text = _norm_text(*parts)
    for label, rx in ENTRY_LEVEL_SIGNALS:
        if rx.search(text):
            return label
    return None

def has_experience_requirement(*parts):
    return bool(EXPERIENCE_REQUIRED_RE.search(_norm_text(*parts)))

def is_full_time_only(*parts):
    """True si es full-time y NO se declara pasantia/intern/part-time."""
    text = _norm_text(*parts)
    return bool(FULL_TIME_RE.search(text)) and not PART_TIME_OR_INTERN_RE.search(text)

def has_term(text, terms):
    """Match por palabra completa (evita que 'it' matchee 'capital' o 'data' dentro de 'database')."""
    t = _norm_text(text)
    return any(re.search(r"(?<![a-z0-9])" + re.escape(_norm_text(k)) + r"(?![a-z0-9])", t) for k in terms)

SEMI_SENIOR_BLACKLIST = [
    'semi-senior', 'semisenior', ' ssr', 'mid-senior', 'semi senior', 'ssr ', '(ssr)', '[ssr]',
    'ssr.', 'semi-sr', 'semisr', 'senior', ' sr.', ' sr ', 'lead', 'staff', 'principal',
    'architect', 'arquitecto', 'gerente', 'head of', 'jefe ', 'director', 'consultant', 'consultor',
    'founding', 'manager'
]

HARD_SENIORITY_RE = re.compile(
    r"\bsemi[\s\-]?senior\b|\bsemi[\s\-]?sr\b|\bssr\b|\bmid[\s\-]?senior\b|\bsenior\b|\bsr\b|\bleads?\b|\bstaff\b|\bprincipal\b"
    r"|\bhead of\b|\bdirector|\bgerente\b|\bjefe\b|\bjefa\b|\bfounding\b"
)
SOFT_SENIORITY_RE = re.compile(r"\barchitect|\barquitect|\bconsultant\b|\bconsultor|\bmanager\b")

def is_senior_role(*parts):
    """Senior/SSR/Lead siempre descarta; Architect/Consultant/Manager solo si NO es un intern/pasante
    (ej. 'Solution Architect Intern' o 'Product Manager Intern' son validos)."""
    text = _norm_text(*parts)
    if HARD_SENIORITY_RE.search(text):
        return True
    return bool(SOFT_SENIORITY_RE.search(text)) and entry_level_label(text) not in ("Pasantía", "Intern")

OUT_OF_COUNTRY_BLACKLIST = [
    'santiago de chile', 'santiago, chile', 'santiago cl', 'santiago', 'valparaiso', 'concepcion',
    'colombia', 'bogota', 'medellin', 'peru', 'lima', 'mexico', 'cdmx', 'guadalajara', 'monterrey',
    'uruguay', 'montevideo', 'espana', 'madrid', 'barcelona', 'chile'
]

# Solo CABA y Gran Buenos Aires (o remoto). Una ciudad o provincia nombrada fuera del AMBA descarta la oferta.
AMBA_RE = re.compile(
    r"\b(caba|capital federal|ciudad autonoma|buenos aires y alrededores|gran buenos aires|gba|conurbano|amba|"
    r"vicente lopez|olivos|florida|munro|martinez|san isidro|beccar|acassuso|boulogne|tigre|san fernando|pilar|escobar|garin|"
    r"san martin|tres de febrero|caseros|hurlingham|ituzaingo|moron|haedo|castelar|merlo|moreno|la matanza|san justo|ramos mejia|"
    r"lanus|avellaneda|quilmes|bernal|lomas de zamora|banfield|adrogue|almirante brown|esteban echeverria|ezeiza|"
    r"jose c\. paz|malvinas argentinas|san miguel|nordelta|llavallol|victoria|los polvorines|tortuguitas|don torcuato|"
    r"puerto madero|palermo|belgrano|nunez|recoleta|retiro|microcentro|san telmo|caballito|almagro|villa urquiza|colegiales|"
    r"saavedra|villa crespo|barracas|parque patricios|monserrat|san nicolas, capital)\b")
OUTSIDE_AMBA_RE = re.compile(
    r"\b(cordoba|rosario|santa fe|mendoza|tucuman|neuquen|salta|jujuy|chaco|resistencia|corrientes|misiones|posadas|"
    r"entre rios|parana|san juan|san luis|la rioja|catamarca|santiago del estero|formosa|la pampa|santa rosa|rio negro|"
    r"bariloche|chubut|comodoro|trelew|puerto madryn|santa cruz|rio gallegos|tierra del fuego|ushuaia|"
    r"mar del plata|bahia blanca|tandil|olavarria|junin|pergamino|necochea|azul|la plata|campana|zarate|lujan|chascomus|"
    r"rafaela|venado tuerto|villa maria|rio cuarto|arroyito|casilda|san nicolas de los arroyos|"
    r"chile|santiago de chile|uruguay|montevideo|paraguay|brasil|brazil|sao paulo|mexico|cdmx|colombia|bogota|medellin|"
    r"peru|lima|ecuador|espana|spain|madrid|barcelona|united states|estados unidos|usa|canada|india|poland|portugal)\b")
REMOTE_RE = re.compile(r"\b(remoto|remota|remote|100% remoto|work from home|teletrabajo)\b")

def is_outside_amba(location, title=""):
    """True si la oferta es presencial/hibrida fuera de CABA y Gran Buenos Aires."""
    loc = _norm_text(location)
    if REMOTE_RE.search(_norm_text(location, title)):
        return False
    # CABA explicita gana; despues una ciudad/provincia de afuera; despues los partidos del GBA
    # (asi "San Miguel de Tucuman" no pasa por "San Miguel")
    if re.search(r"\b(caba|capital federal|ciudad autonoma)\b", loc):
        return False
    if OUTSIDE_AMBA_RE.search(loc):
        return True
    return False

CLOSED_JOB_INDICATORS = [
    'solicitudes cerradas', 'no longer accepting', 'ya no se aceptan', 'no se aceptan nuevas',
    'no se aceptan más solicitudes', 'cerrada', 'closed', 'convocatoria cerrada', 'posicion cubierta',
    'empleo cerrado'
]

TECH_KEYWORDS = [
    'developer', 'desarrollador', 'desarrollo', 'software', 'backend', 'frontend', 'fullstack',
    'python', 'linux', 'devops', 'cloud', 'aws', 'docker', 'kubernetes', 'redes',
    'network', 'telecom', 'telecomunicaciones', 'sistemas', 'infraestructura', 'data',
    'datos', 'ciberseguridad', 'seguridad', 'firmware', 'embebido', 'embedded',
    'iot', 'hardware', 'c++', 'golang', 'sql', 'ingenieria', 'ingeniería', 'ingeniero', 'it',
    'tecnologia', 'tecnología', 'programador', 'microservicios',
    'technology', 'tech', 'informatica', 'computacion', 'ai', 'ia', 'inteligencia artificial', 'machine learning',
    'llm', 'genai', 'automation', 'automatizacion', 'rpa', 'analytics', 'analitica', 'business intelligence', 'bi',
    'qa', 'testing', 'sap', 'erp', 'transformacion digital', 'digital', 'engineering', 'validaciones de software'
]


LINKEDIN_GUEST_SEARCH = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
LINKEDIN_GUEST_POSTING = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/"

def http_get_text(url, timeout=20, extra_headers=None):
    """GET pidiendo gzip: con el Wi-Fi 2.4 GHz del server (a veces ~10 KB/s) una pagina de LinkedIn
    pasa de ~29 KB a ~3 KB. Sin gzip los requests se cortaban por timeout y el portal quedaba en 0."""
    headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)', 'Accept-Language': 'es-AR,es;q=0.9', 'Accept-Encoding': 'gzip'}
    headers.update(extra_headers or {})
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        if r.headers.get('Content-Encoding', '').lower() == 'gzip':
            raw = gzip.decompress(raw)
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        return raw.decode('latin-1', errors='replace')

_LINKEDIN_LOCK = threading.Lock()
_LINKEDIN_LAST = [0.0]
LINKEDIN_MIN_GAP = 4.0  # segundos entre requests a LinkedIn (todos los portales comparten el limite)

def linkedin_get(url):
    """Serializa los requests a LinkedIn: con 8 portales en paralelo LinkedIn devolvia 429 y portales
    enteros quedaban en 0. Un reintento tras 429 con espera larga."""
    for attempt in range(2):
        with _LINKEDIN_LOCK:
            wait = LINKEDIN_MIN_GAP - (time.time() - _LINKEDIN_LAST[0])
            if wait > 0:
                time.sleep(wait)
            try:
                return http_get_text(url, timeout=20)
            except urllib.error.HTTPError as e:
                if e.code != 429 or attempt == 1:
                    raise
            finally:
                _LINKEDIN_LAST[0] = time.time()
        time.sleep(30)

def fetch_linkedin_cards(params, pages=3):
    """Tarjetas de la API publica de LinkedIn: [{title, company, location, link, date}]. 10 por pagina."""
    cards = []
    for page in range(pages):
        url = LINKEDIN_GUEST_SEARCH + "?" + urllib.parse.urlencode({**params, "start": page * 10})
        try:
            html = linkedin_get(url)
        except Exception as e:
            label = params.get('keywords') or f"empresa {params.get('f_C', '')}"
            print(f"[LinkedIn] pagina {page + 1} fallo ({label}): {type(e).__name__}: {e}", file=sys.stderr)
            break
        found = 0
        for block in re.split(r'<li>', html)[1:]:
            t_m = re.search(r'base-search-card__title[^>]*>\s*(.*?)\s*<', block, re.S)
            u_m = re.search(r'href="(https://[a-z]+\.linkedin\.com/jobs/view/[^"?]+)', block)
            if not t_m or not u_m:
                continue
            c_m = re.search(r'base-search-card__subtitle[^>]*>.*?<a[^>]*>\s*(.*?)\s*<', block, re.S)
            l_m = re.search(r'job-search-card__location[^>]*>\s*(.*?)\s*<', block, re.S)
            d_m = re.search(r'datetime="([\d-]+)"', block)
            found += 1
            cards.append({
                "title": html_unescape(t_m.group(1)).strip(),
                "company": html_unescape(c_m.group(1)).strip() if c_m else "",
                "location": html_unescape(l_m.group(1)).strip() if l_m else "",
                "link": canonicalize_job_url(u_m.group(1)),
                "date": d_m.group(1) if d_m else ""
            })
        if found < 10:
            break
    return cards

def fetch_linkedin_company(job_link):
    """Nombre real de la empresa de un aviso de LinkedIn (para reparar filas viejas guardadas como 'LinkedIn Job')."""
    m = re.search(r'/jobs/view/(\d+)', job_link or "")
    if not m:
        return ""
    try:
        req = urllib.request.Request(LINKEDIN_GUEST_POSTING + m.group(1), headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
        with urllib.request.urlopen(req, timeout=8) as r:
            html = r.read().decode('utf-8', errors='replace')
        c_m = re.search(r'topcard__org-name-link[^>]*>\s*(.*?)\s*<', html, re.S) or re.search(r'topcard__flavor[^>]*>\s*(.*?)\s*<', html, re.S)
        return html_unescape(c_m.group(1)).strip() if c_m else ""
    except Exception:
        return ""


def extract_raw_jobs_from_target(t):
    t_id, t_name, t_url, t_criteria, t_last_chk, t_last_hash = t
    jobs = []
    try:
        # 1. CAFÉDEV (Official REST API with tech queries)
        if "cafedev.co" in t_url:
            seen_cafe = set()
            for q_term in ["pasantia", "intern", "trainee", "part-time", "sin experiencia"]:
                api_url = f"https://api.cafedev.co/v1/jobs?limit=50&q={urllib.parse.quote(q_term)}"
                try:
                    req = urllib.request.Request(api_url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
                    with urllib.request.urlopen(req, timeout=5) as cr:
                        cd = json.loads(cr.read().decode('utf-8'))
                        for it in cd.get("items", []):
                            i_id = it.get("id")
                            if not i_id or i_id in seen_cafe:
                                continue
                            seen_cafe.add(i_id)
                            
                            country = (it.get("country") or "").lower()
                            wp = (it.get("workplace_type") or "").lower()
                            countries = [c.lower() for c in it.get("countries", [])]
                            if country != "ar" and wp != "remote" and "ar" not in countries:
                                continue
                                
                            sen = (it.get("seniority") or "").lower()
                            t_title = it.get("title", "")
                            tl = t_title.lower()
                            jtl = f"{tl} {sen}"
                            
                            if any(b in tl for b in NON_TECH_BLACKLIST) or is_senior_role(jtl):
                                continue
                            if has_experience_requirement(jtl):
                                continue
                            entry_label = entry_level_label(jtl)
                            if not entry_label:
                                continue
                            if is_full_time_only(jtl):
                                continue

                            skills_list = it.get("skills", [])
                            skills_str = ", ".join(skills_list[:5]) if isinstance(skills_list, list) else ""
                            city = it.get("city") or ""
                            loc_str = f"{city}, {country}".strip(', ') or ("Remoto (LATAM)" if wp == "remote" else "Buenos Aires, Argentina")
                            raw_link = it.get("url") or it.get("apply_url") or f"https://cafedev.co/empleos/{i_id}"
                            link = canonicalize_job_url(raw_link)
                            
                            jobs.append({
                                "target_id": t_id,
                                "target_name": t_name,
                                "title": t_title,
                                "company": it.get("company_name", "CaféDev Partner"),
                                "modality": f"{entry_label} / {'Remoto' if wp == 'remote' else 'Híbrido'}",
                                "location": loc_str,
                                "skills": skills_str,
                                "link": link
                            })
                except Exception:
                    pass

        # 2. WORK SEARCH ARGENTINA (REST API)
        elif "work-search-ten.vercel.app" in t_url:
            seen_ws = set()
            ws_urls = [
                "https://work-search-ten.vercel.app/api/jobs?country=AR&q=pasantia",
                "https://work-search-ten.vercel.app/api/jobs?country=AR&q=intern",
                "https://work-search-ten.vercel.app/api/jobs?country=AR&q=trainee",
                "https://work-search-ten.vercel.app/api/jobs?country=AR&q=part-time"
            ]
            for ws_url in ws_urls:
                try:
                    req = urllib.request.Request(ws_url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
                    with urllib.request.urlopen(req, timeout=8) as r:
                        raw_b = r.read()
                        d = json.loads(raw_b.decode('utf-8'))
                    for j in d.get("jobs", []):
                        jid = j.get("id") or j.get("url")
                        if not jid or jid in seen_ws:
                            continue
                        seen_ws.add(jid)
                        
                        j_title = j.get("title", "")
                        j_type = (j.get("job_type") or "").strip()
                        tl = j_title.lower()
                        jtl = (j_title + " " + j_type).lower()
                        
                        if any(b in tl for b in NON_TECH_BLACKLIST) or is_senior_role(jtl):
                            continue
                        if has_experience_requirement(jtl):
                            continue
                        entry_label = entry_level_label(jtl)
                        if not entry_label:
                            continue
                        if is_full_time_only(jtl):
                            continue

                        link = canonicalize_job_url(j.get("url", ""))
                        jobs.append({
                            "target_id": t_id,
                            "target_name": t_name,
                            "title": j_title,
                            "company": j.get("company", "Empresa"),
                            "modality": f"{j_type or entry_label} / {j.get('remote', 'Remoto/Híbrido')}",
                            "location": j.get("location", "Buenos Aires, Argentina"),
                            "skills": "",
                            "link": link
                        })
                except Exception:
                    pass

        # 3. GET ON BOARD (Official REST API)
        elif "getonbrd.com" in t_url:
            seen_gob = set()
            gob_urls = [
                "https://www.getonbrd.com/api/v0/search/jobs?query=pasantia",
                "https://www.getonbrd.com/api/v0/search/jobs?query=intern",
                "https://www.getonbrd.com/api/v0/search/jobs?query=trainee",
                "https://www.getonbrd.com/api/v0/search/jobs?query=part-time",
                "https://www.getonbrd.com/api/v0/categories/programming/jobs?per_page=50",
                "https://www.getonbrd.com/api/v0/categories/sysadmin-devops-qa/jobs?per_page=50"
            ]
            for gob_url in gob_urls:
                try:
                    req = urllib.request.Request(gob_url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
                    with urllib.request.urlopen(req, timeout=8) as r:
                        d = json.loads(r.read().decode('utf-8'))
                        for item in d.get("data", []):
                            i_id = item.get("id")
                            if not i_id or i_id in seen_gob:
                                continue
                            seen_gob.add(i_id)
                            
                            attr = item.get("attributes", {})
                            # Get on Board seniority ids: 1 = Sin experiencia, 2 = Junior, 3 = Semi Senior, 4 = Senior, 5 = Expert
                            try:
                                sen_id = int(attr.get("seniority", {}).get("data", {}).get("id", 0))
                            except (TypeError, ValueError):
                                sen_id = 0
                            if sen_id > 2:
                                continue
                                
                            is_rem = attr.get("remote", False)
                            countries = [c.lower() for c in attr.get("countries", [])]
                            if not is_rem and "argentina" not in countries:
                                continue
                                
                            g_title = attr.get("title", "")
                            gtl = g_title.lower()
                            if any(b in gtl for b in NON_TECH_BLACKLIST) or is_senior_role(gtl):
                                continue
                            if has_experience_requirement(gtl):
                                continue
                            # Junior (2) ya no alcanza: tiene que decir pasantia/intern/part-time/trainee o ser "Sin experiencia" (1)
                            entry_label = entry_level_label(gtl) or ("Primer empleo" if sen_id == 1 else None)
                            if not entry_label:
                                continue
                            if is_full_time_only(gtl):
                                continue
                                
                            comp_name = attr.get("company", {}).get("data", {}).get("attributes", {}).get("name", "Get on Board Partner")
                            raw_link = item.get("links", {}).get("public_url") or attr.get("links", {}).get("public_url", "")
                            if not raw_link:
                                continue
                            link = canonicalize_job_url(raw_link)
                            
                            modality = f"{entry_label} / {attr.get('remote_modality') or ('Remoto' if is_rem else 'Híbrido')}"
                            loc = "Argentina / Remoto" if is_rem else "Buenos Aires, Argentina"
                            
                            jobs.append({
                                "target_id": t_id,
                                "target_name": t_name,
                                "title": g_title,
                                "company": comp_name,
                                "modality": modality,
                                "location": loc,
                                "skills": "",
                                "link": link
                            })
                except Exception:
                    pass

        # 4. HIRINGROOM CAMPUS (UCA / UB University Job Boards)
        elif "hiringroomcampus.com" in t_url:
            parsed_t = urllib.parse.urlparse(t_url)
            base_host = f"{parsed_t.scheme}://{parsed_t.netloc}"
            base_jobs_url = f"{base_host}/jobs"
            seen_hr = set()
            for sub_q in ["", "sistemas", "tecnologia", "infraestructura", "telecomunicaciones", "redes", "cloud", "desarrollo"]:
                sub_url = base_jobs_url
                if sub_q:
                    sub_url += f"?q={urllib.parse.quote(sub_q)}"
                try:
                    if True:
                        s_html = http_get_text(sub_url, timeout=30)
                        idx = s_html.find("window.__STATE__ = ")
                        if idx != -1:
                            d, _ = json.JSONDecoder().raw_decode(s_html[idx + len("window.__STATE__ = "):].strip())
                            for j in d.get("data", []):
                                slug = j.get("url")
                                j_name = j.get("name", "").strip()
                                j_area = j.get("job_area", "")
                                # job_type viene como "Pasantía" / "Full-time" / "No especificado": antes se ignoraba
                                j_type = (j.get("job_type") or "").strip()
                                if slug and slug not in seen_hr and j_name:
                                    jl = (j_name + " " + j_area).lower()
                                    if any(b in jl for b in NON_TECH_BLACKLIST) or is_senior_role(jl):
                                        continue
                                    if has_experience_requirement(jl):
                                        continue
                                    entry_label = entry_level_label(j_name, j_type)
                                    if not entry_label or is_full_time_only(j_name, j_type):
                                        continue
                                    seen_hr.add(slug)
                                    jobs.append({
                                        "target_id": t_id,
                                        "target_name": t_name,
                                        "title": j_name,
                                        "company": j.get("company", {}).get("name", ""),
                                        "modality": entry_label,
                                        "location": f"{j.get('city', '')}, Argentina",
                                        "skills": j_area,
                                        "link": canonicalize_job_url(f"{base_jobs_url}/{slug}")
                                    })
                except Exception:
                    pass

        # 4b. COMPUTRABAJO (server-rendered listing, one slug per search)
        elif "computrabajo.com" in t_url:
            parsed_t = urllib.parse.urlparse(t_url)
            base_host = f"{parsed_t.scheme}://{parsed_t.netloc}"
            for page in (1, 2):
                page_url = t_url + (f"?p={page}" if page > 1 else "")
                try:
                    html = http_get_text(page_url, timeout=40)
                except Exception as e:
                    print(f"[Computrabajo] {t_name} p{page} fallo: {type(e).__name__}: {e}", file=sys.stderr)
                    break
                for art in re.findall(r'<article.*?</article>', html, re.S):
                    m = re.search(r'class="js-o-link[^"]*"[^>]*href="([^"]+)"[^>]*>\s*(.*?)\s*</a>', art, re.S)
                    if not m:
                        continue
                    c_title = html_unescape(re.sub(r'<.*?>', '', m.group(2))).strip()
                    comp_m = re.search(r'offer-grid-article-company-url[^>]*>\s*(.*?)\s*</a>', art, re.S)
                    loc_m = re.search(r'<span class="mr10">\s*(.*?)\s*</span>', art, re.S)
                    tl = c_title.lower()
                    if any(b in tl for b in NON_TECH_BLACKLIST) or is_senior_role(tl):
                        continue
                    if has_experience_requirement(tl) or is_full_time_only(tl):
                        continue
                    entry_label = entry_level_label(tl)
                    if not entry_label:
                        continue
                    jobs.append({
                        "target_id": t_id,
                        "target_name": t_name,
                        "title": c_title[:90],
                        "company": html_unescape(re.sub(r'<.*?>', '', comp_m.group(1))).strip() if comp_m else "Computrabajo",
                        "modality": entry_label,
                        "location": html_unescape(re.sub(r'<.*?>', '', loc_m.group(1))).strip() if loc_m else "Argentina",
                        "skills": "",
                        "link": canonicalize_job_url(base_host + m.group(1).split('#')[0])
                    })

        # 5. LINKEDIN JOBS (Filtered for past 7 days & active postings)
        elif "linkedin.com" in t_url:
            # Guest jobs API: trae titulo, empresa, ubicacion y fecha por tarjeta (la pagina de busqueda
            # parseada como texto perdia la empresa). Respeta keywords, location y f_C; ignora f_JT/f_E.
            q = urllib.parse.parse_qs(urllib.parse.urlparse(t_url).query)
            params = {k: q[k][0] for k in ("keywords", "location", "f_C", "geoId") if k in q}
            params.setdefault("location", "Argentina")
            for card in fetch_linkedin_cards(params, pages=4):
                title = card["title"]
                tl = title.lower()
                if len(title) < 5 or any(p in tl for p in JUNK_TITLE_PATTERNS) or any(b in tl for b in NON_TECH_BLACKLIST):
                    continue
                if is_senior_role(tl) or has_experience_requirement(tl) or any(c in tl for c in CLOSED_JOB_INDICATORS):
                    continue
                # El titulo es la unica señal confiable: "Analista Ssr" o "Desarrollador Jr" no pasan
                entry_label = entry_level_label(tl)
                if not entry_label or is_full_time_only(tl):
                    continue
                jobs.append({
                    "target_id": t_id,
                    "target_name": t_name,
                    "title": title[:90],
                    "company": card["company"] or "LinkedIn",
                    "modality": entry_label,
                    "location": card["location"] or "Argentina",
                    "skills": "",
                    "link": card["link"]
                })

        # 5b. STARTUPS ARGENTINA (directorio de startups; listado server-rendered, 24 vacantes por pagina)
        # Solo las areas Ingenieria y Datos e IA; los mismos filtros que el resto de los portales.
        elif "startupsargentina.com" in t_url:
            seen_sa = set()
            row_re = re.compile(r'<a[^>]*href="(/empleos/[^"/]+/[0-9a-f-]{36}/[^"]*)"[^>]*>.*?<strong>(.*?)</strong>\s*<span>(.*?)</span>', re.S)
            for area in ("engineering", "data"):
                for page in range(1, 9):
                    page_url = f"https://www.startupsargentina.com/empleos?area={area}" + (f"&page={page}" if page > 1 else "")
                    try:
                        html = http_get_text(page_url, timeout=25)
                    except Exception as e:
                        print(f"[StartupsArgentina] {area} p{page} fallo: {type(e).__name__}: {e}", file=sys.stderr)
                        break
                    rows = row_re.findall(html)
                    if not rows:
                        break
                    for href, raw_title, raw_meta in rows:
                        if href in seen_sa:
                            continue
                        seen_sa.add(href)
                        title = html_unescape(re.sub(r'<.*?>', '', raw_title)).strip()
                        comp_m = re.search(r'<b>(.*?)</b>', raw_meta, re.S)
                        company = html_unescape(re.sub(r'<.*?>', '', comp_m.group(1))).strip() if comp_m else "Startup"
                        meta = [p.strip() for p in html_unescape(re.sub(r'<.*?>', '', raw_meta)).split('·')]
                        location = meta[1] if len(meta) > 1 else "Argentina"
                        mode = next((p for p in meta[2:] if p.lower() in ("remoto", "híbrido", "hibrido", "presencial")), "")
                        tl = (title + " " + mode).lower()
                        if len(title) < 5 or any(b in tl for b in NON_TECH_BLACKLIST) or is_senior_role(tl):
                            continue
                        if has_experience_requirement(tl):
                            continue
                        entry_label = entry_level_label(tl)
                        if not entry_label or is_full_time_only(tl):
                            continue
                        jobs.append({
                            "target_id": t_id,
                            "target_name": t_name,
                            "title": title[:90],
                            "company": company,
                            "modality": f"{entry_label} / {mode}" if mode else entry_label,
                            "location": location,
                            "skills": "",
                            "link": canonicalize_job_url("https://www.startupsargentina.com" + href)
                        })
                    if len(rows) < 24:
                        break
                    time.sleep(1.0)

        # 5c. AD-CAP (portal de carreras propio; Next.js server-rendered, todas las búsquedas en una página)
        elif "ad-cap.com.ar" in t_url:
            html = http_get_text("https://www.ad-cap.com.ar/carreras/busquedas", timeout=30)
            seen_ad = set()
            for art in re.findall(r'<article.*?</article>', html, re.S):
                h_m = re.search(r'<h3[^>]*>(.*?)</h3>', art, re.S)
                l_m = re.search(r'href="(/carreras/busquedas/aplicar/[^"?#]+)', art)
                if not h_m or not l_m or l_m.group(1) in seen_ad:
                    continue
                seen_ad.add(l_m.group(1))
                area_m = re.search(r'<span[^>]*>(.*?)</span>', h_m.group(1), re.S)
                area = html_unescape(re.sub(r'<.*?>', '', area_m.group(1))).strip(' - ') if area_m else ""
                title = html_unescape(re.sub(r'<.*?>', '', re.sub(r'<span.*?</span>', '', h_m.group(1), flags=re.S))).strip()
                tl = title.lower()
                if len(title) < 5 or any(b in tl for b in NON_TECH_BLACKLIST) or is_senior_role(tl):
                    continue
                if has_experience_requirement(tl):
                    continue
                entry_label = entry_level_label(tl)
                if not entry_label or is_full_time_only(tl):
                    continue
                jobs.append({
                    "target_id": t_id,
                    "target_name": t_name,
                    "title": title[:90],
                    "company": "AD-CAP",
                    "modality": f"{entry_label} / {area}" if area else entry_label,
                    "location": "Buenos Aires, Argentina",
                    "skills": "",
                    "link": canonicalize_job_url("https://www.ad-cap.com.ar" + l_m.group(1))
                })

        # 6. GENERIC FALLBACK
        else:
            req = urllib.request.Request(t_url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
            with urllib.request.urlopen(req, timeout=6) as r:
                raw_b = r.read()
                try:
                    html = raw_b.decode('utf-8')
                except UnicodeDecodeError:
                    html = raw_b.decode('latin-1', errors='replace')

            parser = JobPageExtractor(t_url)
            parser.feed(html)
            raw_lines = [l for l in parser.get_content().split('\n') if len(l) > 4]
            for l in raw_lines:
                link_m = re.search(r'\[LINK:\s*(https?://[^\]]+)\]', l)
                raw_l = link_m.group(1) if link_m else t_url
                link = canonicalize_job_url(raw_l)
                title_c = l.split('[LINK:')[0].strip()
                tl = title_c.lower()
                if len(title_c) < 5 or any(p in tl for p in JUNK_TITLE_PATTERNS) or any(b in tl for b in NON_TECH_BLACKLIST):
                    continue
                if is_senior_role(tl):
                    continue
                if has_experience_requirement(tl):
                    continue
                entry_label = entry_level_label(tl)
                if not entry_label or is_full_time_only(tl):
                    continue
                if any(c in tl for c in CLOSED_JOB_INDICATORS):
                    continue
                jobs.append({
                    "target_id": t_id,
                    "target_name": t_name,
                    "title": title_c[:70],
                    "company": t_name,
                    "modality": entry_label,
                    "location": "Buenos Aires, Argentina",
                    "skills": "",
                    "link": link
                })
    except Exception as e:
        print(f"[Target Extract Error] {t_name}: {e}", file=sys.stderr)
    return jobs


def run_agent_job_scraper(target_id=None, force=True):
    key = load_gemini_key()
    if not key:
        return {"status": "error", "message": "API Key de Google no configurada"}

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    
    if target_id:
        cur.execute("SELECT id, name, url, criteria, last_checked, last_hash FROM agent_targets WHERE id = ?", (target_id,))
    else:
        cur.execute("SELECT id, name, url, criteria, last_checked, last_hash FROM agent_targets WHERE active = 1")
    
    targets = cur.fetchall()
    now = int(time.time())

    # 1. Fetch raw jobs in parallel across all targeted sources.
    # Antes el limite era 30 s para TODO el rastreo: con el Wi-Fi lento del server los portales que no
    # terminaban a tiempo se descartaban en silencio y el rastreo igual decia "todos al dia".
    all_raw_jobs = []
    per_target = {}
    started = time.time()
    pool = ThreadPoolExecutor(max_workers=min(8, len(targets) or 1))
    future_map = {pool.submit(extract_raw_jobs_from_target, t): t for t in targets}
    try:
        for fut in as_completed(future_map, timeout=120 if target_id else 300):
            t_name = future_map[fut][1]
            try:
                jobs = fut.result()
                all_raw_jobs.extend(jobs)
                per_target[t_name] = f"{len(jobs)} ofertas en {int(time.time() - started)}s"
            except Exception as e:
                per_target[t_name] = f"error {type(e).__name__}"
    except Exception:
        pass
    pool.shutdown(wait=False, cancel_futures=True)
    timed_out = [t[1] for t in targets if t[1] not in per_target]
    for name, res in per_target.items():
        print(f"[Scraper] Portal {name}: {res}", file=sys.stderr)
    for name in timed_out:
        print(f"[Scraper] Portal {name}: SIN RESPUESTA (tiempo agotado)", file=sys.stderr)

    # 2. Check existing findings to avoid duplicate evaluations
    cur.execute("SELECT link, title, company FROM agent_findings")
    existing_rows = cur.fetchall()
    existing_links = {canonicalize_job_url(r[0]) for r in existing_rows if r[0]}
    existing_keys = {normalize_job_key(r[1], r[2]) for r in existing_rows if r[1]}

    # 3. Fast pre-filter and intelligent prioritization for Santino's genuine profile
    candidates = []
    seen_in_batch_links = set()
    seen_in_batch_keys = set()
    for j in all_raw_jobs:
        t_title = j.get("title", "").strip()
        t_comp = j.get("company", "").strip()
        t_link = canonicalize_job_url(j.get("link", "").strip())
        t_skills = j.get("skills", "").strip()
        t_mod = j.get("modality", "").strip()
        t_loc = j.get("location", "").strip()
        if not t_title or not t_link:
            continue
        
        # Discard duplicates in DB
        if t_link in existing_links:
            continue
        norm_key = normalize_job_key(t_title, t_comp)
        if norm_key in existing_keys:
            continue
        
        # Discard duplicates in current batch
        if t_link in seen_in_batch_links or norm_key in seen_in_batch_keys:
            continue
        seen_in_batch_links.add(t_link)
        seen_in_batch_keys.add(norm_key)

        tl = (t_title + " " + t_skills + " " + t_mod + " " + t_loc).lower()
        
        # Strictly discard senior, lead, semi-senior, experience required
        if is_senior_role(tl):
            continue
        if has_experience_requirement(tl):
            continue
        # Strictly require entry-level keyword
        entry_label = entry_level_label(tl)
        if not entry_label:
            continue
        # Strictly discard full-time
        if is_full_time_only(tl):
            continue
        # Strictly discard out-of-country onsite
        if is_outside_amba(t_loc, t_title):
            continue
        # Strictly discard closed jobs
        if any(c in tl for c in CLOSED_JOB_INDICATORS):
            continue
        # Strictly discard non-tech & junk
        if any(b in tl for b in NON_TECH_BLACKLIST):
            continue
        if any(p in tl for p in JUNK_TITLE_PATTERNS):
            continue

        is_tech = has_term(tl, TECH_KEYWORDS)
        # Trainee / "sin experiencia" son señales mas debiles: solo valen si el puesto es tech
        if entry_label in ("Trainee", "Primer empleo") and not is_tech:
            continue

        p_score = 0
        if is_tech:
            p_score += 40
        if entry_label in ("Pasantía", "Intern", "Part-Time"):
            p_score += 30
        else:
            p_score += 15
        if has_term(tl, ['networking', 'redes', 'cloud', 'devops', 'linux', 'c++', 'python', 'sistemas', 'infraestructura', 'fullstack', 'backend']):
            p_score += 20
        if any(src in j.get("target_name", "").lower() for src in ['cafedev', 'work search', 'uca', 'belgrano', 'get on board']):
            p_score += 15

        if p_score < 30:
            continue

        j["priority_score"] = p_score
        j["entry_label"] = entry_label
        j["link"] = t_link
        candidates.append(j)

    # Sort descending by priority_score
    candidates.sort(key=lambda x: x.get("priority_score", 0), reverse=True)
    selected_candidates = candidates[:60]

    print(f"[Scraper] All raw jobs: {len(all_raw_jobs)}, Candidates: {len(candidates)}, Selected: {len(selected_candidates)}", file=sys.stderr)
    for idx, sc in enumerate(selected_candidates[:5]):
        print(f"  [Cand {idx+1}] {sc['title']} | {sc['company']} | {sc['modality']} | {sc['location']}", file=sys.stderr)

    total_new = 0
    new_finding_ids = []
    if selected_candidates:
        profile = load_santino_profile()
        job_lines = []
        for c in selected_candidates:
            job_lines.append(f"PUESTO: {c['title']} | EMPRESA: {c['company']} | MODALIDAD: {c['modality']} | UBICACION: {c['location']} | ORIGEN: {c['target_name']} [LINK: {c['link']}]")
        content = '\n'.join(job_lines)

        instruction = f"""Actua como un cazatalentos senior y mentor de ingenieria informatica para el estudiante universitario Santino Hickethier de la UCA en Buenos Aires, Argentina.

PERFIL REAL DEL CANDIDATO (SANTINO HICKETHIER):
- Carrera: Ingenieria en Informatica (Pontificia Universidad Catolica Argentina - UCA). Graduacion Estimada: Dic 2028.
- Conocimientos troncales: Desarrollo Backend y Fullstack con Python, Node.js y TypeScript, administracion de servidores Linux headless, contenedores Docker, microservicios REST, redes (TCP/IP, modelo OSI, Cisco routing/switching, VLANs, VPNs), bases de datos SQL (SQLite, PostgreSQL), Git, CI/CD y metodologias agiles (Scrum).
- Proyectos reales: Tex AI (plataforma RAG de inteligencia normativa financiera, 2026), AlertAR (sistema de monitoreo urbano y prevencion de anegamientos IoT con Python y Flask, 2026), UCA MCP (servidor seguro de integracion de IA para plataformas universitarias con cifrado nativo, 2026), Servidor Homelab y Dashboard de telemetria en Docker/React (2026), pipeline de optimizacion espacial Voronoi en Python (2025).
- Idiomas: Ingles bilingue profesional con certificado Cambridge C1 Advanced (CAE); Espanol nativo.

Filtra estrictamente las ofertas del listado cumpliendo TODAS estas reglas:
1. PRIMERA OPORTUNIDAD LABORAL ESTRICTA: Solo PASANTIAS, INTERNSHIPS / INTERN, PRACTICANTES, puestos PART-TIME / MEDIA JORNADA compatibles con la cursada, o programas TRAINEE pensados para gente SIN experiencia previa.
   ESTRICTAMENTE DESCARTA:
   - Puestos JUNIOR / JR / ANALISTA / ANALYST / DEVELOPER que no sean pasantia, intern, part-time o trainee: un "Junior" full-time NO es una pasantia.
   - Cualquier puesto que pida experiencia previa (aunque sea 1 ano) o "experiencia comprobable".
   - Puestos Semi-Senior (SSR), Senior (SR), Lead, Principal, Staff, Architect, Gerente o similares.
   - Jornada completa (Full-Time / 40hs / 9hs diarias), incluidos programas Trainee full-time para graduados. Ante la duda, DESCARTALO.
2. UBICACION Y MODALIDAD: Remoto 100% o Presencial/Hibrido en CABA / Gran Buenos Aires, Argentina.
   ESTRICTAMENTE DESCARTA: Ofertas presenciales o hibridas en el exterior u otras provincias (ej. Santiago de Chile, Lima, Bogota, etc.).
3. RAMAS DE INTERES: cualquier puesto de informatica en cualquier industria (fintech, tech, banca, consumo masivo, energia, sector publico, etc.):
   Inteligencia Artificial, Automatizacion (RPA, n8n, LLMs, agentes), Datos, Desarrollo de Software (Backend, Fullstack, Frontend), Python, Node.js/TypeScript, Cloud, DevOps, Infraestructura, Servidores Linux, Redes, Telecomunicaciones, Ciberseguridad, IoT, Embebidos, IT corporativo, QA/Testing.
   DESCARTA: Help Desk telefonico, Ventas, Marketing, Finanzas o Administracion puras sin componente informatico.
4. DESCARTA CERRADAS: No admitas puestos que esten cerrados o ya no acepten solicitudes.
5. ESTRICTAMENTE PROHIBIDO INVENTAR: Usa UNICAMENTE los puestos y enlaces reales provistos. El campo 'link' debe ser exactamente la URL provista en [LINK: ...].

EVALUACION DE AFINIDAD (MATCH SCORE 0-100%):
- match_score: Puntaje de 0 a 100 con el perfil real de Santino. Orden de preferencia: IA & Automation / Data > Desarrollo, Cloud, DevOps, Infraestructura > Redes, Ciberseguridad, IT corporativo > QA / Soporte (QA es valido, pero puntua mas bajo).
- match_reason: Justificacion concisa en 1 frase de por que coincide con su perfil.
- missing_skills: Lista JSON de tecnologias a reforzar (ej. ["Kubernetes", "AWS"]).
- language: "es" si es empresa local/argentina, "en" si es internacional en ingles.

Responde estrictamente con un JSON valido:
{{
  "encontrados": [
    {{
      "titulo": "Titulo exacto del puesto",
      "empresa": "Nombre de la empresa",
      "modalidad": "Part-Time / Pasantia / Remoto / Hibrido CABA",
      "resumen": "Resumen conciso en 1 frase destacando funciones y valor",
      "link": "URL exacta extraida de [LINK: ...]",
      "match_score": 92,
      "match_reason": "Alta compatibilidad con su experiencia en Python, Docker y desarrollo web.",
      "missing_skills": ["Kubernetes"],
      "language": "es"
    }}
  ]
}}"""

        full_prompt = instruction + "\n\nListado:\n" + content
        ai_res = execute_hybrid_ai(full_prompt, purpose="Rastreo Inteligente IT", temperature=0.1, max_tokens=3500, timeout=70)
        print(f"[Scraper] AI Result status: {ai_res.get('status')}, model: {ai_res.get('model')}", file=sys.stderr)

        if ai_res.get("status") == "ok":
            raw_text = ai_res.get("text", "")
            found_items = parse_agent_findings_json(raw_text)
            print(f"[Scraper] Parsed findings from AI: {len(found_items)}", file=sys.stderr)
            for item in found_items:
                title = sanitize_utf8_accents(item.get("titulo", "Puesto IT"))
                company = sanitize_utf8_accents(item.get("empresa", "Empresa"))
                modality = sanitize_utf8_accents(item.get("modalidad", "Part-Time / CABA"))
                summary = sanitize_utf8_accents(item.get("resumen", ""))
                link = canonicalize_job_url(item.get("link", ""))
                m_score = int(item.get("match_score", 80))
                m_reason = sanitize_utf8_accents(item.get("match_reason", ""))
                m_skills = json.dumps(item.get("missing_skills", []))
                m_lang = item.get("language", "es")

                if not link or not title:
                    continue

                # Identify source candidate: la IA no puede inventar puestos ni "ascender" un Junior a pasantia
                src_cand = None
                for c in selected_candidates:
                    if c["link"] == link or (c["title"].lower() == title.lower() and c["company"].lower() == company.lower()):
                        src_cand = c
                        break
                if not src_cand:
                    continue
                match_target_id = src_cand["target_id"]

                # Safety post-check (sobre el texto real del candidato; la "modalidad" de la IA suele copiar el ejemplo del prompt)
                chk_text = (title + " " + src_cand["title"] + " " + src_cand.get("modality", "") + " " + summary).lower()
                if is_senior_role(chk_text):
                    continue
                if has_experience_requirement(chk_text):
                    continue
                if is_full_time_only(chk_text):
                    continue
                if any(c in chk_text for c in OUT_OF_COUNTRY_BLACKLIST) and not any(r in chk_text for r in ['remoto', 'remote']):
                    continue
                if not entry_level_label(src_cand["title"], src_cand.get("modality", "")):
                    continue
                if not entry_level_label(modality):
                    modality = f"{src_cand['entry_label']} / {modality}"

                # Deduplication check in DB
                norm_key = normalize_job_key(title, company)
                cur.execute("SELECT id FROM agent_findings WHERE link = ? OR (LOWER(title) = ? AND LOWER(company) = ?)", (link, title.lower(), company.lower()))
                row = cur.fetchone()
                if not row:
                    cur.execute("""
                        INSERT INTO agent_findings (target_id, timestamp, title, company, modality, summary, link, is_read, is_archived, is_applied, match_score, match_reason, missing_skills, language, location)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, 0, ?, ?, ?, ?, ?)
                    """, (match_target_id, now, title, company, modality, summary, link, m_score, m_reason, m_skills, m_lang, src_cand.get("location", "")))
                    new_finding_ids.append(cur.lastrowid)
                    total_new += 1
                    print(f"[Scraper] Inserted NEW finding: {title} | {company} ({link})", file=sys.stderr)
                else:
                    print(f"[Scraper] Already in DB (id={row[0]}): {title} ({company})", file=sys.stderr)

    cur.execute("UPDATE agent_targets SET last_checked = ? WHERE active = 1", (now,))
    conn.commit()
    if new_finding_ids:
        try:
            from event_radar import ai_filter as _er_ai_filter
            rev = _er_ai_filter.review_new_internships(
                conn, new_finding_ids,
                log=lambda line: print(line, file=sys.stderr, flush=True),
            )
            conn.commit()
            total_new = max(0, total_new - int(rev.get("dismissed", 0)))
        except Exception as exc:
            print(f"[Scraper Haiku Filter Error] {exc}", file=sys.stderr, flush=True)
    conn.close()

    msg = f"Rastreo completado: {total_new} nuevas vacantes incorporadas" if total_new > 0 else "Rastreo completado: Todos los portales están al día (0 vacantes nuevas sin postular)."
    if timed_out:
        msg += f" {len(timed_out)} de {len(targets)} portales no respondieron a tiempo: {', '.join(timed_out[:4])}."
    return {"status": "ok", "new_findings": total_new, "timestamp": now, "message": msg, "timed_out": timed_out}


# ---------------------------------------------------------------------------------------------
# EMPRESAS TOP: monitor directo de grandes empresas (big tech, multinacionales con hub en BA,
# empresas remotas que contratan desde Argentina y tech argentinas grandes).
# Fuente comun: LinkedIn guest API filtrada por f_C (id de empresa) + location=Argentina, que si
# respeta el filtro de empresa. Donde el portal oficial tiene API publica se consulta tambien
# (Google, Amazon, JPMorgan/Oracle, Workday, Lever, Greenhouse) para enterarse antes que LinkedIn.
# ---------------------------------------------------------------------------------------------

TOP_TIERS = ["Big Tech", "Finanzas y multinacionales con hub tech en BA", "Remoto desde Argentina (inglés C1)", "Tech argentinas grandes"]

def _li_jobs(cid):
    return f"https://www.linkedin.com/jobs/search?f_C={cid}&location=Argentina&sortBy=DD"

# (nombre, tier, linkedin_id, portal_empleo, portal_estudiantes, ats, nota)
TOP_COMPANIES = [
    ("Google", 0, "1441", "https://www.google.com/about/careers/applications/jobs/results?location=Argentina",
     "https://www.google.com/about/careers/applications/students/", {"type": "google"}, "Oficina en Puerto Madero. Programa de pasantías rentado con inscripción anual."),
    ("Microsoft", 0, "1035", "https://apply.careers.microsoft.com/careers?location=Argentina",
     "https://careers.microsoft.com/v2/global/en/students", None, "Oficina en CABA; internships de estudiantes publicados por temporada."),
    ("Amazon", 0, "1586", "https://www.amazon.jobs/en/search?country%5B%5D=ARG",
     "https://www.amazon.jobs/content/en/career-programs/university", {"type": "amazon"}, "Incluye AWS Buenos Aires (Solutions Architect Intern)."),
    ("Amazon Web Services (AWS)", 0, "2382910", "https://www.amazon.jobs/en/search?country%5B%5D=ARG&business_category%5B%5D=amazon-web-services",
     "https://www.amazon.jobs/content/en/career-programs/university", None, ""),
    ("IBM", 0, "1009", "https://www.ibm.com/careers/search?field_keyword_05[0]=Argentina",
     "https://www.ibm.com/careers/internships", None, "Programa de Pasantías IBM Argentina (20 hs, CABA) varias veces al año."),
    ("Apple", 0, "162479", "https://jobs.apple.com/es-mx/search?location=argentina-ARG",
     "https://www.apple.com/careers/us/work-at-apple/students.html", None, "Sin oficina tech en Argentina: casi nunca publica acá."),
    ("Meta", 0, "10667", "https://www.metacareers.com/jobs",
     "https://www.metacareers.com/careerprograms/students", None, "Sin oficina en Argentina: internships solo en EEUU/Europa."),
    ("Tesla", 0, "15564", "https://www.tesla.com/careers/search/?country=AR",
     "https://www.tesla.com/careers/students", None, "Sin operación tech en Argentina."),
    ("NVIDIA", 0, "3608", "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite",
     "https://www.nvidia.com/en-us/about-nvidia/careers/university-recruiting/", None, ""),
    ("Oracle", 0, "1028", "https://careers.oracle.com/en/sites/jobsearch",
     "https://www.oracle.com/careers/students-grads/", None, "Oficina en CABA."),
    ("Salesforce", 0, "3185", "https://www.salesforce.com/company/careers/jobs/?country=Argentina",
     "https://www.salesforce.com/company/careers/university/internships/",
     {"type": "workday", "host": "salesforce.wd12.myworkdayjobs.com", "tenant": "salesforce", "site": "External_Career_Site", "q": "Argentina"},
     "Futureforce: LATAM Internship Program con sede en Buenos Aires."),
    ("SAP", 0, "1115", "https://jobs.sap.com/search/?locationsearch=Argentina",
     "https://jobs.sap.com/en/students-and-graduates/", None, ""),
    ("Cisco", 0, "1063", "https://careers.cisco.com/global/en",
     "https://www.cisco.com/c/en/us/about/careers/working-at-cisco/students-and-new-graduate-programs.html", None, ""),
    ("Intel", 0, "1053", "https://intel.wd1.myworkdayjobs.com/External", "", None, ""),
    ("OpenAI", 0, "11130470", "https://openai.com/careers/search/", "", None, "Remoto desde Argentina es poco frecuente."),
    ("Anthropic", 0, "74126343", "https://www.anthropic.com/careers/jobs", "", None, "Remoto desde Argentina es poco frecuente."),

    ("JPMorganChase", 1, "1068", "https://www.jpmorganchase.com/careers",
     "https://www.jpmorganchase.com/careers/explore-opportunities/programs", {"type": "jpmc"},
     "Centro tecnológico en CABA. Drive the Future Program for Students (part-time)."),
    ("Citi", 1, "11448", "https://jobs.citi.com/location/argentina-jobs/287/3865483/2", "", None, ""),
    ("Mastercard", 1, "3015", "https://careers.mastercard.com/us/en/search-results?keywords=Argentina", "",
     {"type": "workday", "host": "mastercard.wd1.myworkdayjobs.com", "tenant": "mastercard", "site": "CorporateCareers", "q": "Argentina"}, ""),
    ("Visa", 1, "2190", _li_jobs("2190"), "", None, ""),
    ("Goldman Sachs", 1, "1382", _li_jobs("1382"), "", None, ""),
    ("Morgan Stanley", 1, "497017", _li_jobs("497017"), "", None, ""),
    ("Chevron", 1, "2192", "https://chevron.wd5.myworkdayjobs.com/jobs", "",
     {"type": "workday", "host": "chevron.wd5.myworkdayjobs.com", "tenant": "chevron", "site": "jobs", "q": "Buenos Aires"},
     "Centro de servicios globales en Puerto Madero (BASSC): IT Internship anual."),
    ("Accenture", 1, "1033", "https://www.accenture.com/ar-es/careers",
     "https://www.accenture.com/ar-es/careers/life-at-accenture/internships-students",
     {"type": "workday", "host": "accenture.wd103.myworkdayjobs.com", "tenant": "accenture", "site": "AccentureCareers", "q": "Argentina"},
     "Programa Changemakers (pasantías 20 hs, inglés avanzado)."),
    ("Deloitte", 1, "1038", _li_jobs("1038"), "", None, ""),
    ("PwC", 1, "1044", "https://pwc.wd3.myworkdayjobs.com/Global_Experienced_Careers", "",
     {"type": "workday", "host": "pwc.wd3.myworkdayjobs.com", "tenant": "pwc", "site": "Global_Experienced_Careers", "q": "Argentina"}, ""),
    ("KPMG", 1, "2525300", _li_jobs("2525300"), "https://kpmg.com/ar/es/carreras/programa-de-pasantias.html", None, ""),
    ("Siemens", 1, "1043", _li_jobs("1043"), "", None, ""),
    ("EPAM Systems", 1, "4972", "https://www.epam.com/careers/job-listings?country=Argentina", "", None, ""),
    ("Endava", 1, "9707", "https://www.endava.com/careers", "", None, ""),
    ("Capgemini", 1, "157240", _li_jobs("157240"), "", None, ""),
    ("NTT DATA", 1, "76533648", _li_jobs("76533648"), "", None, ""),
    ("Marvell", 1, "", "https://marvell.wd1.myworkdayjobs.com/MarvellCareers", "",
     {"type": "workday", "host": "marvell.wd1.myworkdayjobs.com", "tenant": "marvell", "site": "MarvellCareers", "q": "Argentina"},
     "Diseño de chips en Córdoba (internships de software/firmware)."),

    ("Sezzle", 2, "7581873", "https://job-boards.greenhouse.io/sezzle", "",
     {"type": "greenhouse", "slug": "sezzle", "loc": "argentin"}, "Fintech de EEUU que contrata interns remotos/híbridos en Argentina."),
    ("Deel", 2, "18922914", "https://www.deel.com/careers/", "", None, "100% remoto."),
    ("Toptal", 2, "1545609", "https://www.toptal.com/careers", "", None, "Remoto; no suele tomar sin experiencia."),
    ("BairesDev", 2, "798671", "https://www.bairesdev.com/join-us/", "", None, "Remoto desde Argentina."),
    ("Canonical (Ubuntu)", 2, "234280", "https://canonical.com/careers", "", None, "Remoto global; publica roles de graduate/entry-level."),
    ("GitLab", 2, "5101804", "https://about.gitlab.com/jobs/", "", None, "Remoto global."),
    ("Automattic", 2, "58194", "https://automattic.com/work-with-us/", "", None, "Remoto global."),
    ("Outlier AI", 2, "6644006", "https://outlier.ai/", "", None, "Part-time remoto entrenando modelos de IA (freelance)."),
    ("DataAnnotation", 2, "", "https://www.dataannotation.tech/", "", None, "Part-time remoto, tareas de código para IA (freelance)."),
    ("Mercor", 2, "", "https://work.mercor.com/", "", None, "Marketplace de trabajos remotos de IA/datos (freelance)."),
    ("Turing", 2, "", "https://www.turing.com/jobs", "", None, "Remoto; trabajos de código para entrenar LLMs."),

    ("Mercado Libre", 3, "14226", "https://careers-meli.mercadolibre.com/es", "", None, "Programas de pasantías IT y Bootcamps; también publica en LinkedIn."),
    ("Mercado Pago", 3, "10664354", "https://careers-meli.mercadolibre.com/es", "", None, ""),
    ("Globant", 3, "8141", "https://career.globant.com/", "", None, ""),
    ("Ualá", 3, "3263024", "https://www.ua.la/sumate", "", None, ""),
    ("Naranja X", 3, "487057", _li_jobs("487057"), "", None, "Programa Talento GO (pasantías, inscripción anual vía LinkedIn)."),
    ("Banco Galicia", 3, "11987", "https://empleos.galicia.com.ar/", "", None, ""),
    ("Brubank", 3, "11852029", _li_jobs("11852029"), "", None, ""),
    ("Personal / Telecom", 3, "209495", _li_jobs("209495"), "", None, "Programa de pasantías universitarias."),
    ("Personal Pay", 3, "71912243", _li_jobs("71912243"), "", None, ""),
    ("Tiendanube", 3, "2309561", _li_jobs("2309561"), "", None, ""),
    ("Despegar", 3, "", "https://jobs.lever.co/despegar", "", {"type": "lever", "slug": "despegar", "loc": "buenos aires|argentin|remot"}, ""),
    ("Etermax", 3, "496884", "https://www.etermax.com/careers", "", None, ""),
    ("Satellogic", 3, "1341432", "https://satellogic.com/company/careers/", "", None, ""),
    ("Pomelo", 3, "76745301", _li_jobs("76745301"), "", None, ""),
    ("belo", 3, "65704569", _li_jobs("65704569"), "", None, ""),
    ("Prisma Medios de Pago", 3, "9465265", _li_jobs("9465265"), "", None, ""),
    ("Santander Argentina", 3, "365334", _li_jobs("365334"), "", None, ""),
    ("BBVA", 3, "4860", _li_jobs("4860"), "", None, ""),
    ("ICBC Argentina", 3, "3060422", _li_jobs("3060422"), "", None, ""),
    ("YPF", 3, "11052764", _li_jobs("11052764"), "", None, "YPF Digital / Tecnología."),
    ("PedidosYa", 3, "1498871", _li_jobs("1498871"), "", None, ""),
    ("Rappi", 3, "9997324", _li_jobs("9997324"), "", None, ""),
]

def _top_aliases():
    names = set()
    for c in TOP_COMPANIES:
        for part in re.split(r"[/()]", c[0]):
            n = _norm_text(part).strip()
            if len(n) >= 3:
                names.add(n)
    names.update({"jpmorgan", "j.p. morgan", "aws", "marvell technology", "telecom argentina", "mercadolibre"})
    return sorted(names, key=len, reverse=True)

_TOP_ALIASES_RE = None

def is_top_company(company):
    global _TOP_ALIASES_RE
    if _TOP_ALIASES_RE is None:
        _TOP_ALIASES_RE = re.compile(r"(?<![a-z0-9])(" + "|".join(re.escape(a) for a in _top_aliases()) + r")(?![a-z0-9])")
    return bool(company) and bool(_TOP_ALIASES_RE.search(_norm_text(company)))

TOP_NON_IT_RE = re.compile(r"\b(finance|finanzas|financial|accounting|contab\w*|contador\w*|legal|legales|audit|auditor\w*|tax|impuest\w*|hr|rrhh|"
                           r"recursos humanos|people|talent|learning|recruit\w*|marketing|sales|ventas|comercial|alliances|channels|"
                           r"communications|comunicacion\w*|media|eminence|responsibility|sustainability|treasury|tesoreria|procurement|"
                           r"compras|logistic\w*|supply|chargeback|fraud|disputes|risk|compliance|investment banking|real estate|regulatory|"
                           r"strategy|consulting|graphic|analog|layout|physical design)\b")
# Un termino IT fuerte gana sobre el filtro anterior (ej. "Cybersecurity Risk Intern", "Data Strategy Intern")
TOP_IT_OVERRIDE_RE = re.compile(r"\b(cyber\w*|ciberseguridad|security engineer|software|developer|desarroll\w*|data|datos|ai|ia|"
                                r"machine learning|automation|automatizacion|cloud|devops|it|sistemas|informatica|tecnologia|technology)\b")
_top_scan_state = {"scanning": False, "last_scan": 0, "last_error": ""}
_top_scan_lock = threading.Lock()

def _ensure_top_table(cur):
    cur.execute("""
        CREATE TABLE IF NOT EXISTS top_company_status (
            name TEXT PRIMARY KEY,
            last_checked INTEGER DEFAULT 0,
            total_ar INTEGER DEFAULT 0,
            entry_json TEXT DEFAULT '[]',
            error TEXT DEFAULT ''
        )
    """)

def _top_http_json(url, payload=None, timeout=12):
    data = json.dumps(payload).encode('utf-8') if payload is not None else None
    headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)', 'Accept': 'application/json'}
    if data is not None:
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8', errors='replace'))

def _top_ats_postings(ats):
    """Postings del portal oficial: [{title, location, link}] ya filtrados a Argentina / remoto."""
    t = ats.get("type")
    out = []
    if t == "workday":
        base = f"https://{ats['host']}/wday/cxs/{ats['tenant']}/{ats['site']}"
        d = _top_http_json(base + "/jobs", {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ats.get("q", "")})
        for j in d.get("jobPostings", []):
            loc = j.get("locationsText") or ""
            # "2 Locations": Workday no dice cuales; para avisos de pasantia se consulta el detalle
            if re.match(r"^\d+ Locations?$", loc.strip()) and _top_is_entry(j.get("title", "")):
                try:
                    det = _top_http_json(base + j.get("externalPath", "")).get("jobPostingInfo", {})
                    loc = " / ".join(filter(None, [det.get("location", "")] + list(det.get("additionalLocations") or [])))
                except Exception:
                    pass
            # searchText no filtra por pais: exigir Argentina / Buenos Aires / remoto en la ubicacion
            if not re.search(r"argentin|buenos aires|caba|remot", _norm_text(loc)):
                continue
            out.append({"title": j.get("title", ""), "location": loc,
                        "link": f"https://{ats['host']}/{ats['site']}{j.get('externalPath', '')}"})
    elif t == "greenhouse":
        d = _top_http_json(f"https://boards-api.greenhouse.io/v1/boards/{ats['slug']}/jobs")
        loc_re = re.compile(ats.get("loc", "argentin"), re.I)
        for j in d.get("jobs", []):
            loc = (j.get("location") or {}).get("name", "")
            if loc_re.search(loc):
                out.append({"title": j.get("title", ""), "location": loc, "link": j.get("absolute_url", "")})
    elif t == "lever":
        d = _top_http_json(f"https://api.lever.co/v0/postings/{ats['slug']}?mode=json")
        loc_re = re.compile(ats.get("loc", "argentin"), re.I)
        for j in d if isinstance(d, list) else []:
            cats = j.get("categories") or {}
            loc = " / ".join(filter(None, [cats.get("location"), ", ".join(cats.get("allLocations") or []), j.get("workplaceType")]))
            if loc_re.search(loc):
                out.append({"title": j.get("text", ""), "location": loc, "link": j.get("hostedUrl", "")})
    elif t == "amazon":
        d = _top_http_json("https://www.amazon.jobs/en/search.json?normalized_country_code%5B%5D=ARG&result_limit=50&offset=0&sort=recent")
        for j in d.get("jobs", []):
            out.append({"title": j.get("title", ""), "location": j.get("city", "") or "Argentina",
                        "link": "https://www.amazon.jobs" + (j.get("job_path") or "")})
    elif t == "jpmc":
        d = _top_http_json("https://jpmc.fa.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
                           "&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber=CX_1001,limit=25,keyword=Buenos%20Aires,sortBy=POSTING_DATES_DESC")
        for j in (d.get("items") or [{}])[0].get("requisitionList", []):
            loc = j.get("PrimaryLocation", "")
            if re.search(r"argentin|buenos aires", loc, re.I):
                out.append({"title": j.get("Title", ""), "location": loc,
                            "link": f"https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001/job/{j.get('Id', '')}"})
    elif t == "google":
        req = urllib.request.Request("https://www.google.com/about/careers/applications/jobs/results?location=Argentina&target_level=INTERN_AND_APPRENTICE",
                                     headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
        with urllib.request.urlopen(req, timeout=12) as r:
            page = r.read().decode('utf-8', errors='replace')
        for m in re.finditer(r'href="(jobs/results/\d+[^"]*)"[^>]*>.*?<h3[^>]*>(.*?)</h3>', page, re.S):
            out.append({"title": html_unescape(re.sub(r'<.*?>', '', m.group(2))).strip(), "location": "Argentina",
                        "link": "https://www.google.com/about/careers/applications/" + html_unescape(m.group(1))})
    return out

def _top_is_entry(title):
    tl = title.lower()
    if is_senior_role(tl) or has_experience_requirement(tl) or is_full_time_only(tl):
        return None
    return entry_level_label(tl)

def _top_target_id(cur):
    url = "internal://top-companies"
    cur.execute("SELECT id FROM agent_targets WHERE url = ?", (url,))
    row = cur.fetchone()
    if row:
        return row[0]
    # active = 0: no lo procesa el scraper generico; lo alimenta scan_top_companies()
    cur.execute("""INSERT INTO agent_targets (name, url, category, criteria, interval_hours, last_checked, active)
                   VALUES (?, ?, ?, ?, 2, 0, 0)""",
                ("Empresas Top (monitor directo)", url, "Empresas Top",
                 "Pasantías / intern / trainee en big tech, multinacionales con hub en BA, remotas y tech argentinas grandes."))
    return cur.lastrowid

def scan_top_companies():
    """Revisa todas las empresas top, guarda el estado por empresa e inserta pasantias nuevas en el radar."""
    with _top_scan_lock:
        if _top_scan_state["scanning"]:
            return {"status": "busy"}
        _top_scan_state["scanning"] = True
    new_findings = []
    new_finding_ids = []
    try:
        # timeout: si otro proceso esta escribiendo (scraper, evaluacion de match) espera en vez de fallar con "database is locked"
        conn = sqlite3.connect(DB_PATH, timeout=60)
        cur = conn.cursor()
        _ensure_top_table(cur)
        target_id = _top_target_id(cur)
        conn.commit()
        for name, tier, li_id, careers, students, ats, note in TOP_COMPANIES:
            postings, errors = [], []
            if li_id:
                try:
                    for c in fetch_linkedin_cards({"f_C": li_id, "location": "Argentina", "sortBy": "DD"}, pages=2):
                        postings.append({"title": c["title"], "location": c["location"], "link": c["link"], "source": "LinkedIn", "date": c["date"]})
                except Exception as e:
                    errors.append(f"LinkedIn: {e}")
                time.sleep(1.5)
            if ats:
                try:
                    for p in _top_ats_postings(ats):
                        postings.append({**p, "source": "Portal oficial", "date": ""})
                except Exception as e:
                    errors.append(f"Portal: {type(e).__name__}")
            seen, seen_titles, entry = set(), set(), []
            for p in postings:
                key = p["link"] or p["title"]
                # el mismo aviso puede venir de LinkedIn y del portal oficial con links distintos
                norm_title = re.sub(r"[^a-z0-9]+", " ", _norm_text(p["title"])).strip()
                if not p["title"] or key in seen or norm_title in seen_titles:
                    continue
                seen.add(key)
                seen_titles.add(norm_title)
                label = _top_is_entry(p["title"])
                if label and not is_outside_amba(p.get("location", ""), p["title"]):
                    nt = _norm_text(p["title"])
                    entry.append({**p, "label": label, "is_it": not TOP_NON_IT_RE.search(nt) or bool(TOP_IT_OVERRIDE_RE.search(nt))})
            cur.execute("""INSERT INTO top_company_status (name, last_checked, total_ar, entry_json, error) VALUES (?, ?, ?, ?, ?)
                           ON CONFLICT(name) DO UPDATE SET last_checked = excluded.last_checked, total_ar = excluded.total_ar,
                           entry_json = excluded.entry_json, error = excluded.error""",
                        (name, int(time.time()), len(seen), json.dumps(entry, ensure_ascii=False), "; ".join(errors)))
            for e in entry:
                if not e["is_it"] or not e["link"]:
                    continue
                cur.execute("SELECT id FROM agent_findings WHERE link = ? OR (LOWER(title) = ? AND LOWER(company) = ?)",
                            (e["link"], e["title"].lower(), name.lower()))
                if cur.fetchone():
                    continue
                cur.execute("""INSERT INTO agent_findings (target_id, timestamp, title, company, modality, summary, link,
                               is_read, is_archived, is_applied, match_score, match_reason, missing_skills, language, location)
                               VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0, '', '[]', 'es', ?)""",
                            (target_id, int(time.time()), e["title"], name, f"TOP · {e['label']}",
                             f"{TOP_TIERS[tier]} · vía {e['source']}", e["link"], e.get("location", "")))
                fid = cur.lastrowid
                new_finding_ids.append(fid)
                new_findings.append((fid, name, e["title"]))
            conn.commit()
        if new_finding_ids:
            try:
                from event_radar import ai_filter as _er_ai_filter
                rev = _er_ai_filter.review_new_internships(
                    conn, new_finding_ids,
                    log=lambda line: print(line, file=sys.stderr, flush=True),
                )
                conn.commit()
                dismissed_set = rev.get("dismissed_ids") or set()
                new_findings = [item for item in new_findings if item[0] not in dismissed_set]
            except Exception as exc:
                print(f"[Top Companies Haiku Filter Error] {exc}", file=sys.stderr, flush=True)
        conn.close()
        # Una sola push por escaneo, agrupada por empresa
        if new_findings:
            companies = list(dict.fromkeys(n for _, n, _ in new_findings))
            msg = (f"{new_findings[0][2]} ({new_findings[0][1]})" if len(new_findings) == 1
                   else f"{len(new_findings)} pasantías nuevas: {', '.join(companies[:6])}")
            dispatch_ha_alert("Pasantía en empresa top", msg + " - revisá el Radar IT y postulate ya.",
                              alert_type="top_company_internship", severity="info")
        _top_scan_state["last_error"] = ""
        return {"status": "ok", "new_findings": len(new_findings)}
    except Exception as e:
        _top_scan_state["last_error"] = str(e)
        print(f"[Top Companies Scan Error] {e}", file=sys.stderr)
        return {"status": "error", "message": str(e)}
    finally:
        _top_scan_state["scanning"] = False
        _top_scan_state["last_scan"] = int(time.time())

def top_companies_loop():
    time.sleep(120)
    while True:
        scan_top_companies()
        time.sleep(2 * 3600)

def get_top_companies_payload():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    _ensure_top_table(cur)
    conn.commit()
    cur.execute("SELECT name, last_checked, total_ar, entry_json, error FROM top_company_status")
    status = {r[0]: r for r in cur.fetchall()}
    conn.close()
    companies = []
    for name, tier, li_id, careers, students, ats, note in TOP_COMPANIES:
        st = status.get(name)
        try:
            entry = json.loads(st[3]) if st else []
        except Exception:
            entry = []
        companies.append({
            "name": name,
            "tier": TOP_TIERS[tier],
            "tier_index": tier,
            "careers_url": careers,
            "students_url": students,
            "linkedin_url": _li_jobs(li_id) if li_id else "",
            "official_api": bool(ats),
            "note": note,
            "last_checked": st[1] if st else 0,
            "last_checked_str": datetime.fromtimestamp(st[1]).strftime("%d/%m %H:%M") if st and st[1] else "Pendiente",
            "total_ar": st[2] if st else 0,
            "entry": entry,
            "error": st[4] if st else ""
        })
    return {"tiers": TOP_TIERS, "companies": companies, "scanning": _top_scan_state["scanning"],
            "last_scan": _top_scan_state["last_scan"]}


# ---------------------------------------------------------------------------------------------
# VERIFICADOR DE OFERTAS (API de Gemini con key; no usa Antigravity CLI)
# Cada 3 h abre el aviso real de cada oferta activa, extrae el texto completo y Gemini (API)
# decide si el candidato puede postularse. Las que no sirven se archivan con el motivo
# (las ya postuladas solo se marcan). No depende de que la PC este prendida.
# ---------------------------------------------------------------------------------------------

VERIFY_VERDICTS = ["ok", "cerrada", "full_time", "fuera_de_zona", "pide_experiencia", "requiere_graduado", "no_it"]
VERIFY_LABELS = {
    "ok": "Verificada", "cerrada": "Ya no acepta postulaciones", "full_time": "Jornada completa",
    "fuera_de_zona": "Fuera de CABA / GBA", "pide_experiencia": "Pide experiencia previa",
    "requiere_graduado": "Requiere título", "no_it": "No es de informática", "sin_leer": "No se pudo leer el aviso",
}
CLOSED_PAGE_RE = re.compile(
    r"no longer accepting applications|ya no (se )?aceptan? (solicitudes|postulaciones)|vacante no encontrada|"
    r"no se encuentra publicada|esta oferta (ha )?(finalizado|caducado|vencido|expirado)|oferta (cerrada|finalizada|vencida)|"
    r"job (is )?no longer available|this job (posting )?(has )?(been )?(closed|filled|expired)|position (has been )?filled|"
    r"the job you are looking for (is no longer|no longer exists)|aviso (finalizado|vencido)", re.I)
VERIFY_INTERVAL = 3 * 3600
_verify_state = {"running": False, "last_run": 0, "checked": 0, "archived": 0, "last_error": ""}
_verify_lock = threading.Lock()

def _http_get_follow(url, timeout=12, max_redirects=4):
    """GET siguiendo 301/302/303/307/308 (urllib de Python 3.10 no sigue 308)."""
    throttled = 0
    for _ in range(max_redirects + 3):
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)', 'Accept-Language': 'es-AR,es;q=0.9,en;q=0.8'})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read().decode('utf-8', errors='replace')
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
                url = urljoin(url, e.headers["Location"])
                continue
            if e.code == 429 and throttled < 2:
                # LinkedIn limita consultas seguidas: esperar y reintentar
                throttled += 1
                time.sleep(8 * throttled)
                continue
            return e.code, ""
    return 310, ""

def _html_to_text(raw):
    body = re.sub(r"(?is)<(script|style|noscript|svg|header|footer|nav)[^>]*>.*?</\1>", " ", raw)
    body = re.sub(r"(?i)<br\s*/?>|</(p|li|div|h[1-6])>", "\n", body)
    txt = html_unescape(re.sub(r"<[^>]+>", " ", body))
    return re.sub(r"[ \t\r\f\v]+", " ", re.sub(r"\n\s*\n+", "\n", txt)).strip()

def fetch_job_page(link):
    """Texto real del aviso: (estado, texto, ubicacion). estado: ok | cerrada | sin_leer."""
    try:
        m = re.search(r"linkedin\.com/jobs/view/(\d+)", link or "")
        if m:
            status, raw = _http_get_follow(LINKEDIN_GUEST_POSTING + m.group(1))
            if status in (404, 410):
                return "cerrada", "", ""
            if not raw:
                return "sin_leer", "", ""
            loc = re.search(r'topcard__flavor topcard__flavor--bullet[^>]*>\s*(.*?)\s*<', raw, re.S)
            desc = re.search(r'show-more-less-html__markup[^>]*>(.*?)</div>', raw, re.S)
            criteria = " | ".join(html_unescape(x).strip() for x in re.findall(r'description__job-criteria-text[^>]*>\s*(.*?)\s*<', raw, re.S))
            text = (_html_to_text(desc.group(1)) if desc else _html_to_text(raw)) + (f"\nCriterios: {criteria}" if criteria else "")
            closed = bool(CLOSED_PAGE_RE.search(raw)) or "closed-job" in raw
            return ("cerrada" if closed else "ok"), text, html_unescape(loc.group(1)).strip() if loc else ""
        m = re.search(r"https://([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/([^/]+)(/job/.+)", link or "")
        if m:
            d = _top_http_json(f"https://{m.group(1)}.{m.group(2)}.myworkdayjobs.com/wday/cxs/{m.group(1)}/{m.group(3)}{m.group(4)}")
            info = d.get("jobPostingInfo", {})
            if not info or info.get("canApply") is False:
                return "cerrada", "", ""
            loc = " / ".join(filter(None, [info.get("location", "")] + list(info.get("additionalLocations") or [])))
            return "ok", f"{info.get('title', '')}\nTipo: {info.get('timeType', '')}\n" + _html_to_text(info.get("jobDescription", "")), loc
        m = re.search(r"jpmc\.fa\.oraclecloud\.com/.*/job/(\d+)", link or "")
        if m:
            d = _top_http_json("https://jpmc.fa.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails"
                               f"?expand=all&onlyData=true&finder=ById;Id=%22{m.group(1)}%22,siteNumber=CX_1001")
            items = d.get("items") or []
            if not items:
                return "cerrada", "", ""
            it = items[0]
            text = "\n".join(_html_to_text(it.get(k) or "") for k in ("ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr"))
            return "ok", f"{it.get('Title', '')}\nJornada: {it.get('JobSchedule', '')}\n{text}", it.get("PrimaryLocation", "")
        status, raw = _http_get_follow(link)
        if status in (404, 410):
            return "cerrada", "", ""
        if not raw:
            return "sin_leer", "", ""
        text = _html_to_text(raw)
        if CLOSED_PAGE_RE.search(text[:6000]):
            return "cerrada", text[:500], ""
        # Computrabajo y similares: arrancar en la descripcion para no gastar el limite en menus
        for marker in ("Descripción de la oferta", "Descripción del puesto", "Job Description", "About the role", "Responsabilidades"):
            i = text.find(marker)
            if i > 0:
                text = text[i:]
                break
        return "ok", text, ""
    except Exception as e:
        print(f"[Verifier] fetch error {link}: {e}", file=sys.stderr)
        return "sin_leer", "", ""

_VERIFY_SCHEMA = {
    "type": "object",
    "properties": {"resultados": {"type": "array", "items": {"type": "object", "properties": {
        "id": {"type": "integer"},
        "veredicto": {"type": "string", "enum": VERIFY_VERDICTS},
        "motivo": {"type": "string"}}, "required": ["id", "veredicto", "motivo"]}}},
    "required": ["resultados"]
}

def _verify_batch_with_cloud(items):
    """items: [{id, title, company, location, text}] -> {id: (veredicto, motivo)}"""
    avisos = "\n\n".join(
        f"=== OFERTA id={it['id']} ===\nPuesto: {it['title']}\nEmpresa: {it['company']}\nUbicación: {it['location'] or 'no informada'}\n"
        f"Texto del aviso:\n{it['text'][:3500]}" for it in items)
    prompt = f"""Sos un reclutador que revisa si un candidato puede postularse a cada oferta. Leé el TEXTO COMPLETO de cada aviso.

CANDIDATO: estudiante de Ingeniería en Informática en la UCA (cursa desde marzo 2024, se recibe en 2028), vive en CABA, SIN experiencia laboral formal (solo proyectos propios). Busca pasantía, internship, part-time, trainee o primer empleo de informática (IA, datos, desarrollo, infraestructura, redes, QA, sistemas).

Para cada oferta elegí UN veredicto:
- "cerrada": el aviso dice que ya no acepta postulaciones, está vencido o la búsqueda finalizó.
- "full_time": exige jornada completa (full-time, 8-9 h diarias, 40+ h semanales) y no es part-time ni compatible con la cursada.
- "fuera_de_zona": presencial o híbrido fuera de CABA y Gran Buenos Aires, o exige vivir en otro país. Remoto desde Argentina es válido.
- "pide_experiencia": exige experiencia laboral previa (cualquier cantidad de años) o un seniority junior/semi-senior/senior real.
- "requiere_graduado": exige título universitario ya obtenido.
- "no_it": el puesto no es de informática ni tecnología (ventas, finanzas, legales, RRHH, etc.).
- "ok": ninguna de las anteriores. Ante la duda o si el texto no alcanza para decidir, "ok".
"Deseable" o "valorable" NO cuenta como exigencia.

"motivo": 1 frase en español que cite o resuma la parte del aviso que justifica el veredicto.
Respondé SOLO el JSON {{"resultados": [{{"id": <id>, "veredicto": "...", "motivo": "..."}}]}} con una entrada por oferta.

{avisos}"""
    res = execute_hybrid_ai(prompt, purpose="Verificador de ofertas", temperature=0.1, max_tokens=1500, timeout=60)
    if res.get("status") != "ok":
        raise RuntimeError(res.get("message", "cloud error"))
    raw = res.get("text", "")
    start, end = raw.find("{"), raw.rfind("}")
    data = json.loads(raw[start:end + 1]) if start != -1 and end > start else {}
    out = {}
    for r in data.get("resultados", []):
        try:
            v = r.get("veredicto", "ok")
            out[int(r.get("id"))] = (v if v in VERIFY_VERDICTS else "ok", str(r.get("motivo", ""))[:300])
        except Exception:
            continue
    return out

def verify_findings_with_pc(max_items=36, batch_size=4, force=False):
    """Revisa las ofertas activas no verificadas en las ultimas 24 h, con la API de Gemini."""
    with _verify_lock:
        if _verify_state["running"]:
            return {"status": "busy"}
        _verify_state["running"] = True
    checked = archived = 0
    ran = False
    try:
        ran = True
        now = int(time.time())
        conn = sqlite3.connect(DB_PATH, timeout=60)
        since = 0 if force else now - 24 * 3600
        rows = conn.execute("""SELECT id, title, company, link, COALESCE(location, ''), is_applied, modality, company
                               FROM agent_findings WHERE is_archived = 0 AND COALESCE(verified_at, 0) <= ?
                               ORDER BY COALESCE(verified_at, 0) ASC, timestamp DESC LIMIT ?""", (since, max_items)).fetchall()
        conn.close()
        pending = []
        decisions = {}
        for fid, title, company, link, loc, applied, modality, _ in rows:
            state, text, page_loc = fetch_job_page(link)
            if state == "cerrada":
                decisions[fid] = ("cerrada", "El aviso ya no está publicado o no acepta postulaciones.")
            elif state == "sin_leer" or len(text) < 120:
                decisions[fid] = ("sin_leer", "No se pudo leer el texto del aviso.")
            else:
                pending.append({"id": fid, "title": title, "company": company, "location": page_loc or loc, "text": text, "page_loc": page_loc})
            time.sleep(1.5)
        fails = 0
        for i in range(0, len(pending), batch_size):
            batch = pending[i:i + batch_size]
            if i:
                time.sleep(6)  # cuota de la API: la cascada dispara 4 modelos por llamada
            try:
                decisions.update(_verify_batch_with_cloud(batch))
                fails = 0
            except Exception as e:
                _verify_state["last_error"] = str(e)[:200]
                print(f"[Verifier] batch error: {e}", file=sys.stderr)
                fails += 1
                if fails >= 3:
                    break  # la API esta caida o sin cuota: queda para la proxima pasada
                if len(batch) > 1:
                    # reintento de a una; si vuelve a fallar queda para la proxima pasada
                    for it in batch:
                        time.sleep(6)
                        try:
                            decisions.update(_verify_batch_with_cloud([it]))
                        except Exception as e2:
                            print(f"[Verifier] retry error #{it['id']}: {e2}", file=sys.stderr)
        page_locs = {p["id"]: p["page_loc"] for p in pending if p.get("page_loc")}
        conn = sqlite3.connect(DB_PATH, timeout=60)
        applied_ids = {r[0] for r in rows if r[5]}
        for fid, (verdict, reason) in decisions.items():
            archive = verdict not in ("ok", "sin_leer") and fid not in applied_ids
            # "sin_leer" (red caida, sitio en JS) no cuenta como verificada: se reintenta en la proxima pasada
            conn.execute("""UPDATE agent_findings SET verify_status = ?, verify_reason = ?, verified_at = CASE WHEN ? = 'sin_leer' THEN 0 ELSE ? END,
                            location = CASE WHEN COALESCE(location, '') = '' AND ? <> '' THEN ? ELSE location END,
                            is_archived = CASE WHEN ? AND COALESCE(is_applied, 0) = 0 THEN 1 ELSE is_archived END WHERE id = ?""",
                         (verdict, reason, verdict, now, page_locs.get(fid, ""), page_locs.get(fid, ""), 1 if archive else 0, fid))
            checked += 1
            archived += 1 if archive else 0
        conn.commit()
        conn.close()
        _verify_state.update({"checked": checked, "archived": archived})
        print(f"[Verifier] revisadas {checked}, archivadas {archived}", file=sys.stderr)
        return {"status": "ok", "checked": checked, "archived": archived}
    except Exception as e:
        _verify_state["last_error"] = str(e)[:200]
        print(f"[Verifier Error] {e}", file=sys.stderr)
        return {"status": "error", "message": str(e)}
    finally:
        _verify_state["running"] = False
        if ran:
            _verify_state["last_run"] = int(time.time())

def offer_verifier_loop():
    """Cada 30 min revisa si toca; corre una pasada completa como maximo cada 3 h (API de Gemini)."""
    time.sleep(300)
    while True:
        try:
            if time.time() - _verify_state["last_run"] >= VERIFY_INTERVAL:
                verify_findings_with_pc()
        except Exception as e:
            print(f"[Verifier Loop Error] {e}", file=sys.stderr)
        time.sleep(1800)


def agent_scheduler_loop():
    while True:
        try:
            now = int(time.time())
            conn = sqlite3.connect(DB_PATH)
            cur = conn.cursor()
            cur.execute("SELECT id, interval_hours, last_checked FROM agent_targets WHERE active = 1")
            targets = cur.fetchall()
            conn.close()

            for t_id, int_h, last_chk in targets:
                # Intervalo máximo de 3 horas para alta frescura
                effective_hours = min(3, max(1, int_h))
                interval_secs = effective_hours * 3600
                if (now - last_chk) >= interval_secs:
                    print(f"[*] Running scheduled agent scrape for target {t_id} (interval: {effective_hours}h)...")
                    run_agent_job_scraper(target_id=t_id)
        except Exception as e:
            print(f"[Agent Scheduler Error] {e}", file=sys.stderr)
        time.sleep(600)

def telemetry_collector_loop():
    loop_count = 0
    # Evitar contención de CPU/Docker durante los primeros segundos del arranque
    time.sleep(25)
    while True:
        try:
            ts = int(time.time())
            cpu = read_cpu_percent()
            mem = read_memory()
            temp = read_temperature()
            disk = read_disk()
            net = read_network_rates()
            ping = read_ping_ms()

            conn = db_connect()
            try:
                cur = conn.cursor()
                cur.execute("""
                    INSERT INTO metrics (timestamp, cpu_percent, ram_used_mb, ram_total_mb, temp_c, disk_used_gb, disk_total_gb, net_rx_kbps, net_tx_kbps, ping_ms)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    ts,
                    cpu,
                    mem["used_mb"] if mem else None,
                    mem["total_mb"] if mem else None,
                    temp,
                    disk["used_gb"] if disk else None,
                    disk["total_gb"] if disk else None,
                    net["rx_kbps"] if net else None,
                    net["tx_kbps"] if net else None,
                    ping
                ))

                # Retention: purge older than 30 days
                cutoff = ts - (30 * 86400)
                cur.execute("DELETE FROM metrics WHERE timestamp < ?", (cutoff,))
                conn.commit()
            finally:
                conn.close()

            # -------------------------------------------------------------
            # PROACTIVE ALERT EVALUATION (Zero-Polling Push)
            # -------------------------------------------------------------
            # 1. Temperatura CPU >= 75°C
            if temp is not None and temp >= 75.0:
                dispatch_ha_alert(
                    title="Alerta Térmica: CPU Elevada",
                    message=f"La temperatura del servidor Lenovo alcanzó {temp}°C (umbral: 75°C).",
                    alert_type="high_temp",
                    severity="danger",
                    metric_val=temp
                )

            # 2. Uso de RAM >= 90%
            if mem and mem.get("percent") is not None and mem["percent"] >= 90.0:
                dispatch_ha_alert(
                    title="Alerta de Recursos: RAM Crítica",
                    message=f"El uso de memoria RAM alcanzó {mem['percent']}% ({mem['used_mb']} MB / {mem['total_mb']} MB).",
                    alert_type="high_ram",
                    severity="danger",
                    metric_val=mem["percent"]
                )

            # 3. Fail2ban: más de 10 intrusiones bloqueadas
            try:
                f2b = get_fail2ban_status()
                cur_banned = f2b.get("currently_banned") or 0
                if cur_banned >= 10:
                    dispatch_ha_alert(
                        title="Alerta de Seguridad: Múltiples Intrusiones SSH",
                        message=f"Fail2ban bloqueó {cur_banned} direcciones IP hostiles concurrentes (umbral: 10 IPs).",
                        alert_type="fail2ban_surge",
                        severity="warning",
                        metric_val=float(cur_banned)
                    )
            except Exception as exc:
                print(f"[Collector Fail2ban Error] {exc}", file=sys.stderr)

            # -------------------------------------------------------------
            # DOCKER RECOVERY WATCHDOG (Cada 60 segundos)
            # -------------------------------------------------------------
            run_docker_watchdog_iteration()

            # -------------------------------------------------------------
            # RESUMEN MATUTINO EJECUTIVO (08:00 AM AR) — 1 corrida/día
            # -------------------------------------------------------------
            now_dt = now_ar()
            today_str = now_dt.strftime("%Y-%m-%d")
            if now_dt.hour == 8 and _last_briefing_date != today_str and not _briefing_running:
                try:
                    threading.Thread(target=generate_and_dispatch_morning_briefing, daemon=True).start()
                except Exception as exc:
                    print(f"[Collector Briefing Thread Error] {exc}", file=sys.stderr)

            # -------------------------------------------------------------
            # LIMPIEZA GFS DE BACKUPS (03:30 AM AR) — 1 corrida/día
            # -------------------------------------------------------------
            if now_dt.hour == 3 and now_dt.minute >= 30 and _last_gfs_date != today_str:
                try:
                    apply_gfs_retention_policy()
                except Exception as exc:
                    print(f"[Collector GFS Error] {exc}", file=sys.stderr)

            # -------------------------------------------------------------
            # AUTO SPEEDTEST & LATENCY SAMPLER (Cada 4 horas / 240 iteraciones)
            # -------------------------------------------------------------
            loop_count += 1
            if loop_count >= 240:
                loop_count = 0
                threading.Thread(target=run_zero_pip_speedtest, kwargs={"source": "auto"}, daemon=True).start()

        except Exception as e:
            print(f"[Collector Error] {e}", file=sys.stderr)
        time.sleep(60)

# -------------------------------------------------------------
# 2. CACHE TTL SINGLEFLIGHT + HTTP HANDLER + SESION PERSISTENTE
# -------------------------------------------------------------
_TTL_CACHE = {}
_TTL_CACHE_META_LOCK = threading.Lock()
_TTL_KEY_LOCKS = {}


def _ttl_cache_clear():
    with _TTL_CACHE_META_LOCK:
        _TTL_CACHE.clear()


def _ttl_cache_invalidate(*keys):
    with _TTL_CACHE_META_LOCK:
        for k in keys:
            _TTL_CACHE.pop(k, None)


def _ttl_cache_call(key, ttl_s, fn, *, cache_errors=False):
    """Cache en memoria con singleflight por clave para evitar tormentas de subprocesses."""
    if os.environ.get("HOMELAB_DISABLE_CACHE") == "1" or ttl_s <= 0:
        return fn()
    now_m = time.monotonic()
    entry = _TTL_CACHE.get(key)
    if entry is not None and entry[0] > now_m:
        return entry[1]
    with _TTL_CACHE_META_LOCK:
        key_lock = _TTL_KEY_LOCKS.setdefault(key, threading.Lock())
    with key_lock:
        now_m = time.monotonic()
        entry = _TTL_CACHE.get(key)
        if entry is not None and entry[0] > now_m:
            return entry[1]
        val = fn()
        should_store = cache_errors or not (
            (isinstance(val, tuple) and len(val) == 2 and val[1] is not None)
            or (isinstance(val, dict) and val.get("status") == "error")
        )
        if should_store:
            _TTL_CACHE[key] = (time.monotonic() + ttl_s, val)
        return val


_SESSION_COOKIE_NAME = "hl_session"
_SESSION_TTL_S = 90 * 86400
_LOGIN_WINDOW_S = 300
_LOGIN_MAX_ATTEMPTS = 8
_login_attempts = {}
_login_attempts_lock = threading.Lock()


def load_dashboard_password():
    return _load_env_var("DASHBOARD_PASSWORD")


def _load_session_secret():
    secret = _load_env_var("SESSION_SECRET")
    if secret:
        return secret
    # Fallback determinista por proceso si no hay SESSION_SECRET explicito en .env
    pw = load_dashboard_password()
    return hashlib.sha256(f"hl-session:{pw}".encode("utf-8")).hexdigest() if pw else ""


def _sign_session(exp_ts):
    secret = _load_session_secret()
    if not secret:
        return ""
    msg = str(int(exp_ts)).encode("ascii")
    sig = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"{int(exp_ts)}.{sig}"


def _verify_session_value(value):
    if not value or "." not in value:
        return False
    secret = _load_session_secret()
    if not secret:
        return False
    exp_str, sig = value.split(".", 1)
    try:
        exp_ts = int(exp_str)
    except ValueError:
        return False
    if exp_ts < int(time.time()):
        return False
    expected = hmac.new(secret.encode("utf-8"), exp_str.encode("ascii"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def _extract_cookie(cookie_header, name):
    if not cookie_header:
        return ""
    for part in cookie_header.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip() == name:
                return v.strip()
    return ""


class HomelabAPIHandler(BaseHTTPRequestHandler):
    def _send_cors_headers(self):
        origin = self.headers.get("Origin") if self.headers else None
        if origin and _is_allowed_origin(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-API-Token")

    def _has_valid_session(self):
        cookie_hdr = self.headers.get("Cookie", "") if self.headers else ""
        return _verify_session_value(_extract_cookie(cookie_hdr, _SESSION_COOKIE_NAME))

    def _has_valid_api_token(self):
        expected = load_api_token()
        if not expected:
            return False
        provided = (self.headers.get("X-API-Token") or "").strip() if self.headers else ""
        if not provided and self.headers:
            auth = (self.headers.get("Authorization") or "").strip()
            if auth.lower().startswith("bearer "):
                provided = auth[7:].strip()
        return bool(provided and hmac.compare_digest(provided, expected))

    def _check_dashboard_auth(self):
        pw = load_dashboard_password()
        if not pw:
            return True
        if self._has_valid_session() or self._has_valid_api_token():
            return True
        self._send_json({"status": "error", "error": "No autorizado"}, 401)
        return False

    def _check_api_token(self):
        expected = load_api_token()
        if not expected:
            return True
        if self._has_valid_api_token() or (load_dashboard_password() and self._has_valid_session()):
            return True
        self._send_json({"status": "error", "error": "No autorizado"}, 401)
        return False

    def _send_json(self, data, status=200, extra_headers=None):
        body = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self._send_cors_headers()
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle_event_radar(self, method, parsed):
        if EVENT_RADAR_ERROR is not None or er_engine.default_context() is None:
            return self._send_json({"error": "Radar de eventos deshabilitado"}, 503)
        try:
            length = int(self.headers.get("Content-Length") or 0) if method == "POST" else 0
            if length > 65536:
                return self._send_json({"error": "Cuerpo demasiado grande"}, 413)
            body = self.rfile.read(length) if length > 0 else None
            status, payload = er_routes.handle(method, parsed.path, parse_qs(parsed.query), body)
        except Exception as exc:
            print("[radar-eventos] %s %s: error %s: %s" % (method, parsed.path, type(exc).__name__, exc), file=sys.stderr, flush=True)
            status, payload = 500, {"error": "Error interno del radar de eventos"}
        self._send_json(payload, status)

    def do_OPTIONS(self):
        self.send_response(200)
        self._send_cors_headers()
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/api/v1/auth/status":
            pw = load_dashboard_password()
            self._send_json({
                "auth_required": bool(pw),
                "authenticated": bool((not pw) or self._has_valid_session() or self._has_valid_api_token()),
            })
            return

        if not self._check_dashboard_auth():
            return

        if path == "/api/v1/events" or path.startswith("/api/v1/events/"):
            return self._handle_event_radar("GET", parsed)

        # 1. LIVE SYSTEM STATS
        if path == "/api/v1/system":
            cpu = read_cpu_percent()
            mem = read_memory()
            temp = read_temperature()
            disk = read_disk()
            uptime = read_uptime()
            net = read_network_rates()
            ping = _ttl_cache_call("ping_1111", 30, lambda: read_ping_ms("1.1.1.1"), cache_errors=True)
            maint = os.path.exists(MAINTENANCE_FLAG)
            
            self._send_json({
                "status": "online",
                "hostname": "lenovo-server",
                "cpu_percent": cpu,
                "memory": mem,
                "temperature_c": temp,
                "disk": disk,
                "uptime": uptime,
                "network": net,
                "latency_ms": ping,
                "maintenance_mode": maint,
                "timestamp": int(time.time())
            })
            return

        # 2. HISTORICAL TELEMETRY (For Charts & Yesterday Comparison; cacheado 30s)
        if path == "/api/v1/telemetry":
            range_val = query.get("range", ["24h"])[0]
            def _fetch_telemetry():
                now = int(time.time())
                seconds_map = {
                    "1h": 3600,
                    "24h": 86400,
                    "7d": 7 * 86400,
                    "30d": 30 * 86400,
                    "historic": 30 * 86400
                }
                duration = seconds_map.get(range_val, 86400)
                since = now - duration

                conn = db_connect()
                try:
                    cur = conn.cursor()
                    # Una sola query cubre ventana actual + 24h previas para comparativa sin N+1
                    cur.execute("""
                        SELECT timestamp, cpu_percent, ram_used_mb, temp_c, disk_used_gb, net_rx_kbps, net_tx_kbps, ping_ms
                        FROM metrics
                        WHERE timestamp >= ?
                        ORDER BY timestamp ASC
                    """, (since - 86400 - 300,))
                    all_rows = cur.fetchall()
                finally:
                    conn.close()

                all_ts = [r[0] for r in all_rows]
                rows = [r for r in all_rows if r[0] >= since]

                # Downsample if too many points for smooth rendering
                max_points = 24 if range_val == "24h" else 30
                step = max(1, len(rows) // max_points) if rows else 1
                sampled = rows[::step] if rows else []

                cpu_series = []
                ram_series = []
                temp_series = []
                net_series = []
                latency_series = []

                for r in sampled:
                    ts = r[0]
                    t_str = fromtimestamp_ar(ts).strftime("%H:%M" if range_val in ["1h", "24h"] else "%d/%m")

                    # Busqueda binaria O(log N) del registro real mas cercano a ts - 86400 (±300s)
                    prev_ts = ts - 86400
                    idx = bisect_left(all_ts, prev_ts)
                    best_prev = None
                    best_diff = 301
                    for cand in (idx - 1, idx):
                        if 0 <= cand < len(all_rows):
                            diff = abs(all_rows[cand][0] - prev_ts)
                            if diff < best_diff and all_rows[cand][1] is not None:
                                best_diff = diff
                                best_prev = round(all_rows[cand][1], 1)

                    cpu_series.append({
                        "time": t_str,
                        "val": round(r[1], 1) if r[1] is not None else None,
                        "prevVal": best_prev
                    })
                    ram_series.append({
                        "time": t_str,
                        "val": round(r[2] / 1024.0, 2) if r[2] is not None else None
                    })
                    temp_series.append({
                        "time": t_str,
                        "val": round(r[3], 1) if r[3] is not None else None
                    })
                    net_series.append({
                        "time": t_str,
                        "val": round(r[5], 1) if r[5] is not None else None,
                        "val2": round(r[6], 1) if r[6] is not None else None
                    })
                    latency_series.append({
                        "time": t_str,
                        "val": round(r[7], 1) if r[7] is not None else None
                    })

                return {
                    "range": range_val,
                    "samples_count": len(sampled),
                    "cpu": cpu_series,
                    "ram": ram_series,
                    "temp": temp_series,
                    "network": net_series,
                    "latency": latency_series
                }

            self._send_json(_ttl_cache_call(f"telemetry:{range_val}", 30.0, _fetch_telemetry))
            return

        # 3. TAILSCALE LIVE MESH STATUS (cacheado 30s)
        if path == "/api/v1/tailscale":
            def _fetch_tailscale():
                res = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=5)
                if res.returncode != 0:
                    return None, (res.stderr or res.stdout or f"exit {res.returncode}").strip()[:150]
                data = json.loads(res.stdout)
                nodes = []
                self_node = data.get("Self", {})
                nodes.append({
                    "name": self_node.get("HostName", "lenovo-server"),
                    "dns": self_node.get("DNSName", "").rstrip("."),
                    "ip": self_node.get("TailscaleIPs", ["100.64.0.10"])[0],
                    "os": self_node.get("OS", "linux"),
                    "online": True,
                    "self": True,
                    "active": True,
                    "rx_bytes": self_node.get("RxBytes", 0),
                    "tx_bytes": self_node.get("TxBytes", 0)
                })
                peers = data.get("Peer", {})
                funnel_nodes_count = 0
                for p in peers.values():
                    name = p.get("HostName", "device")
                    if "funnel-ingress" in name.lower():
                        funnel_nodes_count += 1
                        continue
                    nodes.append({
                        "name": name,
                        "dns": p.get("DNSName", "").rstrip("."),
                        "ip": p.get("TailscaleIPs", [""])[0],
                        "os": p.get("OS", "unknown"),
                        "online": p.get("Online", False),
                        "self": False,
                        "active": p.get("Active", False),
                        "rx_bytes": p.get("RxBytes", 0),
                        "tx_bytes": p.get("TxBytes", 0),
                        "cur_addr": p.get("CurAddr", "")
                    })
                return {
                    "status": "ok",
                    "nodes": nodes,
                    "funnel": {
                        "active": funnel_nodes_count > 0,
                        "ingress_nodes": funnel_nodes_count
                    }
                }, None
            try:
                payload, err = _ttl_cache_call("tailscale", 30, _fetch_tailscale)
                if err is not None:
                    self._send_json({"status": "error", "message": err}, 503)
                    return
                self._send_json(payload)
                return
            except Exception as e:
                self._send_json({"status": "error", "message": str(e)}, 500)
                return

        # 3b. DOCKER CONTAINERS (reemplazo seguro de /api/portainer/, cacheado 15s)
        if path == "/api/v1/docker/containers":
            containers, err = _ttl_cache_call("docker_containers", 15, get_docker_containers)
            if err is not None:
                self._send_json({"status": "error", "error": err, "containers": []}, 503)
                return
            self._send_json({"status": "ok", "containers": containers, "count": len(containers)})
            return

        # 3c. WEATHER SERVER-SIDE VIA OPEN-METEO (cacheado 10 min)
        if path == "/api/v1/weather":
            weather, err = _ttl_cache_call("weather", 600, get_ha_weather)
            if err is not None:
                self._send_json({
                    "status": "error",
                    "temp": None,
                    "condition": None,
                    "humidity": None,
                    "updated_at": None,
                    "error": err
                }, 503)
                return
            self._send_json({"status": "ok", **weather})
            return

        # 4. CONTAINER LOGS
        if path == "/api/v1/docker/logs":
            container = query.get("container", ["dashboard"])[0].strip()
            if not CONTAINER_NAME_RE.match(container):
                self._send_json({"status": "error", "message": "Nombre de contenedor inválido", "lines": []}, 400)
                return
            try:
                lines_int = max(1, min(200, int(query.get("lines", ["50"])[0])))
            except ValueError:
                self._send_json({"status": "error", "message": "Parámetro lines inválido", "lines": []}, 400)
                return
            try:
                c_clean = container.lower().replace("c_", "").replace("-", "")
                if "pihole" in c_clean:
                    res = subprocess.run(["journalctl", "-u", "pihole-FTL", "-b", "--no-pager", "-n", str(lines_int)], capture_output=True, text=True, timeout=5)
                elif "cloudflared" in c_clean:
                    res = subprocess.run(["journalctl", "-u", "cloudflared", "-b", "--no-pager", "-n", str(lines_int)], capture_output=True, text=True, timeout=5)
                else:
                    res = subprocess.run(["docker", "logs", "--tail", str(lines_int), container], capture_output=True, text=True, timeout=5)

                if res.returncode != 0:
                    err_msg = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
                    status_code = 404 if "no such container" in err_msg.lower() else 502
                    self._send_json({"status": "error", "container": container, "message": err_msg, "lines": []}, status_code)
                    return

                log_text = (res.stdout or res.stderr or "").strip()
                if not log_text or "-- No entries --" in log_text:
                    log_lines = []
                else:
                    clean_text = re.sub(r'\x1b\[[0-9;]*m', '', log_text)
                    log_lines = [l for l in clean_text.split("\n") if l.strip()]

                self._send_json({"container": container, "lines": log_lines[-lines_int:]})
                return
            except Exception as e:
                print(f"[Docker Logs Error] {container}: {e}", file=sys.stderr)
                self._send_json({"status": "error", "container": container, "message": str(e), "lines": []}, 500)
                return

        # 5. DOCKER STORAGE REAL BREAKDOWN (cacheado 120s: docker system df tarda ~5s en SSD)
        if path == "/api/v1/docker/storage":
            st = _ttl_cache_call("docker_storage", 120, get_docker_storage)
            self._send_json(st)
            return

        # 6. NETWORK ARP DEVICES DISCOVERY (cacheado 20s)
        if path == "/api/v1/network/devices":
            devs = _ttl_cache_call("network_devices", 20, get_network_devices)
            self._send_json({"devices": devs, "count": len(devs)})
            return

        # 7. LIST BACKUPS (cacheado 30s; invalidado en backup/gfs-purge)
        if path == "/api/v1/backups":
            def _list_backups():
                files = []
                for fname in sorted(os.listdir(BACKUP_DIR), reverse=True):
                    if fname.endswith(".tar.gz"):
                        p = os.path.join(BACKUP_DIR, fname)
                        st = os.stat(p)
                        size_mb = round(st.st_size / (1024 * 1024), 2)
                        date_str = fromtimestamp_ar(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")

                        sha_path = p + ".sha256"
                        sha = ""
                        if os.path.exists(sha_path):
                            with open(sha_path, "r") as sf:
                                sha = sf.read().split()[0]

                        files.append({
                            "filename": fname,
                            "size_bytes": st.st_size,
                            "size_human": f"{size_mb} MB" if size_mb >= 1 else f"{round(st.st_size/1024, 1)} KB",
                            "date": date_str,
                            "sha256": sha
                        })
                return {"backups": files}
            try:
                self._send_json(_ttl_cache_call("backups_list", 30, _list_backups))
                return
            except Exception as e:
                print(f"[Backups List Error] {e}", file=sys.stderr)
                self._send_json({"status": "error", "message": str(e)}, 500)
                return

        # 8. DOWNLOAD BACKUP
        if path == "/api/v1/backups/download":
            if not self._check_api_token():
                return
            fname = query.get("file", [""])[0]
            if (not fname or "/" in fname or "\\" in fname or ".." in fname
                    or os.path.basename(fname) != fname or not fname.endswith(".tar.gz")):
                self._send_json({"error": "Nombre de archivo invalido"}, 400)
                return
            base_real = os.path.realpath(BACKUP_DIR)
            target_path = os.path.realpath(os.path.join(BACKUP_DIR, fname))
            if not target_path.startswith(base_real + os.sep) or not os.path.isfile(target_path):
                self._send_json({"error": "Archivo no encontrado"}, 404)
                return

            try:
                st = os.stat(target_path)
                self.send_response(200)
                self.send_header("Content-Type", "application/gzip")
                self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                self.send_header("Content-Length", str(st.st_size))
                self._send_cors_headers()
                self.end_headers()
                with open(target_path, "rb") as f:
                    while chunk := f.read(65536):
                        self.wfile.write(chunk)
                return
            except Exception as exc:
                print(f"[Backups Download Error] {fname}: {exc}", file=sys.stderr)
                return

        # 9. SECURITY AUDIT & PORT SCAN + REAL FAIL2BAN (cacheado 60s)
        if path == "/api/v1/security/audit":
            def _run_security_audit():
                ports = [22, 80, 443, 81, 3000, 8085]
                open_ports = []
                for p in ports:
                    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    try:
                        s.settimeout(0.2)
                        if s.connect_ex(("127.0.0.1", p)) == 0:
                            open_ports.append(p)
                    finally:
                        s.close()

                cert_days = None
                cert_valid = False
                cert_error = None
                cert_path = "/home/santino/infra/data/santino_lab.crt"
                if os.path.exists(cert_path):
                    try:
                        res = subprocess.run(["openssl", "x509", "-enddate", "-noout", "-in", cert_path], capture_output=True, text=True, timeout=5)
                        if res.returncode == 0 and "=" in res.stdout:
                            date_str = res.stdout.strip().split("=", 1)[1].strip()
                            exp = datetime.strptime(date_str, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
                            delta_days = (exp - datetime.now(timezone.utc)).days
                            cert_days = max(0, delta_days)
                            cert_valid = delta_days > 0
                        else:
                            cert_error = (res.stderr or res.stdout or f"exit {res.returncode}").strip()[:150]
                            print(f"[Security Audit SSL Error] {cert_error}", file=sys.stderr)
                    except Exception as exc:
                        cert_error = f"{type(exc).__name__}: {exc}"
                        print(f"[Security Audit SSL Error] {cert_error}", file=sys.stderr)
                else:
                    cert_error = "Certificado no encontrado"

                vw_status = "unknown"
                try:
                    vw_res = subprocess.run(["docker", "inspect", "-f", "{{.State.Status}}", "vaultwarden"], capture_output=True, text=True, timeout=3)
                    if vw_res.returncode == 0 and vw_res.stdout.strip():
                        vw_status = vw_res.stdout.strip()
                    else:
                        vw_status = "unavailable"
                except Exception as exc:
                    print(f"[Security Audit Vaultwarden Error] {exc}", file=sys.stderr)

                f2b = get_fail2ban_status()

                ssl_info = {
                    "domain": "*.santino.lab",
                    "days_remaining": cert_days,
                    "valid": cert_valid,
                    "tls_version": None
                }
                if cert_error:
                    ssl_info["error"] = cert_error

                return {
                    "ssl_certificate": ssl_info,
                    "open_ports": open_ports,
                    "fail2ban": f2b,
                    "vaultwarden_status": vw_status
                }

            self._send_json(_ttl_cache_call("security_audit", 60, _run_security_audit))
            return

        # 10. MAINTENANCE STATUS
        if path == "/api/v1/maintenance":
            self._send_json({"active": os.path.exists(MAINTENANCE_FLAG)})
            return

        # 11. PI-HOLE LIVE METRICS (cacheado 30s; invalidado en pause/resume)
        if path == "/api/v1/pihole":
            self._send_json(_ttl_cache_call("pihole", 30, get_pihole_live_stats))
            return

        # 11B. AGENT STATUS (Live Background Scraping State)
        if path == "/api/v1/agent/status":
            global _agent_is_scanning, _agent_last_result
            with _agent_scan_lock:
                self._send_json({
                    "status": "ok",
                    "scanning": _agent_is_scanning,
                    "last_result": _agent_last_result
                })
            return

        # 12. AGENT FINDINGS (IT Internships & Part-time Opportunities)
        if path == "/api/v1/agent/findings":
            is_archived = int(query.get("archived", ["0"])[0])
            view = query.get("view", ["active"])[0]
            limit = min(300, int(query.get("limit", ["50"])[0]))
            
            conn = db_connect()
            try:
                cur = conn.cursor()

                # LENGTH() lee solo el header del registro sin traer MB de PDFs desde overflow pages.
                cols_query = """
                    f.id, f.target_id, t.name, f.timestamp, f.title, f.company, f.modality, f.summary, f.link, f.is_read, f.is_archived,
                    COALESCE(f.is_applied, 0), COALESCE(f.is_rejected, 0),
                    COALESCE(f.match_score, 0), COALESCE(f.match_reason, ''), COALESCE(f.missing_skills, ''), COALESCE(f.language, 'es'),
                    CASE WHEN LENGTH(COALESCE(f.generated_cv, '')) > 0 THEN 1 ELSE 0 END,
                    CASE WHEN LENGTH(COALESCE(f.generated_cover_letter, '')) > 0 THEN 1 ELSE 0 END,
                    CASE WHEN LENGTH(COALESCE(f.generated_cv_pdf, '')) > 0 THEN 1 ELSE 0 END,
                    CASE WHEN LENGTH(COALESCE(f.generated_cover_letter_pdf, '')) > 0 THEN 1 ELSE 0 END,
                    COALESCE(f.location, ''), COALESCE(f.verify_status, ''), COALESCE(f.verify_reason, ''), COALESCE(f.verified_at, 0)
                """

                if view == "applied":
                    cur.execute(f"""
                        SELECT {cols_query}
                        FROM agent_findings f
                        LEFT JOIN agent_targets t ON f.target_id = t.id
                        WHERE f.is_applied = 1 AND f.is_archived = 0
                        ORDER BY f.timestamp DESC
                        LIMIT ?
                    """, (limit,))
                elif view == "archived":
                    cur.execute(f"""
                        SELECT {cols_query}
                        FROM agent_findings f
                        LEFT JOIN agent_targets t ON f.target_id = t.id
                        WHERE f.is_archived = 1
                        ORDER BY f.timestamp DESC
                        LIMIT ?
                    """, (limit,))
                elif view == "all":
                    cur.execute(f"""
                        SELECT {cols_query}
                        FROM agent_findings f
                        LEFT JOIN agent_targets t ON f.target_id = t.id
                        ORDER BY f.timestamp DESC
                        LIMIT ?
                    """, (limit,))
                else: # active (not archived)
                    cur.execute(f"""
                        SELECT {cols_query}
                        FROM agent_findings f
                        LEFT JOIN agent_targets t ON f.target_id = t.id
                        WHERE f.is_archived = ?
                        ORDER BY f.timestamp DESC
                        LIMIT ?
                    """, (is_archived, limit))

                rows = cur.fetchall()

                cur.execute("""
                    SELECT
                        COUNT(*),
                        COALESCE(SUM(CASE WHEN is_read = 0 AND is_archived = 0 THEN 1 ELSE 0 END), 0),
                        COALESCE(SUM(CASE WHEN is_applied = 1 AND is_archived = 0 THEN 1 ELSE 0 END), 0),
                        COALESCE(SUM(CASE WHEN is_applied = 1 AND is_rejected = 1 AND is_archived = 0 THEN 1 ELSE 0 END), 0),
                        COALESCE(SUM(CASE WHEN is_applied = 1 AND COALESCE(is_rejected, 0) = 0 AND is_archived = 0 THEN 1 ELSE 0 END), 0)
                    FROM agent_findings
                """)
                total_scraped, unread_count, applied_count, rejected_count, pending_count = cur.fetchone()

                cur.execute("SELECT COUNT(*) FROM agent_targets WHERE active = 1")
                active_targets_count = cur.fetchone()[0]
            finally:
                conn.close()

            findings = []
            for r in rows:
                m_skills_raw = r[15]
                m_skills = []
                if m_skills_raw and isinstance(m_skills_raw, str) and m_skills_raw.startswith("["):
                    try:
                        m_skills = json.loads(m_skills_raw)
                    except Exception:
                        pass

                findings.append({
                    "id": r[0],
                    "target_id": r[1],
                    "target_name": r[2] or "Portal Web",
                    "timestamp": r[3],
                    "date_str": datetime.fromtimestamp(r[3]).strftime("%d/%m/%Y %H:%M"),
                    "title": r[4],
                    "company": r[5],
                    "modality": r[6],
                    "summary": r[7],
                    "link": r[8],
                    "is_read": bool(r[9]),
                    "is_archived": bool(r[10]),
                    "is_applied": bool(r[11]),
                    "is_rejected": bool(r[12]),
                    "match_score": r[13],
                    "match_reason": r[14],
                    "missing_skills": m_skills,
                    "language": r[16],
                    "has_cv": bool(r[17]),
                    "has_cover_letter": bool(r[18]),
                    "has_cv_pdf": bool(r[19]),
                    "has_cover_letter_pdf": bool(r[20]),
                    "location": r[21],
                    "verify_status": r[22],
                    "verify_label": VERIFY_LABELS.get(r[22], ""),
                    "verify_reason": r[23],
                    "verified_at": r[24],
                    "is_top": (r[6] or "").startswith("TOP") or is_top_company(r[5])
                })

            self._send_json({
                "status": "ok",
                "findings": findings,
                "verifier": {"running": _verify_state["running"], "last_run": _verify_state["last_run"],
                             "checked": _verify_state["checked"], "archived": _verify_state["archived"]},
                "stats": {
                    "total_scraped": total_scraped,
                    "unread_count": unread_count,
                    "applied_count": applied_count,
                    "rejected_count": rejected_count,
                    "pending_count": pending_count,
                    "active_targets_count": active_targets_count
                },
                "unread_count": unread_count,
                "applied_count": applied_count,
                "rejected_count": rejected_count,
                "pending_count": pending_count,
                "total_count": total_scraped
            })
            return

        # 12B. GET GENERATED DOCUMENT (HTML / PDF BASE64)
        if path == "/api/v1/agent/doc":
            f_id = query.get("id", [""])[0]
            doc_type = query.get("type", ["cv"])[0].lower()
            if not f_id:
                self._send_json({"status": "error", "message": "ID requerido"}, 400)
                return
            conn = sqlite3.connect(DB_PATH)
            cur = conn.cursor()
            cur.execute("""
                SELECT title, company, generated_cv, generated_cover_letter, generated_cv_pdf, generated_cover_letter_pdf, language
                FROM agent_findings WHERE id = ?
            """, (f_id,))
            row = cur.fetchone()
            conn.close()
            if not row:
                self._send_json({"status": "error", "message": "Vacante no encontrada"}, 404)
                return
            title, company, cv_html, cl_html, cv_pdf, cl_pdf, lang = row
            html = cv_html if doc_type == "cv" else cl_html
            pdf_b64 = cv_pdf if doc_type == "cv" else cl_pdf
            safe_company = "".join(c for c in company if c.isalnum() or c in ['-', '_']) or "Job"
            prefix = "CV" if doc_type == "cv" else "CoverLetter"
            filename = f"{prefix}_Santino_Hickethier_{safe_company}_{(lang or 'ES').upper()}.pdf"

            self._send_json({
                "status": "ok",
                "id": int(f_id),
                "doc_type": doc_type,
                "language": lang or "es",
                "filename": filename,
                "html": html,
                "pdf_base64": pdf_b64,
                "has_pdf": bool(pdf_b64)
            })
            return

        # 12C. DOWNLOAD GENERATED PDF
        if path == "/api/v1/agent/download-doc":
            f_id = query.get("id", [""])[0]
            doc_type = query.get("type", ["cv"])[0].lower()
            conn = sqlite3.connect(DB_PATH)
            cur = conn.cursor()
            cur.execute("""
                SELECT company, generated_cv_pdf, generated_cover_letter_pdf, language
                FROM agent_findings WHERE id = ?
            """, (f_id,))
            row = cur.fetchone()
            conn.close()
            if not row:
                self._send_json({"error": "No encontrado"}, 404)
                return
            company, cv_pdf, cl_pdf, lang = row
            pdf_b64 = cv_pdf if doc_type == "cv" else cl_pdf
            if not pdf_b64:
                self._send_json({"error": "PDF no disponible aún"}, 404)
                return

            try:
                pdf_bytes = base64.b64decode(pdf_b64)
                safe_company = "".join(c for c in company if c.isalnum() or c in ['-', '_']) or "Job"
                prefix = "CV" if doc_type == "cv" else "CoverLetter"
                filename = f"{prefix}_Santino_Hickethier_{safe_company}_{(lang or 'ES').upper()}.pdf"

                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                self.send_header("Content-Length", str(len(pdf_bytes)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(pdf_bytes)
                return
            except Exception as e:
                self._send_json({"error": f"Error decodificando PDF: {e}"}, 500)
                return

        # 12D. GET MASTER CANDIDATE PROFILE
        if path == "/api/v1/agent/profile":
            self._send_json({
                "status": "ok",
                "profile": load_santino_profile()
            })
            return

        # 12b. EMPRESAS TOP (estado del monitor directo de grandes empresas)
        if path == "/api/v1/agent/top-companies":
            self._send_json(get_top_companies_payload())
            return

        # 13. AGENT TARGETS (Configured Web Portals)
        if path == "/api/v1/agent/targets":
            conn = sqlite3.connect(DB_PATH)
            cur = conn.cursor()
            cur.execute("""
                SELECT id, name, url, category, criteria, interval_hours, last_checked, active
                FROM agent_targets
                ORDER BY id ASC
            """)
            rows = cur.fetchall()
            conn.close()

            targets = []
            for r in rows:
                targets.append({
                    "id": r[0],
                    "name": r[1],
                    "url": r[2],
                    "category": r[3],
                    "criteria": r[4],
                    "interval_hours": r[5],
                    "last_checked": r[6],
                    "last_checked_str": datetime.fromtimestamp(r[6]).strftime("%d/%m/%Y %H:%M") if r[6] else "Nunca",
                    "active": bool(r[7])
                })

            self._send_json({
                "status": "ok",
                "targets": targets
            })
            return

        # 14. AI OBSERVABILITY & TOKEN USAGE STATS
        if path == "/api/v1/ai/stats":
            now = int(time.time())
            # Inicio del día actual en hora Argentina
            local_midnight = int(now_ar().replace(hour=0, minute=0, second=0, microsecond=0).timestamp())

            conn = db_connect()
            try:
                cur = conn.cursor()

                # Today stats
                cur.execute("""
                    SELECT COUNT(*), COALESCE(SUM(prompt_tokens), 0), COALESCE(SUM(completion_tokens), 0), COALESCE(SUM(total_tokens), 0), COALESCE(AVG(latency_ms), 0)
                    FROM ai_usage_logs
                    WHERE timestamp >= ? AND status = 'ok'
                """, (local_midnight,))
                t_row = cur.fetchone()
                today_reqs = t_row[0]
                today_prompt = t_row[1]
                today_completion = t_row[2]
                today_tokens = t_row[3]
                today_avg_lat = round(t_row[4] / 1000.0, 2) if t_row[4] else 0.0

                # Current minute requests (RPM)
                cur.execute("SELECT COUNT(*) FROM ai_usage_logs WHERE timestamp >= ?", (now - 60,))
                current_rpm = cur.fetchone()[0]

                # All time stats
                cur.execute("""
                    SELECT COUNT(*), COALESCE(SUM(total_tokens), 0)
                    FROM ai_usage_logs
                    WHERE status = 'ok'
                """)
                all_row = cur.fetchone()
                total_reqs = all_row[0]
                total_tokens = all_row[1]

                # Time range aggregation for token consumption chart
                range_val = query.get("range", ["24h"])[0].lower()
                if range_val not in ["24h", "7d", "30d", "historic"]:
                    range_val = "24h"

                buckets = []
                axis_labels = []

                if range_val == "24h":
                    since_ts = now - 86400
                    cur.execute("""
                        SELECT timestamp, prompt_tokens, completion_tokens, total_tokens, latency_ms
                        FROM ai_usage_logs
                        WHERE timestamp >= ? AND status = 'ok'
                        ORDER BY timestamp ASC
                    """, (since_ts,))
                    range_logs = cur.fetchall()

                    for h in range(23, -1, -1):
                        b_start = now - (h + 1) * 3600
                        b_end = now - h * 3600
                        t_label = fromtimestamp_ar(b_end).strftime("%H:00")
                        in_b = [r for r in range_logs if b_start <= r[0] < b_end]
                        b_tokens = sum(r[3] for r in in_b)
                        b_reqs = len(in_b)
                        buckets.append({
                            "time": t_label,
                            "tokens": b_tokens,
                            "requests": b_reqs
                        })
                    axis_labels = ["Hace 24 horas", "Hace 12 horas", "Hace 6 horas", "Ahora"]

                elif range_val == "7d":
                    since_ts = now - 7 * 86400
                    cur.execute("""
                        SELECT timestamp, prompt_tokens, completion_tokens, total_tokens, latency_ms
                        FROM ai_usage_logs
                        WHERE timestamp >= ? AND status = 'ok'
                        ORDER BY timestamp ASC
                    """, (since_ts,))
                    range_logs = cur.fetchall()

                    for d in range(6, -1, -1):
                        b_start = now - (d + 1) * 86400
                        b_end = now - d * 86400
                        t_label = fromtimestamp_ar(b_end).strftime("%d/%m")
                        in_b = [r for r in range_logs if b_start <= r[0] < b_end]
                        b_tokens = sum(r[3] for r in in_b)
                        b_reqs = len(in_b)
                        buckets.append({
                            "time": t_label,
                            "tokens": b_tokens,
                            "requests": b_reqs
                        })
                    axis_labels = ["Hace 7 días", "Hace 4 días", "Hace 2 días", "Hoy"]

                elif range_val == "30d":
                    since_ts = now - 30 * 86400
                    cur.execute("""
                        SELECT timestamp, prompt_tokens, completion_tokens, total_tokens, latency_ms
                        FROM ai_usage_logs
                        WHERE timestamp >= ? AND status = 'ok'
                        ORDER BY timestamp ASC
                    """, (since_ts,))
                    range_logs = cur.fetchall()

                    for d in range(29, -1, -1):
                        b_start = now - (d + 1) * 86400
                        b_end = now - d * 86400
                        t_label = fromtimestamp_ar(b_end).strftime("%d/%m")
                        in_b = [r for r in range_logs if b_start <= r[0] < b_end]
                        b_tokens = sum(r[3] for r in in_b)
                        b_reqs = len(in_b)
                        buckets.append({
                            "time": t_label,
                            "tokens": b_tokens,
                            "requests": b_reqs
                        })
                    axis_labels = ["Hace 30 días", "Hace 20 días", "Hace 10 días", "Hoy"]

                else:  # historic
                    cur.execute("SELECT MIN(timestamp) FROM ai_usage_logs WHERE status = 'ok'")
                    row_min = cur.fetchone()
                    min_ts = row_min[0] if (row_min and row_min[0]) else (now - 30 * 86400)
                    total_span = max(7 * 86400, now - min_ts)
                    start_hist = now - total_span

                    cur.execute("""
                        SELECT timestamp, prompt_tokens, completion_tokens, total_tokens, latency_ms
                        FROM ai_usage_logs
                        WHERE timestamp >= ? AND status = 'ok'
                        ORDER BY timestamp ASC
                    """, (start_hist,))
                    range_logs = cur.fetchall()

                    num_buckets = 14
                    bucket_duration = total_span / float(num_buckets)
                    for i in range(num_buckets):
                        b_start = start_hist + i * bucket_duration
                        b_end = start_hist + (i + 1) * bucket_duration
                        t_label = fromtimestamp_ar(b_end).strftime("%d/%m")
                        in_b = [r for r in range_logs if b_start <= r[0] < b_end]
                        b_tokens = sum(r[3] for r in in_b)
                        b_reqs = len(in_b)
                        buckets.append({
                            "time": t_label,
                            "tokens": b_tokens,
                            "requests": b_reqs
                        })
                    axis_labels = [
                        fromtimestamp_ar(start_hist).strftime("%d/%m/%Y"),
                        fromtimestamp_ar(start_hist + total_span * 0.33).strftime("%d/%m/%Y"),
                        fromtimestamp_ar(start_hist + total_span * 0.66).strftime("%d/%m/%Y"),
                        "Hoy"
                    ]

                # Last 20 queries log
                cur.execute("""
                    SELECT id, timestamp, model, prompt_tokens, completion_tokens, total_tokens, purpose, latency_ms, status
                    FROM ai_usage_logs
                    ORDER BY timestamp DESC
                    LIMIT 20
                """)
                raw_logs = cur.fetchall()
            finally:
                conn.close()

            logs = []
            for l in raw_logs:
                logs.append({
                    "id": l[0],
                    "timestamp": l[1],
                    "time_str": fromtimestamp_ar(l[1]).strftime("%d/%m %H:%M:%S"),
                    "model": l[2],
                    "prompt_tokens": l[3],
                    "completion_tokens": l[4],
                    "total_tokens": l[5],
                    "purpose": sanitize_utf8_accents(l[6]),
                    "latency_ms": l[7],
                    "latency_sec": round(l[7] / 1000.0, 2),
                    "status": l[8]
                })

            limit_rpd = 1500
            limit_rpm = 15
            remaining_rpd = max(0, limit_rpd - today_reqs)
            remaining_rpm = max(0, limit_rpm - current_rpm)

            # Next UTC reset calculation (00:00 UTC)
            next_reset_ts = ((now // 86400) + 1) * 86400
            seconds_to_reset = max(0, next_reset_ts - now)

            active_model = f"{GEMINI_CLOUD_MODELS[0]} [Cloud Cascade]"

            self._send_json({
                "status": "ok",
                "model": active_model,
                "models": list(GEMINI_CLOUD_MODELS),
                "engine": "cloud-api",
                "bridge_online": False,
                "limits": {
                    "rpd_limit": limit_rpd,
                    "rpm_limit": limit_rpm,
                    "tpm_limit": 1000000
                },
                "usage_today": {
                    "requests": today_reqs,
                    "requests_remaining": remaining_rpd,
                    "percent_used": round((today_reqs / limit_rpd) * 100, 1) if limit_rpd > 0 else 0.0,
                    "prompt_tokens": today_prompt,
                    "completion_tokens": today_completion,
                    "total_tokens": today_tokens,
                    "avg_latency_sec": today_avg_lat
                },
                "usage_current": {
                    "rpm": current_rpm,
                    "rpm_remaining": remaining_rpm,
                    "seconds_to_daily_reset": seconds_to_reset
                },
                "all_time": {
                    "total_requests": total_reqs,
                    "total_tokens": total_tokens
                },
                "chart_range": range_val,
                "chart_axis_labels": axis_labels,
                "hourly_chart": buckets,
                "recent_logs": logs
            })
            return

        # 15. NETWORK SPEEDTEST & LATENCY SAMPLES
        if path == "/api/v1/network/speedtest":
            conn = db_connect()
            try:
                cur = conn.cursor()
                cur.execute("""
                    SELECT timestamp, ping_gw_ms, ping_cf_ms, ping_google_ms, dns_ms, download_mbps, upload_mbps, source
                    FROM network_speed_tests
                    ORDER BY timestamp DESC
                    LIMIT 30
                """)
                rows = cur.fetchall()
            finally:
                conn.close()

            history = []
            for r in rows:
                history.append({
                    "timestamp": r[0],
                    "time_str": fromtimestamp_ar(r[0]).strftime("%H:%M"),
                    "date_str": fromtimestamp_ar(r[0]).strftime("%d/%m %H:%M"),
                    "ping_gw_ms": r[1],
                    "ping_cf_ms": r[2],
                    "ping_google_ms": r[3],
                    "dns_ms": r[4],
                    "download_mbps": r[5],
                    "upload_mbps": r[6],
                    "source": r[7]
                })

            latest = history[0] if history else None

            self._send_json({
                "status": "ok",
                "latest": latest,
                "history": history
            })
            return

        # 16. SYSTEM ALERTS LOG
        if path == "/api/v1/alerts":
            conn = db_connect()
            try:
                cur = conn.cursor()
                cur.execute("""
                    SELECT id, timestamp, alert_type, severity, message, metric_val, notified_ha
                    FROM system_alerts
                    ORDER BY timestamp DESC
                    LIMIT 50
                """)
                rows = cur.fetchall()
            finally:
                conn.close()

            alerts = []
            for r in rows:
                alerts.append({
                    "id": r[0],
                    "timestamp": r[1],
                    "time_str": fromtimestamp_ar(r[1]).strftime("%d/%m %H:%M:%S"),
                    "alert_type": r[2],
                    "severity": r[3],
                    "message": r[4],
                    "metric_val": r[5],
                    "notified_ha": bool(r[6])
                })

            self._send_json({
                "status": "ok",
                "alerts": alerts,
                "count": len(alerts)
            })
            return

        # 17. SCHEDULED & ON-DEMAND TASKS (REAL STATE ONLY)
        if path == "/api/v1/cron/tasks":
            now = int(time.time())
            conn = db_connect()
            try:
                cur = conn.cursor()
                cur.execute("SELECT timestamp FROM network_speed_tests ORDER BY timestamp DESC LIMIT 1")
                last_speed = cur.fetchone()
                cur.execute("SELECT timestamp FROM system_alerts WHERE alert_type = 'morning_briefing' ORDER BY timestamp DESC LIMIT 1")
                last_brief_row = cur.fetchone()
            finally:
                conn.close()

            _, latest_bak_mtime, _ = _get_latest_backup_info()
            if latest_bak_mtime is not None:
                bak_age_h = (now - latest_bak_mtime) / 3600.0
                bak_status = "activo" if bak_age_h <= 48 else "atrasado"
                bak_last = fromtimestamp_ar(latest_bak_mtime).strftime("%d/%m %H:%M")
            else:
                bak_status = "sin_datos"
                bak_last = "Sin backups"

            brief_ts = _last_briefing_ts or (last_brief_row[0] if last_brief_row else None)
            tasks = [
                {
                    "id": "system_backup",
                    "name": "Snapshot Tarball",
                    "schedule": "Manual / Cron del servidor",
                    "description": "Copia de seguridad comprimida SHA-256 de volúmenes Docker y SQLite a /data/backups/.",
                    "action_endpoint": "/api/v1/actions/backup",
                    "category": "backup",
                    "status": bak_status,
                    "last_run": bak_last
                },
                {
                    "id": "speedtest_run",
                    "name": "Muestreo Latencia y Descarga",
                    "schedule": "Cada 4 horas (daemon API)",
                    "description": "Medición zero-pip de descarga, ping a gateway y latencia DNS hacia Cloudflare/Google.",
                    "action_endpoint": "/api/v1/actions/speedtest",
                    "category": "network",
                    "status": "activo" if last_speed else "sin_datos",
                    "last_run": fromtimestamp_ar(last_speed[0]).strftime("%d/%m %H:%M") if last_speed else "Sin registros"
                },
                {
                    "id": "gfs_purge",
                    "name": "Retención GFS de Backups",
                    "schedule": "Diario 03:30 AR (daemon API)",
                    "description": "Aplica política GFS (7 diarios, 4 semanales, 1 mensual) purgando backups redundantes del SSD.",
                    "action_endpoint": "/api/v1/actions/gfs-purge",
                    "category": "backup",
                    "status": "activo" if _last_gfs_ts else "pendiente",
                    "last_run": fromtimestamp_ar(_last_gfs_ts).strftime("%d/%m %H:%M") if _last_gfs_ts else "Pendiente en esta sesión"
                },
                {
                    "id": "morning_briefing",
                    "name": "Resumen Matutino Ejecutivo (IA)",
                    "schedule": "Diario 08:00 AR (daemon API)",
                    "description": "Síntesis ejecutiva de 3 líneas con salud de hardware, backups y mejores pasantías vía Push.",
                    "action_endpoint": "/api/v1/actions/morning-briefing",
                    "category": "ai",
                    "status": "activo" if brief_ts else "pendiente",
                    "last_run": fromtimestamp_ar(brief_ts).strftime("%d/%m %H:%M") if brief_ts else "Sin registros"
                },
                {
                    "id": "docker_prune",
                    "name": "Docker System Prune",
                    "schedule": "Manual (bajo demanda)",
                    "description": "Elimina imágenes huérfanas, contenedores detenidos y capas temporales no asociadas.",
                    "action_endpoint": "/api/v1/actions/docker-prune",
                    "category": "storage",
                    "status": "manual",
                    "last_run": _action_last_runs.get("docker_prune", "Nunca en esta sesión")
                },
                {
                    "id": "sqlite_vacuum",
                    "name": "Compactación SQLite (VACUUM)",
                    "schedule": "Manual (bajo demanda)",
                    "description": "Reorganiza las páginas de metrics.db y defragmenta el espacio libre en el disco SSD.",
                    "action_endpoint": "/api/v1/actions/sqlite-vacuum",
                    "category": "database",
                    "status": "manual",
                    "last_run": _action_last_runs.get("sqlite_vacuum", "Nunca en esta sesión")
                },
                {
                    "id": "ssl_renewal",
                    "name": "Renovación Certificados SSL",
                    "schedule": "Manual (bajo demanda)",
                    "description": "Renueva certificados TLS de Tailscale MagicDNS cuando corresponde.",
                    "action_endpoint": "/api/v1/actions/renew-ssl",
                    "category": "security",
                    "status": "manual",
                    "last_run": _action_last_runs.get("renew_ssl", "Nunca en esta sesión")
                },
                {
                    "id": "dns_flush",
                    "name": "Purga de Caché DNS",
                    "schedule": "Manual (bajo demanda)",
                    "description": "Vacía la caché local de resolución de nombres con resolvectl.",
                    "action_endpoint": "/api/v1/actions/flush-dns",
                    "category": "network",
                    "status": "manual",
                    "last_run": _action_last_runs.get("flush_dns", "Nunca en esta sesión")
                }
            ]

            self._send_json({
                "status": "ok",
                "tasks": tasks
            })
            return

        # 18. DROPZONE & UNIVERSAL CLIPBOARD ITEMS
        if path == "/api/v1/dropzone/items":
            if not self._check_api_token():
                return
            conn = db_connect()
            try:
                cur = conn.cursor()
                cur.execute("""
                    SELECT id, timestamp, content_type, title, text_content, file_name, file_size, file_path, sender_device
                    FROM dropzone_clipboard
                    ORDER BY id DESC
                    LIMIT 40
                """)
                rows = cur.fetchall()
            finally:
                conn.close()

            items = []
            for r in rows:
                items.append({
                    "id": r[0],
                    "timestamp": r[1],
                    "time_str": fromtimestamp_ar(r[1]).strftime("%d/%m %H:%M"),
                    "content_type": r[2], # "text" | "file"
                    "title": r[3],
                    "text_content": r[4],
                    "file_name": r[5],
                    "file_size": r[6],
                    "file_path": r[7],
                    "sender_device": r[8]
                })

            self._send_json({
                "status": "ok",
                "items": items
            })
            return

        # 19. DROPZONE DOWNLOAD FILE (streaming 64 KB)
        if path == "/api/v1/dropzone/download":
            if not self._check_api_token():
                return
            item_id = query.get("id", [""])[0]
            if not item_id:
                self._send_json({"error": "ID de archivo requerido"}, 400)
                return

            conn = db_connect()
            try:
                cur = conn.cursor()
                cur.execute("SELECT file_name, file_path FROM dropzone_clipboard WHERE id = ?", (item_id,))
                row = cur.fetchone()
            finally:
                conn.close()

            if not row or not row[1]:
                self._send_json({"error": "Archivo no encontrado en servidor"}, 404)
                return

            file_name, file_path = row
            base_real = os.path.realpath(DROPZONE_DIR)
            real_path = os.path.realpath(file_path)
            if not real_path.startswith(base_real + os.sep) or not os.path.isfile(real_path):
                self._send_json({"error": "Archivo no encontrado en servidor"}, 404)
                return

            try:
                st = os.stat(real_path)
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="{os.path.basename(file_name)}"')
                self.send_header("Content-Length", str(st.st_size))
                self._send_cors_headers()
                self.end_headers()
                with open(real_path, "rb") as f:
                    while chunk := f.read(65536):
                        self.wfile.write(chunk)
                return
            except Exception as e:
                print(f"[DropZone Download Error] id={item_id}: {e}", file=sys.stderr)
                return

        self._send_json({"error": "Endpoint not found"}, 404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/v1/auth/login":
            expected_pw = load_dashboard_password()
            if not expected_pw:
                self._send_json({"status": "ok", "authenticated": True})
                return
            client_ip = (self.headers.get("X-Real-IP") or self.client_address[0] or "unknown").strip()
            now_ts = time.time()
            with _login_attempts_lock:
                recent = [t for t in _login_attempts.get(client_ip, []) if now_ts - t < _LOGIN_WINDOW_S]
                if len(recent) >= _LOGIN_MAX_ATTEMPTS:
                    self._send_json({"status": "error", "error": "Demasiados intentos. Esperá unos minutos."}, 429)
                    return
                _login_attempts[client_ip] = recent
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self._send_json({"status": "error", "error": "Content-Length inválido"}, 400)
                return
            if length <= 0 or length > 2048:
                self._send_json({"status": "error", "error": "Solicitud inválida"}, 400)
                return
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                self._send_json({"status": "error", "error": "JSON inválido"}, 400)
                return
            provided_pw = str(body.get("password") or "")
            if not hmac.compare_digest(provided_pw, expected_pw):
                with _login_attempts_lock:
                    _login_attempts.setdefault(client_ip, []).append(now_ts)
                self._send_json({"status": "error", "error": "Contraseña incorrecta"}, 401)
                return
            exp_ts = int(now_ts) + _SESSION_TTL_S
            token = _sign_session(exp_ts)
            is_https = (self.headers.get("X-Forwarded-Proto") or "").lower() == "https"
            cookie = f"{_SESSION_COOKIE_NAME}={token}; Max-Age={_SESSION_TTL_S}; Path=/; HttpOnly; SameSite=Lax"
            if is_https:
                cookie += "; Secure"
            self._send_json(
                {"status": "ok", "authenticated": True, "expires_in_days": 90},
                200,
                extra_headers=[("Set-Cookie", cookie)],
            )
            return

        if path == "/api/v1/auth/logout":
            cookie = f"{_SESSION_COOKIE_NAME}=; Max-Age=0; Path=/; HttpOnly; SameSite=Lax"
            self._send_json({"status": "ok", "authenticated": False}, 200, extra_headers=[("Set-Cookie", cookie)])
            return

        if not self._check_dashboard_auth():
            return

        if path == "/api/v1/events" or path.startswith("/api/v1/events/"):
            return self._handle_event_radar("POST", parsed)

        if (path.startswith("/api/v1/actions/")
                or path.startswith("/api/v1/dropzone/")
                or path.startswith("/api/v1/pihole/")
                or path in ("/api/v1/maintenance", "/api/v1/docker/restart")):
            if not self._check_api_token():
                return

        # 0. ACTION: DOCKER RESTART (allowlist estricta de contenedores del homelab)
        if path == "/api/v1/docker/restart":
            ts_str = now_ar().strftime("%H:%M:%S")
            try:
                content_length = int(self.headers.get("Content-Length", 0))
            except ValueError:
                self._send_json({"status": "error", "message": "Content-Length inválido"}, 400)
                return
            if content_length > 4096:
                self._send_json({"status": "error", "message": "Cuerpo demasiado grande"}, 413)
                return
            body = {}
            if content_length > 0:
                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except Exception as exc:
                    print(f"[Action docker-restart JSON Error] {exc}", file=sys.stderr)
                    self._send_json({"status": "error", "message": "JSON inválido"}, 400)
                    return
            container = str(body.get("container", "")).strip()
            if not container or not CONTAINER_NAME_RE.match(container):
                self._send_json({"status": "error", "message": "Nombre de contenedor inválido"}, 400)
                return
            if container not in ALLOWED_RESTART_CONTAINERS:
                self._send_json({"status": "error", "message": f"Contenedor '{container}' fuera de la allowlist permitida"}, 403)
                return
            try:
                res = subprocess.run(["docker", "restart", container], capture_output=True, text=True, timeout=20)
                if res.returncode != 0:
                    err = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
                    print(f"[Action docker-restart Error] {container} exit {res.returncode}: {err}", file=sys.stderr)
                    self._send_json({"status": "error", "action": "docker_restart", "container": container, "message": err, "returncode": res.returncode, "timestamp": ts_str}, 500)
                    return
                _ttl_cache_invalidate("docker_containers", "docker_storage")
                self._send_json({
                    "status": "ok",
                    "action": "docker_restart",
                    "container": container,
                    "output": res.stdout.strip() or f"Contenedor {container} reiniciado.",
                    "timestamp": ts_str
                })
                return
            except Exception as e:
                print(f"[Action docker-restart Error] {container}: {e}", file=sys.stderr)
                self._send_json({"status": "error", "action": "docker_restart", "container": container, "message": str(e)}, 500)
                return

        # 1. ACTION: DOCKER PRUNE
        if path == "/api/v1/actions/docker-prune":
            try:
                res = subprocess.run(["docker", "system", "prune", "-f"], capture_output=True, text=True, timeout=30)
                ts_str = now_ar().strftime("%H:%M:%S")
                if res.returncode != 0:
                    err = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
                    print(f"[Action docker-prune Error] exit {res.returncode}: {err}", file=sys.stderr)
                    self._send_json({"status": "error", "action": "docker_prune", "message": err, "returncode": res.returncode, "timestamp": ts_str}, 500)
                    return
                _action_last_runs["docker_prune"] = now_ar().strftime("%d/%m %H:%M")
                _ttl_cache_invalidate("docker_storage", "docker_containers")
                self._send_json({
                    "status": "ok",
                    "action": "docker_prune",
                    "output": res.stdout.strip() or "Imágenes huérfanas liberadas con éxito.",
                    "timestamp": ts_str
                })
                return
            except Exception as e:
                print(f"[Action docker-prune Error] {e}", file=sys.stderr)
                self._send_json({"status": "error", "action": "docker_prune", "message": str(e)}, 500)
                return

        # 1b. ACTION: SQLITE VACUUM
        if path == "/api/v1/actions/sqlite-vacuum":
            conn = None
            try:
                t0 = time.time()
                conn = db_connect()
                conn.execute("VACUUM")
                dur = round((time.time() - t0) * 1000.0, 1)
                _action_last_runs["sqlite_vacuum"] = now_ar().strftime("%d/%m %H:%M")
                self._send_json({
                    "status": "ok",
                    "action": "sqlite_vacuum",
                    "output": f"Base de datos SQLite optimizada y defragmentada en {dur}ms.",
                    "timestamp": now_ar().strftime("%H:%M:%S")
                })
                return
            except Exception as e:
                print(f"[Action sqlite-vacuum Error] {e}", file=sys.stderr)
                self._send_json({"status": "error", "action": "sqlite_vacuum", "message": str(e)}, 500)
                return
            finally:
                if conn is not None:
                    conn.close()

        # 1c. ACTION: RENEW SSL CERTIFICATES
        if path == "/api/v1/actions/renew-ssl":
            try:
                res = subprocess.run(["tailscale", "cert", "homelab.tailnet-example.ts.net"], capture_output=True, text=True, timeout=30)
                ts_str = now_ar().strftime("%H:%M:%S")
                if res.returncode != 0:
                    err = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
                    print(f"[Action renew-ssl Error] exit {res.returncode}: {err}", file=sys.stderr)
                    self._send_json({"status": "error", "action": "renew_ssl", "message": err, "returncode": res.returncode, "timestamp": ts_str}, 500)
                    return
                _action_last_runs["renew_ssl"] = now_ar().strftime("%d/%m %H:%M")
                out = res.stdout.strip() or "Certificados TLS renovados."
                self._send_json({
                    "status": "ok",
                    "action": "renew_ssl",
                    "output": out,
                    "timestamp": ts_str
                })
                return
            except Exception as e:
                print(f"[Action renew-ssl Error] {e}", file=sys.stderr)
                self._send_json({"status": "error", "action": "renew_ssl", "message": str(e)}, 500)
                return

        # 1d. ACTION: TRIGGER REAL SPEEDTEST
        if path == "/api/v1/actions/speedtest":
            try:
                st_res = run_zero_pip_speedtest(source="manual")
                code = 200 if st_res.get("status") != "error" else 502
                self._send_json({
                    "status": st_res.get("status", "ok"),
                    "action": "speedtest",
                    "result": st_res,
                    "timestamp": now_ar().strftime("%H:%M:%S")
                }, code)
                return
            except Exception as e:
                print(f"[Action speedtest Error] {e}", file=sys.stderr)
                self._send_json({"status": "error", "action": "speedtest", "message": str(e)}, 500)
                return

        # 1e. ACTION: GFS BACKUP PURGE
        if path == "/api/v1/actions/gfs-purge":
            try:
                res_gfs = apply_gfs_retention_policy(force=True)
                if res_gfs.get("error"):
                    self._send_json({"status": "error", "action": "gfs_purge", "message": res_gfs["error"]}, 500)
                    return
                _ttl_cache_invalidate("backups_list")
                msg = f"Retención GFS aplicada: {res_gfs.get('kept', 0)} snapshots conservados, {res_gfs.get('deleted', 0)} obsoletos eliminados."
                self._send_json({
                    "status": "ok",
                    "action": "gfs_purge",
                    "output": msg,
                    "result": res_gfs,
                    "timestamp": now_ar().strftime("%H:%M:%S")
                })
                return
            except Exception as e:
                print(f"[Action gfs-purge Error] {e}", file=sys.stderr)
                self._send_json({"status": "error", "action": "gfs_purge", "message": str(e)}, 500)
                return

        # 1f. ACTION: MORNING BRIEFING
        if path == "/api/v1/actions/morning-briefing":
            try:
                res_brief = generate_and_dispatch_morning_briefing(force=True)
                self._send_json({
                    "status": "ok",
                    "action": "morning_briefing",
                    "output": res_brief.get("briefing", "") if res_brief else "Resumen ya en ejecución.",
                    "timestamp": now_ar().strftime("%H:%M:%S")
                })
                return
            except Exception as e:
                print(f"[Action morning-briefing Error] {e}", file=sys.stderr)
                self._send_json({"status": "error", "action": "morning_briefing", "message": str(e)}, 500)
                return

        # 1g. DROPZONE: SEND TEXT CLIPBOARD
        if path == "/api/v1/dropzone/text":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
            except ValueError:
                self._send_json({"status": "error", "message": "Content-Length inválido"}, 400)
                return
            if content_length > DROPZONE_MAX_BYTES:
                self._send_json({"status": "error", "message": "Contenido excede el límite máximo de 25 MB"}, 413)
                return
            body = {}
            if content_length > 0:
                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except Exception as exc:
                    print(f"[DropZone Text JSON Error] {exc}", file=sys.stderr)
                    self._send_json({"status": "error", "message": "JSON inválido"}, 400)
                    return

            text = body.get("text", "").strip()
            sender = body.get("sender", "Dispositivo").strip()
            if not text:
                self._send_json({"status": "error", "message": "Texto vacío"}, 400)
                return

            now = int(time.time())
            title = text[:40] + ("..." if len(text) > 40 else "")

            conn = db_connect()
            try:
                cur = conn.cursor()
                cur.execute("""
                    INSERT INTO dropzone_clipboard (timestamp, content_type, title, text_content, file_name, file_size, file_path, sender_device)
                    VALUES (?, 'text', ?, ?, '', 0, '', ?)
                """, (now, title, text, sender))
                new_id = cur.lastrowid
                conn.commit()
            finally:
                conn.close()

            self._send_json({
                "status": "ok",
                "id": new_id,
                "message": "Texto sincronizado en portapapeles compartido"
            })
            return

        # 1h. DROPZONE: UPLOAD FILE (Base64 payload con tope 25 MB)
        if path == "/api/v1/dropzone/upload":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
            except ValueError:
                self._send_json({"status": "error", "message": "Content-Length inválido"}, 400)
                return
            if content_length > DROPZONE_MAX_BYTES:
                self._send_json({"status": "error", "message": "Archivo excede el límite máximo de 25 MB"}, 413)
                return
            body = {}
            if content_length > 0:
                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except Exception as exc:
                    print(f"[DropZone Upload JSON Error] {exc}", file=sys.stderr)
                    self._send_json({"status": "error", "message": "JSON inválido"}, 400)
                    return

            filename = body.get("filename", "archivo").strip()
            safe_filename = re.sub(r'[^a-zA-Z0-9_\.-]', '_', os.path.basename(filename))
            b64_content = body.get("content_base64", "")
            sender = body.get("sender", "Dispositivo").strip()

            if not b64_content or not safe_filename:
                self._send_json({"status": "error", "message": "Archivo o contenido inválido"}, 400)
                return

            try:
                raw_bytes = base64.b64decode(b64_content)
                if len(raw_bytes) > DROPZONE_MAX_BYTES:
                    self._send_json({"status": "error", "message": "Archivo excede el límite máximo de 25 MB"}, 413)
                    return
                now = int(time.time())
                save_name = f"{now}_{safe_filename}"
                save_path = os.path.join(DROPZONE_DIR, save_name)

                with open(save_path, "wb") as f:
                    f.write(raw_bytes)

                file_size = len(raw_bytes)
                conn = db_connect()
                try:
                    cur = conn.cursor()
                    cur.execute("""
                        INSERT INTO dropzone_clipboard (timestamp, content_type, title, text_content, file_name, file_size, file_path, sender_device)
                        VALUES (?, 'file', ?, '', ?, ?, ?, ?)
                    """, (now, safe_filename, safe_filename, file_size, save_path, sender))
                    new_id = cur.lastrowid
                    conn.commit()
                finally:
                    conn.close()

                self._send_json({
                    "status": "ok",
                    "id": new_id,
                    "filename": safe_filename,
                    "size": file_size,
                    "message": f"Archivo {safe_filename} recibido exitosamente ({round(file_size/1024, 1)} KB)"
                })
                return
            except Exception as e:
                print(f"[DropZone Upload Error] {e}", file=sys.stderr)
                self._send_json({"status": "error", "message": str(e)}, 500)
                return

        # 1i. DROPZONE: DELETE ITEM
        if path == "/api/v1/dropzone/delete":
            content_length = int(self.headers.get("Content-Length", 0))
            body = {}
            if content_length > 0:
                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except Exception as exc:
                    print(f"[DropZone Delete JSON Error] {exc}", file=sys.stderr)
                    self._send_json({"status": "error", "message": "JSON inválido"}, 400)
                    return

            item_id = body.get("id")
            if not item_id:
                self._send_json({"status": "error", "message": "ID requerido"}, 400)
                return

            conn = db_connect()
            try:
                cur = conn.cursor()
                cur.execute("SELECT file_path FROM dropzone_clipboard WHERE id = ?", (item_id,))
                row = cur.fetchone()
                if row and row[0] and os.path.exists(row[0]):
                    try:
                        os.remove(row[0])
                    except Exception as exc:
                        print(f"[DropZone Delete File Error] {row[0]}: {exc}", file=sys.stderr)
                cur.execute("DELETE FROM dropzone_clipboard WHERE id = ?", (item_id,))
                conn.commit()
            finally:
                conn.close()

            self._send_json({"status": "ok", "message": "Elemento eliminado"})
            return

        # 2. ACTION: FLUSH DNS (Systemd-resolved)
        if path == "/api/v1/actions/flush-dns":
            ts_str = now_ar().strftime("%H:%M:%S")
            try:
                res = subprocess.run(["resolvectl", "flush-caches"], capture_output=True, text=True, timeout=5)
                if res.returncode != 0:
                    err = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
                    print(f"[Action flush-dns Error] exit {res.returncode}: {err}", file=sys.stderr)
                    self._send_json({"status": "error", "action": "flush_dns", "message": err, "returncode": res.returncode, "timestamp": ts_str}, 500)
                    return
                _action_last_runs["flush_dns"] = now_ar().strftime("%d/%m %H:%M")
                self._send_json({
                    "status": "ok",
                    "action": "flush_dns",
                    "output": "Caché DNS del sistema purgada.",
                    "timestamp": ts_str
                })
                return
            except Exception as exc:
                print(f"[Action flush-dns Error] {exc}", file=sys.stderr)
                self._send_json({
                    "status": "error",
                    "action": "flush_dns",
                    "message": str(exc),
                    "timestamp": ts_str
                }, 500)
                return

        # 3. ACTION: MANUAL BACKUP
        if path == "/api/v1/actions/backup":
            ts_str = now_ar().strftime("%H:%M:%S")
            try:
                res = subprocess.run(["/home/santino/infra/scripts/backup.sh"], capture_output=True, text=True, timeout=60)
                if res.returncode != 0:
                    err = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
                    print(f"[Action backup Error] exit {res.returncode}: {err}", file=sys.stderr)
                    self._send_json({"status": "error", "action": "backup", "message": err, "returncode": res.returncode, "timestamp": ts_str}, 500)
                    return
                _ttl_cache_invalidate("backups_list")
                self._send_json({
                    "status": "ok",
                    "action": "backup",
                    "output": res.stdout.strip(),
                    "timestamp": ts_str
                })
                return
            except Exception as e:
                print(f"[Action backup Error] {e}", file=sys.stderr)
                self._send_json({"status": "error", "action": "backup", "message": str(e)}, 500)
                return

        # 5. TOGGLE MAINTENANCE
        if path == "/api/v1/maintenance":
            try:
                if os.path.exists(MAINTENANCE_FLAG):
                    os.remove(MAINTENANCE_FLAG)
                    active = False
                else:
                    with open(MAINTENANCE_FLAG, "w") as f:
                        f.write(f"Maintenance enabled at {now_ar().isoformat()}\n")
                    active = True
                self._send_json({"status": "ok", "active": active})
                return
            except Exception as e:
                print(f"[Action maintenance Error] {e}", file=sys.stderr)
                self._send_json({"status": "error", "message": str(e)}, 500)
                return

        # 6. ACTION: PI-HOLE PAUSE
        if path == "/api/v1/pihole/pause":
            ts_str = now_ar().strftime("%H:%M:%S")
            try:
                res = subprocess.run(["pihole", "disable", "5m"], capture_output=True, text=True, timeout=5)
                if res.returncode != 0:
                    err = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
                    print(f"[Action pihole/pause Error] exit {res.returncode}: {err}", file=sys.stderr)
                    self._send_json({"status": "error", "action": "pause", "message": err, "returncode": res.returncode, "timestamp": ts_str}, 500)
                    return
                _ttl_cache_invalidate("pihole")
                self._send_json({
                    "status": "ok",
                    "action": "pause",
                    "duration": 300,
                    "output": res.stdout.strip(),
                    "timestamp": ts_str
                })
                return
            except Exception as e:
                print(f"[Action pihole/pause Error] {e}", file=sys.stderr)
                self._send_json({"status": "error", "action": "pause", "message": str(e)}, 500)
                return

        # 7. ACTION: PI-HOLE RESUME
        if path == "/api/v1/pihole/resume":
            ts_str = now_ar().strftime("%H:%M:%S")
            try:
                res = subprocess.run(["pihole", "enable"], capture_output=True, text=True, timeout=5)
                if res.returncode != 0:
                    err = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
                    print(f"[Action pihole/resume Error] exit {res.returncode}: {err}", file=sys.stderr)
                    self._send_json({"status": "error", "action": "resume", "message": err, "returncode": res.returncode, "timestamp": ts_str}, 500)
                    return
                _ttl_cache_invalidate("pihole")
                self._send_json({
                    "status": "ok",
                    "action": "resume",
                    "output": res.stdout.strip(),
                    "timestamp": ts_str
                })
                return
            except Exception as e:
                print(f"[Action pihole/resume Error] {e}", file=sys.stderr)
                self._send_json({"status": "error", "action": "resume", "message": str(e)}, 500)
                return

        # 8. AGENT: RUN SCRAPER NOW (Non-blocking background thread)
        if path == "/api/v1/agent/run":
            content_length = int(self.headers.get("Content-Length", 0))
            body = {}
            if content_length > 0:
                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except Exception:
                    pass
            target_id = body.get("target_id")

            global _agent_is_scanning, _agent_last_result
            with _agent_scan_lock:
                if _agent_is_scanning:
                    self._send_json({
                        "status": "already_running",
                        "message": "El rastreo de portales ya está en ejecución...",
                        "scanning": True
                    })
                    return
                _agent_is_scanning = True
                _agent_last_result = {
                    "status": "running",
                    "new_findings": 0,
                    "timestamp": int(time.time()),
                    "message": "Rastreando portales de empleo..."
                }

            def bg_scraper_task():
                global _agent_is_scanning, _agent_last_result
                try:
                    res = run_agent_job_scraper(target_id=target_id, force=True)
                    with _agent_scan_lock:
                        _agent_last_result = res
                except Exception as e:
                    print(f"[Agent Scraper Background Error]: {e}", file=sys.stderr)
                    with _agent_scan_lock:
                        _agent_last_result = {
                            "status": "error",
                            "message": str(e),
                            "new_findings": 0,
                            "timestamp": int(time.time())
                        }
                finally:
                    with _agent_scan_lock:
                        _agent_is_scanning = False

            t = threading.Thread(target=bg_scraper_task, daemon=True)
            t.start()

            self._send_json({
                "status": "started",
                "message": "Rastreo autónomo iniciado en segundo plano",
                "scanning": True
            })
            return

        # 9. AGENT: MARK FINDING READ
        if path == "/api/v1/agent/mark-read":
            content_length = int(self.headers.get("Content-Length", 0))
            body = {}
            if content_length > 0:
                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except Exception:
                    pass
            
            conn = sqlite3.connect(DB_PATH)
            cur = conn.cursor()
            if body.get("all"):
                cur.execute("UPDATE agent_findings SET is_read = 1 WHERE is_read = 0")
            elif "id" in body:
                cur.execute("UPDATE agent_findings SET is_read = 1 WHERE id = ?", (body["id"],))
            conn.commit()
            conn.close()
            self._send_json({"status": "ok"})
            return

        # 10. AGENT: ARCHIVE FINDING
        if path == "/api/v1/agent/archive":
            content_length = int(self.headers.get("Content-Length", 0))
            body = {}
            if content_length > 0:
                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except Exception:
                    pass
            
            if "id" in body:
                conn = sqlite3.connect(DB_PATH)
                cur = conn.cursor()
                cur.execute("UPDATE agent_findings SET is_archived = 1 WHERE id = ?", (body["id"],))
                conn.commit()
                conn.close()
            self._send_json({"status": "ok"})
            return

        # 11. AGENT: ADD TARGET
        if path == "/api/v1/agent/verify":
            if _verify_state["running"]:
                self._send_json({"status": "busy", "running": True})
                return
            threading.Thread(target=verify_findings_with_pc, kwargs={"force": True}, daemon=True).start()
            self._send_json({"status": "started", "running": True})
            return

        if path == "/api/v1/agent/top-companies/scan":
            if _top_scan_state["scanning"]:
                self._send_json({"status": "busy", "scanning": True})
                return
            threading.Thread(target=scan_top_companies, daemon=True).start()
            self._send_json({"status": "started", "scanning": True})
            return

        if path == "/api/v1/agent/targets":
            content_length = int(self.headers.get("Content-Length", 0))
            body = {}
            if content_length > 0:
                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except Exception:
                    pass
            
            name = body.get("name", "").strip()
            url = body.get("url", "").strip()
            category = body.get("category", "Pasantías / IT").strip()
            criteria = body.get("criteria", "Buscar pasantías, trainee o empleos part-time en tecnología.").strip()
            interval_hours = int(body.get("interval_hours", 6))

            if not name or not url:
                self._send_json({"status": "error", "message": "Nombre y URL son obligatorios"}, 400)
                return

            conn = sqlite3.connect(DB_PATH)
            cur = conn.cursor()
            cur.execute("""
                INSERT INTO agent_targets (name, url, category, criteria, interval_hours, last_checked, active)
                VALUES (?, ?, ?, ?, ?, 0, 1)
            """, (name, url, category, criteria, interval_hours))
            new_id = cur.lastrowid
            conn.commit()
            conn.close()

            self._send_json({"status": "ok", "id": new_id})
            return

        # 12. AGENT: TOGGLE TARGET ACTIVE
        if path == "/api/v1/agent/targets/toggle":
            content_length = int(self.headers.get("Content-Length", 0))
            body = {}
            if content_length > 0:
                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except Exception:
                    pass
            
            t_id = body.get("id")
            if t_id is not None:
                conn = sqlite3.connect(DB_PATH)
                cur = conn.cursor()
                cur.execute("UPDATE agent_targets SET active = CASE WHEN active = 1 THEN 0 ELSE 1 END WHERE id = ?", (t_id,))
                conn.commit()
                conn.close()
            self._send_json({"status": "ok"})
            return

        # 13. AGENT: MARK FINDING AS APPLIED (POSTULADO)
        if path == "/api/v1/agent/apply":
            content_length = int(self.headers.get("Content-Length", 0))
            body = {}
            if content_length > 0:
                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except Exception:
                    pass
            
            f_id = body.get("id")
            if f_id is not None:
                conn = sqlite3.connect(DB_PATH)
                cur = conn.cursor()
                cur.execute("UPDATE agent_findings SET is_applied = 1, is_read = 1, is_rejected = 0 WHERE id = ?", (f_id,))
                conn.commit()
                conn.close()
            self._send_json({"status": "ok"})
            return

        # 14. AGENT: UNMARK APPLIED
        if path == "/api/v1/agent/unapply":
            content_length = int(self.headers.get("Content-Length", 0))
            body = {}
            if content_length > 0:
                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except Exception:
                    pass
            
            f_id = body.get("id")
            if f_id is not None:
                conn = sqlite3.connect(DB_PATH)
                cur = conn.cursor()
                cur.execute("UPDATE agent_findings SET is_applied = 0, is_rejected = 0 WHERE id = ?", (f_id,))
                conn.commit()
                conn.close()
            self._send_json({"status": "ok"})
            return

        # 15. AGENT: MARK AS REJECTED (ME RECHAZARON)
        if path == "/api/v1/agent/reject":
            content_length = int(self.headers.get("Content-Length", 0))
            body = {}
            if content_length > 0:
                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except Exception:
                    pass
            
            f_id = body.get("id")
            if f_id is not None:
                conn = sqlite3.connect(DB_PATH)
                cur = conn.cursor()
                cur.execute("UPDATE agent_findings SET is_rejected = 1, is_applied = 1, is_read = 1 WHERE id = ?", (f_id,))
                conn.commit()
                conn.close()
            self._send_json({"status": "ok"})
            return

        # 16. AGENT: UNMARK REJECTED
        if path == "/api/v1/agent/unreject":
            content_length = int(self.headers.get("Content-Length", 0))
            body = {}
            if content_length > 0:
                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except Exception:
                    pass
            
            f_id = body.get("id")
            if f_id is not None:
                conn = sqlite3.connect(DB_PATH)
                cur = conn.cursor()
                cur.execute("UPDATE agent_findings SET is_rejected = 0 WHERE id = ?", (f_id,))
                conn.commit()
                conn.close()
            self._send_json({"status": "ok"})
            return

        # 17. AGENT: DISCARD FINDING
        if path == "/api/v1/agent/discard":
            content_length = int(self.headers.get("Content-Length", 0))
            body = {}
            if content_length > 0:
                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except Exception:
                    pass
            
            f_id = body.get("id")
            if f_id is not None:
                conn = sqlite3.connect(DB_PATH)
                cur = conn.cursor()
                cur.execute("UPDATE agent_findings SET is_archived = 1 WHERE id = ?", (f_id,))
                conn.commit()
                conn.close()
            self._send_json({"status": "ok"})
            return

        # 18. AGENT: GENERATE HARVARD CV / COVER LETTER
        if path == "/api/v1/agent/generate-doc":
            content_length = int(self.headers.get("Content-Length", 0))
            body = {}
            if content_length > 0:
                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except Exception:
                    pass

            f_id = body.get("finding_id")
            doc_type = body.get("doc_type", "cv").lower()
            lang = body.get("language", "auto")

            if not f_id:
                self._send_json({"status": "error", "message": "El campo 'finding_id' es obligatorio"}, 400)
                return

            conn = sqlite3.connect(DB_PATH)
            cur = conn.cursor()
            cur.execute("SELECT id, title, company, modality, summary, link FROM agent_findings WHERE id = ?", (f_id,))
            row = cur.fetchone()
            if not row:
                conn.close()
                self._send_json({"status": "error", "message": "Vacante no encontrada"}, 404)
                return

            finding = {
                "id": row[0],
                "title": row[1],
                "company": row[2],
                "modality": row[3],
                "summary": row[4],
                "link": row[5]
            }

            doc_res = generate_document_hybrid(finding, doc_type=doc_type, language=lang)
            if doc_res.get("status") == "ok":
                html = doc_res.get("html", "")
                pdf_b64 = doc_res.get("pdf_base64", "")
                detected_lang = doc_res.get("language", "es")
                if doc_type == "cv":
                    cur.execute("UPDATE agent_findings SET generated_cv = ?, generated_cv_pdf = ?, language = ? WHERE id = ?", (html, pdf_b64, detected_lang, f_id))
                else:
                    cur.execute("UPDATE agent_findings SET generated_cover_letter = ?, generated_cover_letter_pdf = ?, language = ? WHERE id = ?", (html, pdf_b64, detected_lang, f_id))
                conn.commit()

            conn.close()
            self._send_json(doc_res)
            return

        # 18B. AGENT: SAVE EDITED DOCUMENT & RE-RENDER PDF
        if path == "/api/v1/agent/save-doc":
            content_length = int(self.headers.get("Content-Length", 0))
            body = {}
            if content_length > 0:
                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except Exception:
                    pass

            f_id = body.get("finding_id")
            doc_type = body.get("doc_type", "cover_letter").lower()
            edited_html = body.get("html", "").strip()

            if not f_id or not edited_html:
                self._send_json({"status": "error", "message": "'finding_id' y 'html' son obligatorios"}, 400)
                return

            # Si PC Bridge está online, renderizar nuevo PDF con Edge Headless
            pdf_b64 = ""
            bridge_url = check_pc_bridge_online()
            if bridge_url:
                try:
                    payload = json.dumps({"html": edited_html}).encode("utf-8")
                    req = urllib.request.Request(f"{bridge_url}/api/v1/render-pdf", data=payload, headers={"Content-Type": "application/json"})
                    with urllib.request.urlopen(req, timeout=15) as resp:
                        r_data = json.loads(resp.read().decode("utf-8"))
                        if r_data.get("status") == "ok":
                            pdf_b64 = r_data.get("pdf_base64", "")
                except Exception as e:
                    print(f"[SaveDoc] Error renderizando PDF en bridge: {e}", file=sys.stderr)

            conn = sqlite3.connect(DB_PATH)
            cur = conn.cursor()
            if doc_type == "cv":
                if pdf_b64:
                    cur.execute("UPDATE agent_findings SET generated_cv = ?, generated_cv_pdf = ? WHERE id = ?", (edited_html, pdf_b64, f_id))
                else:
                    cur.execute("UPDATE agent_findings SET generated_cv = ? WHERE id = ?", (edited_html, f_id))
            else:
                if pdf_b64:
                    cur.execute("UPDATE agent_findings SET generated_cover_letter = ?, generated_cover_letter_pdf = ? WHERE id = ?", (edited_html, pdf_b64, f_id))
                else:
                    cur.execute("UPDATE agent_findings SET generated_cover_letter = ? WHERE id = ?", (edited_html, f_id))
            conn.commit()
            conn.close()

            self._send_json({
                "status": "ok",
                "finding_id": f_id,
                "doc_type": doc_type,
                "html": edited_html,
                "has_pdf": bool(pdf_b64),
                "pdf_base64": pdf_b64,
                "message": "Documento editado y PDF actualizado con éxito"
            })
            return

        # 19. AGENT: EVALUATE MATCH SCORE FOR A SPECIFIC FINDING
        if path == "/api/v1/agent/evaluate-match":
            content_length = int(self.headers.get("Content-Length", 0))
            body = {}
            if content_length > 0:
                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except Exception:
                    pass

            f_id = body.get("finding_id")
            if not f_id:
                self._send_json({"status": "error", "message": "El campo 'finding_id' es obligatorio"}, 400)
                return

            conn = sqlite3.connect(DB_PATH)
            cur = conn.cursor()
            cur.execute("SELECT id, title, company, modality, summary, link FROM agent_findings WHERE id = ?", (f_id,))
            row = cur.fetchone()
            if not row:
                conn.close()
                self._send_json({"status": "error", "message": "Vacante no encontrada"}, 404)
                return

            job_data = {
                "title": row[1],
                "company": row[2],
                "modality": row[3],
                "summary": row[4],
                "link": row[5]
            }

            # Check if PC bridge can evaluate
            bridge_url = check_pc_bridge_online()
            if bridge_url:
                try:
                    p_body = json.dumps({"job": job_data}).encode("utf-8")
                    req = urllib.request.Request(f"{bridge_url}/api/v1/evaluate-match", data=p_body, headers={"Content-Type": "application/json"})
                    with urllib.request.urlopen(req, timeout=45) as resp:
                        b_res = json.loads(resp.read().decode())
                        if b_res.get("status") == "ok":
                            ev = b_res.get("evaluation", {})
                            m_score = int(ev.get("match_score", 80))
                            m_reason = sanitize_utf8_accents(ev.get("match_reason", ""))
                            m_skills = ev.get("missing_skills", [])
                            m_lang = ev.get("language", "es")
                            cur.execute("UPDATE agent_findings SET match_score = ?, match_reason = ?, missing_skills = ?, language = ? WHERE id = ?", (m_score, m_reason, json.dumps(m_skills), m_lang, f_id))
                            conn.commit()
                            conn.close()
                            self._send_json({"status": "ok", "evaluation": ev, "model": "Gemini 3.8 Flash (High) [PC Bridge]"})
                            return
                except Exception:
                    pass

            # Fallback evaluation
            profile = load_santino_profile()
            eval_prompt = f"""Actua como un reclutador tecnico senior de IT.
Evalua con precision la afinidad (Match Score de 0 a 100) entre la siguiente oferta y el perfil real de Santino Hickethier.

PERFIL CANDIDATO:
{json.dumps(profile, ensure_ascii=False, indent=2)}

OFERTA:
Titulo: {job_data['title']}
Empresa: {job_data['company']}
Modalidad: {job_data['modality']}
Resumen: {job_data['summary']}

Responde estrictamente con un JSON valido:
{{
  "match_score": 90,
  "match_reason": "Explicacion concisa en 1 frase de fortalezas o adecuacion.",
  "missing_skills": ["skill1", "skill2"],
  "language": "es"
}}"""

            ai_res = execute_hybrid_ai(eval_prompt, purpose=f"Eval Match: {job_data['company']}", temperature=0.1, max_tokens=300)
            if ai_res.get("status") == "ok":
                raw = ai_res.get("text", "").replace("```json", "").replace("```", "").strip()
                try:
                    ev = json.loads(raw)
                    m_score = int(ev.get("match_score", 75))
                    m_reason = sanitize_utf8_accents(ev.get("match_reason", ""))
                    m_skills = ev.get("missing_skills", [])
                    m_lang = ev.get("language", "es")

                    cur.execute("""
                        UPDATE agent_findings
                        SET match_score = ?, match_reason = ?, missing_skills = ?, language = ?
                        WHERE id = ?
                    """, (m_score, m_reason, json.dumps(m_skills), m_lang, f_id))
                    conn.commit()
                    conn.close()
                    self._send_json({"status": "ok", "evaluation": ev, "model": ai_res.get("model")})
                    return
                except Exception as pe:
                    conn.close()
                    self._send_json({"status": "error", "message": f"Parse error: {pe}"}, 500)
                    return
            conn.close()
            self._send_json({"status": "error", "message": ai_res.get("message")}, 502)
            return

        # 20. AGENT: BATCH EVALUATE ALL UNSCORED FINDINGS
        if path == "/api/v1/agent/evaluate-all-unscored":
            def _eval_unscored_worker():
                conn = sqlite3.connect(DB_PATH)
                cur = conn.cursor()
                cur.execute("SELECT id, title, company, modality, summary, link FROM agent_findings WHERE match_score IS NULL OR match_score = 0")
                unscored = cur.fetchall()
                conn.close()

                bridge_url = None  # lote en segundo plano: API de Gemini, nunca agy
                profile = load_santino_profile()

                for row in unscored:
                    f_id, f_title, f_company, f_modality, f_summary, f_link = row
                    job_data = {
                        "title": f_title,
                        "company": f_company,
                        "modality": f_modality,
                        "summary": f_summary,
                        "link": f_link
                    }
                    scored = False
                    if bridge_url:
                        try:
                            p_body = json.dumps({"job": job_data}).encode("utf-8")
                            req = urllib.request.Request(f"{bridge_url}/api/v1/evaluate-match", data=p_body, headers={"Content-Type": "application/json"})
                            with urllib.request.urlopen(req, timeout=45) as resp:
                                b_res = json.loads(resp.read().decode())
                                if b_res.get("status") == "ok":
                                    ev = b_res.get("evaluation", {})
                                    m_score = int(ev.get("match_score", 80))
                                    m_reason = sanitize_utf8_accents(ev.get("match_reason", ""))
                                    m_skills = ev.get("missing_skills", [])
                                    m_lang = ev.get("language", "es")
                                    conn2 = sqlite3.connect(DB_PATH)
                                    cur2 = conn2.cursor()
                                    cur2.execute("UPDATE agent_findings SET match_score = ?, match_reason = ?, missing_skills = ?, language = ? WHERE id = ?", (m_score, m_reason, json.dumps(m_skills), m_lang, f_id))
                                    conn2.commit()
                                    conn2.close()
                                    scored = True
                        except Exception:
                            pass
                    
                    if not scored:
                        eval_prompt = f"""Actua como un reclutador tecnico senior de IT.
Evalua con precision la afinidad (Match Score de 0 a 100) entre la siguiente oferta y el perfil real de Santino Hickethier.

PERFIL CANDIDATO:
{json.dumps(profile, ensure_ascii=False, indent=2)}

OFERTA:
Titulo: {job_data['title']}
Empresa: {job_data['company']}
Modalidad: {job_data['modality']}
Resumen: {job_data['summary']}

Responde estrictamente con un JSON valido:
{{
  "match_score": 90,
  "match_reason": "Explicacion concisa en 1 frase de fortalezas o adecuacion.",
  "missing_skills": ["skill1", "skill2"],
  "language": "es"
}}"""
                        ai_res = execute_hybrid_ai(eval_prompt, purpose=f"Batch Match: {f_company}", temperature=0.1, max_tokens=300)
                        if ai_res.get("status") == "ok":
                            raw = ai_res.get("text", "").replace("```json", "").replace("```", "").strip()
                            try:
                                ev = json.loads(raw)
                                m_score = int(ev.get("match_score", 75))
                                m_reason = sanitize_utf8_accents(ev.get("match_reason", ""))
                                m_skills = ev.get("missing_skills", [])
                                m_lang = ev.get("language", "es")
                                conn2 = sqlite3.connect(DB_PATH)
                                cur2 = conn2.cursor()
                                cur2.execute("UPDATE agent_findings SET match_score = ?, match_reason = ?, missing_skills = ?, language = ? WHERE id = ?", (m_score, m_reason, json.dumps(m_skills), m_lang, f_id))
                                conn2.commit()
                                conn2.close()
                            except Exception:
                                pass
                    time.sleep(1)

            threading.Thread(target=_eval_unscored_worker, daemon=True).start()
            self._send_json({"status": "started", "message": "Evaluacion de vacantes pendientes iniciada en segundo plano"})
            return

        # 20. AI: DIAGNOSTIC TEST CALL (REAL TIME TOKEN TRACKING VIA CLOUD ENGINE)
        if path == "/api/v1/ai/test":
            prompt = "Responde con 'OK: Telemetria IA en linea' y 1 frase sobre servidores homelab."
            ai_res = execute_hybrid_ai(prompt, purpose="Test Diagnóstico", temperature=0.2, max_tokens=100, mime="text/plain")
            if ai_res.get("status") == "ok":
                self._send_json({
                    "status": "ok",
                    "model": ai_res.get("model"),
                    "engine": ai_res.get("engine"),
                    "answer": ai_res.get("text", "").strip(),
                    "prompt_tokens": ai_res.get("prompt_tokens", 0),
                    "completion_tokens": ai_res.get("completion_tokens", 0),
                    "total_tokens": ai_res.get("total_tokens", 0),
                    "latency_ms": ai_res.get("latency_ms", 0)
                })
            else:
                self._send_json({"status": "error", "message": ai_res.get("message", "Error desconocido")}, 500)
            return

        self._send_json({"error": "Action endpoint not found"}, 404)

def main():
    print(f"[*] Initializing SQLite telemetry database at {DB_PATH}...")
    init_db()

    collector_thread = threading.Thread(target=telemetry_collector_loop, daemon=True)
    collector_thread.start()
    print("[*] Telemetry background collector started.")

    agent_thread = threading.Thread(target=agent_scheduler_loop, daemon=True)
    agent_thread.start()
    print("[*] Autonomous IT Agent scheduler loop started.")

    top_thread = threading.Thread(target=top_companies_loop, daemon=True)
    top_thread.start()
    print("[*] Top companies internship monitor started (cada 2 h).")

    verifier_thread = threading.Thread(target=offer_verifier_loop, daemon=True)
    verifier_thread.start()
    print("[*] Offer verifier started (cada 3 h, API de Gemini).")

    if EVENT_RADAR_ERROR is None and er_engine.default_context() is not None:
        try:
            er_engine.start_daemon()
            print("[*] Radar de eventos iniciado (primera pasada en 5-10 min, luego cada 6 h).")
        except Exception as exc:
            print("[radar-eventos] no arrancó el hilo: %s: %s" % (type(exc).__name__, exc), file=sys.stderr, flush=True)

    if not load_api_token():
        print("[Security Warning] HOMELAB_API_TOKEN no configurado: endpoints mutadores y descargas sin validacion de token.", file=sys.stderr, flush=True)
    if not _load_env_var("NTFY_TOPIC"):
        print("[Alert Warning] NTFY_TOPIC no configurado: notificaciones push via ntfy deshabilitadas.", file=sys.stderr, flush=True)

    bind_host = _load_env_var("API_BIND_HOST", "127.0.0.1")
    ThreadingHTTPServer.allow_reuse_address = True
    server = None
    for attempt in range(60):
        try:
            server = ThreadingHTTPServer((bind_host, PORT), HomelabAPIHandler)
            break
        except OSError as exc:
            # En @reboot Docker puede tardar en crear la interfaz homelab-net (EADDRNOTAVAIL=99).
            if getattr(exc, "errno", None) == 99 and attempt < 59:
                print(f"[Boot] Esperando interfaz {bind_host} ({attempt + 1}/60)...", file=sys.stderr, flush=True)
                time.sleep(3)
                continue
            raise
    server.daemon_threads = True

    def _warm_caches_bg():
        time.sleep(10)
        for key, ttl, fn in (
            ("ping_1111", 30, lambda: read_ping_ms("1.1.1.1")),
            ("docker_containers", 15, get_docker_containers),
            ("pihole", 30, get_pihole_live_stats),
            ("weather", 600, get_ha_weather),
            ("docker_storage", 120, get_docker_storage),
        ):
            try:
                _ttl_cache_call(key, ttl, fn)
            except Exception as exc:
                print(f"[Cache Warm Warning] {key}: {exc}", file=sys.stderr)

    threading.Thread(target=_warm_caches_bg, daemon=True).start()
    print(f"[*] Homelab Micro-API listening on http://{bind_host}:{PORT}...")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[!] Shutting down server.")
        server.server_close()

if __name__ == "__main__":
    main()
