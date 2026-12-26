/** Trading bots, Walk-Forward search, tournament and Autopilot API types (Stage 18A split). */

import type { BrokerMode, Timeframe } from "./market";

export type BotMode = "STOPPED" | "SHADOW" | "PAPER" | "PAUSED" | "FROZEN" | "KILLED";
export type BotDecision = "SHADOW_READY" | "HOLD" | "FROZEN";

export interface BotSessionStats {
  trades_count: number;
  wins_count: number;
  win_rate_pct: string | null;
  net_pnl_rub: string;
  expectancy_r: string | null;
}

export interface BotEquityPoint {
  date: string;
  equity_rub: string;
  drawdown_pct: string;
}

export interface BotReplayMetrics {
  strategy_id: string;
  strategy_name_ru: string;
  ticker: string;
  timeframe: string;
  gated: boolean;
  use_news_gate: boolean;
  use_ml_gate: boolean;
  initial_capital_rub: string;
  final_equity_rub: string;
  trades_count: number;
  wins_count: number;
  win_rate_pct: string | null;
  expectancy_r: string | null;
  net_pnl_rub: string;
  gross_pnl_rub: string;
  commission_rub: string;
  slippage_cost_rub: string;
  total_costs_rub: string;
  cost_share_pct: string | null;
  fees_rub?: string;
  slippage_rub?: string;
  fees_to_gross_pct?: string | null;
  cost_dominated?: boolean;
  cost_flag?: "OK" | "COST_DOMINATED";
  max_dd_pct: string;
  max_dd_rub?: string;
  days_traded?: number;
  avg_bars_held: string | null;
  blocked_signals: number;
  blocked_reasons: Record<string, number>;
  session_breakdown: Record<string, BotSessionStats>;
  daily_pnl: Record<string, string>;
  equity_curve: BotEquityPoint[];
  status: BotDecision;
  status_reason_ru: string;
}

export interface BotGatedRawDelta {
  net_pnl_rub: string;
  expectancy_r: string | null;
  trades_count: number;
  win_rate_pct: string | null;
  max_dd_pct: string;
  cost_share_pct: string | null;
}

export interface BotStrategyMeta {
  id: string;
  name_ru: string;
  description_ru: string;
  default_params: Record<string, string>;
}

export interface BotSignalFunnel {
  strategy_id?: string;
  ticker?: string | null;
  timeframe?: string | null;
  raw_signals_count: number;
  blocked_by_session: number;
  blocked_by_spread_atr: number;
  blocked_by_news_shock: number;
  blocked_by_ml_gate: number;
  blocked_by_risk_or_cooldown: number;
  executed_trades_count: number;
}

export interface BotTournamentBot {
  bot_id: string;
  strategy_id: string;
  name_ru: string;
  description_ru: string;
  mode: BotMode;
  decision: BotDecision | null;
  decision_reason_ru: string | null;
  note: string | null;
  daily_pnl_rub: string;
  daily_stop_limit_rub: string;
  daily_date: string | null;
  last_ticker: string | null;
  last_timeframe: string | null;
  last_run_at: string | null;
  raw: BotReplayMetrics | null;
  gated: BotReplayMetrics | null;
  delta: BotGatedRawDelta | null;
  status: BotDecision | null;
  status_reason_ru: string | null;
  cost_dominated?: boolean;
  cost_flag?: string;
  fees_to_gross_pct?: string | null;
  config?: BotAdoptedConfig | null;
  signal_funnel?: BotSignalFunnel | null;
}

export interface BotTournamentLastRun {
  group_id: string;
  ticker: string;
  timeframe: string;
  bars_count: number;
  use_gates: boolean;
  created_at: string;
}

export interface BotAdoptedConfig {
  bot_id: string;
  candidate_id: string | null;
  strategy_id: string;
  ticker: string;
  timeframe: string;
  tp_atr_mult: string;
  sl_atr_mult: string;
  time_exit_bars: number;
  session_filter: string;
  rvol_min: string | null;
  zscore_threshold: string | null;
  commission_pct: string;
  source: string;
  adopted_at: string;
}

