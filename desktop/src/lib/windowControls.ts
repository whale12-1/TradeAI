import { isTauriRuntime } from "./api";

/** Returns true when running inside a native Tauri desktop window. */
export function isDesktopWindow(): boolean {
  return isTauriRuntime();
}

async function withCurrentWindow<T>(
  action: (win: import("@tauri-apps/api/window").Window) => Promise<T>,
  fallback: T,
): Promise<T> {
  if (!isTauriRuntime()) {
    return fallback;
  }
  try {
    const { getCurrentWindow } = await import("@tauri-apps/api/window");
    return await action(getCurrentWindow());
  } catch {
    return fallback;
  }
}

/** Minimize the active Tauri window; safe no-op outside Tauri runtime. */
export async function minimizeWindow(): Promise<boolean> {
  return withCurrentWindow(async (win) => {
    await win.minimize();
    return true;
  }, false);
}

/** Toggle maximize/restore on the active Tauri window; safe no-op outside Tauri runtime. */
export async function toggleMaximizeWindow(): Promise<boolean> {
  return withCurrentWindow(async (win) => {
    await win.toggleMaximize();
    return true;
  }, false);
}

/** Query maximized state of the active Tauri window; returns false outside Tauri runtime. */
export async function isWindowMaximized(): Promise<boolean> {
  return withCurrentWindow(async (win) => win.isMaximized(), false);
}

/** Close the active Tauri window; safe no-op outside Tauri runtime. */
export async function closeWindow(): Promise<boolean> {
  return withCurrentWindow(async (win) => {
    await win.close();
    return true;
  }, false);
}

/** Begin dragging the frameless Tauri window; safe no-op outside Tauri runtime. */
export async function startWindowDragging(): Promise<boolean> {
  return withCurrentWindow(async (win) => {
    await win.startDragging();
    return true;
  }, false);
}
