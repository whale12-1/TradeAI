/**
 * Stage 22-2B outbound proxy settings client (`GET/PUT /api/v1/settings/proxy`,
 * `POST /api/v1/settings/proxy/test`). Credentials travel strictly write-only in
 * the PUT body and are never read back from the backend.
 */
import type {
  ProxySettingsUpdate,
  ProxySettingsView,
  ProxyTestResult,
} from "../types/proxySettings";
import { requestApiJson } from "./apiRequest";

const PROXY_SETTINGS_PATH = "/api/v1/settings/proxy";

export function fetchProxySettings(signal?: AbortSignal): Promise<ProxySettingsView> {
  return requestApiJson<ProxySettingsView>(
    PROXY_SETTINGS_PATH,
    signal ? { signal } : undefined,
  );
}

export function updateProxySettings(
  payload: ProxySettingsUpdate,
  signal?: AbortSignal,
): Promise<ProxySettingsView> {
  return requestApiJson<ProxySettingsView>(PROXY_SETTINGS_PATH, {
    method: "PUT",
    body: JSON.stringify(payload),
    ...(signal ? { signal } : {}),
  });
}

export function testProxyConnection(signal?: AbortSignal): Promise<ProxyTestResult> {
  return requestApiJson<ProxyTestResult>(
    `${PROXY_SETTINGS_PATH}/test`,
    { method: "POST", ...(signal ? { signal } : {}) },
  );
}
