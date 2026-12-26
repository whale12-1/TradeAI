import type { MaxLotsView, OrderDiffCreatePayload, OrderDiffView } from "../types/orders";
import { ApiError, resolveApiBase, resolveSessionToken } from "./api";
import { extractErrorDetail } from "./apiRequest";

async function executionRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const headers = new Headers(init?.headers);
  if (init?.body) headers.set("Content-Type", "application/json");
  if (token) headers.set("X-Session-Token", token);
  const response = await fetch(`${base}${path}`, { ...init, headers });
  if (!response.ok) {
    let message = `Ошибка сервера (${response.status})`;
    try {
      const body: unknown = await response.json();
      message = extractErrorDetail(body, message);
    } catch {
      // Keep the status fallback when the body is not JSON.
    }
    throw new ApiError(response.status, message);
  }
  return (await response.json()) as T;
}

export function fetchMaxLots(
  ticker: string,
  price?: string | null,
  accountId?: string | null,
  signal?: AbortSignal,
): Promise<MaxLotsView> {
  const query = new URLSearchParams({ ticker });
  if (price) query.set("price", price);
  if (accountId) query.set("account_id", accountId);
  return executionRequest(`/api/v1/orders/max-lots?${query.toString()}`, { signal });
}

export function createExecutionOrderDiff(
  payload: OrderDiffCreatePayload,
  signal?: AbortSignal,
): Promise<OrderDiffView> {
  return executionRequest("/api/v1/orders/diffs", {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
}