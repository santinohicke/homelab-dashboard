import React, { useState, useEffect, useCallback, useRef, lazy, Suspense } from "react";
import {
  Activity, Server, Cpu, HardDrive, Shield, Lock, Zap,
  RefreshCw, Clock, Layers, Sliders, Play, Pause, Radar, Thermometer,
  ArrowUpRight, CloudSun, AlertTriangle, Share2, CalendarDays, CheckCircle2, Wifi
} from "lucide-react";
import {
  PageHeader, MetricTile, StatusBadge, ActionButton, NoticeBanner, BottomTabBar
} from "./components/ui/index.js";
import DockerRack3D from "./components/DockerRack3D.jsx";
import {
  fetchJson, formatApiError, formatArgentinaTime, useVisibilityPolling
} from "./utils/polling.js";

const AgentRadar = lazy(() => import("./AgentRadar.jsx"));
const EventRadar = lazy(() => import("./EventRadar.jsx"));
const DropZone = lazy(() => import("./DropZone.jsx"));
const HomelabMetricsObservatory = lazy(() => import("./MetricsObservatory.jsx"));
const NetworkSecurityPanel = lazy(() => import("./NetworkSecurityPanel.jsx"));
const BackupsManager = lazy(() => import("./BackupsManager.jsx"));
const AIObservatory = lazy(() => import("./AIObservatory.jsx"));

function TabLoadingFallback() {
  return (
    <div className="hl-surface rounded-2xl p-6 space-y-3 animate-pulse" aria-busy="true">
      <div className="h-5 w-44 rounded-lg bg-white/10" />
      <div className="h-3 w-72 max-w-full rounded-lg bg-white/[0.06]" />
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 pt-2">
        <div className="h-24 rounded-xl bg-white/[0.05]" />
        <div className="h-24 rounded-xl bg-white/[0.05]" />
        <div className="h-24 rounded-xl bg-white/[0.05]" />
      </div>
    </div>
  );
}

const PRIMARY_TABS = [
  { id: "control", label: "Inicio", shortLabel: "Inicio", icon: Sliders },
  { id: "radar", label: "Pasantías", shortLabel: "Pasantías", icon: Radar },
  { id: "eventos", label: "Eventos", shortLabel: "Eventos", icon: CalendarDays },
  { id: "dropzone", label: "DropZone", shortLabel: "DropZone", icon: Share2 },
  { id: "system", label: "Sistema", shortLabel: "Sistema", icon: Activity },
];

const SYSTEM_SUBTABS = [
  { id: "telemetry", label: "Telemetría" },
  { id: "network", label: "Red y Seguridad" },
  { id: "backups", label: "Backups y Tareas" },
  { id: "ai", label: "Cuota IA" },
];

const SERVICES = [
  {
    name: "Vaultwarden",
    desc: "Bóveda de contraseñas",
    domain: "vault.santino.lab",
    url: "https://vault.santino.lab",
    icon: Lock,
    well: "bg-sky-400/15 text-sky-300 border-sky-400/30 shadow-[0_0_16px_-4px_rgba(56,189,248,0.4)]",
  },
  {
    name: "Pi-hole Admin",
    desc: "Filtro DNS local",
    domain: "pihole.santino.lab",
    url: "https://pihole.santino.lab",
    icon: Shield,
    well: "bg-rose-400/15 text-rose-300 border-rose-400/30 shadow-[0_0_16px_-4px_rgba(251,113,133,0.38)]",
  },
  {
    name: "Nginx Proxy",
    desc: "Proxy inverso y TLS",
    domain: "npm.santino.lab",
    url: "https://npm.santino.lab",
    icon: Server,
    well: "bg-sky-400/15 text-sky-300 border-sky-400/30 shadow-[0_0_16px_-4px_rgba(56,189,248,0.4)]",
  },
];

const WEATHER_CONDITIONS = {
  "clear-night": "Noche despejada",
  cloudy: "Nublado",
  fog: "Niebla",
  hail: "Granizo",
  lightning: "Tormenta eléctrica",
  partlycloudy: "Parcialmente nublado",
  pouring: "Lluvia intensa",
  rainy: "Lluvia",
  snowy: "Nieve",
  sunny: "Despejado",
  windy: "Ventoso",
};

function parseInitialNavigation() {
  if (typeof window === "undefined") return { tab: "control", sub: "telemetry" };
  const params = new URLSearchParams(window.location.search);
  const rawTab = (params.get("tab") || "").toLowerCase();
  const rawSub = (params.get("sub") || "").toLowerCase();

  if (["control", "radar", "eventos", "dropzone", "system"].includes(rawTab)) {
    return {
      tab: rawTab,
      sub: ["telemetry", "network", "backups", "ai"].includes(rawSub) ? rawSub : "telemetry",
    };
  }
  if (rawTab === "metrics") return { tab: "system", sub: "telemetry" };
  if (rawTab === "network" || rawTab === "security") return { tab: "system", sub: "network" };
  if (rawTab === "backups") return { tab: "system", sub: "backups" };
  if (rawTab === "ai") return { tab: "system", sub: "ai" };

  return { tab: "control", sub: "telemetry" };
}

class TabErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, error: null };
  }
  static getDerivedStateFromError(error) {
    return { hasError: true, error };
  }
  render() {
    if (this.state.hasError) {
      return (
        <div
          role="alert"
          className="hl-surface rounded-2xl p-6 border-[var(--status-danger-border)] text-center space-y-3 my-4"
        >
          <AlertTriangle className="w-6 h-6 text-[var(--status-danger-fg)] mx-auto" aria-hidden="true" />
          <h2 className="text-base font-semibold text-white">
            Hubo un error al renderizar esta vista
          </h2>
          <p className="text-xs font-mono text-[var(--status-danger-fg)] max-w-md mx-auto">
            {this.state.error?.message || "Error inesperado de interfaz."}
          </p>
          <ActionButton
            variant="ghost"
            icon={RefreshCw}
            onClick={() => this.setState({ hasError: false, error: null })}
          >
            Reintentar carga
          </ActionButton>
        </div>
      );
    }
    return this.props.children;
  }
}

