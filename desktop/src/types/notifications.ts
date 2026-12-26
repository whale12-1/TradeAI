export type NotificationSeverity = "INFO" | "WARN" | "CRITICAL";
export type NotificationCategory =
  | "EXECUTION"
  | "STOPS"
  | "MARGIN"
  | "DRIFT_GUARD"
  | "MARKET_ALERT"
  | "SYSTEM";

export interface NotificationView {
  id: string;
  event_type: string;
  severity: NotificationSeverity;
  category: NotificationCategory;
  title: string;
  message: string;
  ticker: string | null;
  payload: Record<string, unknown>;
  is_read: boolean;
  created_at: string;
}

export interface NotificationSettingsView {
  enabled: boolean;
  telegram_enabled: boolean;
  telegram_chat_id: string | null;
  webhook_enabled: boolean;
  categories_enabled: NotificationCategory[];
  min_severity: NotificationSeverity;
  sound_enabled: boolean;
  desktop_toast_enabled: boolean;
  quiet_mode: boolean;
  has_telegram_token: boolean;
  has_webhook_url: boolean;
  has_webhook_secret: boolean;
}

export interface NotificationSettingsUpdate {
  enabled: boolean;
  telegram_enabled: boolean;
  telegram_chat_id: string | null;
  telegram_token?: string | null;
  clear_telegram_token?: boolean;
  webhook_enabled: boolean;
  webhook_url?: string | null;
  clear_webhook_url?: boolean;
  webhook_secret?: string | null;
  clear_webhook_secret?: boolean;
  categories_enabled: NotificationCategory[];
  min_severity: NotificationSeverity;
  sound_enabled: boolean;
  desktop_toast_enabled: boolean;
  quiet_mode: boolean;
}

export interface DeliveryResult {
  channel: "telegram" | "webhook";
  success: boolean;
  detail: string;
}

export interface ConfigBundleV1 {
  schema_version: 1;
  exported_at: string;
  modules: Array<{ id: string; enabled: boolean; active_profile_id: string | null; retention_days: number }>;
  workspaces: Array<{ id: string; name: string; description: string; view_type: string; layout: Record<string, unknown>; is_default: boolean; sort_order: number }>;
  indicator_presets: Array<{ id: string; name: string; indicators: Array<Record<string, unknown>>; is_default: boolean }>;
  notifications: Omit<NotificationSettingsView, "has_telegram_token" | "has_webhook_url" | "has_webhook_secret">;
  hotkeys: Record<string, string>;
  /** Stage 22-2A optional portable screener filter presets (formulas re-validated on import). */
  screener_filter_presets?: Array<{ id: string; name: string; expr: string }>;
  /** Stage 22-2A optional portable screener conditional formatting rules. */
  screener_format_rules?: Array<{
    id: string;
    name: string;
    enabled: boolean;
    target_column: string;
    expr: string;
    tone: "positive" | "negative" | "warning" | "accent" | "neutral";
    priority: number;
  }>;
  ai_widgets?: Array<Record<string, unknown>>;
  ai_playbooks?: Array<Record<string, unknown>>;
}

export interface ConfigImportResult {
  schema_version: 1;
  mode: "merge" | "replace";
  dry_run: boolean;
  changed: Record<string, { create: number; update: number; delete: number }>;
}

export interface WsNotificationMessage {
  type: "notification";
  notification: NotificationView;
}