export interface BotDriftEvent {
  id: number;
  bot_id: string;
  event_type: string;
  severity: string;
  action: string;
  previous_mode: string | null;
  new_mode: string | null;
  reason_ru: string;
  metrics: Record<string, unknown>;
  created_at: string;
}

export interface BotLastSearch {
  run_id: string;
  status: string;
  created_at: string;
  summary: Record<string, unknown>;
}

export interface BotTournamentResponse {
  bots: BotTournamentBot[];
  strategies: BotStrategyMeta[];
  available_timeframes?: string[];
  global_kill_switch: boolean;
  last_run: BotTournamentLastRun | null;
  last_search?: BotLastSearch | null;
  drift_events?: BotDriftEvent[];
  total_bots: number;
}

export interface BotReplayRequest {
  ticker: string;
  timeframe?: Timeframe;
  strategies?: string[] | null;
  bars?: number;
  initial_capital_rub?: string;
  risk_per_trade_pct?: string;
  tp_atr_mult?: string;
  sl_atr_mult?: string;
  time_exit_bars?: number;
  commission_pct?: string;
  base_slippage_pct?: string;
  use_gates?: boolean;
  apply_news_gate?: boolean;
}

export interface BotReplayResult {
  strategy_id: string;
  strategy_name_ru: string;
  description_ru: string;
  ticker: string;
  timeframe: string;
  bars_count: number;
  start_ts: string | null;
  end_ts: string | null;
  raw: BotReplayMetrics;
  gated: BotReplayMetrics;
  delta: BotGatedRawDelta;
  status: BotDecision;
  status_reason_ru: string;
}

export interface BotReplayResponse {
  group_id: string;
  ticker: string;
  timeframe: string;
  bars_count: number;
  start_ts: string | null;
  end_ts: string | null;
  use_gates: boolean;
  news_gate_active: boolean;
  ml_gate_active: boolean;
  created_at: string;
  results: BotReplayResult[];
}

export interface BotTradeView {
  id: number;
  run_id: string;
  group_id: string;
  bot_id: string;
  ticker: string;
  timeframe: string;
  direction: "LONG" | "SHORT";
  is_gated: boolean;
  entry_ts: string;
  exit_ts: string;
  entry_price: string;
  exit_price: string;
  lots: number;
  quantity: number;
  exit_reason: "TP" | "SL" | "TIME_EXIT";
  pnl_rub: string;
  pnl_r: string;
  commission_rub: string;
  slippage_cost_rub: string;
  total_costs_rub: string;
  session: string;
  entry_reason: string | null;
}

export interface BotTradesResponse {
  bot_id: string;
  count: number;
  trades: BotTradeView[];
}

export interface BotAnalyticsBot {
  bot_id: string;
  name_ru: string;
  ticker: string;
  timeframe: string;
  run_id: string;
  initial_capital_rub: string;
  net_pnl_rub: string;
  gross_pnl_rub?: string;
  expectancy_r: string | null;
  win_rate_pct: string | null;
  max_dd_pct: string | null;
  cost_share_pct: string | null;
  fees_to_gross_pct?: string | null;
  cost_dominated?: boolean;
  cost_flag?: string;
  total_costs_rub: string;
  status: BotDecision | null;
  daily_pnl: Record<string, string>;
  equity_curve: BotEquityPoint[];
}

export interface BotCorrelationMatrix {
  bot_ids: string[];
  bot_names: string[];
  dates: string[];
  matrix: Array<Array<string | null>>;
}

export interface BotAnalyticsResponse {
  has_data: boolean;
  group_id: string | null;
  ticker: string | null;
  timeframe: string | null;
  created_at: string | null;
  initial_capital_rub: string;
  total_net_pnl_rub: string;
  total_gross_pnl_rub?: string;
  total_costs_rub: string;
  total_fees_rub?: string;
  total_slippage_rub?: string;
  cost_share_pct: string | null;
  cost_flag?: string;
  combined_max_dd_pct: string;
  combined_max_dd_rub?: string;
  combined_end_equity_rub?: string;
  combined_equity_curve: BotEquityPoint[];
  bots: BotAnalyticsBot[];
  correlation: BotCorrelationMatrix;
}

