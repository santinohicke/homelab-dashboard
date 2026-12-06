import React from "react";

const TONE_MAP = {
  neutral:
    "bg-[var(--status-neutral-bg)] text-[var(--status-neutral-fg)] border-[var(--status-neutral-border)]",
  info:
    "bg-[var(--accent-soft-bg)] text-[var(--accent-soft-text)] border-[var(--accent-soft-border)] shadow-[0_0_12px_-4px_rgba(34,211,238,0.35)]",
  success:
    "bg-[var(--status-success-bg)] text-[var(--status-success-fg)] border-[var(--status-success-border)] shadow-[0_0_12px_-4px_rgba(16,185,129,0.32)]",
  warning:
    "bg-[var(--status-warning-bg)] text-[var(--status-warning-fg)] border-[var(--status-warning-border)] shadow-[0_0_12px_-4px_rgba(226,232,112,0.28)]",
  danger:
    "bg-[var(--status-danger-bg)] text-[var(--status-danger-fg)] border-[var(--status-danger-border)] shadow-[0_0_12px_-4px_rgba(244,63,94,0.32)]",
};

const DOT_MAP = {
  neutral: "bg-slate-300",
  info: "bg-cyan-400 shadow-[0_0_6px_#22d3ee]",
  success: "bg-emerald-400 shadow-[0_0_6px_#34d399]",
  warning: "bg-[#e2e870] shadow-[0_0_6px_#e2e870]",
  danger: "bg-rose-400 shadow-[0_0_6px_#fb7185]",
};

export function StatusBadge({
  tone = "neutral",
  icon: Icon,
  dot = false,
  className = "",
  children,
  title,
}) {
  return (
    <span
      title={title}
      className={`inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-xs font-medium border whitespace-nowrap shadow-[inset_0_1px_0_rgba(255,255,255,0.14)] ${
        TONE_MAP[tone] || TONE_MAP.neutral
      } ${className}`}
    >
      {dot && <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${DOT_MAP[tone] || DOT_MAP.neutral}`} aria-hidden="true" />}
      {Icon && <Icon className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />}
      <span>{children}</span>
    </span>
  );
}
