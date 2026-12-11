import React, { useState, useEffect, useRef, useCallback } from "react";
import {
  Terminal, RotateCw, X, Copy, Check, RefreshCw, AlertCircle, Server
} from "lucide-react";
import { ActionButton, StatusBadge, ErrorState, NoticeBanner } from "./ui/index.js";
import { fetchJson, formatApiError, useVisibilityPolling } from "../utils/polling.js";

function getLogLineClass(rawLine) {
  if (!rawLine) return "text-[var(--text-secondary)]";
  const line = rawLine.trim();

  if (
    /\[info\]|\binfo\b|\binf\b/i.test(line) ||
    /\b200\s*ok\b|\b20[0-9]\b|\b30[0-9]\b/i.test(line) ||
    /\b(healthy|nominal|ready|listening|connected|registered|started|operating|success|online|running|completed)\b/i.test(line)
  ) {
    if (!/\b(fatal|panic|crash|emerg|alert)\b/i.test(line)) {
      return "text-[var(--status-success-fg)]";
    }
  }

  if (
    /\[warn\]|\[warning\]|\bwarn\b|\bwarning\b/i.test(line) ||
    /\b(timeout|retrying|deprecated|reloading|unreachable)\b/i.test(line)
  ) {
    return "text-[var(--status-warning-fg)]";
  }

  const sanitized = line.replace(/fail2ban/gi, "").replace(/\+?\d+\s*errors?/gi, "");
  if (
    /\[error\]|\[fatal\]|\[critical\]/i.test(sanitized) ||
    /\b(fatal|critical|panic|syntaxerror|runtimeerror|nullpointerexception|oom|segmentation fault)\b/i.test(sanitized) ||
    /\b(failed to bind|failed to start|failed to connect|connection refused)\b/i.test(sanitized) ||
    /level=error/i.test(sanitized)
  ) {
    return "text-[var(--status-danger-fg)]";
  }

  return "text-[var(--text-secondary)]";
}

