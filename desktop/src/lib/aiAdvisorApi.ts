import type {
  DailyBriefResponse,
  PreTradeCoachRequest,
  PreTradeCoachResponse,
  Stage19cJournalReviewResponse,
} from "../types/aiAdvisor";
import { resolveApiBase, resolveSessionToken } from "./api";

async function advisorRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const headers = new Headers(init?.headers);
  headers.set("Content-Type", "application/json");
  if (token) headers.set("X-Session-Token", token);
  const response = await fetch(`${base}${path}`, { ...init, headers });
  if (!response.ok) {
    const body = await response.text();
    throw new Error(body || `HTTP ${response.status}`);
  }
  return (await response.json()) as T;
}

export function fetchPreTradeCoach(
  payload: PreTradeCoachRequest,
  signal?: AbortSignal,
): Promise<PreTradeCoachResponse> {
  return advisorRequest("/api/v1/ai/pre-trade-coach", {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
}

export function fetchStage19cJournalReview(
  source: "ALL" | "MANUAL" | "AUTOPILOT",
  days: number,
  signal?: AbortSignal,
): Promise<Stage19cJournalReviewResponse> {
  return advisorRequest("/api/v1/ai/journal-review", {
    method: "POST",
    body: JSON.stringify({ source, days }),
    signal,
  });
}

export function fetchDailyBrief(signal?: AbortSignal): Promise<DailyBriefResponse> {
  return advisorRequest("/api/v1/ai/daily-brief", { signal });
}