// ---------------------------------------------------------------------------
// Stage 11: mass Walk-Forward strategy search, candidates, Drift Guard
// ---------------------------------------------------------------------------

export type BotSearchVerdict =
  | "PROMOTED_SHADOW"
  | "CANDIDATE_WATCH"
  | "REJECTED_OVERFIT"
  | "REJECTED_COSTS";

export type BotSessionFilter = "all" | "main_only" | "no_evening";

export type BotSearchPreset = "conservative_shadow" | "watch_discovery" | "diagnostics";

export interface BotSearchFilterConfig {
  min_trades: number;
  min_oos_trades: number;
  min_distinct_days_oos: number;
  min_folds_positive: number;
  max_fees_to_gross_pct: string;
  min_oos_is_ratio: string;
  max_is_oos_delta: string;
  exclude_cost_dominated: boolean;
  require_positive_stress_2x: boolean;
}

export type BotFundingPreset =
  | "zero"
  | "asymmetric"
  | "symmetric"
  | "per_instrument_asymmetric";

export type BotMetaLabelMode = "off" | "meta_gate" | "meta_sizing";
export type BotMetaModelKind = "l2_logistic" | "shallow_catboost";

export interface BotSearchRequest {
  tickers: string[];
  timeframes: string[];
  strategies?: string[] | null;
  bars?: number;
  max_trials?: number;
  folds?: number;
  embargo_bars?: number;
  min_train_bars?: number;
  min_test_bars?: number;
  initial_capital_rub?: string;
  risk_per_trade_pct?: string;
  base_slippage_pct?: string;
  commission_pct_options?: string[];
  session_filters?: string[] | null;
  min_trades?: number;
  min_days?: number;
  min_expectancy_r?: string;
  max_dd_pct?: string;
  cost_dominated_pct?: string;
  use_gates?: boolean;
  auto_promote?: boolean;
  allow_overnight?: boolean | null;
  execution_mode?: "market_next_open" | "limit_pullback";
  funding_preset?: BotFundingPreset;
  overnight_funding_bps_per_day?: string | null;
  enable_meta_labeling?: BotMetaLabelMode;
  meta_model_kind?: BotMetaModelKind;
  meta_min_prob?: string;
  preset?: BotSearchPreset | null;
  filters?: BotSearchFilterConfig | null;
}

export interface BotSearchCandidateParams {
  strategy_id: string;
  tp_atr_mult: string;
  sl_atr_mult: string;
  time_exit_bars: number;
  session_filter: BotSessionFilter;
  rvol_min: string | null;
  zscore_threshold: string | null;
  commission_pct: string;
}

export interface BotSearchFoldBoundary {
  fold_index: number;
  train_start: number;
  train_end: number;
  embargo_bars: number;
  test_start: number;
  test_end: number;
  train_start_ts: string | null;
  train_end_ts: string | null;
  test_start_ts: string | null;
  test_end_ts: string | null;
}

export interface BotSearchFoldMetrics {
  fold_index: number;
  is_trades: number;
  oos_trades: number;
  is_expectancy_r: string | null;
  oos_expectancy_r: string | null;
  is_net_pnl_rub: string;
  oos_net_pnl_rub: string;
  is_gross_pnl_rub: string;
  oos_gross_pnl_rub: string;
  is_fees_to_gross_pct: string | null;
  oos_fees_to_gross_pct: string | null;
  is_max_dd_pct: string;
  oos_max_dd_pct: string;
  is_cost_dominated: boolean;
  oos_cost_dominated: boolean;
  is_win_rate_pct?: string | null;
  oos_win_rate_pct?: string | null;
  is_days?: number;
  oos_days?: number;
  oos_profitable_days?: number;
  is_distinct_days?: number;
  oos_distinct_days?: number;
  is_stress_2x_net_pnl_rub?: string;
  oos_stress_2x_net_pnl_rub?: string;
}

