import { ApiError, resolveApiBase, resolveSessionToken } from "./api";

export type InboxCategory = "execution" | "bots" | "alerts" | "news" | "system";
export type InboxPriority = "P0" | "P1" | "P2";

export interface NotificationActionTarget {
  workspace_tab?: string | null;
  widget_type?: string | null;
  ticker?: string | null;
  entity_id?: string | null;
}

export interface NotificationInboxItem {
  notif_id: string;
  ts_utc: string;
  category: InboxCategory;
  priority: InboxPriority;
  title: string;
  body: string;
  ticker: string | null;
  source_label: string;
  verification_status: string | null;
  action_target: NotificationActionTarget;
  is_read: boolean;
  suppress_toast?: boolean;
}

export interface NotificationInboxResponse {
  items: NotificationInboxItem[];
  total_count: number;
  unread_count: number;
  unread_by_category: Record<InboxCategory, number>;
}

export interface NotificationCategoryPref {
  in_app: boolean;
  toast: boolean;
  telegram: boolean;
  min_priority: InboxPriority;
}

export interface NotificationInboxPreferences {
  dnd_enabled: boolean;
  categories: Record<InboxCategory, NotificationCategoryPref>;
  updated_at?: string;
}

export interface MarkInboxReadResponse {
  updated: number;
  unread_count: number;
  unread_by_category: Record<InboxCategory, number>;
}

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
    } catch {
      // keep fallback
    }
    throw new ApiError(response.status, message, data);
  }
  return response.json() as Promise<T>;
}

export function fetchNotificationInbox(
  params: {
    category?: InboxCategory | "all";
    priority?: InboxPriority | "ALL";
    unread_only?: boolean;
    only_my_tickers?: boolean;
    limit?: number;
    offset?: number;
  } = {},
  signal?: AbortSignal,
): Promise<NotificationInboxResponse> {
  const query = new URLSearchParams();
  if (params.category && params.category !== "all") query.set("category", params.category);
  if (params.priority && params.priority !== "ALL") query.set("priority", params.priority);
  if (params.unread_only) query.set("unread_only", "true");
  if (params.only_my_tickers) query.set("only_my_tickers", "true");
  if (params.limit !== undefined) query.set("limit", String(params.limit));
  if (params.offset !== undefined) query.set("offset", String(params.offset));
  return request<NotificationInboxResponse>(
    `/api/v1/notifications/inbox${query.size ? `?${query}` : ""}`,
    { signal },
  );
}

export function markInboxRead(
  body: { ids?: string[]; mark_all?: boolean; category?: InboxCategory | "all" },
  signal?: AbortSignal,
): Promise<MarkInboxReadResponse> {
  return request<MarkInboxReadResponse>("/api/v1/notifications/mark-read", {
    method: "POST",
    body: JSON.stringify(body),
    signal,
  });
}

export function fetchNotificationPreferences(
  signal?: AbortSignal,
): Promise<NotificationInboxPreferences> {
  return request<NotificationInboxPreferences>("/api/v1/notifications/preferences", { signal });
}

export function updateNotificationPreferences(
  body: {
    dnd_enabled?: boolean;
    categories?: Partial<Record<InboxCategory, Partial<NotificationCategoryPref>>>;
  },
  signal?: AbortSignal,
): Promise<NotificationInboxPreferences> {
  return request<NotificationInboxPreferences>("/api/v1/notifications/preferences", {
    method: "PUT",
    body: JSON.stringify(body),
    signal,
  });
}
