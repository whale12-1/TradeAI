import { isTauriRuntime } from "./api";

export function shouldShowNativeToast(settings: { desktop_toast_enabled: boolean; quiet_mode: boolean }, live: boolean): boolean {
  return live && settings.desktop_toast_enabled && !settings.quiet_mode;
}

export async function showNativeToast(title: string, body: string): Promise<boolean> {
  if (!isTauriRuntime()) return false;
  try {
    const { isPermissionGranted, requestPermission, sendNotification } = await import("@tauri-apps/plugin-notification");
    const granted = await isPermissionGranted() || (await requestPermission()) === "granted";
    if (!granted) return false;
    sendNotification({ title, body });
    return true;
  } catch { return false; }
}