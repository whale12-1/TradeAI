import { ApiError, resolveApiBase, resolveSessionToken } from "./api";

export type VerificationStatus =
  | "OFFICIAL"
  | "CORROBORATED"
  | "SINGLE_SOURCE"
  | "RUMOR_OR_OPINION";

export type ReactionStatus = "MARKET_MOVING" | "PRICED_IN" | "PENDING";

export interface NewsStorySourceRef {
  source_id: string;
  source_name: string;
  tier: number;
  url: string;
  title: string;
  ts_published_utc: string;
}

export interface NewsStoryItem {
  story_id: string;
  canonical_title: string;
  sanitized_summary: string;
  llm_context_summary?: string;
  primary_url: string;
  primary_source_id: string;
  primary_source_name: string;
  tickers: string[];
  event_type: string;
  sentiment: string;
  verification_status: VerificationStatus;
  credibility_multiplier: string;
  novelty_multiplier: string;
  reaction_multiplier: string;
  taxonomy_base_score: string;
  impact_score: string;
  reaction_status: ReactionStatus;
  reaction_ticker: string | null;
  price_delta_pct: string | null;
  price_delta_atr: string | null;
  volume_spike_ratio: string | null;
  sources_count: number;
  first_seen_utc: string;
  last_seen_utc: string;
  sources: NewsStorySourceRef[];
}

export interface NewsStoriesResponse {
  items: NewsStoryItem[];
  total_count: number;
  limit: number;
  offset: number;
}

export interface NewsIntelSource {
  id: string;
  source_id: string;
  name: string;
  tier: number;
  trust_weight: string;
  source_type: string;
  url: string;
  enabled: boolean;
  is_builtin: boolean;
  telegram_slug: string | null;
  last_ok_utc: string | null;
  last_error: string | null;
  items_fetched: number;
  latency_ms: number | null;
}

export interface NewsIntelSourcesResponse {
  sources: NewsIntelSource[];
  count: number;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const headers = new Headers(init.headers);
  if (init.body) headers.set("Content-Type", "application/json");
  if (token) headers.set("X-Session-Token", token);
  const response = await fetch(`${base}${path}`, { ...init, headers });
  if (!response.ok) {
    let data: unknown;
    let message = `Ошибка сервера (${response.status})`;
    try {
      data = await response.json();
      const detail = (data as { detail?: unknown }).detail;
      if (typeof detail === "string") message = detail;
    } catch {
      // keep fallback
    }
    throw new ApiError(response.status, message, data);
  }
  return response.json() as Promise<T>;
}

export function fetchNewsStories(
  params: {
    ticker?: string;
    only_my_tickers?: boolean;
    verification_status?: string;
    hide_rumors?: boolean;
    event_type?: string;
    min_impact?: string;
    limit?: number;
    offset?: number;
  } = {},
  signal?: AbortSignal,
): Promise<NewsStoriesResponse> {
  const query = new URLSearchParams();
  if (params.ticker) query.set("ticker", params.ticker);
  if (params.only_my_tickers) query.set("only_my_tickers", "true");
  if (params.verification_status) query.set("verification_status", params.verification_status);
  if (params.hide_rumors) query.set("hide_rumors", "true");
  if (params.event_type) query.set("event_type", params.event_type);
  if (params.min_impact) query.set("min_impact", params.min_impact);
  if (params.limit !== undefined) query.set("limit", String(params.limit));
  if (params.offset !== undefined) query.set("offset", String(params.offset));
  return request<NewsStoriesResponse>(`/api/v1/news/stories${query.size ? `?${query}` : ""}`, {
    signal,
  });
}

export function fetchNewsIntelSources(signal?: AbortSignal): Promise<NewsIntelSourcesResponse> {
  return request<NewsIntelSourcesResponse>("/api/v1/news/sources", { signal });
}

export function updateNewsIntelSources(
  body: {
    toggles?: Record<string, boolean>;
    add_telegram_slugs?: string[];
    remove_telegram_slugs?: string[];
  },
  signal?: AbortSignal,
): Promise<NewsIntelSourcesResponse> {
  return request<NewsIntelSourcesResponse>("/api/v1/news/sources", {
    method: "PUT",
    body: JSON.stringify(body),
    signal,
  });
}

export function refreshNewsIntel(signal?: AbortSignal): Promise<{
  sources_checked?: number;
  fetched?: number;
  intelligence?: { created_stories?: number; merged_sources?: number; errors?: Record<string, string> };
}> {
  return request("/api/v1/news/refresh", { method: "POST", signal });
}

export function seedDemoNewsIntel(signal?: AbortSignal): Promise<{
  intelligence_seed?: { created_stories?: number; merged_sources?: number };
}> {
  return request("/api/v1/news/seed-demo", { method: "POST", signal });
}
