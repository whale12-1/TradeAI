import type {
  PocketExecutionResult,
  PocketItemInput,
  PocketItemView,
  PocketValidationReport,
} from "../types/api";
import { ApiError, resolveApiBase, resolveSessionToken } from "./api";
import { extractErrorDetail } from "./apiRequest";

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const headers = new Headers(init.headers);
  if (init.body) headers.set("Content-Type", "application/json");
  if (token) headers.set("X-Session-Token", token);
  const response = await fetch(`${base}${path}`, { ...init, headers });
  if (!response.ok) {
    let detail = `Ошибка сервера (${response.status})`;
    try {
      const body: unknown = await response.json();
      detail = extractErrorDetail(body, detail);
    } catch { /* keep status */ }
    throw new ApiError(response.status, detail);
  }
  return response.status === 204 ? undefined as T : await response.json() as T;
}

export const listPocketItems = (signal?: AbortSignal) =>
  request<{ items: PocketItemView[]; count: number }>("/api/v1/pocket", { signal });
export const createPocketItem = (body: PocketItemInput, signal?: AbortSignal) =>
  request<PocketItemView>("/api/v1/pocket/items", { method: "POST", body: JSON.stringify(body), signal });
export const patchPocketItem = (id: string, body: Partial<PocketItemInput>, signal?: AbortSignal) =>
  request<PocketItemView>(`/api/v1/pocket/items/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(body), signal });
export const deletePocketItem = (id: string, signal?: AbortSignal) =>
  request<void>(`/api/v1/pocket/items/${encodeURIComponent(id)}`, { method: "DELETE", signal });
export const clearPocket = (signal?: AbortSignal) =>
  request<{ deleted: number }>("/api/v1/pocket", { method: "DELETE", signal });
export const validatePocket = (signal?: AbortSignal) =>
  request<PocketValidationReport>("/api/v1/pocket/validate", { method: "POST", signal });
export const executePocket = (body: { confirm: true; idempotency_key: string; source: "manual"; confirm_phrase?: string; remove_submitted?: boolean }, signal?: AbortSignal) =>
  request<PocketExecutionResult>("/api/v1/pocket/execute", { method: "POST", body: JSON.stringify(body), signal });