import type {
  CancelFilteredPayload,
  CancelFilteredResult,
  StopForceExecuteResult,
  StopReplacePayload,
  StopReplaceResult,
} from "../types/api";
import type { FlattenExecutionResult, FlattenPreviewResult } from "../types/executionGuard";
import { ApiError, resolveApiBase, resolveSessionToken } from "./api";

async function postJson<T>(path: string, body: unknown, signal?: AbortSignal): Promise<T> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const response = await fetch(`${base}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(token ? { "X-Session-Token": token } : {}) },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok) {
    let data: unknown;
    let detail = `Ошибка сервера (${response.status})`;
    try {
      data = await response.json();
      const parsed = data as { detail?: unknown; code?: unknown };
      if (typeof parsed.detail === "string" && parsed.detail.trim()) detail = parsed.detail;
      else if (typeof parsed.code === "string" && parsed.code.trim()) detail = parsed.code;
    } catch { /* retain status message */ }
    throw new ApiError(response.status, detail, data);
  }
  return (await response.json()) as T;
}

export const replaceStop = (stopId: string, payload: StopReplacePayload, signal?: AbortSignal) =>
  postJson<StopReplaceResult>(`/api/v1/stops/${encodeURIComponent(stopId)}/replace`, payload, signal);

export const forceExecuteStop = (stopId: string, idempotencyKey: string, signal?: AbortSignal) =>
  postJson<StopForceExecuteResult>(`/api/v1/stops/${encodeURIComponent(stopId)}/force-execute`, {
    confirm: true, idempotency_key: idempotencyKey, source: "manual",
  }, signal);

export const cancelFilteredOrders = (payload: CancelFilteredPayload, signal?: AbortSignal) =>
  postJson<CancelFilteredResult>("/api/v1/orders/cancel-filtered", payload, signal);

export const previewFlattenAll = (signal?: AbortSignal) =>
  postJson<FlattenPreviewResult>("/api/v1/positions/flatten-all", {
    preview: true, confirm: false, source: "manual",
  }, signal);

export const executeFlattenAll = (idempotencyKey: string, confirmPhrase: string | null, signal?: AbortSignal) =>
  postJson<FlattenExecutionResult>("/api/v1/positions/flatten-all", {
    preview: false, confirm: true, confirm_phrase: confirmPhrase,
    idempotency_key: idempotencyKey, source: "manual",
  }, signal);