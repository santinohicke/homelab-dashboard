import React, { useState, useEffect, useMemo, useCallback } from "react";
import {
  Cpu, Thermometer, Layers, Wifi, Activity, RefreshCw, RotateCw, ArrowDown, ArrowUp, Timer
} from "lucide-react";
import {
  MetricTile, ActionButton, EmptyState, ErrorState, NoticeBanner
} from "./components/ui/index.js";
import { fetchJson, formatApiError } from "./utils/polling.js";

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

function computeStats(data, decimals = 1) {
  const vals = data.map((d) => Number(d.val)).filter((n) => Number.isFinite(n));
  if (vals.length === 0) return { current: null, min: null, avg: null, max: null };
  const sum = vals.reduce((a, b) => a + b, 0);
  const fmt = (n) => Number(n.toFixed(decimals));
  return {
    current: fmt(vals[vals.length - 1]),
    min: fmt(Math.min(...vals)),
    avg: fmt(sum / vals.length),
    max: fmt(Math.max(...vals)),
  };
}

const CHART_COLORS = {
  cyan: { stroke: "#22d3ee", fill: "#06b6d4" },
  emerald: { stroke: "#34d399", fill: "#10b981" },
  lime: { stroke: "#e2e870", fill: "#c6cf4b" },
  rose: { stroke: "#fb7185", fill: "#f43f5e" },
};

