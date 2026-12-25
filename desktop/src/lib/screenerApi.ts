/**
 * Stage 22-2B screener formula filter presets and conditional formatting rules client.
 *
 * Mirrors `/api/v1/quik/screener/filters` (CRUD + read-only `validate`) and
 * `/api/v1/quik/screener/format-rules` (CRUD) verbatim. Every call is abortable
 * and never evaluates formulas on the client — the backend owns validation.
 */
import type {
  ScreenerFilterPreset,
  ScreenerFilterPresetCreate,
  ScreenerFilterPresetUpdate,
  ScreenerFilterPresetsResponse,
  ScreenerFilterValidateResponse,
  ScreenerFormatRule,
  ScreenerFormatRulesResponse,
  ScreenerFormatRuleUpsert,
} from "../types/market";
import { ApiRequestError, requestApiJson } from "./apiRequest";

export { ApiRequestError };

const FILTERS_PATH = "/api/v1/quik/screener/filters";
const FORMAT_RULES_PATH = "/api/v1/quik/screener/format-rules";

function withSignal(init: RequestInit, signal?: AbortSignal): RequestInit {
  return signal ? { ...init, signal } : init;
}

export function fetchScreenerFilterPresets(
  signal?: AbortSignal,
): Promise<ScreenerFilterPresetsResponse> {
  return requestApiJson<ScreenerFilterPresetsResponse>(
    FILTERS_PATH,
    signal ? { signal } : undefined,
  );
}

export function createScreenerFilterPreset(
  payload: ScreenerFilterPresetCreate,
  signal?: AbortSignal,
): Promise<{ filter: ScreenerFilterPreset }> {
  return requestApiJson<{ filter: ScreenerFilterPreset }>(
    FILTERS_PATH,
    withSignal({ method: "POST", body: JSON.stringify(payload) }, signal),
  );
}

export function updateScreenerFilterPreset(
  filterId: string,
  payload: ScreenerFilterPresetUpdate,
  signal?: AbortSignal,
): Promise<{ filter: ScreenerFilterPreset }> {
  return requestApiJson<{ filter: ScreenerFilterPreset }>(
    `${FILTERS_PATH}/${encodeURIComponent(filterId)}`,
    withSignal({ method: "PUT", body: JSON.stringify(payload) }, signal),
  );
}

export function deleteScreenerFilterPreset(
  filterId: string,
  signal?: AbortSignal,
): Promise<{ deleted: boolean; id: string }> {
  return requestApiJson<{ deleted: boolean; id: string }>(
    `${FILTERS_PATH}/${encodeURIComponent(filterId)}`,
    withSignal({ method: "DELETE" }, signal),
  );
}

export function validateScreenerFilterExpr(
  expr: string,
  signal?: AbortSignal,
): Promise<ScreenerFilterValidateResponse> {
  return requestApiJson<ScreenerFilterValidateResponse>(
    `${FILTERS_PATH}/validate`,
    withSignal({ method: "POST", body: JSON.stringify({ expr }) }, signal),
  );
}

export function fetchScreenerFormatRules(
  signal?: AbortSignal,
): Promise<ScreenerFormatRulesResponse> {
  return requestApiJson<ScreenerFormatRulesResponse>(
    FORMAT_RULES_PATH,
    signal ? { signal } : undefined,
  );
}

export function createScreenerFormatRule(
  payload: ScreenerFormatRuleUpsert,
  signal?: AbortSignal,
): Promise<{ rule: ScreenerFormatRule }> {
  return requestApiJson<{ rule: ScreenerFormatRule }>(
    FORMAT_RULES_PATH,
    withSignal({ method: "POST", body: JSON.stringify(payload) }, signal),
  );
}

export function updateScreenerFormatRule(
  ruleId: string,
  payload: ScreenerFormatRuleUpsert,
  signal?: AbortSignal,
): Promise<{ rule: ScreenerFormatRule }> {
  return requestApiJson<{ rule: ScreenerFormatRule }>(
    `${FORMAT_RULES_PATH}/${encodeURIComponent(ruleId)}`,
    withSignal({ method: "PUT", body: JSON.stringify(payload) }, signal),
  );
}

export function deleteScreenerFormatRule(
  ruleId: string,
  signal?: AbortSignal,
): Promise<{ deleted: boolean; id: string }> {
  return requestApiJson<{ deleted: boolean; id: string }>(
    `${FORMAT_RULES_PATH}/${encodeURIComponent(ruleId)}`,
    withSignal({ method: "DELETE" }, signal),
  );
}