export interface BotReasonCount {
  code: string;
  label: string;
  count: number;
}

export interface BotSearchBreakdownRow {
  key: string;
  trials: number;
  promoted_shadow: number;
  candidate_watch: number;
  rejected_overfit: number;
  rejected_costs: number;
  cost_dominated: number;
  best_score: string | null;
  oos_trades: number;
  oos_net_pnl_rub: string;
  oos_expectancy_r: string | null;
  stress_2x_net_pnl_rub: string;
  top_rejection_reasons: BotReasonCount[];
}

export interface BotSearchBreakdowns {
  by_strategy: BotSearchBreakdownRow[];
  by_timeframe: BotSearchBreakdownRow[];
  by_ticker: BotSearchBreakdownRow[];
  top_rejection_reasons: BotReasonCount[];
}

export interface BotSearchFunnelSummary {
  candidates: number;
  raw_signals_count: number;
  blocked_by_session: number;
  blocked_by_spread_atr: number;
  blocked_by_news_shock: number;
  blocked_by_ml_gate: number;
  blocked_by_risk_or_cooldown: number;
  executed_trades_count: number;
  by_strategy: Record<string, BotSignalFunnel>;
  top_filter_reasons: BotReasonCount[];
}

export interface BotSearchCandidate {
  candidate_id: string;
  ticker: string;
  timeframe: string;
  params: BotSearchCandidateParams;
  verdict: BotSearchVerdict;
  verdict_reason_ru: string;
  composite_score: string;
  penalties: string[];
  folds: BotSearchFoldMetrics[];
  fold_boundaries: BotSearchFoldBoundary[];
  is_trades: number;
  oos_trades: number;
  is_expectancy_r: string | null;
  oos_expectancy_r: string | null;
  is_net_pnl_rub: string;
  oos_net_pnl_rub: string;
  is_gross_pnl_rub: string;
  oos_gross_pnl_rub: string;
  is_fees_to_gross_pct: string | null;
  oos_fees_to_gross_pct: string | null;
  is_max_dd_pct: string;
  oos_max_dd_pct: string;
  cost_dominated: boolean;
  is_cost_dominated: boolean;
  cost_flag: string;
  stability_pct: string;
  daily_win_pct: string | null;
  degradation_pct: string | null;
  is_days: number;
  oos_days: number;
  fold_count: number;
  adopted?: boolean;
  adopted_bot_id?: string | null;
  adopted_at?: string | null;
  filter_reasons?: string[];
  passes_filters?: boolean;
  is_distinct_trading_days?: number;
  oos_distinct_trading_days?: number;
  folds_with_trades?: number;
  folds_positive_net?: number;
  max_single_fold_pnl_share_pct?: string | null;
  median_r?: string | null;
  p25_r?: string | null;
  p75_r?: string | null;
  max_consecutive_losses?: number;
  max_consecutive_wins?: number;
  avg_mae_r?: string | null;
  avg_mfe_r?: string | null;
  stress_2x_net_pnl_rub?: string;
  stress_2x_expectancy_r?: string | null;
  stress_2x_positive?: boolean;
  is_funnel?: BotSignalFunnel | null;
  oos_funnel?: BotSignalFunnel | null;
  asset_class?: string;
  fee_model?: string;
  allow_overnight?: boolean;
  unfilled_limit_orders?: number;
  oos_fees_rub?: string;
  oos_slippage_rub?: string;
  funding_rub?: string;
  net_pnl_ex_top1_rub?: string;
  top1_trade_share_pct?: string | null;
  outlier_dependent?: boolean;
  positive_oos_folds?: number;
  total_oos_folds?: number;
  worst_fold_net_rub?: string | null;
  fold_unstable?: boolean;
  oos_t_stat?: string | null;
  oos_deflated_t_stat?: string | null;
  n_trials_adjusted?: number;
  stat_insignificant?: boolean;
  neighborhood_positive?: number;
  neighborhood_total?: number;
  neighborhood_positive_pct?: string | null;
  isolated_peak?: boolean;
}

