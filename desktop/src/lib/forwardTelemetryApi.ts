import type { ForwardTelemetryResponse } from "../types/api";
import { ApiError, resolveApiBase, resolveSessionToken } from "./api";
import { extractErrorDetail } from "./apiRequest";

export async function fetchForwardTelemetry(
  signal?: AbortSignal,
): Promise<ForwardTelemetryResponse> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const headers = new Headers();
  if (token) headers.set("X-Session-Token", token);
  const response = await fetch(`${base}/api/v1/autopilot/forward-telemetry`, {
    headers,
    signal,
  });
  if (!response.ok) {
    let detail = `Ошибка сервера (${response.status})`;
    try {
      const body: unknown = await response.json();
      detail = extractErrorDetail(body, detail);
    } catch {
      /* keep status */
    }
    throw new ApiError(response.status, detail);
  }
  return (await response.json()) as ForwardTelemetryResponse;
}
