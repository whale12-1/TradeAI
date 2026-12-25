/**
 * Stage 22-2B authenticated sanitized diagnostics ZIP download
 * (`GET /api/v1/diagnostics/bundle.zip`). The archive is built by the backend;
 * tokens, proxy passwords, accounts, balances and trade history are excluded.
 */
import { resolveApiBase, resolveSessionToken } from "./api";
import { ApiRequestError, extractErrorDetail } from "./apiRequest";

export const DIAGNOSTICS_BUNDLE_PATH = "/api/v1/diagnostics/bundle.zip";

/** Fallback filename mirroring the backend (`tradecursor-diagnostics-YYYY-MM-DD.zip`). */
export function fallbackDiagnosticsFilename(now: Date = new Date()): string {
  return `tradecursor-diagnostics-${now.toISOString().slice(0, 10)}.zip`;
}

/** Parse `Content-Disposition` (`filename` or RFC 5987 `filename*`) without extra dependencies. */
export function parseContentDispositionFilename(header: string | null): string | null {
  if (!header) {
    return null;
  }
  const extended = /filename\*=UTF-8''([^;]+)/i.exec(header);
  if (extended?.[1]) {
    try {
      const decoded = decodeURIComponent(extended[1].trim().replace(/^"|"$/g, ""));
      if (decoded.trim()) {
        return decoded.trim();
      }
    } catch {
      // Fall back to the plain filename parameter below.
    }
  }
  const plain = /filename="?([^";]+)"?/i.exec(header);
  const value = plain?.[1]?.trim();
  return value ? value : null;
}

function sanitizeFilename(name: string): string {
  const cleaned = name.replace(/[\\/]/g, "_").trim();
  return cleaned || fallbackDiagnosticsFilename();
}

/** Download the sanitized diagnostics archive with the `X-Session-Token` header. */
export async function downloadDiagnosticsBundle(signal?: AbortSignal): Promise<string> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const headers = new Headers();
  if (token) {
    headers.set("X-Session-Token", token);
  }
  const response = await fetch(`${base}${DIAGNOSTICS_BUNDLE_PATH}`, {
    headers,
    ...(signal ? { signal } : {}),
  });
  if (!response.ok) {
    let payload: unknown;
    try {
      payload = await response.json();
    } catch {
      payload = undefined;
    }
    throw new ApiRequestError(
      response.status,
      extractErrorDetail(
        payload,
        `Не удалось собрать диагностический архив (${response.status})`,
      ),
      payload,
    );
  }
  const blob = await response.blob();
  const filename = sanitizeFilename(
    parseContentDispositionFilename(response.headers?.get?.("Content-Disposition") ?? null) ??
      fallbackDiagnosticsFilename(),
  );
  if (typeof URL !== "undefined" && typeof URL.createObjectURL === "function") {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  }
  return filename;
}