export interface BotSearchTrial {
  candidate_id: string;
  strategy_id: string;
  ticker: string;
  timeframe: string;
  verdict: BotSearchVerdict;
  composite_score: string;
  is_trades: number;
  oos_trades: number;
  is_expectancy_r: string | null;
  oos_expectancy_r: string | null;
  is_net_pnl_rub: string;
  oos_net_pnl_rub: string;
  oos_gross_pnl_rub: string;
  oos_fees_to_gross_pct: string | null;
  cost_dominated: boolean;
  oos_max_dd_pct: string;
  stability_pct: string;
  verdict_reason_ru: string;
}

export interface BotSearchSummary {
  run_id: string;
  created_at: string;
  tickers: string[];
  timeframes: string[];
  folds_requested: number;
  embargo_bars: number;
  trials_total: number;
  trials_evaluated: number;
  trials_skipped: number;
  skipped_datasets: string[];
  promoted_shadow: number;
  candidate_watch: number;
  rejected_overfit: number;
  rejected_costs: number;
  cost_dominated_trials: number;
  cost_dominated_pairs: string[];
  oos_survivors: number;
  duration_ms: number;
  preset?: BotSearchPreset | null;
  filter_config?: BotSearchFilterConfig | null;
  funnel_summary?: BotSearchFunnelSummary | null;
  breakdowns?: BotSearchBreakdowns | null;
}

export interface BotCandidateAdoptResponse {
  candidate_id: string;
  bot_id: string;
  mode: BotMode;
  previous_mode: string | null;
  note: string;
  source: string;
  config: BotAdoptedConfig;
  audit_event_id: number | null;
}

export interface BotSearchResponse extends BotSearchSummary {
  candidates: BotSearchCandidate[];
  trials: BotSearchTrial[];
  summary?: BotSearchSummary;
  auto_promoted?: BotCandidateAdoptResponse[];
}

export interface BotSearchRunResponse {
  has_data: boolean;
  run_id: string | null;
  status: string | null;
  created_at: string | null;
  request: Record<string, unknown> | null;
  summary: BotSearchSummary | null;
  preset?: BotSearchPreset | null;
  filter_config?: BotSearchFilterConfig | null;
  funnel_summary?: BotSearchFunnelSummary | null;
  breakdowns?: BotSearchBreakdowns | null;
  candidates: BotSearchCandidate[];
  trials: BotSearchTrial[];
  total_trials: number;
}

export interface BotDriftEventsResponse {
  bot_id: string | null;
  count: number;
  events: BotDriftEvent[];
}

export interface BotLiveSignal {
  id: string;
  dedup_key: string;
  bot_id: string;
  strategy_id: string;
  ticker: string;
  timeframe: string;
  bar_ts: string;
  direction: "LONG" | "SHORT";
  entry_price: string;
  stop_loss: string;
  take_profit: string;
  atr: string | null;
  mode: string;
  reason: string;
  ml_score: string | null;
  regime_id: string | null;
  regime_label_ru: string | null;
  execution_status: string;
  order_diff_id: string | null;
  created_at: string;
}

export interface BotLiveSignalsResponse {
  count: number;
  signals: BotLiveSignal[];
}

export interface PortfolioTickerSummary {
  ticker: string;
  oos_trades: number;
  oos_gross_pnl_rub: string;
  oos_fees_rub: string;
  oos_slippage_rub: string;
  oos_funding_rub: string;
  oos_net_pnl_rub: string;
  oos_expectancy_r: string | null;
  profitable: boolean;
}

