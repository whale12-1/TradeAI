import type { Timeframe } from "../types/market";
import { ApiError, resolveApiBase, resolveSessionToken } from "./api";

export type IndicatorKind = "SMA" | "EMA" | "WMA" | "VWAP" | "ATR" | "BB" | "RSI" | "MACD" | "ICHIMOKU" | "PSAR" | "ADX" | "STOCHASTIC" | "OBV" | "DONCHIAN" | "CVD" | "OI";
export type IndicatorPane = "overlay" | string;
export interface ChartDataIssue { code: string; series_id?: string | null; message?: string | null; [key: string]: unknown }
export interface IndicatorPoint { ts: string; values: Record<string, string | null> }
export interface IndicatorSeries { id: string; kind: IndicatorKind; pane: IndicatorPane; points: IndicatorPoint[] }
export interface IndicatorsResponse { ticker: string; timeframe: Timeframe; series: IndicatorSeries[]; data_issues: ChartDataIssue[] }
export interface VpvrBin { price_low: string; price_high: string; price_mid: string; volume: string; buy_volume_est: string; sell_volume_est: string; share_pct: string }
export interface VpvrResponse { bins: VpvrBin[]; poc_price: string | null; vah_price: string | null; val_price: string | null; total_volume: string; data_issues: ChartDataIssue[] }
export type CompareMode = "normalized_pct" | "ratio";
export interface CompareResponse { ticker: string; benchmark: string; timeframe: Timeframe; mode: CompareMode; points: Array<{ ts: string; value: string | null }>; data_issues: ChartDataIssue[] }

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const response = await fetch(`${base}${path}`, { ...init, headers: { ...(init.body ? { "Content-Type": "application/json" } : {}), ...(token ? { "X-Session-Token": token } : {}), ...init.headers } });
  if (!response.ok) {
    let detail = `Ошибка сервера (${response.status})`;
    let data: unknown;
    try { data = await response.json(); const body = data as { detail?: unknown; code?: unknown }; detail = typeof body.detail === "string" ? body.detail : typeof body.code === "string" ? body.code : detail; } catch { /* keep status */ }
    throw new ApiError(response.status, detail, data);
  }
  return await response.json() as T;
}

export const computeIndicators = (body: { ticker: string; timeframe: Timeframe; preset_id?: string; indicators?: Array<{ kind: IndicatorKind; params: Record<string, number | string> }> }, signal?: AbortSignal) => request<IndicatorsResponse>("/api/v1/chart/indicators/compute", { method: "POST", body: JSON.stringify(body), signal });

export async function downloadCandlesCsv(params: { ticker: string; timeframe: Timeframe; indicators?: Array<{ kind: IndicatorKind; params: Record<string, number | string> }> }, signal?: AbortSignal): Promise<string> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const query = new URLSearchParams({ timeframe: params.timeframe, limit: "5000" });
  if (params.indicators?.length) query.set("indicators", params.indicators.map((spec) => `${spec.kind}:${Object.entries(spec.params).map(([key, value]) => `${key}=${value}`).join("|")}`).join(","));
  const response = await fetch(`${base}/api/v1/market/${encodeURIComponent(params.ticker)}/candles/export.csv?${query}`, { signal, headers: token ? { "X-Session-Token": token } : {} });
  if (!response.ok) throw new ApiError(response.status, `Ошибка экспорта CSV (${response.status})`);
  const blob = await response.blob();
  const filename = `${params.ticker}_${params.timeframe}_candles.csv`;
  const url = URL.createObjectURL(blob); const link = document.createElement("a"); link.href = url; link.download = filename; link.click(); URL.revokeObjectURL(url);
  return filename;
}
export const fetchVpvr = (ticker: string, timeframe: Timeframe, bins: number, signal?: AbortSignal) => request<VpvrResponse>(`/api/v1/chart/vpvr?ticker=${encodeURIComponent(ticker)}&timeframe=${encodeURIComponent(timeframe)}&bins=${bins}`, { signal });
export const fetchChartCompare = (ticker: string, benchmark: string, timeframe: Timeframe, mode: CompareMode, signal?: AbortSignal) => request<CompareResponse>(`/api/v1/chart/compare?ticker=${encodeURIComponent(ticker)}&benchmark=${encodeURIComponent(benchmark)}&timeframe=${encodeURIComponent(timeframe)}&mode=${mode}`, { signal });