export function AppleIslandDesign() {
  const initialNav = parseInitialNavigation();
  const [activeTab, setActiveTab] = useState(initialNav.tab);
  const [systemSubTab, setSystemSubTab] = useState(initialNav.sub);

  const [islandOpen, setIslandOpen] = useState(false);
  const [timeStr, setTimeStr] = useState(() => formatArgentinaTime());

  // Estado 100% real del servidor
  const [systemStats, setSystemStats] = useState(null);
  const [systemOnline, setSystemOnline] = useState(null);
  const [weather, setWeather] = useState(null);
  const [tailscaleSelf, setTailscaleSelf] = useState(null);
  const [dockerContainersSummary, setDockerContainersSummary] = useState(null);

  // Mantenimiento real
  const [maintenanceMode, setMaintenanceMode] = useState(false);
  const [maintenanceBusy, setMaintenanceBusy] = useState(false);
  const [maintenanceError, setMaintenanceError] = useState(null);

  // Widgets exclusivos de Inicio
  const [piholeStats, setPiholeStats] = useState(null);
  const [piholePaused, setPiholePaused] = useState(false);
  const [piholeBusy, setPiholeBusy] = useState(false);
  const [dockerStorage, setDockerStorage] = useState(null);
  const activeTabRef = useRef(activeTab);
  useEffect(() => {
    activeTabRef.current = activeTab;
  }, [activeTab]);

  // Estimador Electrico (conservado tal cual su logica original)
  const [tariffKwhArs, setTariffKwhArs] = useState(135);

  const navigate = useCallback((nextTab, nextSub) => {
    setActiveTab(nextTab);
    if (nextSub) setSystemSubTab(nextSub);
    if (typeof window !== "undefined") {
      const url = new URL(window.location.href);
      url.searchParams.set("tab", nextTab);
      if (nextTab === "system" && nextSub) {
        url.searchParams.set("sub", nextSub);
      } else if (nextTab !== "system") {
        url.searchParams.delete("sub");
      }
      window.history.replaceState(null, "", url.toString());
    }
  }, []);

  useEffect(() => {
    const onPop = () => {
      const nav = parseInitialNavigation();
      setActiveTab(nav.tab);
      setSystemSubTab(nav.sub);
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  useEffect(() => {
    const timer = setInterval(() => {
      setTimeStr(formatArgentinaTime());
    }, 15000);
    return () => clearInterval(timer);
  }, []);

  useEffect(() => {
    if (!islandOpen) return undefined;
    const onKey = (e) => {
      if (e.key === "Escape") setIslandOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [islandOpen]);

  // Polling consolidado del sistema + contenedores para la Dynamic Island
  const loadSystem = useCallback(async (signal) => {
    try {
      const res = await fetchJson("/api/v1/system", { signal });
      if (res.ok && res.data) {
        setSystemStats(res.data);
        setSystemOnline(res.data.status === "online");
        if (typeof res.data.maintenance_mode === "boolean") {
          setMaintenanceMode(res.data.maintenance_mode);
        }
      } else {
        setSystemOnline(false);
      }
    } catch (err) {
      if (err.name === "AbortError") return;
      setSystemOnline(false);
    }
  }, []);

  useVisibilityPolling(loadSystem, 15000, true);

  // Metadatos reales de Dynamic Island y barra superior (clima, tailscale; Docker lo aporta DockerRack3D en Inicio)
  const loadHeaderMeta = useCallback(async (signal) => {
    try {
      const needDocker = activeTabRef.current !== "control";
      const [wRes, tsRes, dkRes] = await Promise.all([
        fetchJson("/api/v1/weather", { signal }),
        fetchJson("/api/v1/tailscale", { signal }),
        needDocker ? fetchJson("/api/v1/docker/containers", { signal }) : Promise.resolve(null),
      ]);
      if (wRes.ok && wRes.data && wRes.data.temp !== undefined && wRes.data.temp !== null) {
        setWeather(wRes.data);
      } else {
        setWeather(null);
      }
      if (tsRes.ok && Array.isArray(tsRes.data?.nodes)) {
        const selfNode = tsRes.data.nodes.find((n) => n.self) || null;
        setTailscaleSelf(selfNode);
      }
      if (dkRes && dkRes.ok && Array.isArray(dkRes.data?.containers)) {
        const list = dkRes.data.containers;
        const running = list.filter(
          (c) => String(c.state || "").toLowerCase() === "running" || /^up\b/i.test(String(c.status || ""))
        ).length;
        setDockerContainersSummary({ running, total: list.length });
      }
    } catch (err) {
      if (err.name === "AbortError") return;
    }
  }, []);

  useVisibilityPolling(loadHeaderMeta, 120000, true);

  const loadHomeWidgets = useCallback(async (signal) => {
    try {
      const [piRes, stRes] = await Promise.all([
        fetchJson("/api/v1/pihole", { signal }),
        fetchJson("/api/v1/docker/storage", { signal }),
      ]);
      if (piRes.ok && piRes.data) {
        setPiholeStats(piRes.data);
        if (typeof piRes.data.blocking_enabled === "boolean") {
          setPiholePaused(!piRes.data.blocking_enabled);
        }
      }
      if (stRes.ok && stRes.data) {
        setDockerStorage(stRes.data);
      }
    } catch (err) {
      if (err.name === "AbortError") return;
    }
  }, []);

  useVisibilityPolling(loadHomeWidgets, 60000, activeTab === "control");

  const toggleMaintenanceMode = async () => {
    if (maintenanceBusy) return;
    setMaintenanceBusy(true);
    setMaintenanceError(null);
    try {
      const res = await fetchJson("/api/v1/maintenance", { method: "POST" });
      if (!res.ok || typeof res.data?.active !== "boolean") {
        throw new Error(formatApiError(res.status, res.data));
      }
      setMaintenanceMode(res.data.active);
    } catch (err) {
      setMaintenanceError(`No se pudo cambiar el modo mantenimiento: ${err.message}`);
    } finally {
      setMaintenanceBusy(false);
    }
  };

  const togglePiholePause = async () => {
    if (piholeBusy) return;
    setPiholeBusy(true);
    try {
      const path = piholePaused ? "/api/v1/pihole/resume" : "/api/v1/pihole/pause";
      const res = await fetchJson(path, { method: "POST" });
      if (res.ok) {
        setPiholePaused((p) => !p);
        loadHomeWidgets();
      }
    } finally {
      setPiholeBusy(false);
    }
  };

  const handleContainersUpdate = useCallback((list) => {
    const running = list.filter((c) => c.isRunning).length;
    setDockerContainersSummary({ running, total: list.length });
  }, []);

  // Estimador Electrico: logica exacta preservada
  const cpuUsage = typeof systemStats?.cpu_percent === "number" ? systemStats.cpu_percent : 14;
  const currentWatts = +(15.8 + (cpuUsage / 100) * 8.5).toFixed(1);
  const monthlyKwh = +((currentWatts * 24 * 30.5) / 1000).toFixed(1);
  const monthlyCostArs = Math.round(monthlyKwh * tariffKwhArs);
  const pcDesktopCostArs = Math.round(((220 * 24 * 30.5) / 1000) * tariffKwhArs);
  const savingsArs = pcDesktopCostArs - monthlyCostArs;

  const weatherLabel =
    weather && weather.temp !== null && weather.temp !== undefined
      ? `${Math.round(Number(weather.temp))}°C${
          weather.condition ? ` · ${WEATHER_CONDITIONS[weather.condition] || weather.condition}` : ""
        }`
      : null;

  const latencyLabel =
    typeof systemStats?.latency_ms === "number" ? `${Math.round(systemStats.latency_ms)} ms` : null;

  const hostLabel = systemStats?.hostname || "Lenovo Server";
  const ramSummary = systemStats?.memory
    ? `${(systemStats.memory.used_mb / 1024).toFixed(1)}/${(systemStats.memory.total_mb / 1024).toFixed(1)} GB`
    : "Sin datos";
  const tempTone =
    typeof systemStats?.temperature_c === "number"
      ? systemStats.temperature_c >= 75
        ? "danger"
        : systemStats.temperature_c >= 62
        ? "warning"
        : "success"
      : "default";

  return (
    <div className="min-h-screen text-[var(--text-primary)] pb-28 md:pb-12">
      {/* =================================================================== */}
      {/* FLOATING DYNAMIC ISLAND CENTRADA ARRIBA (100% REAL, APPLE GLASS)    */}
      {/* =================================================================== */}
      {islandOpen && (
        <div
          className="fixed inset-0 z-40 bg-[var(--bg-scrim)] backdrop-blur-[2px]"
          onClick={() => setIslandOpen(false)}
          aria-hidden="true"
        />
      )}

      <div
        className="fixed left-1/2 -translate-x-1/2 z-50 flex flex-col items-center"
        style={{ top: "max(0.85rem, calc(env(safe-area-inset-top, 0px) + 6px))" }}
      >
        <button
          type="button"
          onClick={() => setIslandOpen((v) => !v)}
          aria-expanded={islandOpen}
          aria-label="Abrir estado en vivo del servidor"
          className="hl-island-pill min-h-[40px] px-4 rounded-full flex items-center gap-2.5 text-xs cursor-pointer whitespace-nowrap"
        >
          <span
            className={`w-2.5 h-2.5 rounded-full shrink-0 ${
              systemOnline === true
                ? "bg-emerald-400 shadow-[0_0_10px_#34d399]"
                : systemOnline === false
                ? "bg-rose-400 shadow-[0_0_10px_#fb7185]"
                : "bg-cyan-400 shadow-[0_0_10px_#22d3ee]"
            }`}
            aria-hidden="true"
          />
          <span className="font-semibold tracking-tight text-white">{hostLabel}</span>
          {latencyLabel && (
            <>
              <span className="text-white/30" aria-hidden="true">
                ·
              </span>
              <span className="font-mono text-cyan-200/90 tabular-nums">{latencyLabel}</span>
            </>
          )}
          {typeof systemStats?.cpu_percent === "number" && (
            <span className="hidden sm:inline font-mono text-white/60 tabular-nums">
              · CPU {systemStats.cpu_percent}%
            </span>
          )}
        </button>

        {islandOpen && (
          <div
            role="dialog"
            aria-label="Detalle en vivo del servidor"
            className="hl-island-popover hl-glass-overlay mt-2.5 w-[min(92vw,420px)] rounded-3xl p-5 space-y-4"
          >
            <div className="flex items-center justify-between gap-2 pb-3 border-b border-white/10">
              <div className="flex items-center gap-2.5 min-w-0">
                <span
                  className={`w-3 h-3 rounded-full shrink-0 ${
                    systemOnline === true
                      ? "bg-emerald-400 shadow-[0_0_10px_#34d399]"
                      : systemOnline === false
                      ? "bg-rose-400 shadow-[0_0_10px_#fb7185]"
                      : "bg-cyan-400 shadow-[0_0_10px_#22d3ee]"
                  }`}
                  aria-hidden="true"
                />
                <span className="font-bold text-sm text-white truncate">{hostLabel}</span>
              </div>
              <StatusBadge
                dot
                tone={
                  systemOnline === true
                    ? "success"
                    : systemOnline === false
                    ? "danger"
                    : "info"
                }
              >
                {systemOnline === true
                  ? "Online"
                  : systemOnline === false
                  ? "Sin conexión"
                  : "Conectando"}
              </StatusBadge>
            </div>

            <div className="grid grid-cols-2 gap-3 text-xs tabular-nums">
              <div className="p-3 rounded-2xl bg-white/[0.05] border border-white/10 flex items-center gap-2.5 min-w-0">
                <div className="w-8 h-8 rounded-xl bg-cyan-400/15 border border-cyan-400/30 text-cyan-300 flex items-center justify-center shrink-0">
                  <Cpu className="w-4 h-4" aria-hidden="true" />
                </div>
                <div className="min-w-0">
                  <div className="text-[11px] text-[var(--text-muted)]">Hardware real</div>
                  <div className="font-semibold text-white font-mono truncate">
                    {typeof systemStats?.cpu_percent === "number"
                      ? `CPU ${systemStats.cpu_percent}%`
                      : "Sin datos"}
                    {typeof systemStats?.temperature_c === "number"
                      ? ` · ${systemStats.temperature_c}°C`
                      : ""}
                  </div>
                  <div className="text-[11px] text-[var(--text-secondary)] font-mono truncate">
                    RAM {ramSummary}
                  </div>
                </div>
              </div>

              <div className="p-3 rounded-2xl bg-white/[0.05] border border-white/10 flex items-center gap-2.5 min-w-0">
                <div className="w-8 h-8 rounded-xl bg-emerald-400/15 border border-emerald-400/30 text-emerald-300 flex items-center justify-center shrink-0">
                  <Wifi className="w-4 h-4" aria-hidden="true" />
                </div>
                <div className="min-w-0">
                  <div className="text-[11px] text-[var(--text-muted)]">Tailscale</div>
                  <div className="font-semibold text-emerald-300 font-mono truncate">
                    {tailscaleSelf?.ip || "Sin datos"}
                  </div>
                  <div className="text-[11px] text-[var(--text-secondary)] truncate">
                    {tailscaleSelf?.online ? "Malla activa" : "Sin respuesta"}
                  </div>
                </div>
              </div>

              <div className="p-3 rounded-2xl bg-white/[0.05] border border-white/10 flex items-center gap-2.5 min-w-0">
                <div className="w-8 h-8 rounded-xl bg-sky-400/15 border border-sky-400/30 text-sky-300 flex items-center justify-center shrink-0">
                  <Server className="w-4 h-4" aria-hidden="true" />
                </div>
                <div className="min-w-0">
                  <div className="text-[11px] text-[var(--text-muted)]">Docker</div>
                  <div className="font-semibold text-white font-mono truncate">
                    {dockerContainersSummary
                      ? `${dockerContainersSummary.running}/${dockerContainersSummary.total} activos`
                      : "Sin datos"}
                  </div>
                  <div className="text-[11px] text-[var(--text-secondary)] truncate">
                    Contenedores vivos
                  </div>
                </div>
              </div>

              <div className="p-3 rounded-2xl bg-white/[0.05] border border-white/10 flex items-center gap-2.5 min-w-0">
                <div className="w-8 h-8 rounded-xl bg-cyan-400/15 border border-cyan-400/30 text-cyan-300 flex items-center justify-center shrink-0">
                  <Clock className="w-4 h-4" aria-hidden="true" />
                </div>
                <div className="min-w-0">
                  <div className="text-[11px] text-[var(--text-muted)]">Uptime y ping</div>
                  <div className="font-semibold text-cyan-200 font-mono truncate">
                    {systemStats?.uptime?.formatted || "Sin datos"}
                  </div>
                  <div className="text-[11px] text-[var(--text-secondary)] font-mono truncate">
                    {latencyLabel ? `Latencia ${latencyLabel}` : "Sin latencia"}
                  </div>
                </div>
              </div>
            </div>

            <div className="flex items-center justify-between pt-2 text-xs text-[var(--text-muted)] border-t border-white/10">
              <span className="font-mono tabular-nums">{timeStr}</span>
              <button
                type="button"
                onClick={() => setIslandOpen(false)}
                className="text-cyan-300 hover:text-cyan-200 font-medium cursor-pointer"
              >
                Tocar para contraer
              </button>
            </div>
          </div>
        )}
      </div>

      {/* =================================================================== */}
      {/* CONTENEDOR PRINCIPAL CON DESPEJE PARA LA DYNAMIC ISLAND             */}
      {/* =================================================================== */}
      <div
        className="max-w-6xl mx-auto px-4 sm:px-6 space-y-6"
        style={{ paddingTop: "max(4.5rem, calc(env(safe-area-inset-top, 0px) + 3.85rem))" }}
      >
        {/* BARRA DE NAVEGACION GLASS + WIDGETS DE ESTADO */}
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-3">
          {/* Desktop 5 tabs pill bar */}
          <nav
            aria-label="Navegación principal"
            className="hidden md:flex items-center gap-1 p-1.5 rounded-2xl hl-glass-bar border"
          >
            {PRIMARY_TABS.map((tab) => {
              const Icon = tab.icon;
              const isActive = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => navigate(tab.id)}
                  aria-current={isActive ? "page" : undefined}
                  className={`min-h-[38px] px-4 rounded-xl text-xs font-medium inline-flex items-center gap-2 transition-all cursor-pointer border ${
                    isActive
                      ? "hl-tab-active"
                      : "text-[var(--text-secondary)] hover:text-white hover:bg-white/[0.06] border-transparent"
                  }`}
                >
                  <Icon
                    className={`w-3.5 h-3.5 ${isActive ? "text-cyan-300" : "text-cyan-400/70"}`}
                    aria-hidden="true"
                  />
                  <span>{tab.label}</span>
                </button>
              );
            })}
          </nav>

          {/* Widgets derecha: Mantenimiento + Hora ART + Clima real */}
          <div className="flex flex-wrap items-center justify-between md:justify-end gap-2">
            <button
              type="button"
              onClick={toggleMaintenanceMode}
              disabled={maintenanceBusy}
              aria-pressed={maintenanceMode}
              title="Activar o desactivar modo mantenimiento"
              className={`min-h-[40px] sm:min-h-[38px] px-3.5 rounded-xl border text-xs font-medium inline-flex items-center gap-2 transition-all cursor-pointer disabled:opacity-50 ${
                maintenanceMode
                  ? "bg-[var(--status-warning-bg)] border-[var(--status-warning-border)] text-[var(--status-warning-fg)] shadow-[0_0_18px_-4px_rgba(226,232,112,0.35)] font-semibold"
                  : "hl-btn-ghost"
              }`}
            >
              <AlertTriangle className="w-3.5 h-3.5" aria-hidden="true" />
              <span>Mantenimiento: {maintenanceMode ? "ON" : "OFF"}</span>
            </button>

            <div className="flex items-center gap-2">
              <div className="hl-surface inline-flex items-center gap-1.5 px-3 py-2 rounded-xl text-xs font-mono text-[var(--text-primary)] tabular-nums">
                <Clock className="w-3.5 h-3.5 text-cyan-300" aria-hidden="true" />
                <span>{timeStr}</span>
              </div>

              {weatherLabel && (
                <div className="hl-surface inline-flex items-center gap-1.5 px-3 py-2 rounded-xl text-xs text-[var(--text-primary)] tabular-nums">
                  <CloudSun className="w-3.5 h-3.5 text-sky-300" aria-hidden="true" />
                  <span>{weatherLabel}</span>
                </div>
              )}
            </div>
          </div>
        </div>

        {/* BANNER MODO MANTENIMIENTO */}
        {maintenanceMode && (
          <NoticeBanner tone="warning">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
              <div className="flex items-start gap-2.5">
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" aria-hidden="true" />
                <span>
                  Modo mantenimiento activo en el servidor. Algunos servicios pueden experimentar reinicios breves.
                </span>
              </div>
              <ActionButton
                variant="ghost"
                loading={maintenanceBusy}
                onClick={toggleMaintenanceMode}
                className="shrink-0"
              >
                Desactivar
              </ActionButton>
            </div>
          </NoticeBanner>
        )}

        {maintenanceError && (
          <NoticeBanner tone="danger" onClose={() => setMaintenanceError(null)}>
            {maintenanceError}
          </NoticeBanner>
        )}

        {/* CONTENIDO DE LA TAB ACTIVA */}
        <main>
          <TabErrorBoundary key={`${activeTab}-${systemSubTab}`}>
            {/* TAB 1: INICIO */}
            {activeTab === "control" && (
              <div className="space-y-7">
                <PageHeader
                  icon={Sliders}
                  title="Centro de Control"
                  subtitle="Estado en vivo del servidor, contenedores y servicios"
                  meta={
                    systemStats?.uptime?.formatted
                      ? `Uptime ${systemStats.uptime.formatted}`
                      : systemOnline === false
                      ? "Servidor sin respuesta"
                      : "Consultando..."
                  }
                  actions={
                    <ActionButton
                      variant="secondary"
                      icon={RefreshCw}
                      onClick={() => {
                        loadSystem();
                        loadHeaderMeta();
                        loadHomeWidgets();
                      }}
                    >
                      Actualizar
                    </ActionButton>
                  }
                />

                {/* Telemetria en vivo real (corrige disk.percent) */}
                <section className="grid grid-cols-2 lg:grid-cols-4 gap-3.5">
                  <MetricTile
                    label="CPU host"
                    value={systemStats?.cpu_percent !== undefined ? systemStats.cpu_percent : "—"}
                    unit="%"
                    icon={Cpu}
                    iconTone="cyan"
                    tone="accent"
                    progress={systemStats?.cpu_percent}
                    progressTone={systemStats?.cpu_percent >= 85 ? "danger" : "accent"}
                    subtext={systemStats?.hostname || "Sin datos"}
                  />
                  <MetricTile
                    label="Temperatura CPU"
                    value={systemStats?.temperature_c !== undefined ? systemStats.temperature_c : "—"}
                    unit="°C"
                    icon={Thermometer}
                    iconTone={
                      tempTone === "danger"
                        ? "rose"
                        : tempTone === "warning"
                        ? "lime"
                        : "emerald"
                    }
                    tone={tempTone === "default" ? "default" : tempTone}
                    progress={
                      typeof systemStats?.temperature_c === "number"
                        ? (systemStats.temperature_c / 85) * 100
                        : undefined
                    }
                    progressTone={
                      tempTone === "danger"
                        ? "danger"
                        : tempTone === "warning"
                        ? "warning"
                        : "success"
                    }
                    subtext={
                      typeof systemStats?.temperature_c === "number"
                        ? systemStats.temperature_c < 62
                          ? "Rango óptimo"
                          : systemStats.temperature_c < 75
                          ? "Temperatura moderada"
                          : "Temperatura elevada"
                        : "Sin lectura"
                    }
                  />
                  <MetricTile
                    label="Memoria RAM"
                    value={
                      systemStats?.memory
                        ? (systemStats.memory.used_mb / 1024).toFixed(2)
                        : "—"
                    }
                    unit={
                      systemStats?.memory
                        ? `/ ${(systemStats.memory.total_mb / 1024).toFixed(1)} GB`
                        : "GB"
                    }
                    icon={Layers}
                    iconTone="sky"
                    progress={systemStats?.memory?.percent}
                    progressTone={systemStats?.memory?.percent >= 85 ? "warning" : "accent"}
                    subtext={
                      systemStats?.memory
                        ? `${(systemStats.memory.avail_mb / 1024).toFixed(1)} GB libres (${systemStats.memory.percent}%)`
                        : "Sin datos"
                    }
                  />
                  <MetricTile
                    label="Disco SSD"
                    value={systemStats?.disk ? Math.round(systemStats.disk.used_gb) : "—"}
                    unit={systemStats?.disk ? `/ ${Math.round(systemStats.disk.total_gb)} GB` : "GB"}
                    icon={HardDrive}
                    iconTone="emerald"
                    tone="success"
                    progress={systemStats?.disk?.percent}
                    progressTone={systemStats?.disk?.percent >= 85 ? "danger" : "success"}
                    subtext={
                      systemStats?.disk
                        ? `${systemStats.disk.free_gb} GB libres (${systemStats.disk.percent}% usado)`
                        : "Sin datos"
                    }
                  />
                </section>

                {/* Accesos a servicios del servidor */}
                <section className="space-y-3">
                  <h2 className="text-sm font-semibold text-white/90">Servicios del servidor</h2>
                  <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3.5">
                    {SERVICES.map((s) => {
                      const Icon = s.icon;
                      return (
                        <a
                          key={s.name}
                          href={s.url}
                          target="_blank"
                          rel="noreferrer"
                          className="group hl-surface-interactive hl-glass-sheen rounded-2xl p-4 sm:p-5 flex flex-col justify-between gap-4"
                        >
                          <div className="flex items-start justify-between gap-3">
                            <div className="flex items-center gap-3.5 min-w-0">
                              <div
                                className={`w-11 h-11 rounded-2xl border flex items-center justify-center shrink-0 ${s.well}`}
                              >
                                <Icon className="w-5 h-5" aria-hidden="true" />
                              </div>
                              <div className="min-w-0">
                                <div className="text-sm font-semibold text-white group-hover:text-cyan-200 transition-colors truncate">
                                  {s.name}
                                </div>
                                <div className="text-xs text-[var(--text-secondary)] truncate">
                                  {s.desc}
                                </div>
                              </div>
                            </div>
                            <div className="w-8 h-8 rounded-xl bg-white/[0.06] border border-white/10 group-hover:bg-cyan-400 group-hover:text-[#031017] group-hover:border-cyan-300 group-hover:shadow-[0_0_16px_rgba(34,211,238,0.45)] text-white/70 flex items-center justify-center transition-all shrink-0">
                              <ArrowUpRight className="w-4 h-4" aria-hidden="true" />
                            </div>
                          </div>

                          <div className="pt-3 border-t border-white/10 flex items-center justify-between text-xs font-mono">
                            <span className="text-[var(--text-muted)] group-hover:text-[var(--text-secondary)] transition-colors truncate">
                              {s.domain}
                            </span>
                          </div>
                        </a>
                      );
                    })}
                  </div>
                </section>

                {/* Rack 3D Docker 100% REAL */}
                <DockerRack3D onContainersUpdate={handleContainersUpdate} />

                {/* Pi-hole DNS real + Almacenamiento Docker real */}
                <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                  <section className="hl-surface hl-glass-sheen rounded-2xl p-5 flex flex-col justify-between gap-4">
                    <div className="flex items-start justify-between gap-3">
                      <div className="flex items-center gap-3">
                        <div className="w-10 h-10 rounded-2xl bg-rose-400/15 border border-rose-400/30 text-rose-300 shadow-[0_0_16px_-4px_rgba(251,113,133,0.4)] flex items-center justify-center shrink-0">
                          <Shield className="w-5 h-5" aria-hidden="true" />
                        </div>
                        <div>
                          <h2 className="text-sm font-semibold text-white">Pi-hole DNS</h2>
                          <p className="text-xs text-[var(--text-muted)]">
                            Filtrado de anuncios y telemetría local
                          </p>
                        </div>
                      </div>

                      <ActionButton
                        variant={piholePaused ? "secondary" : "ghost"}
                        icon={piholePaused ? Play : Pause}
                        loading={piholeBusy}
                        onClick={togglePiholePause}
                      >
                        {piholePaused ? "Reanudar" : "Pausar 5m"}
                      </ActionButton>
                    </div>

                    {piholeStats ? (
                      <div className="grid grid-cols-2 gap-3">
                        <div className="p-3.5 rounded-xl bg-black/30 border border-white/10">
                          <div className="text-xs text-[var(--text-muted)]">Bloqueados hoy</div>
                          <div className="text-xl font-bold text-rose-300 mt-0.5 font-mono tabular-nums">
                            {(piholeStats.blocked_today ?? 0).toLocaleString("es-AR")}
                          </div>
                          <div className="text-xs text-[var(--text-secondary)] tabular-nums">
                            {piholeStats.percent_blocked ?? 0}% del tráfico
                          </div>
                        </div>
                        <div className="p-3.5 rounded-xl bg-black/30 border border-white/10">
                          <div className="text-xs text-[var(--text-muted)]">Lista de gravedad</div>
                          <div className="text-xl font-bold text-cyan-200 mt-0.5 font-mono tabular-nums">
                            {typeof piholeStats.domains_being_blocked === "number"
                              ? `${(piholeStats.domains_being_blocked / 1000).toFixed(1)}k`
                              : "—"}
                          </div>
                          <div className="text-xs text-[var(--text-secondary)] tabular-nums">
                            {(piholeStats.queries_today ?? 0).toLocaleString("es-AR")} consultas hoy
                          </div>
                        </div>
                      </div>
                    ) : (
                      <div className="text-xs text-[var(--text-muted)] py-4">
                        Sin respuesta de /api/v1/pihole.
                      </div>
                    )}

                    <div className="pt-3 border-t border-white/10 flex items-center justify-between text-xs">
                      <span className="font-mono text-[var(--text-muted)]">
                        Estado: {piholeStats?.status || "desconocido"}
                      </span>
                      <StatusBadge dot tone={piholePaused ? "warning" : "success"}>
                        {piholePaused ? "Pausado" : "Filtrado activo"}
                      </StatusBadge>
                    </div>
                  </section>

                  <section className="hl-surface hl-glass-sheen rounded-2xl p-5 space-y-4">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-3">
                        <div className="w-10 h-10 rounded-2xl bg-emerald-400/15 border border-emerald-400/30 text-emerald-300 shadow-[0_0_16px_-4px_rgba(52,211,153,0.4)] flex items-center justify-center shrink-0">
                          <HardDrive className="w-5 h-5" aria-hidden="true" />
                        </div>
                        <div>
                          <h2 className="text-sm font-semibold text-white">
                            Almacenamiento y capas Docker
                          </h2>
                          <p className="text-xs text-[var(--text-muted)]">
                            Uso real del SSD y volúmenes del host
                          </p>
                        </div>
                      </div>
                      {systemStats?.disk && (
                        <StatusBadge tone={systemStats.disk.percent >= 85 ? "danger" : "success"}>
                          <span className="tabular-nums">{systemStats.disk.percent}% usado</span>
                        </StatusBadge>
                      )}
                    </div>

                    {systemStats?.disk ? (
                      <div className="space-y-2">
                        <div className="flex items-center justify-between text-xs text-[var(--text-secondary)] tabular-nums">
                          <span>Usado: {systemStats.disk.used_gb} GB</span>
                          <span>
                            Libre: {systemStats.disk.free_gb} GB / {systemStats.disk.total_gb} GB
                          </span>
                        </div>
                        <div className="w-full h-2 rounded-full bg-white/10 overflow-hidden">
                          <div
                            className="h-full rounded-full bg-gradient-to-r from-cyan-400 to-emerald-400 shadow-[0_0_12px_rgba(34,211,238,0.45)] transition-[width] duration-300"
                            style={{ width: `${Math.min(100, Math.max(0, systemStats.disk.percent || 0))}%` }}
                          />
                        </div>
                      </div>
                    ) : (
                      <div className="text-xs text-[var(--text-muted)]">Sin datos de disco.</div>
                    )}

                    {dockerStorage?.containers && dockerStorage.containers.length > 0 ? (
                      <div className="space-y-2 pt-2 border-t border-white/10">
                        {dockerStorage.reclaimable_images && (
                          <div className="text-xs text-cyan-200">
                            Imágenes recuperables (docker prune): {dockerStorage.reclaimable_images}
                          </div>
                        )}
                        <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
                          {dockerStorage.containers.slice(0, 6).map((c) => (
                            <div
                              key={c.name}
                              className="p-2.5 rounded-xl bg-black/30 border border-white/10 min-w-0"
                            >
                              <div className="text-xs font-medium text-white truncate">
                                {c.name}
                              </div>
                              <div className="text-xs font-mono text-cyan-300 tabular-nums">
                                {c.virtual_size}
                              </div>
                              <div className="text-[11px] font-mono text-[var(--text-muted)] tabular-nums">
                                Capa: {c.writable_layer}
                              </div>
                            </div>
                          ))}
                        </div>
                      </div>
                    ) : (
                      <div className="text-xs text-[var(--text-muted)] pt-2 border-t border-white/10">
                        Sin desglose de contenedores desde /api/v1/docker/storage.
                      </div>
                    )}
                  </section>
                </div>

                {/* ESTIMADOR DE CONSUMO ELECTRICO (CONSERVADO TAL CUAL, APPLE GLASS SIN NARANJA) */}
                <section className="space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h2 className="text-sm font-semibold text-white/90 flex items-center gap-2">
                      <Zap className="w-4 h-4 text-cyan-300" aria-hidden="true" />
                      <span>Estimador de Consumo Eléctrico y Costo Mensual ($ ARS)</span>
                    </h2>
                    <div className="flex items-center gap-2 text-xs font-mono tabular-nums">
                      <span className="text-cyan-300 font-semibold">{currentWatts} W</span>
                      <span className="text-white/30">·</span>
                      <span className="text-[var(--text-secondary)]">
                        Servidor Lenovo (Intel Core i3 M 380)
                      </span>
                    </div>
                  </div>

                  <div className="hl-surface hl-glass-sheen rounded-2xl p-5 space-y-4">
                    <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3.5">
                      <div className="p-4 rounded-xl bg-black/30 border border-white/10 space-y-1">
                        <div className="flex items-center justify-between text-xs text-[var(--text-secondary)]">
                          <span>Potencia en Tiempo Real</span>
                          <Zap className="w-4 h-4 text-cyan-300" aria-hidden="true" />
                        </div>
                        <div className="text-2xl font-bold font-mono text-white tabular-nums">
                          {currentWatts}{" "}
                          <span className="text-xs font-sans text-[var(--text-muted)] font-normal">
                            Watts
                          </span>
                        </div>
                        <div className="text-xs text-emerald-300 font-mono tabular-nums">
                          Oscilando con CPU al {cpuUsage}%
                        </div>
                      </div>

                      <div className="p-4 rounded-xl bg-black/30 border border-white/10 space-y-1">
                        <div className="flex items-center justify-between text-xs text-[var(--text-secondary)]">
                          <span>Consumo Proyectado</span>
                          <Activity className="w-4 h-4 text-sky-300" aria-hidden="true" />
                        </div>
                        <div className="text-2xl font-bold font-mono text-cyan-300 tabular-nums">
                          {monthlyKwh}{" "}
                          <span className="text-xs font-sans text-[var(--text-muted)] font-normal">
                            kWh/mes
                          </span>
                        </div>
                        <div className="text-xs text-[var(--text-muted)] font-mono tabular-nums">
                          {(monthlyKwh / 30.5).toFixed(2)} kWh por día (24/7)
                        </div>
                      </div>

                      <div className="p-4 rounded-xl bg-black/30 border border-white/10 space-y-1.5">
                        <div className="flex items-center justify-between text-xs text-[var(--text-secondary)]">
                          <label htmlFor="tariff-kwh-input">Tarifa Eléctrica (Factura)</label>
                          <Sliders className="w-4 h-4 text-sky-300" aria-hidden="true" />
                        </div>
                        <div className="flex items-center gap-2">
                          <span className="text-base font-bold font-mono text-cyan-200">$</span>
                          <input
                            id="tariff-kwh-input"
                            type="number"
                            min="10"
                            max="1000"
                            value={tariffKwhArs}
                            onChange={(e) => setTariffKwhArs(Number(e.target.value) || 0)}
                            className="w-24 min-h-[38px] bg-white/[0.08] border border-white/20 rounded-lg px-2.5 py-1 text-base sm:text-sm font-bold font-mono text-white tabular-nums focus:outline-none focus:border-cyan-400"
                          />
                          <span className="text-xs font-mono text-[var(--text-muted)]">ARS / kWh</span>
                        </div>
                        <div className="text-xs text-[var(--text-muted)]">
                          Ajustable según factura de luz
                        </div>
                      </div>

                      <div className="p-4 rounded-xl bg-gradient-to-br from-emerald-500/20 to-teal-500/10 border border-emerald-400/35 shadow-[0_0_24px_-8px_rgba(16,185,129,0.4)] space-y-1">
                        <div className="flex items-center justify-between text-xs text-emerald-200 font-medium">
                          <span>Costo Mensual Estimado</span>
                          <CheckCircle2 className="w-4 h-4 text-emerald-300" aria-hidden="true" />
                        </div>
                        <div className="text-2xl font-bold font-mono text-emerald-300 tabular-nums">
                          ${monthlyCostArs.toLocaleString("es-AR")}{" "}
                          <span className="text-xs font-sans font-normal opacity-80">ARS</span>
                        </div>
                        <div className="text-xs text-emerald-200/80 font-mono">
                          Menos de 1 café al mes
                        </div>
                      </div>
                    </div>

                    <div className="p-3.5 rounded-xl bg-black/30 border border-white/10 flex flex-col sm:flex-row sm:items-center justify-between gap-3 text-xs">
                      <div className="space-y-0.5">
                        <div className="font-semibold text-white">
                          Eficiencia Energética de Servidor Lenovo (Laptop)
                        </div>
                        <div className="text-[var(--text-secondary)]">
                          Una PC de escritorio común (220W) costaría{" "}
                          <strong className="text-rose-300 font-mono tabular-nums">
                            ${pcDesktopCostArs.toLocaleString("es-AR")} ARS/mes
                          </strong>
                          . Tu Servidor Lenovo te ahorra{" "}
                          <strong className="text-emerald-300 font-mono tabular-nums">
                            ${savingsArs.toLocaleString("es-AR")} ARS al mes
                          </strong>{" "}
                          manteniéndolo encendido 24/7.
                        </div>
                      </div>
                      <StatusBadge tone="success" className="self-start sm:self-center">
                        Ahorro ~92%
                      </StatusBadge>
                    </div>
                  </div>
                </section>
              </div>
            )}

            {/* TAB 2: PASANTIAS */}
            {activeTab === "radar" && (
              <Suspense fallback={<TabLoadingFallback />}>
                <AgentRadar />
              </Suspense>
            )}

            {/* TAB 3: EVENTOS */}
            {activeTab === "eventos" && (
              <Suspense fallback={<TabLoadingFallback />}>
                <EventRadar />
              </Suspense>
            )}

            {/* TAB 4: DROPZONE */}
            {activeTab === "dropzone" && (
              <Suspense fallback={<TabLoadingFallback />}>
                <DropZone />
              </Suspense>
            )}

            {/* TAB 5: SISTEMA */}
            {activeTab === "system" && (
              <div className="space-y-5">
                <PageHeader
                  icon={Activity}
                  title="Sistema"
                  subtitle="Telemetría histórica, red local, seguridad, backups y cuota de IA"
                />

                <div
                  role="tablist"
                  aria-label="Secciones de Sistema"
                  className="hl-surface flex items-center gap-1 p-1.5 rounded-2xl overflow-x-auto no-scrollbar max-w-full"
                >
                  {SYSTEM_SUBTABS.map((sub) => {
                    const isActive = systemSubTab === sub.id;
                    return (
                      <button
                        key={sub.id}
                        type="button"
                        role="tab"
                        aria-selected={isActive}
                        onClick={() => navigate("system", sub.id)}
                        className={`min-h-[44px] sm:min-h-[36px] px-4 rounded-xl text-sm sm:text-xs font-medium transition-all whitespace-nowrap shrink-0 cursor-pointer border ${
                          isActive
                            ? "hl-tab-active"
                            : "text-[var(--text-secondary)] hover:text-white hover:bg-white/[0.06] border-transparent"
                        }`}
                      >
                        {sub.label}
                      </button>
                    );
                  })}
                </div>

                <Suspense fallback={<TabLoadingFallback />}>
                  {systemSubTab === "telemetry" && (
                    <HomelabMetricsObservatory systemStats={systemStats} />
                  )}
                  {systemSubTab === "network" && <NetworkSecurityPanel />}
                  {systemSubTab === "backups" && <BackupsManager />}
                  {systemSubTab === "ai" && <AIObservatory />}
                </Suspense>
              </div>
            )}
          </TabErrorBoundary>
        </main>
      </div>

      {/* FLOATING GLASS BOTTOM TAB BAR PARA IPHONE 11 (< 768px) */}
      <BottomTabBar
        tabs={PRIMARY_TABS}
        activeTab={activeTab}
        onSelect={(tabId) => navigate(tabId)}
      />
    </div>
  );
}

function AuthGate({ children }) {
  const [authState, setAuthState] = useState("checking"); // checking | login | ok | offline
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [checkTick, setCheckTick] = useState(0);

  useEffect(() => {
    let active = true;
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 10000);
    fetch("/api/v1/auth/status", { credentials: "same-origin", signal: ctrl.signal })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (!active) return;
        if (data && data.auth_required && !data.authenticated) {
          setAuthState("login");
        } else {
          setAuthState("ok");
        }
      })
      .catch((err) => {
        if (!active) return;
        if (err && err.name === "AbortError") {
          setAuthState("offline");
        } else {
          setAuthState("ok");
        }
      })
      .finally(() => clearTimeout(timer));
    return () => {
      active = false;
      clearTimeout(timer);
      ctrl.abort();
    };
  }, [checkTick]);

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!password || submitting) return;
    setSubmitting(true);
    setError("");
    try {
      const res = await fetch("/api/v1/auth/login", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setError(data.error || "Contraseña incorrecta");
        return;
      }
      setPassword("");
      setAuthState("ok");
    } catch {
      setError("No se pudo conectar con el servidor");
    } finally {
      setSubmitting(false);
    }
  };

  if (authState === "checking") {
    return (
      <div className="min-h-screen flex items-center justify-center px-4">
        <div className="text-xs text-[var(--text-muted)]">Verificando sesión...</div>
      </div>
    );
  }

  if (authState === "offline") {
    return (
      <div className="min-h-screen flex items-center justify-center px-4">
        <div className="hl-surface w-full max-w-sm rounded-2xl p-6 text-center space-y-3">
          <p className="text-sm text-white font-medium">El servidor demoró demasiado en responder</p>
          <p className="text-xs text-[var(--text-muted)]">
            No se pudo verificar la sesión en 10 segundos.
          </p>
          <ActionButton
            variant="primary"
            icon={RefreshCw}
            onClick={() => {
              setAuthState("checking");
              setCheckTick((n) => n + 1);
            }}
          >
            Reintentar
          </ActionButton>
        </div>
      </div>
    );
  }

  if (authState === "login") {
    return (
      <div className="min-h-screen flex items-center justify-center px-4">
        <form
          onSubmit={handleSubmit}
          className="hl-surface w-full max-w-sm rounded-2xl p-6 space-y-4"
        >
          <div className="space-y-1">
            <h1 className="text-lg font-semibold text-white tracking-tight">Homelab Panel</h1>
            <p className="text-xs text-[var(--text-secondary)]">
              La sesión se recuerda por 90 días en este dispositivo.
            </p>
          </div>
          <div className="space-y-2">
            <label htmlFor="hl-pass" className="block text-xs font-medium text-[var(--text-secondary)]">
              Contraseña
            </label>
            <input
              id="hl-pass"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Ingresá tu contraseña"
              className="w-full min-h-[44px] px-3.5 rounded-xl bg-white/[0.05] border border-white/15 text-base sm:text-sm text-white placeholder:text-white/35 focus:outline-none focus:border-white/35"
              autoFocus
            />
          </div>
          {error && (
            <p role="alert" className="text-xs text-[var(--status-danger-fg)]">
              {error}
            </p>
          )}
          <ActionButton
            type="submit"
            variant="primary"
            loading={submitting}
            disabled={!password}
            className="w-full"
          >
            Entrar
          </ActionButton>
        </form>
      </div>
    );
  }

  return children;
}

export default function App() {
  return (
    <AuthGate>
      <AppleIslandDesign />
    </AuthGate>
  );
}
