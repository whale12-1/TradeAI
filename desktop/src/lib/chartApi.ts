import { ApiError, resolveApiBase, resolveSessionToken } from "./api";
import { extractErrorDetail } from "./apiRequest";

export type AnnotationType =
  | "horizontal_level"
  | "trendline"
  | "ray"
  | "price_zone"
  | "parallel_channel"
  | "rectangle"
  | "fib_retracement";
export type AnnotationStyle = "solid" | "dashed" | "dotted";
export type AnnotationColor = "accent" | "positive" | "negative" | "warning" | "muted";
export interface FibLevelView {
  ratio: string;
  price: string;
}
export interface ChartAnnotationView {
  id: string;
  ticker: string;
  timeframe: string | null;
  type: AnnotationType;
  price: string;
  price_end: string | null;
  price_channel?: string | null;
  ts_start: string | null;
  ts_end: string | null;
  ts_channel?: string | null;
  label: string | null;
  style: AnnotationStyle;
  color: AnnotationColor;
  locked: boolean;
  levels?: FibLevelView[];
  channel_price_start?: string | null;
  channel_price_end?: string | null;
  created_at: string;
  updated_at: string;
}
export type ChartAnnotationCreatePayload = Omit<
  ChartAnnotationView,
  "id" | "levels" | "channel_price_start" | "channel_price_end" | "created_at" | "updated_at"
>;
export type ChartAnnotationPatchPayload = Partial<
  Omit<
    ChartAnnotationView,
    "id" | "ticker" | "type" | "levels" | "channel_price_start" | "channel_price_end" | "created_at" | "updated_at"
  >
>;
export type IndicatorKind = "SMA" | "EMA" | "WMA" | "VWAP" | "ATR" | "BB" | "RSI" | "MACD" | "ICHIMOKU" | "PSAR" | "ADX" | "STOCHASTIC" | "OBV" | "DONCHIAN" | "CVD" | "OI";
export interface IndicatorSpec { kind: IndicatorKind; params: Record<string, number | string> }
export interface IndicatorPresetView { id: string; name: string; indicators: IndicatorSpec[]; is_default: boolean; created_at: string; updated_at: string }
export interface IndicatorParameterSpec { name: string; type: "int" | "decimal" | "string"; default: number | string; minimum: number | string | null; maximum: number | string | null }
export interface IndicatorMetadata { kind: IndicatorKind; label: string; pane: "overlay" | "subpane"; outputs: string[]; parameters: IndicatorParameterSpec[] }

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const response = await fetch(`${base}${path}`, { ...init, headers: { ...(init.body ? { "Content-Type": "application/json" } : {}), ...(token ? { "X-Session-Token": token } : {}), ...init.headers } });
  if (!response.ok) { let detail = `Ошибка сервера (${response.status})`; try { const body: unknown = await response.json(); detail = extractErrorDetail(body, detail); } catch { /* status message */ } throw new ApiError(response.status, detail); }
  return response.status === 204 ? undefined as T : await response.json() as T;
}
export const listChartAnnotations = (ticker: string, timeframe: string, signal?: AbortSignal) => request<ChartAnnotationView[]>(`/api/v1/chart/annotations?ticker=${encodeURIComponent(ticker)}&timeframe=${encodeURIComponent(timeframe)}&include_global=true`, { signal });
export const createChartAnnotation = (body: ChartAnnotationCreatePayload, signal?: AbortSignal) => request<ChartAnnotationView>("/api/v1/chart/annotations", { method: "POST", body: JSON.stringify(body), signal });
export const patchChartAnnotation = (id: string, body: ChartAnnotationPatchPayload, signal?: AbortSignal) => request<ChartAnnotationView>(`/api/v1/chart/annotations/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(body), signal });
export const deleteChartAnnotation = (id: string, signal?: AbortSignal) => request<void>(`/api/v1/chart/annotations/${encodeURIComponent(id)}`, { method: "DELETE", signal });
export const listIndicatorPresets = (signal?: AbortSignal) => request<IndicatorPresetView[]>("/api/v1/chart/indicator-presets", { signal });
export const listIndicatorMetadata = (signal?: AbortSignal) => request<IndicatorMetadata[]>("/api/v1/chart/indicators/metadata", { signal });
export const createIndicatorPreset = (body: { name: string; indicators: IndicatorSpec[] }, signal?: AbortSignal) => request<IndicatorPresetView>("/api/v1/chart/indicator-presets", { method: "POST", body: JSON.stringify(body), signal });
export const patchIndicatorPreset = (id: string, body: { indicators: IndicatorSpec[] }, signal?: AbortSignal) => request<IndicatorPresetView>(`/api/v1/chart/indicator-presets/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(body), signal });
export const deleteIndicatorPreset = (id: string, signal?: AbortSignal) => request<void>(`/api/v1/chart/indicator-presets/${encodeURIComponent(id)}`, { method: "DELETE", signal });