function GlassAreaChart({
  title,
  subtitle,
  unit = "",
  decimals = 1,
  color = "cyan",
  data = [],
  secondaryLabel,
  secondaryColor = "emerald",
  comparePrevious = false,
}) {
  const [hoverIndex, setHoverIndex] = useState(null);

  const c1 = CHART_COLORS[color] || CHART_COLORS.cyan;
  const c2 = CHART_COLORS[secondaryColor] || CHART_COLORS.emerald;
  const gradId = title.replace(/[^a-zA-Z0-9]/g, "").toLowerCase();

  const width = 500;
  const height = 144;
  const paddingY = 16;
  const chartHeight = height - paddingY * 2;

  const stats = useMemo(() => computeStats(data, decimals), [data, decimals]);
  const hasSeries2 = useMemo(() => data.some((d) => typeof d.val2 === "number"), [data]);
  const hasPrevSeries = useMemo(
    () => comparePrevious && data.some((d) => typeof d.prevVal === "number"),
    [comparePrevious, data]
  );

  const { points1, points2, pointsPrev } = useMemo(() => {
    if (!data.length) return { points1: [], points2: [], pointsPrev: [] };
    const allVals = data.flatMap((d) => {
      const list = [Number(d.val)];
      if (typeof d.val2 === "number") list.push(d.val2);
      if (hasPrevSeries && typeof d.prevVal === "number") list.push(d.prevVal);
      return list.filter((n) => Number.isFinite(n));
    });
    const minV = Math.min(...allVals);
    const maxV = Math.max(...allVals);
    const span = maxV - minV || 1;
    const stepX = width / Math.max(1, data.length - 1);

    const toY = (v) => paddingY + chartHeight - ((v - minV) / span) * chartHeight;

    const p1 = data.map((d, i) => ({ x: i * stepX, y: toY(Number(d.val) || 0), raw: d }));
    const p2 = hasSeries2
      ? data.map((d, i) => ({ x: i * stepX, y: toY(Number(d.val2) || 0), raw: d }))
      : [];
    const pPrev = hasPrevSeries
      ? data
          .map((d, i) =>
            typeof d.prevVal === "number" ? { x: i * stepX, y: toY(d.prevVal), rawVal: d.prevVal } : null
          )
          .filter(Boolean)
      : [];
    return { points1: p1, points2: p2, pointsPrev: pPrev };
  }, [data, hasSeries2, hasPrevSeries, chartHeight]);

  const path1 = getSvgPath(points1);
  const area1 = getSvgAreaPath(points1, height);
  const path2 = hasSeries2 ? getSvgPath(points2) : "";
  const area2 = hasSeries2 ? getSvgAreaPath(points2, height) : "";
  const pathPrev = hasPrevSeries && pointsPrev.length > 1 ? getSvgPath(pointsPrev) : "";

  const activePoint = hoverIndex !== null && points1[hoverIndex] ? points1[hoverIndex] : null;
  const activePoint2 = hoverIndex !== null && points2[hoverIndex] ? points2[hoverIndex] : null;

  const handlePointerUpdate = (e) => {
    if (!data.length) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const relX = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
    const idx = Math.min(data.length - 1, Math.max(0, Math.round(relX * (data.length - 1))));
    setHoverIndex(idx);
  };

  return (
    <article className="hl-surface rounded-2xl p-4 sm:p-5 flex flex-col justify-between gap-3.5 min-w-0">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="text-sm font-semibold text-[var(--text-primary)]">{title}</h3>
          {subtitle && <p className="text-xs text-[var(--text-muted)] mt-0.5">{subtitle}</p>}
        </div>

        <div className="flex items-baseline gap-1.5 tabular-nums shrink-0">
          <span className="text-xl font-bold text-[var(--text-primary)]">
            {activePoint ? activePoint.raw.val : stats.current ?? "—"}
          </span>
          <span className="text-xs text-[var(--text-muted)]">{unit}</span>
          {hasSeries2 && secondaryLabel && (
            <span className="text-xs text-[var(--status-success-fg)] font-medium ml-1">
              / {activePoint2 ? activePoint2.raw.val2 : data[data.length - 1]?.val2 ?? "—"} {unit}
            </span>
          )}
        </div>
      </div>

      {data.length === 0 ? (
        <div className="h-[144px] rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] flex items-center justify-center text-xs text-[var(--text-muted)]">
          Sin muestras en este intervalo
        </div>
      ) : (
        <div
          className="relative w-full h-[144px] overflow-hidden rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] p-1 touch-pan-y"
          onPointerDown={handlePointerUpdate}
          onPointerMove={handlePointerUpdate}
          onPointerLeave={() => setHoverIndex(null)}
          onPointerCancel={() => setHoverIndex(null)}
        >
          <svg
            viewBox={`0 0 ${width} ${height}`}
            preserveAspectRatio="none"
            className="w-full h-full overflow-visible"
            role="img"
            aria-label={`Gráfico de ${title}`}
          >
            <defs>
              <linearGradient id={`grad1-${gradId}`} x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor={c1.fill} stopOpacity="0.32" />
                <stop offset="100%" stopColor={c1.fill} stopOpacity="0.01" />
              </linearGradient>
              {hasSeries2 && (
                <linearGradient id={`grad2-${gradId}`} x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={c2.fill} stopOpacity="0.24" />
                  <stop offset="100%" stopColor={c2.fill} stopOpacity="0.01" />
                </linearGradient>
              )}
            </defs>

            <line x1="0" y1={paddingY} x2={width} y2={paddingY} stroke="rgba(186,230,253,0.08)" strokeDasharray="3 3" />
            <line x1="0" y1={height / 2} x2={width} y2={height / 2} stroke="rgba(186,230,253,0.08)" strokeDasharray="3 3" />
            <line x1="0" y1={height - paddingY} x2={width} y2={height - paddingY} stroke="rgba(186,230,253,0.08)" strokeDasharray="3 3" />

            {hasSeries2 && (
              <>
                <path d={area2} fill={`url(#grad2-${gradId})`} />
                <path d={path2} fill="none" stroke={c2.stroke} strokeWidth="2" strokeLinecap="round" />
              </>
            )}

            {pathPrev && (
              <path
                d={pathPrev}
                fill="none"
                stroke="rgba(168,184,204,0.45)"
                strokeWidth="1.75"
                strokeDasharray="4 4"
              />
            )}

            <path d={area1} fill={`url(#grad1-${gradId})`} />
            <path d={path1} fill="none" stroke={c1.stroke} strokeWidth="2.25" strokeLinecap="round" />

            {activePoint && (
              <>
                <line
                  x1={activePoint.x}
                  y1={0}
                  x2={activePoint.x}
                  y2={height}
                  stroke="rgba(186,230,253,0.35)"
                  strokeWidth="1.25"
                  strokeDasharray="2 2"
                />
                <circle cx={activePoint.x} cy={activePoint.y} r="4" fill="#f8fafc" stroke={c1.stroke} strokeWidth="2" />
                {activePoint2 && (
                  <circle cx={activePoint2.x} cy={activePoint2.y} r="3.5" fill="#f8fafc" stroke={c2.stroke} strokeWidth="2" />
                )}
              </>
            )}
          </svg>

          {activePoint && (
            <div
              className="absolute top-2 pointer-events-none px-2.5 py-1 rounded-lg bg-[#070b10]/95 border border-[var(--border-default)] text-xs font-mono flex items-center gap-2 -translate-x-1/2 tabular-nums"
              style={{ left: `${Math.min(82, Math.max(18, (activePoint.x / width) * 100))}%` }}
            >
              <span className="text-[var(--text-muted)]">{activePoint.raw.time}</span>
              <span className="text-[var(--accent-primary)] font-semibold">
                {activePoint.raw.val} {unit}
              </span>
              {hasSeries2 && (
                <span className="text-[var(--status-success-fg)] font-semibold">
                  / {activePoint2?.raw.val2} {unit}
                </span>
              )}
              {hasPrevSeries && typeof activePoint.raw.prevVal === "number" && (
                <span className="text-[var(--text-secondary)] border-l border-[var(--border-subtle)] pl-2">
                  Prev: {activePoint.raw.prevVal} {unit}
                </span>
              )}
            </div>
          )}
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-[var(--border-subtle)] text-xs text-[var(--text-muted)] tabular-nums">
        <div className="flex items-center gap-3">
          <span>
            Mín: <strong className="text-[var(--text-primary)] font-medium">{stats.min ?? "—"}{stats.min !== null ? ` ${unit}` : ""}</strong>
          </span>
          <span>
            Prom: <strong className="text-[var(--text-primary)] font-medium">{stats.avg ?? "—"}{stats.avg !== null ? ` ${unit}` : ""}</strong>
          </span>
          <span>
            Máx: <strong className="text-[var(--text-primary)] font-medium">{stats.max ?? "—"}{stats.max !== null ? ` ${unit}` : ""}</strong>
          </span>
        </div>
        {data.length > 0 && (
          <span>
            {data[0]?.time} — {data[data.length - 1]?.time}
          </span>
        )}
      </div>
    </article>
  );
}

const RANGES = [
  { id: "1h", label: "1H" },
  { id: "24h", label: "24H" },
  { id: "7d", label: "7D" },
  { id: "30d", label: "30D" },
  { id: "historic", label: "Histórico" },
];

export default function HomelabMetricsObservatory({ systemStats }) {
  const [timeRange, setTimeRange] = useState("24h");
  const [comparePrevious, setComparePrevious] = useState(false);

  const [telemetry, setTelemetry] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [reloadTick, setReloadTick] = useState(0);

  const [speedData, setSpeedData] = useState(null);
  const [runningSpeed, setRunningSpeed] = useState(false);
  const [speedNotice, setSpeedNotice] = useState(null);

  useEffect(() => {
    const ctrl = new AbortController();
    const load = async () => {
      try {
        const [telRes, spRes] = await Promise.all([
          fetchJson(`/api/v1/telemetry?range=${encodeURIComponent(timeRange)}`, { signal: ctrl.signal }),
          fetchJson("/api/v1/network/speedtest", { signal: ctrl.signal }),
        ]);

        if (!telRes.ok) throw new Error(formatApiError(telRes.status, telRes.data));
        setTelemetry(telRes.data);
        if (spRes.ok && spRes.data) setSpeedData(spRes.data);
        setError(null);
      } catch (err) {
        if (err.name === "AbortError") return;
        setError(err.message || "No se pudo cargar la telemetría histórica.");
      } finally {
        if (!ctrl.signal.aborted) setLoading(false);
      }
    };
    load();
    return () => ctrl.abort();
  }, [timeRange, reloadTick]);

  const handleRunSpeedtest = useCallback(async () => {
    if (runningSpeed) return;
    setRunningSpeed(true);
    setSpeedNotice(null);
    try {
      const res = await fetchJson("/api/v1/actions/speedtest", { method: "POST" });
      if (!res.ok) throw new Error(formatApiError(res.status, res.data));
      const r = res.data?.result;
      setSpeedNotice({
        tone: "success",
        text: r
          ? `Speedtest completado: ↓ ${r.download_mbps} Mbps · Ping ${r.ping_cf_ms} ms`
          : "Speedtest completado.",
      });
      setReloadTick((v) => v + 1);
    } catch (err) {
      setSpeedNotice({ tone: "danger", text: `Error al ejecutar speedtest: ${err.message}` });
    } finally {
      setRunningSpeed(false);
    }
  }, [runningSpeed]);

  const latestSpeed = speedData?.latest || null;
  const cpuSeries = telemetry?.cpu || [];
  const ramSeries = telemetry?.ram || [];
  const tempSeries = telemetry?.temp || [];
  const netSeries = telemetry?.network || [];
  const latSeries = telemetry?.latency || [];

  return (
    <div className="space-y-6">
      {/* Controles de intervalo */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="hl-surface flex items-center gap-1 p-1 rounded-2xl overflow-x-auto no-scrollbar max-w-full">
          {RANGES.map((p) => (
            <button
              key={p.id}
              type="button"
              onClick={() => {
                setLoading(true);
                setTimeRange(p.id);
              }}
              className={`min-h-[44px] sm:min-h-[36px] px-3.5 rounded-xl text-xs font-medium cursor-pointer border transition-all whitespace-nowrap ${
                timeRange === p.id
                  ? "hl-tab-active"
                  : "text-[var(--text-secondary)] border-transparent hover:text-white hover:bg-white/[0.06]"
              }`}
            >
              {p.label}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <ActionButton
            variant={comparePrevious ? "secondary" : "ghost"}
            icon={RotateCw}
            onClick={() => setComparePrevious((v) => !v)}
            title="Superpone mediciones reales de 24 h antes donde estén disponibles (CPU)"
          >
            Comparar 24h previas
          </ActionButton>
          <ActionButton
            variant="ghost"
            size="icon"
            icon={RefreshCw}
            loading={loading}
            aria-label="Actualizar telemetría"
            onClick={() => {
              setLoading(true);
              setReloadTick((v) => v + 1);
            }}
          />
        </div>
      </div>

      {/* KPIs en vivo reales */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3.5">
        <MetricTile
          label="CPU en vivo"
          value={systemStats?.cpu_percent !== undefined ? systemStats.cpu_percent : "—"}
          unit="%"
          icon={Cpu}
          iconTone="cyan"
          tone="accent"
          subtext={telemetry ? `${telemetry.samples_count ?? 0} muestras` : "Consultando..."}
        />
        <MetricTile
          label="Temperatura CPU"
          value={systemStats?.temperature_c !== undefined ? systemStats.temperature_c : "—"}
          unit="°C"
          icon={Thermometer}
          iconTone={
            systemStats?.temperature_c >= 75
              ? "rose"
              : systemStats?.temperature_c >= 62
              ? "lime"
              : "emerald"
          }
          tone={
            systemStats?.temperature_c >= 75
              ? "danger"
              : systemStats?.temperature_c >= 62
              ? "warning"
              : "success"
          }
          subtext="Sensor térmico del host"
        />
        <MetricTile
          label="RAM usada"
          value={
            systemStats?.memory
              ? (systemStats.memory.used_mb / 1024).toFixed(2)
              : "—"
          }
          unit={systemStats?.memory ? `/ ${(systemStats.memory.total_mb / 1024).toFixed(1)} GB` : "GB"}
          icon={Layers}
          iconTone="sky"
          subtext={systemStats?.memory ? `${systemStats.memory.percent}% en uso` : "Sin datos"}
        />
        <MetricTile
          label="Latencia ping"
          value={systemStats?.latency_ms !== undefined ? Math.round(systemStats.latency_ms) : "—"}
          unit="ms"
          icon={Activity}
          iconTone="emerald"
          tone="success"
          subtext={systemStats?.uptime?.formatted ? `Uptime ${systemStats.uptime.formatted}` : "Sin datos"}
        />
      </div>

      {/* 5 graficos historicos reales desde /api/v1/telemetry */}
      {error ? (
        <ErrorState
          title="No se pudo cargar la telemetría"
          message={error}
          onRetry={() => {
            setLoading(true);
            setReloadTick((v) => v + 1);
          }}
        />
      ) : loading && !telemetry ? (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {Array.from({ length: 4 }).map((_, i) => (
            <div key={i} className="hl-surface rounded-2xl h-60 animate-pulse" />
          ))}
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          <GlassAreaChart
            title="Uso de CPU"
            subtitle="Porcentaje de carga del host (metrics.db)"
            unit="%"
            decimals={1}
            color="cyan"
            data={cpuSeries}
            comparePrevious={comparePrevious}
          />
          <GlassAreaChart
            title="Memoria RAM usada"
            subtitle="Consumo residente en GB (metrics.db)"
            unit="GB"
            decimals={2}
            color="emerald"
            data={ramSeries}
          />
          <GlassAreaChart
            title="Temperatura CPU"
            subtitle="Lectura térmica real en grados Celsius"
            unit="°C"
            decimals={1}
            color="lime"
            data={tempSeries}
          />
          <GlassAreaChart
            title="Tráfico de red (RX / TX)"
            subtitle="Cian: descarga (RX) · Verde: subida (TX) en KB/s"
            unit="KB/s"
            decimals={1}
            color="cyan"
            secondaryLabel="TX"
            secondaryColor="emerald"
            data={netSeries}
          />
          <div className="lg:col-span-2">
            <GlassAreaChart
              title="Latencia de red"
              subtitle="Tiempo de respuesta ICMP en milisegundos"
              unit="ms"
              decimals={1}
              color="cyan"
              data={latSeries}
            />
          </div>
        </div>
      )}

      {/* Speedtest real (/api/v1/network/speedtest) */}
      <section className="hl-surface rounded-2xl p-4 sm:p-5 space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div className="space-y-0.5">
            <h2 className="text-sm font-semibold text-[var(--text-primary)] flex items-center gap-2">
              <Wifi className="w-4 h-4 text-[var(--accent-primary)]" aria-hidden="true" />
              <span>Medición de ancho de banda y latencia</span>
            </h2>
            <p className="text-xs text-[var(--text-muted)] tabular-nums">
              {latestSpeed?.time_str
                ? `Última medición real: ${latestSpeed.time_str}`
                : "Sin mediciones registradas todavía"}
            </p>
          </div>
          <ActionButton
            variant="primary"
            icon={RotateCw}
            loading={runningSpeed}
            onClick={handleRunSpeedtest}
          >
            {runningSpeed ? "Midiendo..." : "Ejecutar speedtest"}
          </ActionButton>
        </div>

        {speedNotice && (
          <NoticeBanner tone={speedNotice.tone} onClose={() => setSpeedNotice(null)}>
            {speedNotice.text}
          </NoticeBanner>
        )}

        {latestSpeed ? (
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <MetricTile
              label="Descarga"
              value={latestSpeed.download_mbps ?? "—"}
              unit="Mbps"
              icon={ArrowDown}
              tone="accent"
            />
            <MetricTile
              label="Ping Cloudflare"
              value={latestSpeed.ping_cf_ms ?? "—"}
              unit="ms"
              icon={Timer}
            />
            <MetricTile
              label="Ping Gateway"
              value={latestSpeed.ping_gw_ms ?? latestSpeed.dns_ms ?? "—"}
              unit="ms"
              icon={ArrowUp}
            />
          </div>
        ) : (
          <EmptyState
            icon={Wifi}
            title="Sin mediciones de speedtest"
            description="Ejecutá una medición real para registrar descarga y latencia en el servidor."
          />
        )}
      </section>
    </div>
  );
}