export interface PortfolioCandidateResult {
  candidate_id: string;
  timeframe: string;
  params: BotSearchCandidateParams;
  tickers: string[];
  verdict: BotSearchVerdict;
  verdict_reason_ru: string;
  oos_trades: number;
  oos_expectancy_r: string | null;
  oos_gross_pnl_rub: string;
  oos_fees_rub: string;
  oos_slippage_rub: string;
  oos_funding_rub: string;
  oos_net_pnl_rub: string;
  portfolio_max_dd_pct: string;
  portfolio_max_dd_rub: string;
  stress_2x_net_pnl_rub: string;
  stress_2x_positive: boolean;
  fees_to_gross_pct: string | null;
  cost_dominated: boolean;
  profitable_tickers: number;
  total_tickers: number;
  positive_oos_folds: number;
  total_oos_folds: number;
  oos_t_stat: string | null;
  daily_sharpe: string | null;
  daily_t_stat: string | null;
  avg_pairwise_corr: string | null;
  concurrent_overlap_pct: string;
  rejected_portfolio_heat: number;
  oos_deflated_t_stat: string | null;
  stat_insignificant: boolean;
  isolated_peak: boolean;
  filter_reasons: string[];
  passes_filters: boolean;
  meta_labeling_mode?: BotMetaLabelMode;
  meta_model_kind?: string | null;
  baseline_daily_t_stat?: string | null;
  ml_daily_t_stat?: string | null;
  delta_daily_t_stat?: string | null;
  baseline_max_dd_pct?: string | null;
  ml_max_dd_pct?: string | null;
  baseline_oos_net_pnl_rub?: string | null;
  ml_filtered_signals_count?: number;
  ml_purged_train_events?: number;
  ml_improved_oos?: boolean;
  per_ticker: PortfolioTickerSummary[];
}

export interface PortfolioSearchReport {
  run_id: string;
  created_at: string;
  tickers: string[];
  timeframes: string[];
  trials_evaluated: number;
  promoted_shadow: number;
  candidate_watch: number;
  rejected_overfit: number;
  rejected_costs: number;
  duration_ms: number;
  candidates: PortfolioCandidateResult[];
}

/* ============================================================================
 * Stage 13A — Risk-First Sizing & Price/Indicator Alerts
 * ========================================================================== */


export type AutopilotMlMode = "off" | "meta_gate" | "meta_sizing";
export type AutopilotExecutionMode = "market_open" | "limit_pullback";

export interface AutopilotSignalEvent {
  id: string;
  dedup_key: string;
  bot_id: string;
  strategy_id: string;
  ticker: string;
  timeframe: string;
  bar_ts: string;
  direction: "LONG" | "SHORT" | string;
  entry_price: string;
  stop_loss: string;
  take_profit: string;
  atr: string | null;
  mode: string;
  reason: string;
  ml_score: string | null;
  regime_id: string | null;
  regime_label_ru: string | null;
  execution_status: string;
  order_diff_id: string | null;
  broker_order_id?: string | null;
  broker_stop_order_id?: string | null;
  execution_venue?: string | null;
  slippage_bps?: string | null;
  created_at: string;
}

export interface AutopilotExitPolicy {
  breakeven_r?: string | null;
  partial_tp_r?: string | null;
  partial_tp_fraction?: string | null;
  chandelier_atr_mult?: string | null;
  stagnation_bars?: number | null;
  stagnation_min_r?: string | null;
  force_eod_flat?: boolean;
  eod_flat_time_msk?: string;
}

export interface AutopilotBot {
  bot_id: string;
  strategy_id: string;
  name_ru: string;
  mode: string;
  timeframe: string;
  tickers: string[];
  active_contracts?: Record<string, string> | null;
  execution_mode: AutopilotExecutionMode | string;
  risk_pct: string;
  tp_atr_mult: string;
  sl_atr_mult: string;
  time_exit_bars: number;
  session_filter: string;
  ml_mode: AutopilotMlMode | string;
  ml_min_prob: string;
  is_autopilot: boolean;
  daily_pnl_rub: string;
  daily_stop_limit_rub: string;
  broker_stop_order_id: string | null;
  open_position: Record<string, unknown> | null;
  exit_policy?: AutopilotExitPolicy | null;
  max_cluster_risk_pct?: string | null;
  dd_throttle_pct?: string | null;
  force_eod_flat?: boolean;
  min_atr_to_cost_ratio?: string | null;
  active_layers?: string[];
  allocation_weight?: string | null;
  allocation_weight_pct?: string | null;
  risk_parity_multiplier?: string | null;
  signals_total?: number;
  orders_filled?: number;
  fill_rate_pct?: string | null;
  avg_slippage_bps?: string | null;
  server_stop_active?: boolean;
  last_reconcile_status?: string | null;
  last_error: string | null;
  last_signal: AutopilotSignalEvent | null;
  updated_at: string | null;
}

