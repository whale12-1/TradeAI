/**
 * Stage 24A — AI Operator artifact proposal and explicit human apply contracts.
 * All financial numbers remain backend Decimal strings (zero TS financial math).
 */

export type AiArtifactKind =
  | "screener_filter"
  | "screener_format_rule"
  | "alert_draft"
  | "chart_annotation_draft"
  | "pocket_draft_bundle"
  | "python_plugin_draft"
  | "workspace_action";

export type AiArtifactValidationStatus = "VALID" | "INVALID";

export interface AiActionArtifact {
  artifact_id: string;
  kind: AiArtifactKind;
  title: string;
  summary: string;
  validation_status: AiArtifactValidationStatus;
  validation_errors: string[];
  payload: Record<string, unknown>;
  execution_blocked: true;
}

export interface AiOperatorProposeRequest {
  prompt: string;
  active_ticker?: string;
  timeframe?: "1m" | "5m" | "15m" | "1h" | "1d";
  workspace_context?: Record<string, unknown> | null;
}

export interface AiOperatorProposeResponse {
  summary: string;
  artifacts: AiActionArtifact[];
  provider: string;
  execution_blocked: true;
}

export interface AiOperatorApplyRequest {
  artifact: AiActionArtifact;
  confirm: boolean;
  source?: "manual";
}

export interface AiOperatorApplyResponse {
  applied: boolean;
  kind: AiArtifactKind;
  artifact_id: string;
  detail: string;
  result: Record<string, unknown>;
}
