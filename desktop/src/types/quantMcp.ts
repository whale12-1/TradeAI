/**
 * Stage 24C — Iterative Quant Investigator & Local Read-Only MCP Server contracts.
 * All numbers remain backend Decimal strings (zero TS financial math).
 */

import type { AiWidgetSpecV1 } from "./aiWorkspace";

export type InvestigatorVerdict =
  | "SHADOW_CANDIDATE_FOUND"
  | "WATCH_ONLY"
  | "NO_ROBUST_EDGE";

export interface QuantInvestigateRequest {
  goal: string;
  tickers?: string[];
  timeframes?: Array<"15m" | "1h" | "1d">;
  strategies?: string[];
  preset?: "conservative_shadow" | "watch_discovery" | "diagnostics";
  commission_pct?: string;
  max_iterations?: number;
  max_trials_per_iter?: number;
  min_atr_to_cost_ratio?: string | null;
}

export interface QuantIterationTrace {
  iteration: number;
  hypothesis: string;
  search_params: Record<string, unknown>;
  funnel_summary: Record<string, unknown>;
  bottleneck_code: string;
  bottleneck_diagnosis: string;
  best_strategy: string | null;
  best_ticker: string | null;
  best_timeframe: string | null;
  oos_trades: number;
  oos_net_pnl_rub: string | null;
  oos_expectancy_r: string | null;
  fees_to_gross_pct: string | null;
  stress_2x_net_pnl_rub: string | null;
  daily_t_stat: string | null;
  dsr_prob: string | null;
  verdict: string;
  filter_reasons: string[];
}

export interface QuantComparisonRow {
  iteration: number;
  strategy: string;
  ticker: string;
  timeframe: string;
  oos_trades: number;
  oos_net_pnl_rub: string;
  oos_expectancy_r: string;
  stress_2x_net_pnl_rub: string;
  fees_to_gross_pct: string | null;
  max_dd_pct: string;
  verdict: string;
  passes_filters: boolean;
}

export interface QuantResearchRunView {
  run_id: string;
  goal: string;
  status: "COMPLETED";
  verdict: InvestigatorVerdict;
  iterations: QuantIterationTrace[];
  comparison_rows: QuantComparisonRow[];
  pinnable_widget: AiWidgetSpecV1;
  adopt_shadow_candidate_id: string | null;
  summary: string;
  execution_blocked: true;
  created_at: string;
}

export interface McpToolInfo {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  annotations?: {
    readOnlyHint?: boolean;
    destructiveHint?: boolean;
    idempotentHint?: boolean;
    openWorldHint?: boolean;
  };
}

export interface McpServerInfo {
  endpoint_path: string;
  protocol_version: string;
  protocol_versions?: string[];
  server_name: string;
  server_display_name?: string;
  server_version: string;
  read_only: boolean;
  execution_blocked: boolean;
  auth_header: string;
  token_placeholder: string;
  tools_count: number;
  tools: McpToolInfo[];
  resources: Array<{ uri: string; name: string; mimeType: string }>;
  resource_templates?: Array<{
    uriTemplate: string;
    name: string;
    description?: string;
    mimeType: string;
  }>;
  resource_templates_count?: number;
  prompts_count?: number;
  stdio_command?: string;
}
