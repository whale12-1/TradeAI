export type UiDensity = "compact" | "comfortable";

const STORAGE_KEY = "tradecursor_ui_density";

export function readUiDensity(): UiDensity {
  if (typeof window === "undefined") return "compact";
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    return raw === "comfortable" ? "comfortable" : "compact";
  } catch {
    return "compact";
  }
}

export function applyUiDensity(density: UiDensity): void {
  if (typeof document !== "undefined") {
    document.documentElement.dataset.density = density;
  }
  if (typeof window !== "undefined") {
    try {
      window.localStorage.setItem(STORAGE_KEY, density);
    } catch {
      // Storage unavailable.
    }
  }
}

export function toggleUiDensity(): UiDensity {
  const next: UiDensity = readUiDensity() === "compact" ? "comfortable" : "compact";
  applyUiDensity(next);
  return next;
}
