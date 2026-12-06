import React from "react";

export function FeedCard({
  badges,
  timestamp,
  title,
  metaRows = [],
  summary,
  linksSlot,
  actionsSlot,
  className = "",
}) {
  return (
    <article
      className={`hl-surface-interactive hl-glass-sheen rounded-2xl p-4 sm:p-5 flex flex-col justify-between gap-3.5 min-w-0 ${className}`}
    >
      <div className="space-y-2.5 min-w-0">
        {(badges || timestamp) && (
          <div className="flex items-start justify-between gap-2 min-w-0">
            <div className="flex flex-wrap items-center gap-1.5 min-w-0">{badges}</div>
            {timestamp && (
              <span className="text-xs text-[var(--text-muted)] font-mono tabular-nums whitespace-nowrap shrink-0">
                {timestamp}
              </span>
            )}
          </div>
        )}

        <h3 className="text-[0.95rem] leading-[1.35] font-semibold text-white break-words">
          {title}
        </h3>

        {metaRows.length > 0 && (
          <div className="space-y-1.5 text-xs min-w-0">
            {metaRows.map((row, idx) => {
              const Icon = row.icon;
              return (
                <div
                  key={idx}
                  className={`flex items-start gap-2 min-w-0 ${
                    row.emphasis
                      ? "text-cyan-200 font-medium"
                      : "text-[var(--text-secondary)]"
                  }`}
                >
                  {Icon && (
                    <Icon
                      className={`w-3.5 h-3.5 mt-0.5 shrink-0 ${
                        row.emphasis ? "text-cyan-400" : "text-[var(--text-muted)]"
                      }`}
                      aria-hidden="true"
                    />
                  )}
                  <span className="break-words min-w-0 tabular-nums">{row.text}</span>
                </div>
              );
            })}
          </div>
        )}

        {summary && (
          <p className="text-xs leading-relaxed text-[var(--text-secondary)] line-clamp-2 break-words">
            {summary}
          </p>
        )}

        {linksSlot && <div className="flex flex-wrap gap-2 pt-0.5">{linksSlot}</div>}
      </div>

      {actionsSlot && (
        <div className="pt-3 border-t border-white/10 flex flex-wrap items-center justify-between gap-2">
          {actionsSlot}
        </div>
      )}
    </article>
  );
}
