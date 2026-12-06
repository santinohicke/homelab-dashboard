import React from "react";

const VALUE_TONES = {
  default: "text-[var(--text-primary)]",
  accent: "text-cyan-300",
  success: "text-emerald-300",
  warning: "text-[#e2e870]",
  danger: "text-rose-300",
};

const ICON_WELLS = {
  cyan: "bg-cyan-400/15 text-cyan-300 border-cyan-400/30 shadow-[0_0_16px_-4px_rgba(34,211,238,0.4)]",
  sky: "bg-sky-400/15 text-sky-300 border-sky-400/30 shadow-[0_0_16px_-4px_rgba(56,189,248,0.38)]",
  emerald: "bg-emerald-400/15 text-emerald-300 border-emerald-400/30 shadow-[0_0_16px_-4px_rgba(52,211,153,0.38)]",
  lime: "bg-[#e2e870]/15 text-[#e2e870] border-[#e2e870]/35 shadow-[0_0_16px_-4px_rgba(226,232,112,0.32)]",
  rose: "bg-rose-400/15 text-rose-300 border-rose-400/30 shadow-[0_0_16px_-4px_rgba(251,113,133,0.38)]",
};

const BAR_GRADIENTS = {
  accent: "bg-gradient-to-r from-cyan-400 to-sky-300 shadow-[0_0_10px_rgba(34,211,238,0.45)]",
  success: "bg-gradient-to-r from-emerald-400 to-teal-300 shadow-[0_0_10px_rgba(52,211,153,0.42)]",
  warning: "bg-gradient-to-r from-[#d4dc52] to-[#e2e870] shadow-[0_0_10px_rgba(226,232,112,0.4)]",
  danger: "bg-gradient-to-r from-rose-500 to-rose-300 shadow-[0_0_10px_rgba(244,63,94,0.45)]",
};

export function MetricTile({
  label,
  value,
  unit,
  subtext,
  icon: Icon,
  iconTone = "cyan",
  tone = "default",
  progress,
  progressTone = "accent",
  className = "",
}) {
  return (
    <div
      className={`hl-surface-interactive hl-glass-sheen rounded-2xl p-4 flex flex-col justify-between gap-2.5 min-w-0 ${className}`}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-medium text-[var(--text-secondary)] truncate">{label}</span>
        {Icon && (
          <div
            className={`w-8 h-8 rounded-xl border flex items-center justify-center shrink-0 ${
              ICON_WELLS[iconTone] || ICON_WELLS.cyan
            }`}
          >
            <Icon className="w-4 h-4" aria-hidden="true" />
          </div>
        )}
      </div>

      <div className="flex items-baseline gap-1.5 min-w-0">
        <span
          className={`text-2xl sm:text-[1.65rem] font-bold tracking-tight tabular-nums truncate ${
            VALUE_TONES[tone] || VALUE_TONES.default
          }`}
        >
          {value ?? "—"}
        </span>
        {unit && <span className="text-xs text-[var(--text-muted)] shrink-0">{unit}</span>}
      </div>

      {typeof progress === "number" && Number.isFinite(progress) && (
        <div className="w-full h-1.5 rounded-full bg-white/10 overflow-hidden" aria-hidden="true">
          <div
            className={`h-full rounded-full transition-[width] duration-300 ${
              BAR_GRADIENTS[progressTone] || BAR_GRADIENTS.accent
            }`}
            style={{ width: `${Math.max(0, Math.min(100, progress))}%` }}
          />
        </div>
      )}

      {subtext && (
        <div className="text-xs text-[var(--text-muted)] truncate tabular-nums">{subtext}</div>
      )}
    </div>
  );
}
