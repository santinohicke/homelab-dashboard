import { useEffect, useRef } from "react";

export async function fetchJson(url, options = {}) {
  const res = await fetch(url, options);
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  return { ok: res.ok, status: res.status, data };
}

export function formatApiError(status, data) {
  const msg = data && (data.error || data.message || data.detail);
  return msg ? `Error ${status}: ${msg}` : `Error HTTP ${status}`;
}

export function formatArgentinaTime(date = new Date()) {
  try {
    return (
      new Intl.DateTimeFormat("es-AR", {
        timeZone: "America/Argentina/Buenos_Aires",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      }).format(date) + " ART"
    );
  } catch {
    return date.toLocaleTimeString("es-AR", { hour: "2-digit", minute: "2-digit" }) + " ART";
  }
}

/**
 * Polling seguro con AbortController y pausa automatica cuando la pestana esta oculta.
 * El callback recibe `{ signal }` y nunca se invoca sincronicamente con setState directo
 * fuera del contexto asincrono.
 */
export function useVisibilityPolling(callback, intervalMs, enabled = true) {
  const cbRef = useRef(callback);

  useEffect(() => {
    cbRef.current = callback;
  }, [callback]);

  useEffect(() => {
    if (!enabled) return undefined;

    let ctrl = new AbortController();
    let timer = null;

    const run = () => {
      if (typeof document !== "undefined" && document.hidden) return;
      ctrl.abort();
      ctrl = new AbortController();
      cbRef.current(ctrl.signal);
    };

    const handleVisibility = () => {
      if (!document.hidden) {
        run();
      }
    };

    run();
    if (intervalMs && intervalMs > 0) {
      timer = setInterval(run, intervalMs);
    }
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", handleVisibility);
    }

    return () => {
      ctrl.abort();
      if (timer) clearInterval(timer);
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", handleVisibility);
      }
    };
  }, [intervalMs, enabled]);
}
