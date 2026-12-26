import { requestApiJson } from "./apiRequest";
import type {
  McpServerInfo,
  QuantInvestigateRequest,
  QuantResearchRunView,
} from "../types/quantMcp";

export async function runQuantInvestigation(
  payload: QuantInvestigateRequest,
  signal?: AbortSignal,
): Promise<QuantResearchRunView> {
  return requestApiJson<QuantResearchRunView>("/api/v1/ai/quant/investigate", {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
}

export async function fetchQuantRuns(
  limit = 30,
  signal?: AbortSignal,
): Promise<QuantResearchRunView[]> {
  return requestApiJson<QuantResearchRunView[]>(`/api/v1/ai/quant/runs?limit=${limit}`, {
    signal,
  });
}

export async function fetchMcpInfo(signal?: AbortSignal): Promise<McpServerInfo> {
  return requestApiJson<McpServerInfo>("/api/v1/mcp/info", { signal });
}

export async function adoptShadowCandidate(
  candidateId: string,
  signal?: AbortSignal,
): Promise<Record<string, unknown>> {
  return requestApiJson<Record<string, unknown>>(
    `/api/v1/bots/candidates/${encodeURIComponent(candidateId)}/adopt`,
    {
      method: "POST",
      body: JSON.stringify({ target_mode: "SHADOW" }),
      signal,
    },
  );
}
