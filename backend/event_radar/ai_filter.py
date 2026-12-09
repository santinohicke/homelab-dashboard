"""Filtro de relevancia Nivel 2 con Claude Code headless (`claude -p --model haiku`).

Evalúa uno por uno eventos nuevos (`events`) y pasantías nuevas (`agent_findings`).
- Eventos rechazados: `user_status = 'dismissed'` (recuperables en "Ver descartados").
- Pasantías rechazadas: `is_archived = 1` (no se borran ni vuelven a insertarse).
- Todos los descartes automáticos se registran en `~/infra/data/haiku_discards.jsonl`
  (JSONL auditable para revisar en 1 mes si hubo falsos positivos).

Solo stdlib, compatible con Python 3.10.
"""

import json
import os
import re
import shutil
import subprocess
import threading
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, Optional, Set

from . import timeutil

LOG_PREFIX = "[radar-eventos]"
IT_LOG_PREFIX = "[radar-it]"
DEFAULT_MODEL = "haiku"
PER_EVENT_TIMEOUT_S = 45
MAX_EVENTS_PER_PASS = 40
DEFAULT_DISCARDS_PATH = "/home/santino/infra/data/haiku_discards.jsonl"

_review_lock = threading.Lock()
_JSON_OBJ_RE = re.compile(r"\{[^{}]*\}", re.DOTALL)


def _find_claude_bin() -> Optional[str]:
    found = shutil.which("claude")
    if found:
        return found
    local_bin = os.path.expanduser("~/.local/bin/claude")
    if os.path.isfile(local_bin) and os.access(local_bin, os.X_OK):
        return local_bin
    return None


def _append_discard_log(
    path: Optional[str],
    *,
    ts: str,
    kind: str,
    item_id: int,
    title: str,
    context: str,
    url: str,
    reason: str,
    log: Callable[[str], None],
) -> None:
    target = path or os.environ.get("HAIKU_DISCARDS_PATH", DEFAULT_DISCARDS_PATH)
    if not target:
        return
    try:
        parent = os.path.dirname(target)
        if parent:
            os.makedirs(parent, exist_ok=True)
        record = {
            "ts": ts,
            "kind": kind,
            "id": int(item_id),
            "title": str(title or "").strip(),
            "context": str(context or "").strip(),
            "url": str(url or "").strip(),
            "reason": str(reason or "").strip(),
        }
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as exc:
        log(f"[haiku-log] no se pudo escribir {target}: {type(exc).__name__}: {exc}")


def _build_prompt(row: Any, source_names: str) -> str:
    title = (row["title"] or "").strip()
    desc = (row["description"] or "").strip()[:500]
    venue = (row["venue"] or "").strip()
    city = (row["city"] or "").strip()
    cat = (row["category"] or "").strip()
    start = (row["start_local"] or "").strip()
    return (
        "Sos el filtro estricto de un radar personal de eventos TECH presenciales en CABA/AMBA (Argentina) "
        "para un estudiante de ingeniería en sistemas / desarrollador IT.\n"
        "APROBA (approve: true) SOLO si el evento es genuinamente técnico o útil para carrera IT/ingeniería "
        "(programación, IA/ML, software, infraestructura, cloud, ciberseguridad, datos, hardware/robótica, "
        "hackatones, charlas/meetups tech reales, startups tecnológicas con foco producto/ingeniería) "
        "y ocurre presencialmente en Buenos Aires / CABA / AMBA.\n"
        "RECHAZA (approve: false) si es una fiesta, bar/after social sin foco técnico, café genérico, "
        "música/arte/yoga/espiritualidad, turismo, marketing genérico sin tech, evento sin relación con IT, "
        "o un evento claramente en otro país/ciudad (ej. Lima, Bogotá, CDMX, Madrid, Córdoba, Rosario).\n"
        "Respondé UNICAMENTE un JSON válido en una línea sin markdown: "
        "{\"approve\": true|false, \"reason\": \"motivo breve en español\"}\n\n"
        f"Título: {title}\n"
        f"Categoría: {cat}\n"
        f"Fecha: {start}\n"
        f"Lugar: {venue} | Ciudad: {city}\n"
        f"Fuentes: {source_names}\n"
        f"Descripción: {desc or '(sin descripción)'}\n"
    )


