import type { ExchangeSpecView, MarketTransportStatus } from "../types/exchange";
import { ApiError, resolveApiBase, resolveSessionToken } from "./api";

async function marketRequest<T>(path: string, signal?: AbortSignal): Promise<T> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const headers = new Headers();
  if (token) headers.set("X-Session-Token", token);
  const response = await fetch(`${base}${path}`, { signal, headers });
  if (!response.ok) throw new ApiError(response.status, `Ошибка сервера (${response.status})`);
  return (await response.json()) as T;
}

export function fetchMarketTransportStatus(signal?: AbortSignal): Promise<MarketTransportStatus> {
  return marketRequest("/api/v1/market/status", signal);
}

export function fetchExchangeSpec(ticker: string, signal?: AbortSignal): Promise<ExchangeSpecView> {
  return marketRequest(`/api/v1/market/${encodeURIComponent(ticker)}/exchange-spec`, signal);
}