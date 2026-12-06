import React, { useState, useCallback } from "react";
import {
  Network, Globe, ShieldCheck, RefreshCw, Server, Laptop, Smartphone, Lock, Radio
} from "lucide-react";
import {
  MetricTile, StatusBadge, ActionButton, SearchFilterBar, EmptyState, ErrorState
} from "./components/ui/index.js";
import { fetchJson, formatApiError, useVisibilityPolling } from "./utils/polling.js";

export default function NetworkSecurityPanel() {
  const [devices, setDevices] = useState([]);
  const [devicesError, setDevicesError] = useState(null);
  const [tailscaleNodes, setTailscaleNodes] = useState([]);
  const [tailscaleFunnel, setTailscaleFunnel] = useState(null);
  const [tsError, setTsError] = useState(null);
  const [audit, setAudit] = useState(null);
  const [auditError, setAuditError] = useState(null);
  const [loading, setLoading] = useState(true);
  const [searchQuery, setSearchQuery] = useState("");

  const loadAll = useCallback(async (signal) => {
    try {
      const [devRes, tsRes, audRes] = await Promise.all([
        fetchJson("/api/v1/network/devices", { signal }),
        fetchJson("/api/v1/tailscale", { signal }),
        fetchJson("/api/v1/security/audit", { signal }),
      ]);

      if (devRes.ok) {
        setDevices(Array.isArray(devRes.data?.devices) ? devRes.data.devices : []);
        setDevicesError(null);
      } else {
        setDevicesError(formatApiError(devRes.status, devRes.data));
      }

      if (tsRes.ok && tsRes.data) {
        const rawNodes = Array.isArray(tsRes.data.nodes) ? tsRes.data.nodes : [];
        setTailscaleNodes(
          rawNodes.filter((n) => !String(n.name || "").toLowerCase().includes("funnel-ingress"))
        );
        setTailscaleFunnel(tsRes.data.funnel || null);
        setTsError(null);
      } else {
        setTsError(formatApiError(tsRes.status, tsRes.data));
      }

      if (audRes.ok && audRes.data) {
        setAudit(audRes.data);
        setAuditError(null);
      } else {
        setAuditError(formatApiError(audRes.status, audRes.data));
      }
    } catch (err) {
      if (err.name === "AbortError") return;
      setDevicesError("No se pudo conectar con la API de red.");
    } finally {
      setLoading(false);
    }
  }, []);

  useVisibilityPolling(loadAll, 20000, true);

  const filteredDevices = devices.filter((d) => {
    if (!searchQuery.trim()) return true;
    const q = searchQuery.toLowerCase();
    return `${d.hostname || ""} ${d.ip || ""} ${d.mac || ""} ${d.type || ""} ${d.vendor || ""}`
      .toLowerCase()
      .includes(q);
  });

  const openPorts = Array.isArray(audit?.open_ports) ? audit.open_ports : [];
  const bannedIps = Array.isArray(audit?.fail2ban?.banned_ips) ? audit.fail2ban.banned_ips : [];
  const sslDays =
    typeof audit?.ssl_certificate?.days_remaining === "number"
      ? audit.ssl_certificate.days_remaining
      : null;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-xs text-[var(--text-secondary)]">
          Inventario real de red LAN, malla Tailscale y auditoría de puertos, SSL y Fail2ban.
        </p>
        <ActionButton
          variant="ghost"
          icon={RefreshCw}
          loading={loading}
          onClick={() => {
            setLoading(true);
            loadAll();
          }}
        >
          Actualizar
        </ActionButton>
      </div>

      {/* KPIs reales */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3.5">
        <MetricTile
          label="Dispositivos LAN"
          value={devicesError ? "—" : devices.length}
          icon={Network}
          iconTone="sky"
          subtext={devicesError ? "Sin respuesta" : "Descubiertos por ARP"}
        />
        <MetricTile
          label="Nodos Tailscale"
          value={tsError ? "—" : tailscaleNodes.filter((n) => n.online).length}
          unit={tsError ? "" : `/ ${tailscaleNodes.length}`}
          icon={Globe}
          iconTone="cyan"
          tone="accent"
          subtext={tailscaleFunnel?.active ? `Funnel activo (${tailscaleFunnel.ingress_nodes})` : "Malla WireGuard"}
        />
        <MetricTile
          label="SSL restante"
          value={sslDays !== null ? sslDays : "—"}
          unit={sslDays !== null ? "días" : ""}
          icon={Lock}
          iconTone={sslDays !== null && sslDays < 15 ? "lime" : "emerald"}
          tone={sslDays !== null && sslDays < 15 ? "warning" : "success"}
          subtext={audit?.ssl_certificate?.domain || "Sin certificado detectado"}
        />
        <MetricTile
          label="IPs bloqueadas"
          value={auditError ? "—" : bannedIps.length}
          icon={ShieldCheck}
          iconTone={bannedIps.length > 0 ? "rose" : "emerald"}
          tone={bannedIps.length > 0 ? "warning" : "success"}
          subtext={`${openPorts.length} puertos abiertos en host`}
        />
      </div>

      {/* Dispositivos LAN reales (/api/v1/network/devices) */}
      <section className="space-y-3">
        <div className="flex items-center gap-2 text-sm font-semibold text-[var(--text-primary)]">
          <Network className="w-4 h-4 text-[var(--accent-primary)]" aria-hidden="true" />
          <h2>Dispositivos en red local ({devices.length})</h2>
        </div>

        <SearchFilterBar
          searchQuery={searchQuery}
          onSearchChange={setSearchQuery}
          searchPlaceholder="Buscar por hostname, IP o MAC..."
        />

        {devicesError ? (
          <ErrorState
            title="No se pudieron listar dispositivos LAN"
            message={devicesError}
            onRetry={() => loadAll()}
          />
        ) : filteredDevices.length === 0 ? (
          <EmptyState
            icon={Network}
            title={searchQuery ? `Sin resultados para "${searchQuery}"` : "Sin dispositivos detectados"}
            description="El servidor consulta la tabla ARP real de la red local."
            actionLabel={searchQuery ? "Limpiar búsqueda" : undefined}
            onAction={searchQuery ? () => setSearchQuery("") : undefined}
          />
        ) : (
          <div className="hl-surface rounded-2xl overflow-hidden">
            <div className="overflow-x-auto">
              <table className="w-full min-w-[600px] text-left text-xs">
                <thead>
                  <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                    <th className="py-3 px-4 font-medium">Dispositivo</th>
                    <th className="py-3 px-3 font-medium">IP</th>
                    <th className="py-3 px-3 font-medium">MAC</th>
                    <th className="py-3 px-3 font-medium">Interfaz</th>
                    <th className="py-3 px-4 font-medium text-right">Estado</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-subtle)]">
                  {filteredDevices.map((d, idx) => (
                    <tr key={`${d.ip || ""}-${d.mac || idx}`} className="hover:bg-[var(--bg-surface-elevated)]/60">
                      <td className="py-3 px-4 font-medium text-[var(--text-primary)]">
                        {d.hostname || d.type || "Dispositivo LAN"}
                      </td>
                      <td className="py-3 px-3 font-mono text-[var(--accent-soft-text)] tabular-nums">
                        {d.ip || "—"}
                      </td>
                      <td className="py-3 px-3 font-mono text-[var(--text-secondary)]">
                        {d.mac || "—"}
                      </td>
                      <td className="py-3 px-3 font-mono text-[var(--text-muted)]">
                        {d.iface || "—"}
                      </td>
                      <td className="py-3 px-4 text-right">
                        <StatusBadge tone={d.status === "online" ? "success" : "neutral"}>
                          {d.status || "activo"}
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

      {/* Malla Tailscale real (/api/v1/tailscale) */}
      <section className="space-y-3">
        <div className="flex items-center gap-2 text-sm font-semibold text-[var(--text-primary)]">
          <Globe className="w-4 h-4 text-[var(--accent-primary)]" aria-hidden="true" />
          <h2>Malla Tailscale ({tailscaleNodes.length})</h2>
        </div>

        {tsError ? (
          <ErrorState
            title="No se pudo consultar Tailscale"
            message={tsError}
            onRetry={() => loadAll()}
          />
        ) : tailscaleNodes.length === 0 ? (
          <EmptyState
            icon={Globe}
            title="Sin nodos Tailscale informados"
            description="El backend no devolvió nodos activos en la malla."
          />
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
            {tailscaleNodes.map((n, idx) => {
              const osLower = String(n.os || "").toLowerCase();
              const Icon = n.self ? Server : osLower.includes("win") ? Laptop : Smartphone;
              const displayName =
                n.name === "localhost" && osLower.includes("ios") ? "iPhone" : n.name || `Nodo ${idx + 1}`;
              return (
                <div
                  key={`${displayName}-${n.ip || idx}`}
                  className={`hl-surface rounded-2xl p-4 space-y-2 ${n.online ? "" : "opacity-65"}`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 min-w-0">
                      <Icon className="w-4 h-4 text-[var(--accent-primary)] shrink-0" aria-hidden="true" />
                      <span className="text-sm font-semibold text-[var(--text-primary)] truncate">
                        {displayName}
                      </span>
                    </div>
                    <StatusBadge tone={n.online ? "success" : "neutral"}>
                      {n.self ? "Host" : n.online ? "Online" : "Offline"}
                    </StatusBadge>
                  </div>
                  <div className="text-xs font-mono text-[var(--accent-soft-text)] tabular-nums">
                    {n.ip || "—"}
                  </div>
                  <div className="text-xs text-[var(--text-muted)] truncate">
                    {n.os || "OS sin informar"}
                    {n.cur_addr ? ` · ${n.cur_addr}` : ""}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Auditoria real: Puertos + Fail2ban (/api/v1/security/audit) */}
      <section className="space-y-3">
        <div className="flex items-center gap-2 text-sm font-semibold text-[var(--text-primary)]">
          <ShieldCheck className="w-4 h-4 text-[var(--accent-primary)]" aria-hidden="true" />
          <h2>Seguridad del host (puertos y Fail2ban)</h2>
        </div>

        {auditError ? (
          <ErrorState
            title="No se pudo completar la auditoría de seguridad"
            message={auditError}
            onRetry={() => loadAll()}
          />
        ) : (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div className="hl-surface rounded-2xl p-4 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-sm font-semibold text-[var(--text-primary)] flex items-center gap-2">
                  <Radio className="w-4 h-4 text-[var(--accent-primary)]" aria-hidden="true" />
                  <span>Puertos escuchando en localhost</span>
                </h3>
                <StatusBadge tone="neutral">{openPorts.length} abiertos</StatusBadge>
              </div>
              {openPorts.length === 0 ? (
                <p className="text-xs text-[var(--text-muted)]">Sin puertos abiertos reportados.</p>
              ) : (
                <div className="flex flex-wrap gap-2">
                  {openPorts.map((port) => (
                    <span
                      key={port}
                      className="px-3 py-1.5 rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-default)] font-mono text-xs text-[var(--accent-soft-text)] tabular-nums"
                    >
                      :{port}
                    </span>
                  ))}
                </div>
              )}
            </div>

            <div className="hl-surface rounded-2xl p-4 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-sm font-semibold text-[var(--text-primary)]">
                  Fail2ban (IPs bloqueadas reales)
                </h3>
                <StatusBadge tone={bannedIps.length > 0 ? "warning" : "success"}>
                  {bannedIps.length} bloqueadas
                </StatusBadge>
              </div>
              {bannedIps.length === 0 ? (
                <p className="text-xs text-[var(--text-secondary)]">
                  No hay IPs bloqueadas actualmente por Fail2ban.
                </p>
              ) : (
                <ul className="space-y-2 text-xs font-mono">
                  {bannedIps.map((b, idx) => {
                    const ip = typeof b === "string" ? b : b.ip;
                    const jail = typeof b === "object" && b?.jail ? b.jail : "fail2ban";
                    return (
                      <li
                        key={`${ip}-${idx}`}
                        className="p-2.5 rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] flex items-center justify-between gap-2"
                      >
                        <span className="text-[var(--text-primary)]">{ip}</span>
                        <StatusBadge tone="danger">{jail}</StatusBadge>
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>
          </div>
        )}
      </section>
    </div>
  );
}
