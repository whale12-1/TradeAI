import { requestApiJson } from "./apiRequest";
import type {
  AiOperatorApplyRequest,
  AiOperatorApplyResponse,
  AiOperatorProposeRequest,
  AiOperatorProposeResponse,
} from "../types/aiOperator";

export async function proposeAiArtifacts(
  payload: AiOperatorProposeRequest,
  signal?: AbortSignal,
): Promise<AiOperatorProposeResponse> {
  return requestApiJson<AiOperatorProposeResponse>("/api/v1/ai/operator/propose", {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
}

export async function applyAiArtifact(
  payload: AiOperatorApplyRequest,
  signal?: AbortSignal,
): Promise<AiOperatorApplyResponse> {
  return requestApiJson<AiOperatorApplyResponse>("/api/v1/ai/operator/apply", {
    method: "POST",
    body: JSON.stringify({
      artifact: payload.artifact,
      confirm: payload.confirm,
      source: payload.source ?? "manual",
    }),
    signal,
  });
}
