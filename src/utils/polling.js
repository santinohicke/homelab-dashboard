import { useEffect, useRef } from "react";

export async function fetchJson(url, options = {}) {
  const res = await fetch(url, { credentials: "same-origin", ...options });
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
 * Polling seguro sin superposicion: espera a que termine el request actual antes de
 * programar el siguiente (nunca aborta un request lento en curso) y pausa cuando la
 * pestana esta oculta.
 */
export function useVisibilityPolling(callback, intervalMs, enabled = true) {
  const cbRef = useRef(callback);

  useEffect(() => {
    cbRef.current = callback;
  }, [callback]);

  useEffect(() => {
    if (!enabled) return undefined;

    let disposed = false;
    let inFlight = false;
    let timer = null;
    const ctrl = new AbortController();

    const scheduleNext = () => {
      if (disposed || !intervalMs || intervalMs <= 0) return;
      if (timer) clearTimeout(timer);
      timer = setTimeout(run, intervalMs);
    };

    const run = async () => {
      if (disposed || inFlight) return;
      if (typeof document !== "undefined" && document.hidden) return;
      inFlight = true;
      try {
        await cbRef.current(ctrl.signal);
      } catch {
        // El callback maneja sus propios errores; evitar rejection no atrapada.
      } finally {
        inFlight = false;
        scheduleNext();
      }
    };

    const handleVisibility = () => {
      if (!document.hidden && !inFlight) {
        if (timer) clearTimeout(timer);
        run();
      }
    };

    run();
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", handleVisibility);
    }

    return () => {
      disposed = true;
      ctrl.abort();
      if (timer) clearTimeout(timer);
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", handleVisibility);
      }
    };
  }, [intervalMs, enabled]);
}
