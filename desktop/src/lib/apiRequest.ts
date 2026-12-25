import { resolveApiBase, resolveSessionToken } from "./api";

/** Error carrying the backend HTTP status and the raw redacted `detail` payload. */
export class ApiRequestError extends Error {
  status: number;
  detail?: unknown;

  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.name = "ApiRequestError";
    this.status = status;
    this.detail = detail;
  }
}

/** Extract a human-readable backend message from FastAPI `HTTPException`/validation payloads. */
export function extractErrorDetail(payload: unknown, fallback: string): string {
  if (typeof payload !== "object" || payload === null) {
    return fallback;
  }
  const record = payload as { detail?: unknown; message?: unknown };
  const detail = record.detail;
  if (typeof detail === "string" && detail.trim()) {
    return detail;
  }
  if (Array.isArray(detail)) {
    const parts: string[] = [];
    for (const item of detail) {
      if (typeof item === "string" && item.trim()) {
        parts.push(item);
      } else if (typeof item === "object" && item !== null && "msg" in item) {
        parts.push(String((item as { msg: unknown }).msg));
      }
    }
    if (parts.length > 0) {
      return parts.join("; ");
    }
  }
  if (typeof record.message === "string" && record.message.trim()) {
    return record.message;
  }
  return fallback;
}

/**
 * Fetch JSON from the backend with the session token header and strict error
 * mapping. Used by Stage 22-2B secondary surfaces (screener filters/rules, proxy).
 */
export async function requestApiJson<T>(path: string, init?: RequestInit): Promise<T> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const headers = new Headers(init?.headers);
  if (init?.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (token) {
    headers.set("X-Session-Token", token);
  }
  const response = await fetch(`${base}${path}`, { ...init, headers });
  if (!response.ok) {
    let payload: unknown;
    try {
      payload = await response.json();
    } catch {
      payload = undefined;
    }
    throw new ApiRequestError(
      response.status,
      extractErrorDetail(payload, `Ошибка сервера (${response.status})`),
      payload,
    );
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}
