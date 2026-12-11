import React, { useState, useEffect, useRef } from "react";
import {
  CalendarDays, MapPin, Clock, RefreshCw, ArrowUpRight, Plus, Trash2, X, Check,
  AlertCircle, Globe, Layers, Radar, CalendarCheck, RotateCcw, EyeOff, Sliders
} from "lucide-react";
import {
  PageHeader, SearchFilterBar, FeedCard, MetricTile, StatusBadge,
  ActionButton, EmptyState, ErrorState, SkeletonGrid, NoticeBanner
} from "./components/ui/index.js";

// ============================================================================
// Radar Eventos: hackatones, charlas, meetups y comunidad en CABA/AMBA.
// Contrato: /api/v1/events* (fechas llegan en hora AR "-03:00").
// ============================================================================

const API = "/api/v1/events";

const CATEGORY_TABS = [
  { id: "todos", label: "Todos", empty: "No hay eventos próximos." },
  { id: "hackatones", label: "Hackatones", empty: "No hay hackatones próximos." },
  { id: "charlas_cfps", label: "Charlas y CFPs", empty: "No hay charlas ni CFPs abiertos." },
  { id: "meetups", label: "Meetups", empty: "No hay meetups próximos." },
  { id: "afters", label: "Afters", empty: "No hay afters próximos." },
  { id: "voluntariados", label: "Voluntariados", empty: "No hay voluntariados próximos." },
  { id: "otros", label: "Otros", empty: "No hay otros eventos próximos." },
];

const CATEGORY_LABELS = Object.fromEntries(CATEGORY_TABS.map((t) => [t.id, t.label]));
const INSCRIPCIONES = "inscripciones";

const USER_ACTIONS = {
  register: { path: "/register", from: "cat", to: "registered", verb: "marcar la inscripción", done: "Pasó a Mis inscripciones." },
  dismiss: { path: "/dismiss", from: "cat", to: "dismissed", verb: "descartar el evento", done: "Evento descartado. Podés restaurarlo en Descartados." },
  unregister: { path: "/unregister", from: "registered", to: "cat", verb: "quitar la inscripción", done: "Volvió a Próximos." },
  undismiss: { path: "/undismiss", from: "dismissed", to: "cat", verb: "restaurar el evento", done: "Evento restaurado en Próximos." },
};

const byStart = (a, b) =>
  String(a.start_local || "").localeCompare(String(b.start_local || "")) || a.id - b.id;

const KINDS = [
  { id: "luma_discover", label: "Luma · búsqueda por palabra clave", short: "Luma búsqueda", needsValue: true, placeholder: "Palabra clave (ej.: hackathon)" },
  { id: "luma_calendar", label: "Luma · calendario", short: "Luma calendarios", needsValue: true, placeholder: "cal-XXXXXXXX" },
  { id: "meetup", label: "Meetup · grupo", short: "Meetup", needsValue: true, placeholder: "urlname del grupo (ej.: sysarmy)" },
  { id: "page_hash", label: "Página monitoreada", short: "Páginas monitoreadas", needsValue: true, placeholder: "https://..." },
  { id: "nexa_mcp", label: "NEXA", short: "NEXA", needsValue: false },
  { id: "argentinahackathons_rss", label: "Argentina Hackathons (RSS)", short: "Argentina Hackathons", needsValue: false },
  { id: "condor_nest", label: "Condor Nest", short: "Condor Nest", needsValue: false },
  { id: "devevents_cfps", label: "developers.events (CFPs)", short: "developers.events", needsValue: false },
];

const KIND_BY_ID = Object.fromEntries(KINDS.map((k) => [k.id, k]));

const STATUS_TONES = {
  ok: { label: "OK", tone: "success" },
  zero: { label: "0 resultados", tone: "warning" },
  error: { label: "Error", tone: "danger" },
  timeout: { label: "Timeout", tone: "danger" },
};

const MESES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"];
const DIAS = ["dom", "lun", "mar", "mié", "jue", "vie", "sáb"];
const ISO_RE = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?/;

const parseLocal = (s) => {
  if (typeof s !== "string") return null;
  const m = s.match(ISO_RE);
  if (!m) return null;
  return { y: Number(m[1]), mo: Number(m[2]), d: Number(m[3]), hh: m[4] || null, mm: m[5] || null };
};

const weekday = (y, mo, d) => {
  const t = [0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4];
  const yy = mo < 3 ? y - 1 : y;
  return (yy + Math.floor(yy / 4) - Math.floor(yy / 100) + Math.floor(yy / 400) + t[mo - 1] + d) % 7;
};

const fmtDay = (p) => `${DIAS[weekday(p.y, p.mo, p.d)]} ${p.d} ${MESES[p.mo - 1]} ${p.y}`;
const fmtTime = (p) => (p && p.hh ? `${p.hh}:${p.mm}` : "");
const sameDay = (a, b) => a && b && a.y === b.y && a.mo === b.mo && a.d === b.d;

