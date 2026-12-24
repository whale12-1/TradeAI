import { ApiError, resolveApiBase, resolveSessionToken } from "./api";
import type { HotkeyBindings } from "./hotkeys";
import type { ConfigBundleV1, ConfigImportResult, DeliveryResult, NotificationCategory, NotificationSettingsUpdate, NotificationSettingsView, NotificationSeverity, NotificationView } from "../types/notifications";

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const headers = new Headers(init.headers);
  if (init.body) headers.set("Content-Type", "application/json");
  if (token) headers.set("X-Session-Token", token);
  const response = await fetch(`${base}${path}`, { ...init, headers });
  if (!response.ok) {
    let data: unknown;
    let message = `Ошибка сервера (${response.status})`;
    try {
      data = await response.json();
      const detail = (data as { detail?: unknown }).detail;
      if (typeof detail === "string") message = detail;
      else if (Array.isArray(detail)) message = detail.map((item) => typeof item === "object" && item && "msg" in item ? String((item as { msg: unknown }).msg) : String(item)).join("; ");
    } catch { /* keep fallback */ }
    throw new ApiError(response.status, message, data);
  }
  return response.json() as Promise<T>;
}

export function fetchNotifications(params: { category?: NotificationCategory; severity?: NotificationSeverity; unread_only?: boolean; since?: string; limit?: number } = {}, signal?: AbortSignal): Promise<NotificationView[]> {
  const query = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => { if (value !== undefined) query.set(key, String(value)); });
  return request(`/api/v1/notifications${query.size ? `?${query}` : ""}`, { signal });
}
export const markNotificationRead = (id: string, signal?: AbortSignal) => request<NotificationView>(`/api/v1/notifications/${encodeURIComponent(id)}/read`, { method: "POST", signal });
export const markAllNotificationsRead = (signal?: AbortSignal) => request<{ updated: number }>("/api/v1/notifications/read-all", { method: "POST", signal });
export const fetchNotificationSettings = (signal?: AbortSignal) => request<NotificationSettingsView>("/api/v1/notification-settings", { signal });
export const updateNotificationSettings = (body: NotificationSettingsUpdate, signal?: AbortSignal) => request<NotificationSettingsView>("/api/v1/notification-settings", { method: "PUT", body: JSON.stringify(body), signal });
export const testNotificationChannels = (channels: Array<"telegram" | "webhook"> | null, signal?: AbortSignal) => request<DeliveryResult[]>("/api/v1/notification-settings/test", { method: "POST", body: JSON.stringify({ channels }), signal });
export const fetchHotkeys = (signal?: AbortSignal) => request<{ bindings: HotkeyBindings }>("/api/v1/hotkeys", { signal });
export const updateHotkeys = (bindings: HotkeyBindings, signal?: AbortSignal) => request<{ bindings: HotkeyBindings }>("/api/v1/hotkeys", { method: "PUT", body: JSON.stringify({ bindings }), signal });
export const resetHotkeys = (signal?: AbortSignal) => request<{ bindings: HotkeyBindings }>("/api/v1/hotkeys/reset", { method: "POST", signal });
export const exportConfig = (signal?: AbortSignal) => request<ConfigBundleV1>("/api/v1/config/export", { signal });
export const importConfig = (bundle: ConfigBundleV1, mode: "merge" | "replace", dry_run: boolean, signal?: AbortSignal) => request<ConfigImportResult>("/api/v1/config/import", { method: "POST", body: JSON.stringify({ mode, dry_run, bundle }), signal });

export function mergeNotifications(current: NotificationView[], incoming: NotificationView[]): NotificationView[] {
  const byId = new Map(current.map((item) => [item.id, item]));
  for (const item of incoming) byId.set(item.id, item);
  return [...byId.values()].sort((a, b) => b.created_at.localeCompare(a.created_at)).slice(0, 500);
}