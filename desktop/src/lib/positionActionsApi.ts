import type { BrokerMode } from "../types/market";
import { ApiError, resolveApiBase, resolveSessionToken } from "./api";

export type PositionAction = "CLOSE" | "REVERSE" | "BRACKET";
export interface PositionActionLeg { role: string; order_id: string | null; requested_lots: number; filled_lots: number; status: string; reason_code: string | null }
export interface PositionActionResult { action_id: string; action: PositionAction; ticker: string; mode: BrokerMode; account_id: string; status: string; legs: PositionActionLeg[]; remaining_position_lots: number; reason_code: string | null }

async function post(ticker: string, action: string, body: unknown, signal?: AbortSignal): Promise<PositionActionResult> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const response = await fetch(`${base}/api/v1/positions/${encodeURIComponent(ticker)}/${action}`, { method: "POST", headers: { "Content-Type": "application/json", ...(token ? { "X-Session-Token": token } : {}) }, body: JSON.stringify(body), signal });
  if (!response.ok) { let detail = `Ошибка сервера (${response.status})`; let data: unknown; try { data = await response.json(); const parsed = data as { detail?: unknown; code?: unknown }; detail = typeof parsed.detail === "string" ? parsed.detail : typeof parsed.code === "string" ? parsed.code : detail; } catch { /* keep status */ } throw new ApiError(response.status, detail, data); }
  return await response.json() as PositionActionResult;
}
export const closePosition = (ticker: string, body: { lots: number | null; order_type: "MARKET" | "LIMIT"; limit_price: string | null; idempotency_key: string; confirm_live: boolean }, signal?: AbortSignal) => post(ticker, "close", body, signal);
export const reversePositionAction = (ticker: string, body: { target_lots: number | null; idempotency_key: string; confirm_live: boolean }, signal?: AbortSignal) => post(ticker, "reverse", body, signal);
export const bracketPosition = (ticker: string, body: { stop_loss_price?: string; take_profit_price?: string; execution_venue: "BROKER_SERVER" | "LOCAL_TERMINAL"; idempotency_key: string; confirm_live: boolean }, signal?: AbortSignal) => post(ticker, "bracket", body, signal);