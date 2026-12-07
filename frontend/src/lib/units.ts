import { useSyncExternalStore } from "react";

/**
 * How the interface writes numbers: Indian (45,91,910 · 45.9L · 1.5Cr, the
 * default) or International (4,591,910 · 4.6M · 15M). Display only — the data,
 * the queries and the model's written answer are never changed.
 */
export type Units = "indian" | "international";

const KEY = "nha.units";
const listeners = new Set<() => void>();

function read(): Units {
  try {
    return localStorage.getItem(KEY) === "international" ? "international" : "indian";
  } catch {
    return "indian";
  }
}

let current: Units = typeof window === "undefined" ? "indian" : read();

export function getUnits(): Units {
  return current;
}

export function setUnits(u: Units): void {
  current = u;
  try {
    localStorage.setItem(KEY, u);
  } catch {
    /* private mode: keep it for this visit */
  }
  listeners.forEach((l) => l());
}

/** Re-render on a change of units. */
export function useUnits(): Units {
  return useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    getUnits,
    () => "indian"
  );
}

export function locale(u: Units = current): string {
  return u === "indian" ? "en-IN" : "en-US";
}