function normalizeContainer(raw, index) {
  const name = String(raw.name || (Array.isArray(raw.Names) ? raw.Names[0] : "") || `container-${index}`)
    .replace(/^\//, "");
  const state = String(raw.state || raw.State || "").toLowerCase();
  const status = String(raw.status || raw.Status || "");
  const isRunning = state === "running" || /^up\b/i.test(status);
  return {
    id: String(raw.id || raw.Id || name),
    name,
    image: String(raw.image || raw.Image || ""),
    state: state || (isRunning ? "running" : "unknown"),
    status,
    ports: Array.isArray(raw.ports)
      ? raw.ports.join(", ")
      : typeof raw.ports === "string"
      ? raw.ports
      : "",
    isRunning,
    layer: `U${String(index + 1).padStart(2, "0")}`,
  };
}

export default function DockerRack3D({ onContainersUpdate }) {
  const [angles, setAngles] = useState({ rx: -12, ry: -22 });
  const [hoveredName, setHoveredName] = useState(null);
  const [selectedName, setSelectedName] = useState(null);
  const [isDragging, setIsDragging] = useState(false);

  // Touch-safe drag ref: solo activa rotacion horizontal si |dx| > |dy| para no secuestrar scroll vertical
  const dragRef = useRef({
    active: false,
    lockedAxis: null,
    pointerId: null,
    pointerType: "mouse",
    x: 0,
    y: 0,
    rx: -12,
    ry: -22,
  });

  const [containers, setContainers] = useState([]);
  const [loadingContainers, setLoadingContainers] = useState(true);
  const [containersError, setContainersError] = useState(null);

  const [restartingName, setRestartingName] = useState(null);
  const [actionFeedback, setActionFeedback] = useState(null);

  const [showLogs, setShowLogs] = useState(false);
  const [logs, setLogs] = useState([]);
  const [logsError, setLogsError] = useState(null);
  const [loadingLogs, setLoadingLogs] = useState(false);
  const [copiedLogs, setCopiedLogs] = useState(false);

  const logsPanelRef = useRef(null);
  const [isMobileView, setIsMobileView] = useState(
    () => typeof window !== "undefined" && window.innerWidth < 1024
  );

  useEffect(() => {
    const handleResize = () => setIsMobileView(window.innerWidth < 1024);
    window.addEventListener("resize", handleResize);
    return () => window.removeEventListener("resize", handleResize);
  }, []);

  useEffect(() => {
    if (selectedName && isMobileView) {
      const t = setTimeout(() => {
        logsPanelRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }, 120);
      return () => clearTimeout(t);
    }
    return undefined;
  }, [selectedName, isMobileView]);

  const loadContainers = useCallback(
    async (signal) => {
      try {
        const res = await fetchJson("/api/v1/docker/containers", { signal });
        if (!res.ok) {
          setContainersError(formatApiError(res.status, res.data));
          setLoadingContainers(false);
          return;
        }
        const rawList = Array.isArray(res.data)
          ? res.data
          : Array.isArray(res.data?.containers)
          ? res.data.containers
          : [];
        const normalized = rawList.map(normalizeContainer);
        setContainers(normalized);
        setContainersError(null);
        setLoadingContainers(false);
        if (onContainersUpdate) onContainersUpdate(normalized);
      } catch (err) {
        if (err.name === "AbortError") return;
        setContainersError("No se pudo conectar con /api/v1/docker/containers.");
        setLoadingContainers(false);
      }
    },
    [onContainersUpdate]
  );

  useVisibilityPolling(loadContainers, 30000, true);

  const selectedContainer = selectedName
    ? containers.find((c) => c.name === selectedName) || null
    : null;

  const loadLogs = useCallback(
    async (signal) => {
      if (!selectedName) return;
      setLoadingLogs(true);
      try {
        const res = await fetchJson(
          `/api/v1/docker/logs?container=${encodeURIComponent(selectedName)}&lines=40`,
          { signal }
        );
        if (!res.ok) {
          setLogs([]);
          setLogsError(formatApiError(res.status, res.data));
          setLoadingLogs(false);
          return;
        }
        const lines = Array.isArray(res.data?.lines) ? res.data.lines : [];
        setLogs(lines);
        setLogsError(null);
      } catch (err) {
        if (err.name === "AbortError") return;
        setLogs([]);
        setLogsError("No se pudieron obtener logs reales del contenedor.");
      } finally {
        setLoadingLogs(false);
      }
    },
    [selectedName]
  );

  useVisibilityPolling(loadLogs, 5000, Boolean(showLogs && selectedName));

  const handleCopyLogs = async () => {
    if (logs.length === 0) return;
    try {
      await navigator.clipboard.writeText(logs.join("\n"));
      setCopiedLogs(true);
      setTimeout(() => setCopiedLogs(false), 1800);
    } catch {
      setActionFeedback({ tone: "danger", msg: "No se pudo copiar al portapapeles." });
    }
  };

  const handleRestart = async (containerName) => {
    if (restartingName) return;
    setRestartingName(containerName);
    setActionFeedback({ tone: "info", msg: `Reiniciando ${containerName}...` });

    try {
      const res = await fetchJson("/api/v1/docker/restart", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ container: containerName }),
      });
      if (!res.ok) {
        throw new Error(formatApiError(res.status, res.data));
      }
      setActionFeedback({
        tone: "success",
        msg: `Contenedor ${containerName} reiniciado correctamente.`,
      });
      loadContainers();
      if (showLogs) setTimeout(() => loadLogs(), 1200);
    } catch (err) {
      setActionFeedback({
        tone: "danger",
        msg: `No se pudo reiniciar ${containerName}: ${err.message}`,
      });
    } finally {
      setRestartingName(null);
    }
  };

  const handlePointerDown = (e) => {
    dragRef.current = {
      active: true,
      lockedAxis: e.pointerType === "mouse" ? "rotate" : null,
      pointerId: e.pointerId,
      pointerType: e.pointerType,
      x: e.clientX,
      y: e.clientY,
      rx: angles.rx,
      ry: angles.ry,
    };
    if (e.pointerType === "mouse") setIsDragging(true);
  };

  const handlePointerMove = (e) => {
    const d = dragRef.current;
    if (!d.active) return;
    const dx = e.clientX - d.x;
    const dy = e.clientY - d.y;

    if (!d.lockedAxis) {
      if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return;
      if (Math.abs(dy) > Math.abs(dx)) {
        // Dejar pasar el scroll vertical nativo en iPhone 11
        d.active = false;
        setIsDragging(false);
        return;
      }
      d.lockedAxis = "rotate";
      setIsDragging(true);
    }

    setAngles({
      rx: Math.max(-35, Math.min(18, d.rx - dy * 0.2)),
      ry: Math.max(-70, Math.min(70, d.ry + dx * 0.35)),
    });
  };

  const handlePointerEnd = () => {
    dragRef.current.active = false;
    dragRef.current.lockedAxis = null;
    setIsDragging(false);
  };

  const runningCount = containers.filter((c) => c.isRunning).length;

  const unitHeight = 44;
  const gap = 4;
  const positionedUnits = containers.map((c, idx) => ({
    ...c,
    y: idx * (unitHeight + gap),
    h: unitHeight,
  }));
  const totalHeight = Math.max(180, containers.length * (unitHeight + gap) - gap);

  const renderDetailsPanel = (isMobile) => {
    if (!selectedContainer) return null;

    return (
      <div
        ref={isMobile ? logsPanelRef : null}
        onPointerDown={(e) => e.stopPropagation()}
        className={
          isMobile
            ? "w-full mt-4 flex flex-col rounded-2xl hl-glass-overlay overflow-hidden min-h-[380px] max-h-[520px]"
            : "absolute top-4 right-4 bottom-4 w-[430px] z-30 flex flex-col rounded-2xl hl-glass-overlay overflow-hidden"
        }
      >
        {/* Header del detalle */}
        <div className="p-3.5 border-b border-[var(--border-subtle)] flex items-start justify-between gap-3">
          <div className="space-y-1 min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <span className="px-2 py-0.5 rounded-md bg-[var(--bg-surface-elevated)] text-[var(--text-primary)] border border-[var(--border-default)] font-mono text-xs font-semibold">
                {selectedContainer.layer}
              </span>
              <span className="text-sm font-semibold text-[var(--text-primary)] truncate">
                {selectedContainer.name}
              </span>
              <StatusBadge
                tone={
                  restartingName === selectedContainer.name
                    ? "warning"
                    : selectedContainer.isRunning
                    ? "success"
                    : "danger"
                }
              >
                {restartingName === selectedContainer.name
                  ? "Reiniciando"
                  : selectedContainer.status || selectedContainer.state}
              </StatusBadge>
            </div>
            <div className="text-xs text-[var(--text-muted)] font-mono truncate">
              {selectedContainer.image || "Sin imagen informada"}
              {selectedContainer.id ? ` · ${selectedContainer.id.slice(0, 12)}` : ""}
            </div>
          </div>

          <button
            type="button"
            onClick={() => setSelectedName(null)}
            aria-label="Cerrar panel de contenedor"
            className="min-h-[44px] min-w-[44px] sm:min-h-[34px] sm:min-w-[34px] -m-1 flex items-center justify-center rounded-xl text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-surface-elevated)] cursor-pointer shrink-0"
          >
            <X className="w-4 h-4" aria-hidden="true" />
          </button>
        </div>

        {/* Acciones reales */}
        <div className="px-3.5 py-2.5 border-b border-[var(--border-subtle)] flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <ActionButton
              variant="secondary"
              icon={RotateCw}
              loading={restartingName === selectedContainer.name}
              onClick={() => handleRestart(selectedContainer.name)}
            >
              {restartingName === selectedContainer.name ? "Reiniciando" : "Reiniciar"}
            </ActionButton>
            {!showLogs && (
              <ActionButton variant="ghost" icon={Terminal} onClick={() => setShowLogs(true)}>
                Ver logs
              </ActionButton>
            )}
          </div>
          {selectedContainer.ports && (
            <span className="text-xs font-mono text-[var(--text-muted)] truncate max-w-[180px]">
              {selectedContainer.ports}
            </span>
          )}
        </div>

        {actionFeedback && (
          <div className="px-3.5 pt-2.5">
            <NoticeBanner tone={actionFeedback.tone} onClose={() => setActionFeedback(null)}>
              {actionFeedback.msg}
            </NoticeBanner>
          </div>
        )}

        {/* Logs reales */}
        {showLogs ? (
          <div className="flex-1 flex flex-col min-h-0 bg-[#05080d] font-mono text-xs">
            <div className="flex items-center justify-between px-3.5 py-2 border-b border-[var(--border-subtle)]">
              <span className="text-[var(--text-secondary)] truncate">
                logs // {selectedContainer.name}
              </span>
              <div className="flex items-center gap-1 shrink-0">
                <button
                  type="button"
                  onClick={() => loadLogs()}
                  aria-label="Refrescar logs"
                  className="min-h-[36px] min-w-[36px] flex items-center justify-center rounded-lg text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-white/10 cursor-pointer"
                >
                  <RefreshCw className={`w-3.5 h-3.5 ${loadingLogs ? "animate-spin text-[var(--accent-primary)]" : ""}`} aria-hidden="true" />
                </button>
                <button
                  type="button"
                  onClick={handleCopyLogs}
                  aria-label="Copiar logs"
                  className="min-h-[36px] min-w-[36px] flex items-center justify-center rounded-lg text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-white/10 cursor-pointer"
                >
                  {copiedLogs ? (
                    <Check className="w-3.5 h-3.5 text-[var(--status-success-fg)]" aria-hidden="true" />
                  ) : (
                    <Copy className="w-3.5 h-3.5" aria-hidden="true" />
                  )}
                </button>
                <button
                  type="button"
                  onClick={() => setShowLogs(false)}
                  aria-label="Ocultar logs"
                  className="min-h-[36px] min-w-[36px] flex items-center justify-center rounded-lg text-[var(--text-muted)] hover:text-[var(--status-danger-fg)] hover:bg-white/10 cursor-pointer"
                >
                  <X className="w-3.5 h-3.5" aria-hidden="true" />
                </button>
              </div>
            </div>

            <div className="flex-1 p-3 overflow-y-auto space-y-1 leading-relaxed">
              {logsError ? (
                <div className="py-6 text-center text-[var(--status-danger-fg)] flex flex-col items-center gap-2">
                  <AlertCircle className="w-5 h-5" aria-hidden="true" />
                  <span>{logsError}</span>
                </div>
              ) : loadingLogs && logs.length === 0 ? (
                <div className="py-6 text-center text-[var(--text-muted)]">Cargando logs reales...</div>
              ) : logs.length === 0 ? (
                <div className="py-6 text-center text-[var(--text-muted)]">
                  Sin líneas recientes en stdout/stderr.
                </div>
              ) : (
                logs.map((line, idx) => (
                  <div key={idx} className={`break-all px-1 rounded hover:bg-white/[0.04] ${getLogLineClass(line)}`}>
                    <span className="text-[var(--text-muted)] select-none mr-2 tabular-nums">
                      {String(idx + 1).padStart(2, "0")}
                    </span>
                    {line}
                  </div>
                ))
              )}
            </div>
          </div>
        ) : (
          <div className="p-6 text-center text-xs text-[var(--text-muted)]">
            Panel de logs oculto. Seleccioná &ldquo;Ver logs&rdquo; para leer salida en vivo.
          </div>
        )}
      </div>
    );
  };

  return (
    <section className="hl-surface hl-glass-sheen rounded-2xl p-4 sm:p-5 space-y-4 overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-white/10">
        <div className="flex items-center gap-3">
          <div className="w-9 h-9 rounded-xl bg-cyan-400/15 border border-cyan-400/30 text-cyan-300 shadow-[0_0_16px_-4px_rgba(34,211,238,0.4)] flex items-center justify-center shrink-0">
            <Server className="w-4 h-4" aria-hidden="true" />
          </div>
          <div>
            <h2 className="text-sm font-semibold text-white">Rack Docker 3D</h2>
            <p className="text-xs text-[var(--text-muted)]">
              Contenedores en vivo, logs reales y reinicio seguro
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {!containersError && !loadingContainers && (
            <StatusBadge
              dot
              tone={runningCount === containers.length && containers.length > 0 ? "success" : "warning"}
            >
              <span className="tabular-nums">
                {runningCount}/{containers.length} activos
              </span>
            </StatusBadge>
          )}
          <ActionButton
            variant="ghost"
            size="icon"
            icon={RefreshCw}
            loading={loadingContainers}
            aria-label="Actualizar contenedores"
            onClick={() => loadContainers()}
          />
        </div>
      </div>

      {containersError ? (
        <ErrorState
          title="No se pudo leer el estado de Docker"
          message={containersError}
          onRetry={() => loadContainers()}
        />
      ) : loadingContainers && containers.length === 0 ? (
        <div className="h-[260px] rounded-xl bg-white/[0.03] animate-pulse flex items-center justify-center text-xs text-[var(--text-muted)]">
          Consultando contenedores reales...
        </div>
      ) : containers.length === 0 ? (
        <div className="py-10 text-center text-sm text-[var(--text-secondary)]">
          No se informaron contenedores en el servidor.
        </div>
      ) : (
        <>
          <div
            onPointerDown={handlePointerDown}
            onPointerMove={handlePointerMove}
            onPointerUp={handlePointerEnd}
            onPointerCancel={handlePointerEnd}
            className={`w-full rounded-xl rack-stage flex items-center justify-center relative ${
              isDragging ? "drag" : ""
            }`}
          >
            <div
              className={`rack-scaler ${selectedName ? "unit-selected" : ""}`}
              style={{ "--rack-rh": `${totalHeight}px` }}
            >
              <div
                className="rack-assembly"
                style={{
                  transform: `rotateX(${angles.rx}deg) rotateY(${angles.ry}deg)`,
                }}
              >
                <div className="rack-back-grill" style={{ height: `${totalHeight}px` }} />
                <div className="rack-floor-grid" style={{ top: `${totalHeight + 20}px` }} />

                <div className="rack-box rack-post left" style={{ "--box-h": `${totalHeight}px` }}>
                  <div className="rack-fr" />
                  <div className="rack-tp" />
                  <div className="rack-sd" />
                  <div className="rack-sd-left" />
                </div>
                <div className="rack-box rack-post right" style={{ "--box-h": `${totalHeight}px` }}>
                  <div className="rack-fr" />
                  <div className="rack-tp" />
                  <div className="rack-sd" />
                  <div className="rack-sd-left" />
                </div>

                {positionedUnits.map((u) => {
                  const isHovered = hoveredName === u.name;
                  const isSelected = selectedName === u.name;
                  const isRestarting = restartingName === u.name;
                  const z = isHovered || isSelected ? 88 : 0;

                  return (
                    <button
                      type="button"
                      key={u.id}
                      onPointerEnter={() => setHoveredName(u.name)}
                      onPointerLeave={() => setHoveredName(null)}
                      onClick={(e) => {
                        e.stopPropagation();
                        setSelectedName((curr) => {
                          if (curr === u.name) return null;
                          setShowLogs(true);
                          setLogs([]);
                          setLogsError(null);
                          return u.name;
                        });
                      }}
                      aria-label={`Inspeccionar contenedor ${u.name}, estado ${u.state}`}
                      aria-pressed={isSelected}
                      style={{
                        transform: `translate3d(0px, ${u.y}px, ${z}px)`,
                        "--box-h": `${u.h}px`,
                      }}
                      className={`rack-box rack-unit-box text-left ${isSelected ? "selected" : ""} ${
                        isHovered ? "hovered" : ""
                      }`}
                    >
                      <div className="rack-fr rack-front-face">
                        <span className="rack-ear" aria-hidden="true">
                          <i />
                          <i />
                        </span>
                        <span className="text-[11px] font-mono text-[var(--text-muted)] pl-1 tabular-nums">
                          {u.layer}
                        </span>
                        <span
                          className={`w-2 h-2 rounded-full shrink-0 ${
                            isRestarting
                              ? "bg-[#e2e870] shadow-[0_0_8px_#e2e870]"
                              : u.isRunning
                              ? "bg-emerald-400 shadow-[0_0_8px_#34d399]"
                              : "bg-rose-400 shadow-[0_0_8px_#fb7185]"
                          }`}
                          aria-hidden="true"
                        />
                        <div className="flex flex-col min-w-0 flex-1 pr-2 leading-tight">
                          <span className="font-semibold text-xs text-[var(--text-primary)] truncate">
                            {u.name}
                          </span>
                          <span className="text-[11px] font-mono text-[var(--text-muted)] truncate">
                            {isRestarting ? "Reiniciando..." : u.status || u.state}
                          </span>
                        </div>
                        <span className="rack-ear right" aria-hidden="true">
                          <i />
                          <i />
                        </span>
                      </div>

                      <div className="rack-tp" />
                      <div className="rack-bt" />
                      <div className="rack-sd" />
                      <div className="rack-sd-left" />
                    </button>
                  );
                })}
              </div>
            </div>

            {!isMobileView && renderDetailsPanel(false)}
          </div>

          <div className="text-xs text-[var(--text-muted)] flex flex-wrap items-center justify-between gap-2">
            <span>Tocá cualquier unidad para ver logs reales o reiniciar. Arrastrá horizontalmente para girar el bastidor.</span>
            <button
              type="button"
              onClick={() => setAngles({ rx: -12, ry: -22 })}
              className="text-[var(--accent-soft-text)] hover:underline cursor-pointer"
            >
              Centrar vista
            </button>
          </div>

          {isMobileView && renderDetailsPanel(true)}
        </>
      )}
    </section>
  );
}