def _build_internship_prompt(row: Any) -> str:
    title = (row["title"] or "").strip()
    company = (row["company"] or "").strip()
    modality = (row["modality"] or "").strip()
    location = (row["location"] or "").strip()
    summary = (row["summary"] or "").strip()[:500]
    return (
        "Sos el filtro estricto de un radar personal de pasantías y puestos trainee/junior de CARRERA IT "
        "para un estudiante de Ingeniería en Sistemas / Informática.\n"
        "APROBA (approve: true) SOLO si el puesto corresponde a tecnología/sistemas/ingeniería informática: "
        "desarrollo de software, programación, sistemas, IT, infraestructura, cloud, DevOps, redes, "
        "soporte técnico IT, QA/testing, ciberseguridad, datos/BI/analytics técnico, IA/ML, embebidos/IoT "
        "o producto técnico.\n"
        "RECHAZA (approve: false) si el puesto es de otro rubro aunque sea en una empresa tech o grande: "
        "ventas, comercial, ejecutivos de cuentas, marketing, growth/social media/community manager, "
        "comunicación, RRHH/recruiting/people, administración, contabilidad, impuestos, finanzas/auditoría no-IT, "
        "legales, compras, supply chain, logística/operaciones/depósito, mantenimiento edilicio/obras/industrial "
        "no-IT, atención al cliente, call center o diseño gráfico puro.\n"
        "Respondé UNICAMENTE un JSON válido en una línea sin markdown: "
        "{\"approve\": true|false, \"reason\": \"motivo breve en español\"}\n\n"
        f"Puesto: {title}\n"
        f"Empresa: {company}\n"
        f"Modalidad: {modality}\n"
        f"Ubicación: {location}\n"
        f"Resumen: {summary or '(sin resumen)'}\n"
    )


def _parse_verdict(stdout: str) -> Optional[Dict[str, Any]]:
    text = (stdout or "").strip()
    if not text:
        return None
    for candidate in (text, *(_JSON_OBJ_RE.findall(text))):
        try:
            obj = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("approve"), bool):
            return {
                "approve": obj["approve"],
                "reason": str(obj.get("reason") or "").strip()[:180],
            }
    return None


def _default_runner(prompt: str, model: str = DEFAULT_MODEL, timeout_s: int = PER_EVENT_TIMEOUT_S):
    claude_bin = _find_claude_bin()
    if not claude_bin:
        return None, "binario claude no encontrado"
    env = dict(os.environ)
    local_dir = os.path.expanduser("~/.local/bin")
    if local_dir not in env.get("PATH", ""):
        env["PATH"] = local_dir + os.pathsep + env.get("PATH", "")
    cmd = [
        claude_bin, "-p",
        "--model", model,
        "--no-session-persistence",
        "--tools", "",
        "--",
        prompt,
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, env=env)
    except subprocess.TimeoutExpired:
        return None, f"timeout ({timeout_s}s)"
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"
    combined = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
    if "not logged in" in combined.lower() or "please run /login" in combined.lower():
        return "AUTH_REQUIRED", "claude no autenticado (correr /login)"
    if res.returncode != 0:
        return None, f"exit {res.returncode}: {combined[:160]}"
    return res.stdout, None


def review_new_events(
    conn,
    event_ids: Iterable[int],
    now: datetime,
    *,
    log: Callable[[str], None] = print,
    runner: Optional[Callable[..., Any]] = None,
    max_events: int = MAX_EVENTS_PER_PASS,
    discards_path: Optional[str] = None,
) -> Dict[str, int]:
    """Revisa uno por uno `event_ids` nuevos con Claude Haiku."""
    ids = [int(i) for i in event_ids if i is not None][:max_events]
    stats = {"checked": 0, "approved": 0, "dismissed": 0, "skipped": 0}
    if not ids:
        return stats
    if not _review_lock.acquire(blocking=False):
        log(f"{LOG_PREFIX} haiku omitido: otra revisión en curso")
        stats["skipped"] = len(ids)
        return stats

    run_fn = runner or _default_runner
    now_iso = timeutil.format_local(now)
    try:
        for idx, eid in enumerate(ids):
            row = conn.execute(
                "SELECT id, title, description, category, start_local, venue, city, primary_url, user_status "
                "FROM events WHERE id = ?",
                (eid,),
            ).fetchone()
            if row is None or row["user_status"] is not None:
                continue
            src_rows = conn.execute(
                "SELECT s.kind, s.name FROM event_links l "
                "LEFT JOIN event_sources s ON s.id = l.source_id WHERE l.event_id = ?",
                (eid,),
            ).fetchall()
            src_names = ", ".join(
                f"{r['kind']}:{r['name']}" for r in src_rows if r["name"]
            ) or "desconocida"

            out, err = run_fn(_build_prompt(row, src_names))
            if out == "AUTH_REQUIRED" or (err and "no encontrado" in err):
                log(f"{LOG_PREFIX} haiku omitido: {err}")
                stats["skipped"] += len(ids) - idx
                break
            if err:
                log(f"{LOG_PREFIX} haiku error en #{eid} \"{row['title']}\": {err}")
                stats["skipped"] += 1
                continue

            verdict = _parse_verdict(out)
            if verdict is None:
                log(f"{LOG_PREFIX} haiku respuesta ilegible en #{eid} \"{row['title']}\"")
                stats["skipped"] += 1
                continue

            stats["checked"] += 1
            if verdict["approve"]:
                stats["approved"] += 1
                log(f"{LOG_PREFIX} haiku aprobó #{eid} \"{row['title']}\": {verdict['reason']}")
            else:
                conn.execute(
                    "UPDATE events SET user_status = 'dismissed', user_status_at = ? "
                    "WHERE id = ? AND user_status IS NULL",
                    (now_iso, eid),
                )
                # Commit inmediato por fila para no retener write-lock de SQLite mientras corre claude.
                conn.commit()
                _append_discard_log(
                    discards_path,
                    ts=now_iso,
                    kind="event",
                    item_id=eid,
                    title=row["title"],
                    context=f"{row['venue'] or ''} | {row['city'] or ''} ({src_names})".strip(" |"),
                    url=row["primary_url"] or "",
                    reason=verdict["reason"],
                    log=log,
                )
                stats["dismissed"] += 1
                log(f"{LOG_PREFIX} haiku descartó #{eid} \"{row['title']}\": {verdict['reason']}")
    finally:
        _review_lock.release()
    return stats


