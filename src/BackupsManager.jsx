import React, { useState, useCallback, useMemo } from "react";
import {
  Archive, Calendar, Download, RefreshCw, FileText, Check, Copy,
  Timer, Play, Bell, AlertTriangle, CheckCircle2
} from "lucide-react";
import {
  MetricTile, StatusBadge, ActionButton, EmptyState, ErrorState, NoticeBanner
} from "./components/ui/index.js";
import { fetchJson, formatApiError, useVisibilityPolling } from "./utils/polling.js";

/**
 * Extrae una fecha real (YYYY-MM-DD) de un backup usando `b.date` o el nombre del archivo.
 */
function parseBackupDate(bk) {
  const fromDate = typeof bk.date === "string" && bk.date.match(/^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2}))?/);
  if (fromDate) {
    return {
      y: Number(fromDate[1]),
      mo: Number(fromDate[2]),
      d: Number(fromDate[3]),
      hh: fromDate[4] || null,
      mm: fromDate[5] || null,
      isoDay: `${fromDate[1]}-${fromDate[2]}-${fromDate[3]}`,
      ms: Date.parse(`${fromDate[1]}-${fromDate[2]}-${fromDate[3]}T${fromDate[4] || "00"}:${fromDate[5] || "00"}:00-03:00`),
    };
  }
  const fromName = typeof bk.filename === "string" && bk.filename.match(/(\d{4})(\d{2})(\d{2})/);
  if (fromName) {
    return {
      y: Number(fromName[1]),
      mo: Number(fromName[2]),
      d: Number(fromName[3]),
      hh: null,
      mm: null,
      isoDay: `${fromName[1]}-${fromName[2]}-${fromName[3]}`,
      ms: Date.parse(`${fromName[1]}-${fromName[2]}-${fromName[3]}T00:00:00-03:00`),
    };
  }
  return null;
}