export interface PendingExitRetryItem {
  client_order_id: string;
  ticker: string;
  side: string;
  lots: number;
  bot_id: string | null;
  reason: string;
  attempts: number;
  max_attempts: number;
  next_retry_at: string | null;
  last_error: string | null;
  status: string;
}

export type AutopilotAllocationMode = "equal" | "risk_parity";

export interface AutopilotPortfolioRisk {
  vol_target_enabled: boolean;
  target_annual_vol_pct: string;
  max_vol_scale: string;
  max_portfolio_heat_pct: string;
  current_vol_scale: string;
  current_heat_pct: string;
  cash_overlay_enabled: boolean;
  cash_overlay_ticker: string;
  cash_overlay_target_pct: string;
  cash_overlay_blocked_live: boolean;
  allocation_mode?: AutopilotAllocationMode;
  allocation_weights?: Record<string, string>;
  allocation_multipliers?: Record<string, string>;
  equity_rub: string;
  idle_cash_rub: string;
  min_margin_buffer_rub: string;
  current_lqdt_rub: string;
  target_lqdt_rub: string;
  rebalance_delta_rub: string;
  estimated_carry_annual_pct: string;
}

export interface UpdateAutopilotPortfolioRiskPayload {
  vol_target_enabled?: boolean;
  target_annual_vol_pct?: string;
  cash_overlay_enabled?: boolean;
  cash_overlay_ticker?: string;
  cash_overlay_target_pct?: string;
  allocation_mode?: AutopilotAllocationMode;
}

export interface AutopilotBasisSnapshot {
  ts_utc: string;
  perp_ticker: string;
  spot_ticker: string;
  perp_price: string;
  spot_price: string;
  basis_pct: string;
  annualized_basis_pct: string;
  spread_bps: string | null;
}

export interface AutopilotBasisHistoricalStats {
  bars_count: number;
  last_date: string | null;
  last_basis_pct: string | null;
  avg_30d_basis_pct: string | null;
  min_basis_pct: string | null;
  max_basis_pct: string | null;
}

export interface AutopilotBasisPair {
  perp_ticker: string;
  spot_ticker: string;
  latest_live: AutopilotBasisSnapshot | null;
  historical_1d: AutopilotBasisHistoricalStats;
}

export interface AutopilotBasisRadarResponse {
  pairs: AutopilotBasisPair[];
  snapshots_count: number;
  recent_snapshots: AutopilotBasisSnapshot[];
  last_collected_at: string | null;
  note_ru: string;
}

export interface AutopilotForwardTestStatus {
  frozen_at: string | null;
  active_trading_days: number;
  target_days: number;
  signals_total: number;
  orders_filled: number;
  e2c_filtered_count: number;
  fill_rate_pct: string | null;
  avg_slippage_bps: string | null;
  ready_for_review: boolean;
}

export interface AutopilotStatus {
  autopilot_paused: boolean;
  running: boolean;
  broker_mode: BrokerMode;
  live_blocked: boolean;
  kill_switch_active: boolean;
  started_at: string | null;
  last_cycle_at: string | null;
  uptime_sec: number;
  cycles_count: number;
  active_bots_count: number;
  sandbox_auto_bots_count: number;
  pending_exit_retries: PendingExitRetryItem[];
  last_reconcile_status?: string | null;
  portfolio_risk?: AutopilotPortfolioRisk;
  forward_test?: AutopilotForwardTestStatus;
  bots: AutopilotBot[];
  recent_events: AutopilotSignalEvent[];
}