def review_new_internships(
    conn,
    finding_ids: Iterable[int],
    now: Optional[datetime] = None,
    *,
    log: Callable[[str], None] = print,
    runner: Optional[Callable[..., Any]] = None,
    max_items: int = MAX_EVENTS_PER_PASS,
    discards_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Revisa uno por uno `finding_ids` nuevos de `agent_findings` con Claude Haiku.

    Las ofertas rechazadas se archivan (`is_archived = 1`, nunca se borran) y se
    registran en `haiku_discards.jsonl` para auditoría posterior.
    """
    ids = [int(i) for i in finding_ids if i is not None][:max_items]
    dismissed_ids: Set[int] = set()
    stats: Dict[str, Any] = {
        "checked": 0, "approved": 0, "dismissed": 0, "skipped": 0,
        "dismissed_ids": dismissed_ids,
    }
    if not ids:
        return stats
    if not _review_lock.acquire(blocking=False):
        log(f"{IT_LOG_PREFIX} haiku omitido: otra revisión en curso")
        stats["skipped"] = len(ids)
        return stats

    run_fn = runner or _default_runner
    now_iso = timeutil.format_local(now or timeutil.now_ar())
    prev_factory = conn.row_factory
    conn.row_factory = _dict_row_factory
    try:
        for idx, fid in enumerate(ids):
            row = conn.execute(
                "SELECT id, title, company, modality, summary, link, location, is_archived, is_applied, match_reason "
                "FROM agent_findings WHERE id = ?",
                (fid,),
            ).fetchone()
            if row is None or row["is_archived"] or row["is_applied"]:
                continue

            out, err = run_fn(_build_internship_prompt(row))
            if out == "AUTH_REQUIRED" or (err and "no encontrado" in err):
                log(f"{IT_LOG_PREFIX} haiku omitido: {err}")
                stats["skipped"] += len(ids) - idx
                break
            if err:
                log(f"{IT_LOG_PREFIX} haiku error en #{fid} \"{row['title']}\": {err}")
                stats["skipped"] += 1
                continue

            verdict = _parse_verdict(out)
            if verdict is None:
                log(f"{IT_LOG_PREFIX} haiku respuesta ilegible en #{fid} \"{row['title']}\"")
                stats["skipped"] += 1
                continue

            stats["checked"] += 1
            if verdict["approve"]:
                stats["approved"] += 1
                log(f"{IT_LOG_PREFIX} haiku aprobó #{fid} \"{row['title']}\" ({row['company']}): {verdict['reason']}")
            else:
                reason_tag = f"[Haiku descartado] {verdict['reason']}" if verdict["reason"] else "[Haiku descartado]"
                new_reason = row["match_reason"] or reason_tag
                conn.execute(
                    "UPDATE agent_findings SET is_archived = 1, match_reason = ? "
                    "WHERE id = ? AND is_archived = 0 AND is_applied = 0",
                    (new_reason, fid),
                )
                # Commit inmediato por fila para no retener write-lock de SQLite mientras corre claude.
                conn.commit()
                dismissed_ids.add(fid)
                _append_discard_log(
                    discards_path,
                    ts=now_iso,
                    kind="internship",
                    item_id=fid,
                    title=row["title"],
                    context=f"{row['company'] or ''} | {row['location'] or ''}".strip(" |"),
                    url=row["link"] or "",
                    reason=verdict["reason"],
                    log=log,
                )
                stats["dismissed"] += 1
                log(f"{IT_LOG_PREFIX} haiku descartó #{fid} \"{row['title']}\" ({row['company']}): {verdict['reason']}")
    finally:
        conn.row_factory = prev_factory
        _review_lock.release()
    return stats


def _dict_row_factory(cursor, row):
    return {col[0]: row[idx] for idx, col in enumerate(cursor.description)}
