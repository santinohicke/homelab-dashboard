import React, { useState, useEffect, useMemo, useCallback } from "react";
import {
  Cpu, Zap, Activity, RefreshCw, Database, Play, Terminal
} from "lucide-react";
import {
  MetricTile, StatusBadge, ActionButton, EmptyState, ErrorState, NoticeBanner
} from "./components/ui/index.js";
import { fetchJson, formatApiError, useVisibilityPolling } from "./utils/polling.js";

function getSvgPath(points) {
  if (!points || points.length === 0) return "";
  return points.reduce((acc, point, i, arr) => {
    if (i === 0) return `M ${point.x.toFixed(1)},${point.y.toFixed(1)}`;
    const prev = arr[i - 1];
    const cpX = prev.x + (point.x - prev.x) / 2;
    return `${acc} C ${cpX.toFixed(1)},${prev.y.toFixed(1)} ${cpX.toFixed(1)},${point.y.toFixed(1)} ${point.x.toFixed(1)},${point.y.toFixed(1)}`;
  }, "");
}

function getSvgAreaPath(points, height) {
  if (!points || points.length === 0) return "";
  const linePath = getSvgPath(points);
  const first = points[0];
  const last = points[points.length - 1];
  return `${linePath} L ${last.x.toFixed(1)},${height} L ${first.x.toFixed(1)},${height} Z`;
}

const RANGES = [
  { id: "24h", label: "24H" },
  { id: "7d", label: "7D" },
  { id: "30d", label: "30D" },
  { id: "historic", label: "Histórico" },
];

