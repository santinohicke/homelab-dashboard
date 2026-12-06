import React from "react";
import { RefreshCw } from "lucide-react";

const VARIANTS = {
  primary: "hl-btn-primary",
  secondary: "hl-btn-secondary",
  ghost: "hl-btn-ghost",
  danger: "hl-btn-danger",
  success: "hl-btn-success",
};

export function ActionButton({
  variant = "ghost",
  size = "md",
  icon: Icon,
  loading = false,
  disabled = false,
  className = "",
  children,
  type = "button",
  ...rest
}) {
  const isDisabled = disabled || loading;
  const sizeCls =
    size === "icon"
      ? "min-h-[44px] min-w-[44px] sm:min-h-[38px] sm:min-w-[38px] p-2"
      : "min-h-[44px] sm:min-h-[38px] px-4 py-2 text-sm sm:text-xs";

  return (
    <button
      type={type}
      disabled={isDisabled}
      className={`inline-flex items-center justify-center gap-2 rounded-xl transition-all duration-200 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap active:scale-[0.98] ${sizeCls} ${
        VARIANTS[variant] || VARIANTS.ghost
      } ${className}`}
      {...rest}
    >
      {loading ? (
        <RefreshCw className="w-4 h-4 sm:w-3.5 sm:h-3.5 animate-spin shrink-0" aria-hidden="true" />
      ) : Icon ? (
        <Icon className="w-4 h-4 sm:w-3.5 sm:h-3.5 shrink-0" aria-hidden="true" />
      ) : null}
      {children}
    </button>
  );
}