export default function BackupsManager() {
  const [backups, setBackups] = useState([]);
  const [backupsError, setBackupsError] = useState(null);
  const [cronTasks, setCronTasks] = useState([]);
  const [alerts, setAlerts] = useState([]);
  const [loading, setLoading] = useState(true);
  const [nowMs, setNowMs] = useState(() => Date.now());

  const [creatingSnapshot, setCreatingSnapshot] = useState(false);
  const [runningTaskId, setRunningTaskId] = useState(null);
  const [feedback, setFeedback] = useState(null);
  const [copiedSha, setCopiedSha] = useState(null);

  const loadAll = useCallback(async (signal) => {
    try {
      const [bkRes, cronRes, alRes] = await Promise.all([
        fetchJson("/api/v1/backups", { signal }),
        fetchJson("/api/v1/cron/tasks", { signal }),
        fetchJson("/api/v1/alerts", { signal }),
      ]);

      if (bkRes.ok) {
        setBackups(Array.isArray(bkRes.data?.backups) ? bkRes.data.backups : []);
        setBackupsError(null);
      } else {
        setBackupsError(formatApiError(bkRes.status, bkRes.data));
      }

      if (cronRes.ok) {
        setCronTasks(Array.isArray(cronRes.data?.tasks) ? cronRes.data.tasks : []);
      }
      if (alRes.ok) {
        setAlerts(Array.isArray(alRes.data?.alerts) ? alRes.data.alerts : []);
      }
      setNowMs(Date.now());
    } catch (err) {
      if (err.name === "AbortError") return;
      setBackupsError("No se pudo conectar con /api/v1/backups.");
    } finally {
      setLoading(false);
    }
  }, []);

  useVisibilityPolling(loadAll, 30000, true);

  const handleCreateSnapshotNow = async () => {
    if (creatingSnapshot) return;
    setCreatingSnapshot(true);
    setFeedback(null);
    try {
      const res = await fetchJson("/api/v1/actions/backup", { method: "POST" });
      if (!res.ok || res.data?.status !== "ok") {
        throw new Error(formatApiError(res.status, res.data));
      }
      setFeedback({ tone: "success", text: "Snapshot manual completado correctamente." });
      loadAll();
    } catch (err) {
      setFeedback({ tone: "danger", text: `Error al crear snapshot: ${err.message}` });
    } finally {
      setCreatingSnapshot(false);
    }
  };

  const handleRunTask = async (task) => {
    if (runningTaskId) return;
    setRunningTaskId(task.id);
    setFeedback(null);
    try {
      const res = await fetchJson(task.action_endpoint, { method: "POST" });
      if (!res.ok) throw new Error(formatApiError(res.status, res.data));
      setFeedback({
        tone: "success",
        text: `${task.name}: ${res.data?.output || "finalizó correctamente."}`,
      });
      loadAll();
    } catch (err) {
      setFeedback({ tone: "danger", text: `Fallo al ejecutar ${task.name}: ${err.message}` });
    } finally {
      setRunningTaskId(null);
    }
  };

  const handleCopySha = async (filename, sha) => {
    if (!sha) return;
    try {
      await navigator.clipboard.writeText(sha);
      setCopiedSha(filename);
      setTimeout(() => setCopiedSha(null), 1800);
    } catch {
      setFeedback({ tone: "danger", text: "No se pudo copiar el hash SHA-256." });
    }
  };

  // Calendario 100% REAL cruzando cada dia del mes actual con los archivos reales devueltos por /api/v1/backups
  const calendarMeta = useMemo(() => {
    const now = new Date(nowMs);
    const year = now.getFullYear();
    const month = now.getMonth() + 1; // 1..12
    const currentDay = now.getDate();
    const totalDays = new Date(year, month, 0).getDate();
    // Lunes = 0 .. Domingo = 6
    const firstWeekday = (new Date(year, month - 1, 1).getDay() + 6) % 7;

    const monthName = now.toLocaleString("es-AR", { month: "long" });
    const monthLabel = `${monthName.charAt(0).toUpperCase()}${monthName.slice(1)} ${year}`;

    const daysWithBackup = new Map();
    let newestMs = null;
    let newestBackup = null;

    for (const bk of backups) {
      const parsed = parseBackupDate(bk);
      if (!parsed) continue;
      if (newestMs === null || parsed.ms > newestMs) {
        newestMs = parsed.ms;
        newestBackup = bk;
      }
      if (parsed.y === year && parsed.mo === month) {
        const list = daysWithBackup.get(parsed.d) || [];
        list.push({ bk, parsed });
        daysWithBackup.set(parsed.d, list);
      }
    }

    const hoursSinceLast = newestMs !== null ? (nowMs - newestMs) / (1000 * 60 * 60) : null;
    const isStale = hoursSinceLast === null || hoursSinceLast > 48;

    return {
      monthLabel,
      totalDays,
      currentDay,
      firstWeekday,
      daysWithBackup,
      newestBackup,
      hoursSinceLast,
      isStale,
    };
  }, [backups, nowMs]);

  const ageLabel =
    calendarMeta.hoursSinceLast === null
      ? "Sin snapshots"
      : calendarMeta.hoursSinceLast < 24
      ? `Hace ${Math.max(1, Math.round(calendarMeta.hoursSinceLast))} h`
      : `Hace ${Math.floor(calendarMeta.hoursSinceLast / 24)} días`;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-xs text-[var(--text-secondary)]">
          Snapshots reales en disco, tareas programadas y alertas del watchdog.
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <ActionButton
            variant="ghost"
            icon={RefreshCw}
            loading={loading}
            onClick={() => {
              setLoading(true);
              loadAll();
            }}
          >
            Refrescar
          </ActionButton>
          <ActionButton
            variant="primary"
            icon={Archive}
            loading={creatingSnapshot}
            onClick={handleCreateSnapshotNow}
          >
            {creatingSnapshot ? "Creando snapshot..." : "Snapshot manual"}
          </ActionButton>
        </div>
      </div>

      {feedback && (
        <NoticeBanner tone={feedback.tone} onClose={() => setFeedback(null)}>
          {feedback.text}
        </NoticeBanner>
      )}

      {/* Alerta honesta si el ultimo snapshot supera 48h o no hay snapshots */}
      {!loading && !backupsError && calendarMeta.isStale && (
        <NoticeBanner tone="warning">
          <div className="flex items-start gap-2">
            <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" aria-hidden="true" />
            <span>
              {calendarMeta.newestBackup
                ? `Último snapshot real (${calendarMeta.newestBackup.filename}, ${calendarMeta.newestBackup.date}) tiene más de 48 horas (${ageLabel}). Revisá el cron de backups o creá un snapshot manual.`
                : "No se encontraron archivos de backup en el servidor. Creá un snapshot manual y revisá el cron."}
            </span>
          </div>
        </NoticeBanner>
      )}

      {/* KPIs 100% reales */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3.5">
        <MetricTile
          label="Último backup real"
          value={ageLabel}
          icon={Archive}
          iconTone={calendarMeta.isStale ? "lime" : "emerald"}
          tone={calendarMeta.isStale ? "warning" : "success"}
          subtext={calendarMeta.newestBackup?.date || "Sin registros"}
        />
        <MetricTile
          label="Snapshots en disco"
          value={backupsError ? "—" : backups.length}
          icon={FileText}
          iconTone="cyan"
          tone="accent"
          subtext={`${calendarMeta.daysWithBackup.size} días con backup este mes`}
        />
        <MetricTile
          label="Con SHA-256"
          value={backupsError ? "—" : backups.filter((b) => Boolean(b.sha256)).length}
          unit={backupsError ? "" : `/ ${backups.length}`}
          icon={CheckCircle2}
          iconTone="sky"
          subtext="Checksums presentes en disco"
        />
        <MetricTile
          label="Alertas registradas"
          value={alerts.length}
          icon={Bell}
          iconTone={alerts.length > 0 ? "rose" : "emerald"}
          tone={alerts.length > 0 ? "warning" : "success"}
          subtext="Watchdog del servidor"
        />
      </div>

      {/* Calendario visual de backups 100% REAL */}
      <section className="hl-surface rounded-2xl p-4 sm:p-5 space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 pb-3 border-b border-[var(--border-subtle)]">
          <div className="flex items-center gap-2.5">
            <Calendar className="w-4 h-4 text-[var(--accent-primary)]" aria-hidden="true" />
            <div>
              <h2 className="text-sm font-semibold text-[var(--text-primary)]">
                Calendario de backups reales · {calendarMeta.monthLabel}
              </h2>
              <p className="text-xs text-[var(--text-muted)]">
                Solo se marcan los días con archivo real devuelto por /api/v1/backups
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-3 text-xs">
            <span className="flex items-center gap-1.5 text-[var(--status-success-fg)]">
              <span className="w-2.5 h-2.5 rounded-full bg-emerald-400" aria-hidden="true" />
              Snapshot real
            </span>
            <span className="flex items-center gap-1.5 text-[var(--text-muted)]">
              <span className="w-2.5 h-2.5 rounded-full bg-white/20" aria-hidden="true" />
              Sin snapshot
            </span>
          </div>
        </div>

        <div className="grid grid-cols-7 gap-1 sm:gap-2">
          {["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"].map((d) => (
            <div key={d} className="text-center text-xs font-medium text-[var(--text-muted)] pb-1">
              {d}
            </div>
          ))}

          {Array.from({ length: calendarMeta.firstWeekday }).map((_, i) => (
            <div key={`pad-${i}`} aria-hidden="true" />
          ))}

          {Array.from({ length: calendarMeta.totalDays }, (_, i) => i + 1).map((day) => {
            const entries = calendarMeta.daysWithBackup.get(day) || [];
            const hasBackup = entries.length > 0;
            const isToday = day === calendarMeta.currentDay;
            const isFuture = day > calendarMeta.currentDay;
            const timeHint = entries[0]?.parsed?.hh
              ? `${entries[0].parsed.hh}:${entries[0].parsed.mm}`
              : hasBackup
              ? "OK"
              : null;

            return (
              <div
                key={day}
                title={
                  hasBackup
                    ? `${entries.length} backup(s): ${entries.map((e) => e.bk.filename).join(", ")}`
                    : isFuture
                    ? `Día ${day}: futuro`
                    : `Día ${day}: sin backup registrado`
                }
                className={`p-1.5 sm:p-2 rounded-xl border flex flex-col justify-between min-h-[48px] sm:min-h-[64px] tabular-nums ${
                  hasBackup
                    ? "bg-[var(--status-success-bg)] border-[var(--status-success-border)]"
                    : isToday
                    ? "bg-[var(--status-warning-bg)] border-[var(--status-warning-border)]"
                    : isFuture
                    ? "bg-transparent border-[var(--border-subtle)] opacity-45"
                    : "bg-[var(--bg-canvas)]/60 border-[var(--border-subtle)]"
                }`}
              >
                <div className="flex items-center justify-between text-xs">
                  <span
                    className={`font-semibold ${
                      hasBackup
                        ? "text-[var(--status-success-fg)]"
                        : isToday
                        ? "text-[var(--status-warning-fg)]"
                        : "text-[var(--text-secondary)]"
                    }`}
                  >
                    {day}
                  </span>
                  {hasBackup && (
                    <Check className="w-3.5 h-3.5 text-[var(--status-success-fg)]" aria-hidden="true" />
                  )}
                </div>
                <div className="text-[11px] font-mono hidden sm:block">
                  {hasBackup ? (
                    <span className="text-[var(--status-success-fg)]">{timeHint}</span>
                  ) : isToday ? (
                    <span className="text-[var(--status-warning-fg)]">Pendiente</span>
                  ) : (
                    <span className="text-[var(--text-muted)]">—</span>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </section>

      {/* Explorador de archivos reales */}
      <section className="space-y-3">
        <h2 className="text-sm font-semibold text-[var(--text-primary)] flex items-center gap-2">
          <Archive className="w-4 h-4 text-[var(--accent-primary)]" aria-hidden="true" />
          <span>Archivos de snapshot ({backups.length})</span>
        </h2>

        {backupsError ? (
          <ErrorState
            title="No se pudo listar /api/v1/backups"
            message={backupsError}
            onRetry={() => loadAll()}
          />
        ) : backups.length === 0 ? (
          <EmptyState
            icon={Archive}
            title="No hay archivos de backup disponibles"
            description="Podés disparar un snapshot manual con el botón superior."
          />
        ) : (
          <div className="hl-surface rounded-2xl overflow-hidden">
            <div className="overflow-x-auto">
              <table className="w-full min-w-[600px] text-left text-xs">
                <thead>
                  <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                    <th className="py-3 px-4 font-medium">Archivo</th>
                    <th className="py-3 px-3 font-medium">Fecha</th>
                    <th className="py-3 px-3 font-medium">Tamaño</th>
                    <th className="py-3 px-3 font-medium">SHA-256</th>
                    <th className="py-3 px-4 font-medium text-right">Descarga</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-subtle)]">
                  {backups.map((bk) => (
                    <tr key={bk.filename} className="hover:bg-[var(--bg-surface-elevated)]/60">
                      <td className="py-3 px-4 font-mono text-[var(--text-primary)]">
                        {bk.filename}
                      </td>
                      <td className="py-3 px-3 font-mono text-[var(--text-secondary)] tabular-nums">
                        {bk.date}
                      </td>
                      <td className="py-3 px-3 font-mono text-[var(--accent-soft-text)] tabular-nums">
                        {bk.size_human}
                      </td>
                      <td className="py-3 px-3 font-mono text-[var(--text-muted)]">
                        {bk.sha256 ? (
                          <button
                            type="button"
                            onClick={() => handleCopySha(bk.filename, bk.sha256)}
                            className="inline-flex items-center gap-1.5 hover:text-[var(--text-primary)] cursor-pointer"
                            title="Copiar hash SHA-256 completo"
                          >
                            <span>{bk.sha256.slice(0, 12)}…</span>
                            {copiedSha === bk.filename ? (
                              <Check className="w-3.5 h-3.5 text-[var(--status-success-fg)]" aria-hidden="true" />
                            ) : (
                              <Copy className="w-3.5 h-3.5" aria-hidden="true" />
                            )}
                          </button>
                        ) : (
                          <span>Sin hash</span>
                        )}
                      </td>
                      <td className="py-3 px-4 text-right">
                        <a
                          href={`/api/v1/backups/download?file=${encodeURIComponent(bk.filename)}`}
                          className="min-h-[36px] px-3 py-1.5 rounded-xl bg-[var(--accent-soft-bg)] hover:bg-cyan-400/20 border border-[var(--accent-soft-border)] text-[var(--accent-soft-text)] font-medium inline-flex items-center gap-1.5 transition-colors"
                        >
                          <Download className="w-3.5 h-3.5" aria-hidden="true" />
                          <span>Descargar</span>
                        </a>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </section>

      {/* Tareas programadas reales (/api/v1/cron/tasks) */}
      <section className="space-y-3">
        <h2 className="text-sm font-semibold text-[var(--text-primary)] flex items-center gap-2">
          <Timer className="w-4 h-4 text-[var(--accent-primary)]" aria-hidden="true" />
          <span>Tareas programadas ({cronTasks.length})</span>
        </h2>

        {cronTasks.length === 0 ? (
          <EmptyState
            icon={Timer}
            title="Sin tareas informadas"
            description="No se recibieron definiciones de tareas desde /api/v1/cron/tasks."
          />
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
            {cronTasks.map((t) => (
              <article key={t.id} className="hl-surface rounded-2xl p-4 flex flex-col justify-between gap-3">
                <div className="space-y-1.5">
                  <div className="flex items-center justify-between gap-2">
                    <StatusBadge tone="neutral">{t.schedule}</StatusBadge>
                    <span className="text-xs text-[var(--text-muted)] tabular-nums">{t.last_run}</span>
                  </div>
                  <h3 className="text-sm font-semibold text-[var(--text-primary)]">{t.name}</h3>
                  <p className="text-xs text-[var(--text-secondary)] leading-relaxed">{t.description}</p>
                </div>

                <div className="pt-2.5 border-t border-[var(--border-subtle)] flex justify-end">
                  <ActionButton
                    variant="secondary"
                    icon={Play}
                    loading={runningTaskId === t.id}
                    disabled={Boolean(runningTaskId)}
                    onClick={() => handleRunTask(t)}
                  >
                    {runningTaskId === t.id ? "Ejecutando..." : "Ejecutar ahora"}
                  </ActionButton>
                </div>
              </article>
            ))}
          </div>
        )}
      </section>

      {/* Alertas Watchdog reales (/api/v1/alerts) */}
      <section className="space-y-3">
        <h2 className="text-sm font-semibold text-[var(--text-primary)] flex items-center gap-2">
          <Bell className="w-4 h-4 text-[var(--accent-primary)]" aria-hidden="true" />
          <span>Alertas del watchdog ({alerts.length})</span>
        </h2>

        {alerts.length === 0 ? (
          <EmptyState
            icon={CheckCircle2}
            title="Sin alertas registradas"
            description="Todos los umbrales monitoreados se mantienen en rango normal."
          />
        ) : (
          <div className="hl-surface rounded-2xl divide-y divide-[var(--border-subtle)]">
            {alerts.slice(0, 20).map((a) => (
              <div key={a.id} className="p-3.5 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs">
                <div className="space-y-0.5 min-w-0">
                  <div className="flex items-center gap-2">
                    <StatusBadge tone={a.severity === "danger" ? "danger" : "warning"}>
                      {a.alert_type}
                    </StatusBadge>
                    {a.notified_ha && <StatusBadge tone="success">Notificada</StatusBadge>}
                  </div>
                  <p className="text-[var(--text-secondary)] break-words pt-0.5">{a.message}</p>
                </div>
                <span className="text-[var(--text-muted)] font-mono tabular-nums shrink-0">
                  {a.time_str}
                </span>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
