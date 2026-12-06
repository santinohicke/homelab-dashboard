import React from "react";
import { Search, X } from "lucide-react";

export function SearchFilterBar({
  tabs = [],
  activeTab,
  onTabChange,
  searchQuery,
  onSearchChange,
  searchPlaceholder = "Buscar...",
  chips = [],
  activeChip,
  onChipChange,
  extraControls,
  className = "",
}) {
  return (
    <div className={`space-y-3 ${className}`}>
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-3">
        {tabs.length > 0 && (
          <div
            role="tablist"
            className="hl-surface flex items-center gap-1 p-1 rounded-2xl overflow-x-auto no-scrollbar max-w-full"
          >
            {tabs.map((tab) => {
              const isActive = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={isActive}
                  onClick={() => onTabChange?.(tab.id)}
                  className={`min-h-[44px] sm:min-h-[36px] px-3.5 rounded-xl text-sm sm:text-xs font-medium transition-all whitespace-nowrap shrink-0 cursor-pointer border tabular-nums ${
                    isActive
                      ? "hl-tab-active"
                      : "text-[var(--text-secondary)] hover:text-white hover:bg-white/[0.06] border-transparent"
                  }`}
                >
                  <span>{tab.label}</span>
                  {typeof tab.count === "number" && (
                    <span
                      className={`ml-1.5 ${
                        isActive ? "text-cyan-200" : "text-[var(--text-muted)]"
                      }`}
                    >
                      {tab.count}
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        )}

        {typeof onSearchChange === "function" && (
          <div className="relative flex-1 md:max-w-xs min-w-0">
            <Search
              className="w-4 h-4 text-cyan-300/70 absolute left-3.5 top-1/2 -translate-y-1/2 pointer-events-none"
              aria-hidden="true"
            />
            <input
              type="search"
              value={searchQuery || ""}
              onChange={(e) => onSearchChange(e.target.value)}
              placeholder={searchPlaceholder}
              aria-label={searchPlaceholder}
              className="hl-surface w-full min-h-[44px] sm:min-h-[38px] pl-10 pr-11 rounded-xl text-base sm:text-sm text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-cyan-400/60 focus:shadow-[0_0_20px_-4px_rgba(34,211,238,0.3)] focus:outline-none transition-all"
            />
            {searchQuery && (
              <button
                type="button"
                onClick={() => onSearchChange("")}
                aria-label="Limpiar búsqueda"
                className="absolute right-0 top-1/2 -translate-y-1/2 min-h-[44px] min-w-[44px] sm:min-h-[38px] sm:min-w-[38px] flex items-center justify-center text-[var(--text-muted)] hover:text-white cursor-pointer"
              >
                <X className="w-4 h-4" aria-hidden="true" />
              </button>
            )}
          </div>
        )}
      </div>

      {(chips.length > 0 || extraControls) && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          {chips.length > 0 && (
            <div className="flex items-center gap-1.5 overflow-x-auto no-scrollbar max-w-full py-0.5">
              {chips.map((chip) => {
                const isSelected = activeChip === chip.id;
                return (
                  <button
                    key={chip.id}
                    type="button"
                    onClick={() => onChipChange?.(chip.id)}
                    className={`min-h-[44px] sm:min-h-[34px] px-3 rounded-xl text-xs font-medium border transition-all whitespace-nowrap shrink-0 cursor-pointer tabular-nums ${
                      isSelected
                        ? "hl-tab-active"
                        : "bg-white/[0.04] text-[var(--text-secondary)] border-white/10 hover:text-white hover:bg-white/[0.08] hover:border-white/20"
                    }`}
                  >
                    <span>{chip.label}</span>
                    {typeof chip.count === "number" && (
                      <span className="ml-1.5 text-[var(--text-muted)]">{chip.count}</span>
                    )}
                  </button>
                );
              })}
            </div>
          )}

          {extraControls && (
            <div className="flex flex-wrap items-center gap-2">{extraControls}</div>
          )}
        </div>
      )}
    </div>
  );
}
