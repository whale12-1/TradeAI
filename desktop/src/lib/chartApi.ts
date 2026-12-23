import { ApiError, resolveApiBase, resolveSessionToken } from "./api";

export type AnnotationType = "horizontal_level" | "trendline" | "ray" | "price_zone";
export type AnnotationStyle = "solid" | "dashed" | "dotted";
export type AnnotationColor = "accent" | "positive" | "negative" | "warning" | "muted";
export interface ChartAnnotationView { id: string; ticker: string; timeframe: string | null; type: AnnotationType; price: string; price_end: string | null; ts_start: string | null; ts_end: string | null; label: string | null; style: AnnotationStyle; color: AnnotationColor; locked: boolean; created_at: string; updated_at: string }
export interface IndicatorSpec { kind: "EMA" | "VWAP" | "ATR" | "BB" | "RSI" | "MACD" | "CVD" | "OI"; params: Record<string, number | string> }
export interface IndicatorPresetView { id: string; name: string; indicators: IndicatorSpec[]; is_default: boolean; created_at: string; updated_at: string }

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const response = await fetch(`${base}${path}`, { ...init, headers: { ...(init.body ? { "Content-Type": "application/json" } : {}), ...(token ? { "X-Session-Token": token } : {}), ...init.headers } });
  if (!response.ok) { let detail = `Ошибка сервера (${response.status})`; try { const body = await response.json() as { detail?: string }; detail = body.detail || detail; } catch { /* status message */ } throw new ApiError(response.status, detail); }
  return response.status === 204 ? undefined as T : await response.json() as T;
}
export const listChartAnnotations = (ticker: string, timeframe: string, signal?: AbortSignal) => request<ChartAnnotationView[]>(`/api/v1/chart/annotations?ticker=${encodeURIComponent(ticker)}&timeframe=${encodeURIComponent(timeframe)}&include_global=true`, { signal });
export const createChartAnnotation = (body: Omit<ChartAnnotationView, "id" | "created_at" | "updated_at">, signal?: AbortSignal) => request<ChartAnnotationView>("/api/v1/chart/annotations", { method: "POST", body: JSON.stringify(body), signal });
export const patchChartAnnotation = (id: string, body: Partial<Omit<ChartAnnotationView, "id" | "ticker" | "type" | "created_at" | "updated_at">>, signal?: AbortSignal) => request<ChartAnnotationView>(`/api/v1/chart/annotations/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(body), signal });
export const deleteChartAnnotation = (id: string, signal?: AbortSignal) => request<void>(`/api/v1/chart/annotations/${encodeURIComponent(id)}`, { method: "DELETE", signal });
export const listIndicatorPresets = (signal?: AbortSignal) => request<IndicatorPresetView[]>("/api/v1/chart/indicator-presets", { signal });
export const createIndicatorPreset = (body: { name: string; indicators: IndicatorSpec[] }, signal?: AbortSignal) => request<IndicatorPresetView>("/api/v1/chart/indicator-presets", { method: "POST", body: JSON.stringify(body), signal });
export const deleteIndicatorPreset = (id: string, signal?: AbortSignal) => request<void>(`/api/v1/chart/indicator-presets/${encodeURIComponent(id)}`, { method: "DELETE", signal });