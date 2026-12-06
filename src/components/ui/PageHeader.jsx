import React from "react";

export function PageHeader({ title, subtitle, meta, icon: Icon, actions, className = "" }) {
  return (
    <header className={`space-y-3.5 ${className}`}>
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3.5">
        <div className="flex items-center gap-3.5 min-w-0">
          {Icon && (
            <div className="w-11 h-11 rounded-2xl bg-cyan-400/15 border border-cyan-400/35 text-cyan-300 shadow-[0_0_22px_-4px_rgba(34,211,238,0.42),inset_0_1px_0_rgba(207,250,254,0.3)] flex items-center justify-center shrink-0">
              <Icon className="w-5 h-5" aria-hidden="true" />
            </div>
          )}
          <div className="min-w-0 space-y-0.5">
            <h1 className="text-xl sm:text-2xl leading-[1.2] font-bold tracking-[-0.02em] text-[var(--text-primary)]">
              {title}
            </h1>
            {(subtitle || meta) && (
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-[var(--text-secondary)]">
                {subtitle && <span>{subtitle}</span>}
                {subtitle && meta && (
                  <span className="text-cyan-400/50" aria-hidden="true">
                    ·
                  </span>
                )}
                {meta && <span className="text-cyan-200/80 tabular-nums">{meta}</span>}
              </div>
            )}
          </div>
        </div>

        {actions && (
          <div className="flex flex-wrap items-center gap-2 shrink-0">{actions}</div>
        )}
      </div>
      <div className="hl-divider" aria-hidden="true" />
    </header>
  );
}
