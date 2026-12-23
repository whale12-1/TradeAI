import type { ActiveOrder } from "../types/api";
import { ApiError, resolveApiBase, resolveSessionToken } from "./api";

export interface ReplaceOrderPayload {
  new_price?: string;
  new_quantity?: number;
  idempotency_key?: string;
  confirm_live?: boolean;
}

export interface ReplaceOrderResult {
  previous_order_id: string;
  order: ActiveOrder;
}

export async function replaceActiveOrder(
  orderId: string,
  payload: ReplaceOrderPayload,
  signal?: AbortSignal,
): Promise<ReplaceOrderResult> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const response = await fetch(`${base}/api/v1/orders/${encodeURIComponent(orderId)}/replace`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(token ? { "X-Session-Token": token } : {}),
    },
    body: JSON.stringify(payload),
    signal,
  });
  if (!response.ok) {
    let detail = `Ошибка сервера (${response.status})`;
    let data: unknown;
    try {
      data = await response.json();
      const body = data as { detail?: unknown; code?: unknown };
      if (typeof body.detail === "string" && body.detail.trim()) detail = body.detail;
      else if (typeof body.code === "string" && body.code.trim()) detail = body.code;
    } catch {
      // Keep the status-based message.
    }
    throw new ApiError(response.status, detail, data);
  }
  return (await response.json()) as ReplaceOrderResult;
}