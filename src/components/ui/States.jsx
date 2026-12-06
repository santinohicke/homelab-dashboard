import React from "react";
import { AlertCircle, Inbox, RefreshCw, X } from "lucide-react";
import { ActionButton } from "./ActionButton.jsx";

export function EmptyState({ icon: Icon = Inbox, title, description, actionLabel, onAction }) {
  return (
    <div className="hl-surface rounded-2xl p-8 text-center flex flex-col items-center justify-center gap-3">
      <div className="w-10 h-10 rounded-xl bg-[var(--bg-surface-elevated)] border border-[var(--border-subtle)] flex items-center justify-center text-[var(--text-muted)]">
        <Icon className="w-5 h-5" aria-hidden="true" />
      </div>
      <div className="space-y-1 max-w-sm">
        <div className="text-sm font-semibold text-[var(--text-primary)]">{title}</div>
        {description && (
          <p className="text-xs text-[var(--text-secondary)] leading-relaxed">{description}</p>
        )}
      </div>
      {actionLabel && onAction && (
        <ActionButton variant="secondary" onClick={onAction} className="mt-1">
          {actionLabel}
        </ActionButton>
      )}
    </div>
  );
}

export function ErrorState({ title = "No se pudieron cargar los datos", message, onRetry }) {
  return (
    <div
      role="alert"
      className="rounded-2xl p-6 bg-[var(--status-danger-bg)] border border-[var(--status-danger-border)] text-center flex flex-col items-center justify-center gap-3"
    >
      <AlertCircle className="w-6 h-6 text-[var(--status-danger-fg)]" aria-hidden="true" />
      <div className="space-y-1 max-w-md">
        <div className="text-sm font-semibold text-[var(--text-primary)]">{title}</div>
        {message && (
          <p className="text-xs text-[var(--status-danger-fg)] break-words">{message}</p>
        )}
      </div>
      {onRetry && (
        <ActionButton variant="ghost" icon={RefreshCw} onClick={onRetry}>
          Reintentar
        </ActionButton>
      )}
    </div>
  );
}

export function SkeletonGrid({ count = 4, columns = "grid-cols-1 md:grid-cols-2" }) {
  return (
    <div className={`grid ${columns} gap-4`} aria-busy="true" aria-label="Cargando contenido">
      {Array.from({ length: count }).map((_, idx) => (
        <div key={idx} className="hl-surface rounded-2xl p-4 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div className="h-5 w-24 rounded-full bg-white/10 animate-pulse" />
            <div className="h-4 w-16 rounded bg-white/10 animate-pulse" />
          </div>
          <div className="h-5 w-3/4 rounded bg-white/10 animate-pulse" />
          <div className="space-y-2">
            <div className="h-3.5 w-2/3 rounded bg-white/[0.07] animate-pulse" />
            <div className="h-3.5 w-1/2 rounded bg-white/[0.07] animate-pulse" />
          </div>
          <div className="pt-3 border-t border-[var(--border-subtle)] flex gap-2">
            <div className="h-9 w-24 rounded-xl bg-white/[0.08] animate-pulse" />
            <div className="h-9 w-24 rounded-xl bg-white/[0.08] animate-pulse" />
          </div>
        </div>
      ))}
    </div>
  );
}

const NOTICE_TONES = {
  info: "bg-[var(--accent-soft-bg)] border-[var(--accent-soft-border)] text-[var(--accent-soft-text)]",
  success: "bg-[var(--status-success-bg)] border-[var(--status-success-border)] text-[var(--status-success-fg)]",
  warning: "bg-[var(--status-warning-bg)] border-[var(--status-warning-border)] text-[var(--status-warning-fg)]",
  danger: "bg-[var(--status-danger-bg)] border-[var(--status-danger-border)] text-[var(--status-danger-fg)]",
};

export function NoticeBanner({ tone = "info", children, onClose, className = "" }) {
  return (
    <div
      role={tone === "danger" ? "alert" : "status"}
      className={`px-4 py-2.5 rounded-2xl border text-xs flex items-center justify-between gap-3 ${
        NOTICE_TONES[tone] || NOTICE_TONES.info
      } ${className}`}
    >
      <div className="min-w-0 break-words leading-relaxed">{children}</div>
      {onClose && (
        <button
          type="button"
          onClick={onClose}
          aria-label="Cerrar aviso"
          className="min-h-[44px] min-w-[44px] sm:min-h-[32px] sm:min-w-[32px] -mr-2 flex items-center justify-center rounded-xl text-current opacity-75 hover:opacity-100 cursor-pointer shrink-0"
        >
          <X className="w-4 h-4" aria-hidden="true" />
        </button>
      )}
    </div>
  );
}
