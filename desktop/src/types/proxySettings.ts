/** Outbound proxy settings contracts mirroring Stage 22-2A `/api/v1/settings/proxy`. */

export type ProxyScheme = "http" | "https" | "socks5";

export const PROXY_SCHEMES: readonly ProxyScheme[] = ["http", "https", "socks5"];

/** Non-secret proxy configuration view returned by the backend. */
export interface ProxySettingsView {
  enabled: boolean;
  scheme: ProxyScheme;
  host: string;
  port: number;
  no_proxy: string[];
  has_credentials: boolean;
  socks5_supported: boolean;
  proxy_url_redacted: string | null;
}

/**
 * Write-only update payload. `username`/`password` are never read back from the
 * backend and must never be persisted in browser storage.
 */
export interface ProxySettingsUpdate {
  enabled: boolean;
  scheme: ProxyScheme;
  host: string;
  port: number;
  no_proxy: string[];
  username?: string | null;
  password?: string | null;
  clear_credentials?: boolean;
}

/** Bounded strict-TLS proxy connectivity probe result (credentials never echoed). */
export interface ProxyTestResult {
  ok: boolean;
  latency_ms: number | null;
  via_proxy: boolean;
  target_url: string;
  proxy_redacted_url: string | null;
  detail: string;
  error_code: string | null;
}