export default function AIObservatory() {
  const [stats, setStats] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [testingAI, setTestingAI] = useState(false);
  const [testResult, setTestResult] = useState(null);
  const [hoverIndex, setHoverIndex] = useState(null);
  const [secondsRemaining, setSecondsRemaining] = useState(0);
  const [timeRange, setTimeRange] = useState("24h");

  const loadStats = useCallback(
    async (signal) => {
      try {
        const res = await fetchJson(`/api/v1/ai/stats?range=${encodeURIComponent(timeRange)}`, {
          signal,
        });
        if (!res.ok) throw new Error(formatApiError(res.status, res.data));
        setStats(res.data);
        if (typeof res.data?.usage_current?.seconds_to_daily_reset === "number") {
          setSecondsRemaining(res.data.usage_current.seconds_to_daily_reset);
        }
        setError(null);
      } catch (err) {
        if (err.name === "AbortError") return;
        setError(err.message || "No se pudo conectar con la telemetría de IA.");
      } finally {
        setLoading(false);
      }
    },
    [timeRange]
  );

  useVisibilityPolling(loadStats, 15000, true);

  useEffect(() => {
    const timer = setInterval(() => {
      setSecondsRemaining((prev) => Math.max(0, prev - 1));
    }, 1000);
    return () => clearInterval(timer);
  }, []);

  const formatCountdown = (secs) => {
    const h = Math.floor(secs / 3600);
    const m = Math.floor((secs % 3600) / 60);
    const s = secs % 60;
    return `${String(h).padStart(2, "0")}h ${String(m).padStart(2, "0")}m ${String(s).padStart(2, "0")}s`;
  };

  const handleTestInference = async () => {
    if (testingAI) return;
    setTestingAI(true);
    setTestResult(null);
    try {
      const res = await fetchJson("/api/v1/ai/test", { method: "POST" });
      if (!res.ok) throw new Error(formatApiError(res.status, res.data));
      setTestResult(res.data);
      loadStats();
    } catch (err) {
      setTestResult({ status: "error", message: err.message });
    } finally {
      setTestingAI(false);
    }
  };

  const chartHeight = 160;
  const chartWidth = 700;
  const paddingX = 20;
  const paddingY = 24;

  const chartData = useMemo(() => stats?.hourly_chart || [], [stats]);

  const maxTokens = useMemo(() => {
    if (!chartData.length) return 100;
    const max = Math.max(...chartData.map((d) => d.tokens || 0));
    return max > 0 ? Math.ceil(max * 1.2) : 100;
  }, [chartData]);

  const points = useMemo(() => {
    if (!chartData.length) return [];
    const stepX = (chartWidth - paddingX * 2) / Math.max(1, chartData.length - 1);
    const usableHeight = chartHeight - paddingY * 2;
    return chartData.map((d, i) => ({
      x: paddingX + i * stepX,
      y: chartHeight - paddingY - ((d.tokens || 0) / maxTokens) * usableHeight,
      data: d,
    }));
  }, [chartData, maxTokens]);

  const linePath = useMemo(() => getSvgPath(points), [points]);
  const areaPath = useMemo(() => getSvgAreaPath(points, chartHeight - paddingY), [points]);

  const handlePointerScrub = (e) => {
    if (!points.length) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const relX = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
    const idx = Math.min(points.length - 1, Math.max(0, Math.round(relX * (points.length - 1))));
    setHoverIndex(idx);
  };

  const today = stats?.usage_today || null;
  const rpdLimit = stats?.limits?.rpd_limit || 1500;
  const tpmLimit = stats?.limits?.tpm_limit || 1000000;
  const rpmLimit = stats?.limits?.rpm_limit || 15;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="text-xs text-[var(--text-secondary)] tabular-nums">
          <span>{stats?.model ? `Modelo: ${stats.model}` : "Telemetría Gemini (Free Tier)"}</span>
          {secondsRemaining > 0 && (
            <span> · Reseteo en {formatCountdown(secondsRemaining)}</span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <ActionButton
            variant="primary"
            icon={Play}
            loading={testingAI}
            onClick={handleTestInference}
          >
            {testingAI ? "Ejecutando..." : "Test de inferencia"}
          </ActionButton>
          <ActionButton
            variant="ghost"
            size="icon"
            icon={RefreshCw}
            loading={loading}
            aria-label="Actualizar cuota IA"
            onClick={() => {
              setLoading(true);
              loadStats();
            }}
          />
        </div>
      </div>

      {testResult && (
        <NoticeBanner
          tone={testResult.status === "ok" ? "success" : "danger"}
          onClose={() => setTestResult(null)}
        >
          {testResult.status === "ok"
            ? `Inferencia OK (${testResult.latency_ms} ms, ${testResult.total_tokens} tokens): "${testResult.answer}"`
            : `Error en inferencia: ${testResult.message}`}
        </NoticeBanner>
      )}

      {error ? (
        <ErrorState
          title="No se pudo cargar la telemetría de IA"
          message={error}
          onRetry={() => {
            setLoading(true);
            loadStats();
          }}
        />
      ) : (
        <>
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3.5">
            <MetricTile
              label="Peticiones hoy (RPD)"
              value={today ? today.requests : "—"}
              unit={`/ ${rpdLimit.toLocaleString("es-AR")}`}
              icon={Zap}
              iconTone={today && today.percent_used >= 80 ? "lime" : "cyan"}
              tone={today && today.percent_used >= 80 ? "warning" : "accent"}
              progress={today ? today.percent_used : undefined}
              progressTone={today && today.percent_used >= 80 ? "warning" : "accent"}
              subtext={
                today
                  ? `${today.requests_remaining.toLocaleString("es-AR")} restantes`
                  : "Sin datos"
              }
            />
            <MetricTile
              label="Tokens hoy"
              value={today ? today.total_tokens.toLocaleString("es-AR") : "—"}
              icon={Cpu}
              iconTone="sky"
              tone="accent"
              subtext={
                today
                  ? `Prompt ${today.prompt_tokens.toLocaleString("es-AR")} · Salida ${today.completion_tokens.toLocaleString("es-AR")}`
                  : `Límite ${tpmLimit.toLocaleString("es-AR")} TPM`
              }
            />
            <MetricTile
              label="Tasa actual (RPM)"
              value={stats?.usage_current ? stats.usage_current.rpm : "—"}
              unit={`/ ${rpmLimit}`}
              icon={Activity}
              iconTone="emerald"
              tone="success"
              subtext={
                today ? `Latencia prom. ${today.avg_latency_sec}s` : "Sin datos"
              }
            />
            <MetricTile
              label="Acumulado histórico"
              value={
                stats?.all_time
                  ? (stats.all_time.total_tokens || 0).toLocaleString("es-AR")
                  : "—"
              }
              icon={Database}
              iconTone="cyan"
              subtext={
                stats?.all_time
                  ? `${stats.all_time.total_requests || 0} llamadas totales`
                  : "Sin datos"
              }
            />
          </div>

          {/* Curva de tokens con soporte tactil */}
          <section className="hl-surface rounded-2xl p-4 sm:p-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="text-sm font-semibold text-[var(--text-primary)]">
                  Consumo de tokens
                </h2>
                <p className="text-xs text-[var(--text-muted)] tabular-nums">
                  Escala máx.: {maxTokens.toLocaleString("es-AR")} tokens
                </p>
              </div>

              <div className="flex items-center gap-1 p-1 rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)]">
                {RANGES.map((p) => (
                  <button
                    key={p.id}
                    type="button"
                    onClick={() => {
                      setLoading(true);
                      setTimeRange(p.id);
                    }}
                    className={`min-h-[36px] px-3 rounded-lg text-xs font-medium cursor-pointer border transition-colors ${
                      timeRange === p.id
                        ? "bg-[var(--accent-soft-bg)] text-[var(--accent-soft-text)] border-[var(--accent-soft-border)]"
                        : "text-[var(--text-secondary)] border-transparent hover:text-[var(--text-primary)]"
                    }`}
                  >
                    {p.label}
                  </button>
                ))}
              </div>
            </div>

            {points.length === 0 ? (
              <div className="h-44 rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] flex items-center justify-center text-xs text-[var(--text-muted)]">
                Sin actividad de tokens en este intervalo
              </div>
            ) : (
              <div
                className="relative w-full h-44 overflow-hidden rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] touch-pan-y"
                onPointerDown={handlePointerScrub}
                onPointerMove={handlePointerScrub}
                onPointerLeave={() => setHoverIndex(null)}
                onPointerCancel={() => setHoverIndex(null)}
              >
                <svg
                  viewBox={`0 0 ${chartWidth} ${chartHeight}`}
                  className="w-full h-full overflow-visible"
                  preserveAspectRatio="none"
                  role="img"
                  aria-label="Curva de consumo de tokens de IA"
                >
                  <defs>
                    <linearGradient id="aiCyanGrad" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="0%" stopColor="#06b6d4" stopOpacity="0.34" />
                      <stop offset="100%" stopColor="#06b6d4" stopOpacity="0.01" />
                    </linearGradient>
                  </defs>

                  {[0, 0.33, 0.66, 1].map((pct, idx) => {
                    const y = paddingY + (chartHeight - paddingY * 2) * pct;
                    return (
                      <line
                        key={idx}
                        x1={paddingX}
                        y1={y}
                        x2={chartWidth - paddingX}
                        y2={y}
                        stroke="rgba(186,230,253,0.08)"
                        strokeDasharray="4 4"
                      />
                    );
                  })}

                  {areaPath && <path d={areaPath} fill="url(#aiCyanGrad)" />}
                  {linePath && (
                    <path
                      d={linePath}
                      fill="none"
                      stroke="#22d3ee"
                      strokeWidth="2.25"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    />
                  )}

                  {hoverIndex !== null && points[hoverIndex] && (
                    <circle
                      cx={points[hoverIndex].x}
                      cy={points[hoverIndex].y}
                      r={4.5}
                      fill="#f8fafc"
                      stroke="#22d3ee"
                      strokeWidth={2}
                    />
                  )}
                </svg>

                {hoverIndex !== null && points[hoverIndex] && (
                  <div
                    className="absolute top-2 pointer-events-none -translate-x-1/2 px-2.5 py-1 rounded-lg bg-[#070b10]/95 border border-[var(--border-default)] text-xs font-mono tabular-nums flex items-center gap-2"
                    style={{
                      left: `${Math.min(82, Math.max(18, (points[hoverIndex].x / chartWidth) * 100))}%`,
                    }}
                  >
                    <span className="text-[var(--text-muted)]">{points[hoverIndex].data.time}</span>
                    <span className="text-[var(--accent-primary)] font-semibold">
                      {(points[hoverIndex].data.tokens || 0).toLocaleString("es-AR")} tok
                    </span>
                    <span className="text-[var(--text-secondary)]">
                      ({points[hoverIndex].data.requests} req)
                    </span>
                  </div>
                )}
              </div>
            )}
          </section>

          {/* Registro de consultas */}
          <section className="space-y-3">
            <h2 className="text-sm font-semibold text-[var(--text-primary)] flex items-center gap-2">
              <Terminal className="w-4 h-4 text-[var(--accent-primary)]" aria-hidden="true" />
              <span>Consultas recientes ({stats?.recent_logs?.length || 0})</span>
            </h2>

            {!stats?.recent_logs || stats.recent_logs.length === 0 ? (
              <EmptyState
                icon={Terminal}
                title="Sin consultas registradas"
                description="Ejecutá un test de inferencia o un rastreo para ver el historial."
              />
            ) : (
              <div className="hl-surface rounded-2xl overflow-hidden">
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[600px] text-left text-xs">
                    <thead>
                      <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                        <th className="py-3 px-4 font-medium">Hora</th>
                        <th className="py-3 px-3 font-medium">Operación</th>
                        <th className="py-3 px-3 font-medium">Modelo</th>
                        <th className="py-3 px-3 font-medium text-right">Tokens</th>
                        <th className="py-3 px-3 font-medium text-right">Latencia</th>
                        <th className="py-3 px-4 font-medium text-right">Estado</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--border-subtle)] font-mono tabular-nums">
                      {stats.recent_logs.map((log) => (
                        <tr key={log.id} className="hover:bg-[var(--bg-surface-elevated)]/60">
                          <td className="py-2.5 px-4 text-[var(--text-muted)] whitespace-nowrap">
                            {log.time_str}
                          </td>
                          <td className="py-2.5 px-3 font-sans text-[var(--text-primary)] max-w-[240px] truncate">
                            {log.purpose}
                          </td>
                          <td className="py-2.5 px-3 text-[var(--accent-soft-text)]">
                            {log.model}
                          </td>
                          <td className="py-2.5 px-3 text-right text-[var(--text-primary)]">
                            {(log.total_tokens || 0).toLocaleString("es-AR")}
                          </td>
                          <td className="py-2.5 px-3 text-right text-[var(--text-secondary)]">
                            {log.latency_sec}s
                          </td>
                          <td className="py-2.5 px-4 text-right">
                            <StatusBadge tone={log.status === "ok" ? "success" : "danger"}>
                              {log.status === "ok" ? "OK" : "Error"}
                            </StatusBadge>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
