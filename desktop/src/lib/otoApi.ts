import type {
  OtoCreateRequest,
  OtoOrderView,
  OtoPreviewRequest,
  OtoPreviewResponse,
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
    } catch {
      /* keep status */
    }
    throw new ApiError(response.status, detail);
  }
  return (await response.json()) as T;
}

export const fetchOtoOrders = (
  params: { status?: string; ticker?: string; limit?: number } = {},
  signal?: AbortSignal,
) => {
  const qs = new URLSearchParams();
  if (params.status) qs.set("status", params.status);
  if (params.ticker) qs.set("ticker", params.ticker);
  if (typeof params.limit === "number") qs.set("limit", String(params.limit));
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return request<{ orders: OtoOrderView[]; count: number }>(`/api/v1/orders/oto${suffix}`, {
    signal,
  });
};

export const previewOtoOrder = (body: OtoPreviewRequest, signal?: AbortSignal) =>
  request<OtoPreviewResponse>("/api/v1/orders/oto/preview", {
    method: "POST",
    body: JSON.stringify(body),
    signal,
  });

export const createOtoOrder = (body: OtoCreateRequest, signal?: AbortSignal) =>
  request<OtoOrderView>("/api/v1/orders/oto", {
    method: "POST",
    body: JSON.stringify(body),
    signal,
  });

export const cancelOtoOrder = (otoId: string, cancelEntry = true, signal?: AbortSignal) =>
  request<OtoOrderView>(
    `/api/v1/orders/oto/${encodeURIComponent(otoId)}?cancel_entry=${cancelEntry ? "true" : "false"}`,
    { method: "DELETE", signal },
  );
