import React from "react";

export function BottomTabBar({ tabs, activeTab, onSelect }) {
  return (
    <nav
      aria-label="Navegación principal móvil"
      className="md:hidden fixed bottom-0 inset-x-0 z-40 px-3 pt-1"
      style={{ paddingBottom: "max(0.5rem, env(safe-area-inset-bottom, 0px))" }}
    >
      <div className="hl-glass-bar border rounded-2xl grid grid-cols-5 max-w-lg mx-auto p-1">
        {tabs.map((tab) => {
          const Icon = tab.icon;
          const isActive = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              onClick={() => onSelect(tab.id)}
              aria-current={isActive ? "page" : undefined}
              className={`min-h-[50px] flex flex-col items-center justify-center gap-1 px-1 py-1.5 rounded-xl transition-all cursor-pointer border ${
                isActive
                  ? "hl-tab-active"
                  : "text-[var(--text-muted)] hover:text-white border-transparent"
              }`}
            >
              <Icon className={`w-5 h-5 ${isActive ? "text-cyan-300" : ""}`} aria-hidden="true" />
              <span className="text-[11px] leading-none font-medium truncate max-w-full">
                {tab.shortLabel || tab.label}
              </span>
            </button>
          );
        })}
      </div>
    </nav>
  );
}