export interface CreateAutopilotBotPayload {
  bot_id?: string;
  name_ru?: string;
  strategy_id: string;
  timeframe: Timeframe;
  tickers: string[];
  execution_mode: AutopilotExecutionMode;
  risk_pct: string;
  ml_mode: AutopilotMlMode;
  ml_min_prob?: string;
  mode: "SHADOW" | "PAPER" | "PAUSED";
  daily_stop_limit_rub?: string;
  exit_policy?: AutopilotExitPolicy | null;
  max_cluster_risk_pct?: string | null;
  dd_throttle_pct?: string | null;
  force_eod_flat?: boolean;
  min_atr_to_cost_ratio?: string | null;
}

export interface UpdateAutopilotBotPayload {
  mode?: "SHADOW" | "PAPER" | "PAUSED" | "STOPPED";
  tickers?: string[];
  execution_mode?: AutopilotExecutionMode;
  risk_pct?: string;
  ml_mode?: AutopilotMlMode;
  ml_min_prob?: string;
  reason?: string;
  exit_policy?: AutopilotExitPolicy | null;
  max_cluster_risk_pct?: string | null;
  dd_throttle_pct?: string | null;
  force_eod_flat?: boolean;
  min_atr_to_cost_ratio?: string | null;
}

export interface DeploySandboxFortsPresetResponse {
  preset: string;
  created_count: number;
  total_bots: number;
  allocation_mode?: AutopilotAllocationMode;
  target_annual_vol_pct?: string;
  max_vol_scale?: string;
  bots: AutopilotBot[];
}

/* ============================================================================
 * Stage 28B — Forward-Test vs Model Telemetry (read-only)
 * ========================================================================== */

export type ForwardCorridorStatus =
  | "INSUFFICIENT_SAMPLE"
  | "ON_TRACK"
  | "SLIPPAGE_DRIFT"
  | "DD_WARNING"
  | "OUT_OF_CORRIDOR";

export interface ForwardSleeveCorridor {
  p5: string | null;
  p50: string | null;
  p95: string | null;
}

export interface ForwardSleeveTelemetry {
  sleeve_id: string;
  label_ru: string;
  target_mode: string;
  bot_ids: string[];
  active_bots_count: number;
  model: {
    expected_annual_return_pct: string | null;
    corridor_30d: ForwardSleeveCorridor;
    corridor_90d: ForwardSleeveCorridor;
    max_dd_ceiling_pct: string | null;
    modeled_slippage_bps: string | null;
    modeled_long_funding_bps_day: string | null;
  };
  observed: {
    observed_trades_count: number;
    realized_net_pnl_rub: string | null;
    realized_return_pct: string | null;
    realized_max_dd_pct: string | null;
    win_rate_pct: string | null;
    avg_r: string | null;
    observed_median_slippage_bps: string | null;
    slippage_delta_bps: string | null;
    observed_avg_latency_ms: string | null;
    observed_perp_basis_ann_pct: string | null;
    implied_daily_funding_bps: string | null;
    funding_delta_bps: string | null;
  };
  corridor_status: ForwardCorridorStatus;
}

export interface ForwardReadinessChecklist {
  min_forward_days: number;
  target_forward_days: number;
  min_forward_days_ok: boolean;
  min_trades: number;
  target_trades: number;
  min_trades_ok: boolean;
  slippage_ok: boolean;
  drift_guard_clean: boolean;
  ready_for_paper_review: boolean;
  items: Array<{ key: string; label_ru: string; ok: boolean }>;
}

export interface ForwardTelemetryResponse {
  as_of_utc: string;
  read_only: boolean;
  observed_forward_days: number;
  execution_quality: {
    transactions_count: number;
    observed_median_slippage_bps: string | null;
    observed_avg_latency_ms: string | null;
    observed_perp_basis_ann_pct: string | null;
    implied_daily_funding_bps: string | null;
    basis_snapshots_count: number;
  };
  sleeves: ForwardSleeveTelemetry[];
  per_bot: Array<{
    bot_id: string;
    strategy_id: string;
    mode: string;
    ticker: string | null;
    observed_trades_count: number;
    realized_net_pnl_rub: string | null;
    avg_r: string | null;
    has_drift_error: boolean;
  }>;
  readiness: ForwardReadinessChecklist;
}

