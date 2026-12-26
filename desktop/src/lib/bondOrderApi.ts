import type { BondPriceFromYtmResult } from "../types/market";
import { ApiError, resolveApiBase, resolveSessionToken } from "./api";
import { extractErrorDetail } from "./apiRequest";

export async function priceBondFromYtm(
  ticker: string,
  targetYtmPct: string,
  lots: number,
  signal?: AbortSignal,
): Promise<BondPriceFromYtmResult> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const headers = new Headers({ "Content-Type": "application/json" });
  if (token) headers.set("X-Session-Token", token);
  const response = await fetch(
    `${base}/api/v1/bonds/${encodeURIComponent(ticker)}/price-from-ytm`,
    {
      method: "POST",
      headers,
      body: JSON.stringify({ target_ytm_pct: targetYtmPct, lots }),
      signal,
    },
  );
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
  return (await response.json()) as BondPriceFromYtmResult;
}