const fmtEventWhen = (ev) => {
  const start = parseLocal(ev.start_local);
  if (!start) return ev.start_local || "Fecha sin informar";
  const withTime = !!ev.has_time && !!start.hh;
  let text = fmtDay(start);
  if (withTime) text += ` · ${fmtTime(start)}`;
  const end = parseLocal(ev.end_local);
  if (end) {
    if (sameDay(start, end)) {
      if (withTime && end.hh) text += ` a ${fmtTime(end)}`;
    } else {
      text += ` al ${fmtDay(end)}`;
      if (withTime && end.hh) text += ` · ${fmtTime(end)}`;
    }
  }
  return text;
};

const fmtStamp = (s) => {
  if (s === null || s === undefined || s === "") return "sin datos";
  const p = parseLocal(String(s));
  if (!p) return String(s);
  return p.hh ? `${p.d} ${MESES[p.mo - 1]} · ${p.hh}:${p.mm}` : `${p.d} ${MESES[p.mo - 1]} ${p.y}`;
};

const closingWarning = (days) => {
  if (typeof days !== "number" || days < 0 || days > 7) return null;
  if (days === 0) return "Cierra hoy";
  if (days === 1) return "Cierra mañana";
  return `Cierra en ${days} días`;
};

const hostOf = (url) => {
  const m = typeof url === "string" && url.match(/^https?:\/\/(?:www\.)?([^/?#]+)/i);
  return m ? m[1] : url;
};

const eventLinks = (ev) => {
  const raw = Array.isArray(ev.urls) && ev.urls.length ? ev.urls : [ev.primary_url];
  const seen = new Set();
  const out = [];
  for (const item of raw) {
    const url = typeof item === "string" ? item : item && item.url;
    if (!url || seen.has(url)) continue;
    seen.add(url);
    out.push({ url, label: hostOf(url) });
  }
  return out;
};

const apiErrorText = (status, data) => {
  const msg = data && (data.error || data.message || data.detail);
  return msg ? `Error ${status}: ${msg}` : `Error ${status}`;
};

const readJson = async (res) => {
  try {
    return await res.json();
  } catch {
    return null;
  }
};

const postJson = async (path, body) => {
  const res = await fetch(`${API}${path}`, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  const data = await readJson(res);
  return { ok: res.ok, status: res.status, data };
};

const isOn = (v) => v === true || v === 1 || v === "1";

const inputCls =
  "w-full min-h-[44px] px-3 rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-default)] text-base sm:text-sm text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:outline-none focus:border-[var(--accent-primary)]";

function SourceRow({ source, busy, confirming, onToggle, onAskDelete, onCancelDelete, onDelete }) {
  const h = source.health && typeof source.health === "object" ? { ...source, ...source.health } : source;
  const statusInfo = STATUS_TONES[h.last_status];
  const enabled = isOn(source.enabled);
  const isPage = source.kind === "page_hash";

  return (
    <div className="hl-surface rounded-2xl p-4 flex flex-col gap-3 min-w-0">
      <div className="flex items-start justify-between gap-3 min-w-0">
        <div className="min-w-0 space-y-1">
          <div className={`font-semibold text-sm break-words ${enabled ? "text-[var(--text-primary)]" : "text-[var(--text-muted)]"}`}>
            {source.name}
          </div>
          {source.url && (
            <div className="text-xs text-[var(--text-muted)] font-mono break-all">{source.url}</div>
          )}
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={enabled}
          aria-label={enabled ? `Desactivar ${source.name}` : `Activar ${source.name}`}
          onClick={() => onToggle(source)}
          disabled={busy}
          className="min-h-[44px] min-w-[44px] flex items-center justify-center shrink-0 cursor-pointer disabled:opacity-50"
        >
          <span
            className={`relative w-11 h-6 rounded-full border transition-colors ${
              enabled
                ? "bg-[var(--accent-soft-bg)] border-[var(--accent-soft-border)]"
                : "bg-white/10 border-[var(--border-subtle)]"
            }`}
          >
            <span
              className={`absolute top-0.5 w-[18px] h-[18px] rounded-full transition-all ${
                enabled ? "left-[22px] bg-[var(--accent-primary)]" : "left-0.5 bg-[var(--text-muted)]"
              }`}
            />
          </span>
        </button>
      </div>

      <div className="flex flex-wrap items-center gap-1.5">
        {statusInfo ? (
          <StatusBadge tone={statusInfo.tone}>{statusInfo.label}</StatusBadge>
        ) : (
          <StatusBadge tone="neutral">Sin datos</StatusBadge>
        )}
        {!enabled && <StatusBadge tone="neutral">Desactivada</StatusBadge>}
        {h.streak_kind && (
          <span className="text-xs text-[var(--status-danger-fg)]">
            Racha {h.streak_kind === "down" ? "caída" : "sin resultados"} desde {fmtStamp(h.streak_started_at)}
          </span>
        )}
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-1 text-xs text-[var(--text-secondary)] tabular-nums">
        <span>Última consulta: {fmtStamp(h.last_run_at)}</span>
        {!isPage && <span>Último OK: {fmtStamp(h.last_ok_at)}</span>}
        {!isPage && typeof h.last_count === "number" && <span>Resultados: {h.last_count}</span>}
        {isPage && <span>Código HTTP: {h.last_http_status ?? "sin datos"}</span>}
        {isPage && <span>Último cambio: {fmtStamp(h.last_changed_at)}</span>}
      </div>

      {(h.last_error || source.disabled_reason) && (
        <div className="text-xs text-[var(--status-danger-fg)] break-words">
          {source.disabled_reason ? `Desactivada por ${source.disabled_reason}. ` : ""}
          {h.last_error || ""}
        </div>
      )}

      <div className="flex flex-wrap gap-2">
        {confirming ? (
          <>
            <ActionButton
              variant="danger"
              icon={Check}
              disabled={busy}
              onClick={() => onDelete(source)}
            >
              Confirmar borrado
            </ActionButton>
            <ActionButton variant="ghost" disabled={busy} onClick={onCancelDelete}>
              Cancelar
            </ActionButton>
          </>
        ) : (
          <ActionButton
            variant="ghost"
            icon={Trash2}
            disabled={busy}
            onClick={() => onAskDelete(source)}
          >
            Borrar
          </ActionButton>
        )}
      </div>
    </div>
  );
}

function SourcesPanel({ dataVersion, runStatus, onRun, runMsg }) {
  const [sources, setSources] = useState([]);
  const [health, setHealth] = useState(null);
  const [candidates, setCandidates] = useState([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(null);
  const [reload, setReload] = useState(0);
  const [busyId, setBusyId] = useState(null);
  const [confirmId, setConfirmId] = useState(null);
  const [actionMsg, setActionMsg] = useState(null);

  const [form, setForm] = useState({ kind: "luma_discover", value: "", name: "", default_category: "" });
  const [formError, setFormError] = useState(null);
  const [formBusy, setFormBusy] = useState(false);

  useEffect(() => {
    const ctrl = new AbortController();
    const load = async () => {
      try {
        const [sRes, hRes, cRes] = await Promise.all([
          fetch(`${API}/sources`, { signal: ctrl.signal }),
          fetch(`${API}/health`, { signal: ctrl.signal }),
          fetch(`${API}/candidates`, { signal: ctrl.signal }),
        ]);
        const [sData, hData, cData] = await Promise.all([readJson(sRes), readJson(hRes), readJson(cRes)]);
        if (!sRes.ok) throw new Error(`Fuentes: ${apiErrorText(sRes.status, sData)}`);
        setSources(Array.isArray(sData) ? sData : (sData && sData.sources) || []);
        setHealth(hRes.ok ? hData : null);
        setCandidates(cRes.ok && cData ? cData.candidates || [] : []);
        setLoadError(null);
      } catch (err) {
        if (err.name === "AbortError") return;
        setLoadError(err.message || "No se pudo conectar con la API.");
      } finally {
        if (!ctrl.signal.aborted) setLoading(false);
      }
    };
    load();
    return () => ctrl.abort();
  }, [dataVersion, reload]);

  const refresh = () => setReload((v) => v + 1);

  const handleToggle = async (source) => {
    setBusyId(source.id);
    setActionMsg(null);
    try {
      const r = await postJson("/sources/update", { id: source.id, enabled: !isOn(source.enabled) });
      if (!r.ok) setActionMsg({ tone: "danger", text: apiErrorText(r.status, r.data) });
    } catch (err) {
      setActionMsg({ tone: "danger", text: `No se pudo actualizar la fuente: ${err.message}` });
    }
    setBusyId(null);
    refresh();
  };

  const handleDelete = async (source) => {
    setBusyId(source.id);
    setActionMsg(null);
    try {
      const r = await postJson("/sources/delete", { id: source.id });
      setActionMsg(
        r.ok
          ? { tone: "success", text: `Fuente "${source.name}" borrada. Sus eventos se conservan.` }
          : { tone: "danger", text: apiErrorText(r.status, r.data) }
      );
    } catch (err) {
      setActionMsg({ tone: "danger", text: `No se pudo borrar la fuente: ${err.message}` });
    }
    setBusyId(null);
    setConfirmId(null);
    refresh();
  };

  const handleCandidate = async (cand, action) => {
    const key = `cand-${cand.calendar_api_id}`;
    setBusyId(key);
    setActionMsg(null);
    try {
      const r = await postJson(`/candidates/${action}`, { cal_api_id: cand.calendar_api_id });
      setActionMsg(
        r.ok
          ? {
              tone: "success",
              text:
                action === "accept"
                  ? `Ahora se sigue el calendario "${cand.name || cand.slug}".`
                  : `Calendario "${cand.name || cand.slug}" descartado.`,
            }
          : { tone: "danger", text: apiErrorText(r.status, r.data) }
      );
    } catch (err) {
      setActionMsg({ tone: "danger", text: `No se pudo procesar el calendario: ${err.message}` });
    }
    setBusyId(null);
    refresh();
  };

  const kindInfo = KIND_BY_ID[form.kind];

  const handleSubmit = async (e) => {
    e.preventDefault();
    setFormError(null);
    setActionMsg(null);
    const body = { kind: form.kind, name: form.name.trim(), value: kindInfo.needsValue ? form.value.trim() : "" };
    if (form.default_category) body.default_category = form.default_category;
    setFormBusy(true);
    try {
      const r = await postJson("/sources", body);
      if (r.ok) {
        setForm((f) => ({ ...f, value: "", name: "" }));
        setActionMsg({ tone: "success", text: `Fuente "${body.name}" agregada.` });
        refresh();
      } else {
        setFormError(apiErrorText(r.status, r.data));
      }
    } catch (err) {
      setFormError(`No se pudo conectar con la API: ${err.message}`);
    }
    setFormBusy(false);
  };

  const running = !!(runStatus && runStatus.running);
  const summary = runStatus && runStatus.last_pass_summary;
  const pageSources = sources.filter((s) => s.kind === "page_hash");
  const groups = KINDS.filter((k) => k.id !== "page_hash")
    .map((k) => ({ kind: k, items: sources.filter((s) => s.kind === k.id) }))
    .filter((g) => g.items.length > 0);
  const unknown = sources.filter((s) => !KIND_BY_ID[s.kind]);

  const rowProps = (s) => ({
    source: s,
    busy: busyId === s.id,
    confirming: confirmId === s.id,
    onToggle: handleToggle,
    onAskDelete: (src) => setConfirmId(src.id),
    onCancelDelete: () => setConfirmId(null),
    onDelete: handleDelete,
  });

  return (
    <div className="space-y-6">
      {/* Estado de pasada y salud */}
      <div className="hl-surface rounded-2xl p-4 sm:p-5 space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div className="min-w-0 space-y-1">
            <div className="text-sm font-semibold text-[var(--text-primary)]">Salud de fuentes</div>
            <div className="text-xs text-[var(--text-secondary)] tabular-nums">
              {running
                ? "Pasada en curso..."
                : runStatus && runStatus.last_pass_finished_at
                ? `Última pasada: ${fmtStamp(runStatus.last_pass_finished_at)}`
                : "Sin pasadas registradas."}
            </div>
            {!running && summary && summary.events && (
              <div className="text-xs text-[var(--text-muted)] tabular-nums">
                Eventos: {summary.events.new ?? 0} nuevos, {summary.events.updated ?? 0} actualizados, {summary.events.missing ?? 0} sin figurar
                {summary.sources
                  ? ` · Fuentes: ${summary.sources.ok ?? 0} OK, ${(summary.sources.error ?? 0) + (summary.sources.timeout ?? 0)} con error`
                  : ""}
              </div>
            )}
          </div>
          <ActionButton variant="primary" icon={RefreshCw} loading={running} onClick={onRun}>
            {running ? "Rastreando..." : "Rastrear ahora"}
          </ActionButton>
        </div>

        {runMsg && <NoticeBanner tone={runMsg.tone === "error" ? "danger" : "info"}>{runMsg.text}</NoticeBanner>}

        {health && (
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            <MetricTile label="Fuentes" value={health.sources_total ?? 0} />
            <MetricTile label="OK" value={health.sources_ok ?? 0} tone="accent" />
            <MetricTile label="0 resultados" value={health.sources_zero ?? 0} tone={health.sources_zero > 0 ? "warning" : "default"} />
            <MetricTile label="Con error" value={health.sources_error ?? 0} tone={health.sources_error > 0 ? "danger" : "default"} />
          </div>
        )}

        {health && Array.isArray(health.alerting) && health.alerting.length > 0 && (
          <div className="space-y-1 text-xs text-[var(--status-danger-fg)]">
            {health.alerting.map((a) => (
              <div key={a.id} className="flex items-start gap-1.5 break-words">
                <AlertCircle className="w-3.5 h-3.5 shrink-0 mt-0.5" aria-hidden="true" />
                <span>
                  {a.name}: {a.streak_kind === "down" ? "caída" : "sin resultados"} desde {fmtStamp(a.streak_started_at)}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>

      {actionMsg && (
        <NoticeBanner tone={actionMsg.tone} onClose={() => setActionMsg(null)}>
          {actionMsg.text}
        </NoticeBanner>
      )}

      {/* Alta de fuente */}
      <form onSubmit={handleSubmit} className="hl-surface rounded-2xl p-4 sm:p-5 space-y-3">
        <div className="flex items-center gap-2 text-sm font-semibold text-[var(--text-primary)]">
          <Plus className="w-4 h-4 text-[var(--accent-primary)]" aria-hidden="true" />
          <span>Agregar fuente</span>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          <label className="space-y-1 min-w-0">
            <span className="text-xs text-[var(--text-secondary)]">Tipo</span>
            <select
              value={form.kind}
              onChange={(e) => {
                setForm((f) => ({ ...f, kind: e.target.value }));
                setFormError(null);
              }}
              className={inputCls}
            >
              {KINDS.map((k) => (
                <option key={k.id} value={k.id} className="bg-[#0d131c]">
                  {k.label}
                </option>
              ))}
            </select>
          </label>
          <label className="space-y-1 min-w-0">
            <span className="text-xs text-[var(--text-secondary)]">Valor</span>
            <input
              type="text"
              value={kindInfo.needsValue ? form.value : ""}
              disabled={!kindInfo.needsValue}
              placeholder={kindInfo.needsValue ? kindInfo.placeholder : "No requiere valor"}
              onChange={(e) => setForm((f) => ({ ...f, value: e.target.value }))}
              autoCapitalize="none"
              autoCorrect="off"
              spellCheck={false}
              className={`${inputCls} disabled:opacity-50`}
            />
          </label>
          <label className="space-y-1 min-w-0">
            <span className="text-xs text-[var(--text-secondary)]">Nombre</span>
            <input
              type="text"
              value={form.name}
              maxLength={80}
              placeholder="Nombre visible (1 a 80 caracteres)"
              onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))}
              className={inputCls}
            />
          </label>
          <label className="space-y-1 min-w-0">
            <span className="text-xs text-[var(--text-secondary)]">Categoría por defecto</span>
            <select
              value={form.default_category}
              onChange={(e) => setForm((f) => ({ ...f, default_category: e.target.value }))}
              className={inputCls}
            >
              <option value="" className="bg-[#0d131c]">
                Automática
              </option>
              {CATEGORY_TABS.filter((c) => c.id !== "todos").map((c) => (
                <option key={c.id} value={c.id} className="bg-[#0d131c]">
                  {c.label}
                </option>
              ))}
            </select>
          </label>
        </div>
        {formError && <NoticeBanner tone="danger">{formError}</NoticeBanner>}
        <ActionButton type="submit" variant="primary" icon={Plus} loading={formBusy}>
          {formBusy ? "Agregando..." : "Agregar fuente"}
        </ActionButton>
      </form>

      {loading ? (
        <SkeletonGrid count={4} />
      ) : loadError ? (
        <ErrorState message={loadError} onRetry={refresh} />
      ) : (
        <>
          <section className="space-y-3">
            <div className="flex items-center gap-2 text-sm font-semibold text-[var(--text-primary)]">
              <Layers className="w-4 h-4 text-[var(--accent-primary)]" aria-hidden="true" />
              <span>Calendarios propuestos ({candidates.length})</span>
            </div>
            {candidates.length === 0 ? (
              <div className="hl-surface rounded-2xl p-5 text-center text-xs text-[var(--text-muted)]">
                No hay calendarios propuestos por ahora.
              </div>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                {candidates.map((c) => {
                  const busy = busyId === `cand-${c.calendar_api_id}`;
                  return (
                    <div key={c.calendar_api_id || c.id} className="hl-surface rounded-2xl p-4 space-y-2 min-w-0">
                      <div className="font-semibold text-sm text-[var(--text-primary)] break-words">
                        {c.name || c.slug || c.calendar_api_id}
                      </div>
                      <div className="text-xs text-[var(--text-muted)] font-mono break-all">
                        {c.slug ? `luma.com/${c.slug} · ` : ""}visto en {c.seen_count} eventos
                      </div>
                      {Array.isArray(c.sample_titles) && c.sample_titles.length > 0 && (
                        <ul className="text-xs text-[var(--text-secondary)] space-y-0.5 list-disc pl-4">
                          {c.sample_titles.slice(0, 3).map((t, i) => (
                            <li key={i} className="break-words">
                              {t}
                            </li>
                          ))}
                        </ul>
                      )}
                      <div className="flex flex-wrap gap-2 pt-1">
                        <ActionButton variant="secondary" icon={Check} disabled={busy} onClick={() => handleCandidate(c, "accept")}>
                          Seguir
                        </ActionButton>
                        <ActionButton variant="ghost" icon={X} disabled={busy} onClick={() => handleCandidate(c, "dismiss")}>
                          Descartar
                        </ActionButton>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </section>

          {groups.map((g) => (
            <section key={g.kind.id} className="space-y-3">
              <div className="flex items-center gap-2 text-sm font-semibold text-[var(--text-primary)]">
                <Radar className="w-4 h-4 text-[var(--accent-primary)]" aria-hidden="true" />
                <span>
                  {g.kind.short} ({g.items.length})
                </span>
              </div>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                {g.items.map((s) => (
                  <SourceRow key={s.id} {...rowProps(s)} />
                ))}
              </div>
            </section>
          ))}

          <section className="space-y-3">
            <div className="flex items-center gap-2 text-sm font-semibold text-[var(--text-primary)]">
              <Globe className="w-4 h-4 text-[var(--accent-primary)]" aria-hidden="true" />
              <span>Páginas monitoreadas ({pageSources.length})</span>
            </div>
            {pageSources.length === 0 ? (
              <div className="hl-surface rounded-2xl p-5 text-center text-xs text-[var(--text-muted)]">
                No hay páginas monitoreadas.
              </div>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                {pageSources.map((s) => (
                  <SourceRow key={s.id} {...rowProps(s)} />
                ))}
              </div>
            )}
          </section>

          {unknown.length > 0 && (
            <section className="space-y-3">
              <div className="text-sm font-semibold text-[var(--text-primary)]">
                Otros tipos ({unknown.length})
              </div>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                {unknown.map((s) => (
                  <SourceRow key={s.id} {...rowProps(s)} />
                ))}
              </div>
            </section>
          )}
        </>
      )}
    </div>
  );
}

// ============================================================================
// Vista principal (unificada con AgentRadar sobre PageHeader + SearchFilterBar + FeedCard)
// ============================================================================
let _eventsCache = null;

export default function EventRadar() {
  const [viewMode, setViewMode] = useState("proximos"); // "proximos" | "inscripciones" | "descartados" | "fuentes"
  const [category, setCategory] = useState("todos");
  const [searchQuery, setSearchQuery] = useState("");

  const [events, setEvents] = useState(() => _eventsCache?.events || []);
  const [counts, setCounts] = useState(() => _eventsCache?.counts || {});
  const [lastPass, setLastPass] = useState(() => _eventsCache?.lastPass || null);
  const [loading, setLoading] = useState(() => !_eventsCache);
  const [error, setError] = useState(null);
  const [retry, setRetry] = useState(0);
  const [dataVersion, setDataVersion] = useState(0);
  const [runStatus, setRunStatus] = useState(null);
  const [runMsg, setRunMsg] = useState(null);
  const [registered, setRegistered] = useState(() => _eventsCache?.registered || []);
  const [dismissed, setDismissed] = useState([]);
  const [actionMsg, setActionMsg] = useState(null);

  const pollRef = useRef(null);
  const categoryRef = useRef(category);
  const runningRef = useRef(false);
  const aliveRef = useRef(true);

  useEffect(() => {
    categoryRef.current = category;
  }, [category]);

  const stopPolling = () => {
    if (pollRef.current) {
      clearInterval(pollRef.current);
      pollRef.current = null;
    }
  };

  const loadRunStatus = async () => {
    try {
      const res = await fetch(`${API}/run/status`);
      const data = await readJson(res);
      if (!aliveRef.current || !res.ok || !data) return null;
      setRunStatus(data);
      if (data.running) {
        runningRef.current = true;
      } else {
        stopPolling();
        if (runningRef.current) {
          runningRef.current = false;
          setRunMsg({ tone: "ok", text: `Pasada terminada: ${fmtStamp(data.last_pass_finished_at)}.` });
          setDataVersion((v) => v + 1);
        }
      }
      return data;
    } catch {
      return null;
    }
  };

  const startPolling = () => {
    if (pollRef.current) return;
    pollRef.current = setInterval(loadRunStatus, 3000);
  };

  useEffect(() => {
    aliveRef.current = true;
    const ctrl = new AbortController();
    fetch(`${API}/run/status`, { signal: ctrl.signal })
      .then((res) => (res.ok ? readJson(res) : null))
      .then((d) => {
        if (!aliveRef.current || !d) return;
        setRunStatus(d);
        if (d.running) {
          runningRef.current = true;
          if (!pollRef.current) pollRef.current = setInterval(loadRunStatus, 3000);
        }
      })
      .catch(() => {});
    return () => {
      ctrl.abort();
      aliveRef.current = false;
      stopPolling();
    };
  }, []);

  const handleRun = async () => {
    setRunMsg(null);
    try {
      const r = await postJson("/run", {});
      if (!aliveRef.current) return;
      if (r.status === 202 || r.status === 409) {
        runningRef.current = true;
        setRunStatus((prev) => ({ ...(prev || {}), running: true }));
        setRunMsg(
          r.status === 409
            ? { tone: "ok", text: "Ya había una pasada en curso; se sigue su estado." }
            : { tone: "ok", text: "Pasada iniciada." }
        );
        startPolling();
      } else {
        setRunMsg({ tone: "error", text: apiErrorText(r.status, r.data) });
      }
    } catch (err) {
      setRunMsg({ tone: "error", text: `No se pudo iniciar la pasada: ${err.message}` });
    }
  };

  // Carga de eventos, inscripciones y descartados con AbortController
  useEffect(() => {
    if (viewMode === "fuentes") return undefined;
    const ctrl = new AbortController();

    const getJson = (url) =>
      fetch(url, { credentials: "same-origin", signal: ctrl.signal }).then(async (res) => {
        const data = await readJson(res);
        if (!res.ok || !data) throw new Error(apiErrorText(res.status, data));
        return data;
      });

    const load = async () => {
      try {
        const eventsUrl =
          viewMode === "proximos" && category !== "todos"
            ? `${API}?category=${encodeURIComponent(category)}`
            : API;

        const [evData, disData] = await Promise.all([
          getJson(eventsUrl),
          viewMode === "descartados" ? getJson(`${API}/dismissed`) : Promise.resolve(null),
        ]);

        const nextEvents = Array.isArray(evData.events) ? evData.events : [];
        const nextReg = Array.isArray(evData.registered) ? evData.registered : [];
        const nextCounts = evData.counts || {};
        const nextLastPass = evData.last_pass || null;
        setEvents(nextEvents);
        setRegistered(nextReg);
        setCounts(nextCounts);
        setLastPass(nextLastPass);
        if (viewMode === "proximos" && category === "todos") {
          _eventsCache = { events: nextEvents, registered: nextReg, counts: nextCounts, lastPass: nextLastPass };
        }
        if (disData) {
          setDismissed(Array.isArray(disData.events) ? disData.events : []);
        }
        setError(null);
      } catch (err) {
        if (err.name === "AbortError") return;
        setError(err.message || "No se pudo conectar con la API.");
      } finally {
        if (!ctrl.signal.aborted) setLoading(false);
      }
    };

    load();
    return () => ctrl.abort();
  }, [viewMode, category, retry, dataVersion]);

  const moveEvent = (ev, from, to) => {
    const bump = (key, delta) =>
      setCounts((c) => ({ ...c, [key]: Math.max(0, (c[key] ?? 0) + delta) }));
    const without = (list) => list.filter((e) => e.id !== ev.id);

    if (from === "cat") {
      setEvents(without);
      bump(ev.category, -1);
    } else if (from === "registered") {
      setRegistered(without);
      bump(INSCRIPCIONES, -1);
    } else if (from === "dismissed") {
      setDismissed(without);
    }

    if (to === "cat") {
      if (categoryRef.current === "todos" || categoryRef.current === ev.category) {
        setEvents((list) => [...without(list), ev].sort(byStart));
      }
      bump(ev.category, 1);
    } else if (to === "registered") {
      setRegistered((list) => [...without(list), ev].sort(byStart));
      bump(INSCRIPCIONES, 1);
    } else if (to === "dismissed") {
      setDismissed((list) => [ev, ...without(list)]);
    }
  };

  const handleUserAction = async (ev, action) => {
    const plan = USER_ACTIONS[action];
    setActionMsg(null);
    moveEvent(ev, plan.from, plan.to);
    try {
      const r = await postJson(plan.path, { id: ev.id });
      if (!r.ok) throw new Error(apiErrorText(r.status, r.data));
      if (aliveRef.current) setActionMsg({ tone: "success", text: `"${ev.title}": ${plan.done}` });
    } catch (err) {
      if (!aliveRef.current) return;
      moveEvent(ev, plan.to, plan.from);
      setActionMsg({ tone: "danger", text: `No se pudo ${plan.verb}. ${err.message}` });
    }
  };

  const running = !!(runStatus && runStatus.running);
  const finishedAt = (runStatus && runStatus.last_pass_finished_at) || (lastPass && lastPass.finished_at);

  const totalUpcoming = CATEGORY_TABS.filter((c) => c.id !== "todos").reduce(
    (acc, c) => acc + (counts[c.id] ?? 0),
    0
  );

  const rawList =
    viewMode === "inscripciones"
      ? registered
      : viewMode === "descartados"
      ? dismissed
      : events;

  const filteredList = rawList.filter((ev) => {
    if (!searchQuery.trim()) return true;
    const q = searchQuery.toLowerCase();
    const combined = `${ev.title || ""} ${ev.venue || ""} ${ev.city || ""} ${CATEGORY_LABELS[ev.category] || ev.category || ""}`.toLowerCase();
    return combined.includes(q);
  });

  const activeCat = CATEGORY_TABS.find((c) => c.id === category);

  return (
    <div className="space-y-5">
      <PageHeader
        icon={CalendarDays}
        title="Radar de Eventos"
        subtitle="Hackatones, charlas y comunidad en CABA y AMBA"
        meta={
          running
            ? "Pasada en curso..."
            : finishedAt
            ? `Última pasada: ${fmtStamp(finishedAt)}`
            : "Sin pasadas registradas"
        }
        actions={
          <>
            <ActionButton
              variant="primary"
              icon={RefreshCw}
              loading={running}
              onClick={handleRun}
            >
              {running ? "Rastreando..." : "Rastrear ahora"}
            </ActionButton>
            <ActionButton
              variant={viewMode === "fuentes" ? "secondary" : "ghost"}
              icon={Sliders}
              onClick={() => setViewMode((m) => (m === "fuentes" ? "proximos" : "fuentes"))}
            >
              {viewMode === "fuentes" ? "Volver a eventos" : "Fuentes"}
            </ActionButton>
          </>
        }
      />

      {runMsg && viewMode !== "fuentes" && (
        <NoticeBanner tone={runMsg.tone === "error" ? "danger" : "info"} onClose={() => setRunMsg(null)}>
          {runMsg.text}
        </NoticeBanner>
      )}

      {viewMode === "fuentes" ? (
        <SourcesPanel dataVersion={dataVersion} runStatus={runStatus} onRun={handleRun} runMsg={runMsg} />
      ) : (
        <>
          <SearchFilterBar
            tabs={[
              { id: "proximos", label: "Próximos", count: totalUpcoming },
              { id: "inscripciones", label: "Mis inscripciones", count: counts[INSCRIPCIONES] ?? registered.length },
              { id: "descartados", label: "Descartados" },
            ]}
            activeTab={viewMode}
            onTabChange={(next) => {
              setLoading(true);
              setViewMode(next);
            }}
            searchQuery={searchQuery}
            onSearchChange={setSearchQuery}
            searchPlaceholder="Buscar evento, lugar o categoría..."
            chips={
              viewMode === "proximos"
                ? CATEGORY_TABS.map((c) => ({
                    id: c.id,
                    label: c.label,
                    count: c.id === "todos" ? totalUpcoming : counts[c.id] ?? 0,
                  }))
                : []
            }
            activeChip={category}
            onChipChange={(nextCat) => {
              setLoading(true);
              setCategory(nextCat);
            }}
          />

          {actionMsg && (
            <NoticeBanner tone={actionMsg.tone} onClose={() => setActionMsg(null)}>
              {actionMsg.text}
            </NoticeBanner>
          )}

          {loading ? (
            <SkeletonGrid count={4} />
          ) : error ? (
            <ErrorState
              title="No se pudieron cargar los eventos"
              message={error}
              onRetry={() => setRetry((v) => v + 1)}
            />
          ) : filteredList.length === 0 ? (
            <EmptyState
              icon={CalendarDays}
              title={
                searchQuery
                  ? `Sin resultados para "${searchQuery}"`
                  : viewMode === "inscripciones"
                  ? "Todavía no te inscribiste a ningún evento"
                  : viewMode === "descartados"
                  ? "No hay eventos descartados próximos"
                  : activeCat
                  ? activeCat.empty
                  : "No hay eventos próximos"
              }
              description={
                searchQuery
                  ? "Probá con otra palabra o limpiá el buscador."
                  : "Los horarios se muestran en hora oficial de Argentina."
              }
              actionLabel={searchQuery ? "Limpiar búsqueda" : undefined}
              onAction={searchQuery ? () => setSearchQuery("") : undefined}
            />
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {filteredList.map((ev) => {
                const warning = closingWarning(ev.closing_in_days);
                const closing = parseLocal(ev.closing_local);
                const closingText = !isOn(ev.closing_explicit)
                  ? "Cierre al inicio"
                  : closing
                  ? `Cierre: ${fmtDay(closing)}${closing.hh ? ` · ${fmtTime(closing)}` : ""}`
                  : "Cierre sin informar";
                const place = [ev.venue, ev.city].filter(Boolean).join(", ");
                const links = eventLinks(ev);

                return (
                  <FeedCard
                    key={ev.id}
                    title={ev.title}
                    badges={
                      <>
                        {ev.category && (
                          <StatusBadge tone="neutral">
                            {CATEGORY_LABELS[ev.category] || ev.category}
                          </StatusBadge>
                        )}
                        {warning && <StatusBadge tone="danger">{warning}</StatusBadge>}
                        {isOn(ev.sold_out) && <StatusBadge tone="danger">Agotado</StatusBadge>}
                        {isOn(ev.require_approval) && <StatusBadge tone="info">Requiere aprobación</StatusBadge>}
                        {isOn(ev.location_unconfirmed) && (
                          <StatusBadge tone="warning">Lugar sin confirmar</StatusBadge>
                        )}
                        {ev.missing_since && (
                          <StatusBadge tone="neutral">Ya no figura en la fuente</StatusBadge>
                        )}
                      </>
                    }
                    metaRows={[
                      { icon: CalendarDays, text: fmtEventWhen(ev), emphasis: true },
                      { icon: MapPin, text: place || "Lugar sin informar" },
                      { icon: Clock, text: closingText },
                    ]}
                    linksSlot={
                      links.length > 0 &&
                      links.map((link) => (
                        <a
                          key={link.url}
                          href={link.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="hl-btn-ghost min-h-[44px] sm:min-h-[38px] px-3.5 rounded-xl text-xs inline-flex items-center gap-1.5 min-w-0 max-w-full transition-all"
                        >
                          <span className="truncate">{link.label}</span>
                          <ArrowUpRight className="w-3.5 h-3.5 text-cyan-300 shrink-0" aria-hidden="true" />
                        </a>
                      ))
                    }
                    actionsSlot={
                      viewMode === "inscripciones" ? (
                        <>
                          <span className="text-xs text-[var(--accent-soft-text)] tabular-nums">
                            {ev.user_status_at ? `Inscripto el ${fmtStamp(ev.user_status_at)}` : "Inscripto"}
                          </span>
                          <ActionButton
                            variant="ghost"
                            icon={RotateCcw}
                            onClick={() => handleUserAction(ev, "unregister")}
                          >
                            Ya no voy
                          </ActionButton>
                        </>
                      ) : viewMode === "descartados" ? (
                        <>
                          <span className="text-xs text-[var(--text-muted)]">Descartado</span>
                          <ActionButton
                            variant="secondary"
                            icon={RotateCcw}
                            onClick={() => handleUserAction(ev, "undismiss")}
                          >
                            Restaurar
                          </ActionButton>
                        </>
                      ) : (
                        <>
                          <ActionButton
                            variant="secondary"
                            icon={CalendarCheck}
                            onClick={() => handleUserAction(ev, "register")}
                          >
                            Me inscribí
                          </ActionButton>
                          <ActionButton
                            variant="ghost"
                            icon={EyeOff}
                            onClick={() => handleUserAction(ev, "dismiss")}
                          >
                            Descartar
                          </ActionButton>
                        </>
                      )
                    }
                  />
                );
              })}
            </div>
          )}

          {!loading && !error && filteredList.length > 0 && (
            <div className="text-xs text-[var(--text-muted)] text-center tabular-nums">
              {filteredList.length} {filteredList.length === 1 ? "evento" : "eventos"} · horarios en hora de Argentina
            </div>
          )}
        </>
      )}
    </div>
  );
}
