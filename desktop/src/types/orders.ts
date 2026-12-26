/** Order, RiskEngine, OrderDiff, ActiveOrder and ConditionalOrder API types (Stage 18A split). */

import type { ActiveNewsShock, PersonalMetaPrediction } from "./api";
import type { BrokerMode } from "./market";

export type OrderSide = "buy" | "sell";
export type OrderType = "MARKET" | "LIMIT";
export type TimeInForce = "DAY" | "IOC" | "FOK" | "POST_ONLY";
export type MaxLotsDataStatus = "ok" | "unavailable" | "stale";
export type ActiveOrderStatus = "ACTIVE" | "FILLED" | "CANCELLED";
export type RiskCheckSeverity = "OK" | "WARN" | "BLOCK";
export type OrderDiffStatus = "DRAFT" | "EXECUTING" | "APPROVED_EXECUTED" | "REJECTED" | "EXPIRED";

export interface RiskLimits {
  trading_halted: boolean;
  reason?: string | null;
  max_risk_per_trade_pct: string;
  max_position_weight_pct: string;
  max_position_pct: string;
  daily_loss_limit_pct: string;
  max_daily_loss_rub: string;
  max_trades_per_day?: number;
  cooldown_losses_trigger?: number;
  cooldown_minutes?: number;
  cooldown_until_utc?: string | null;
  stock_commission_pct?: string;
  futures_commission_pct?: string;
  block_overnight_warn?: boolean;
  /** Stage 22-3A/22-3B — master anti-tilt toggle (verbatim `risk_settings.antitilt_enabled`). */
  antitilt_enabled?: boolean;
  updated_at?: string | null;
}

export interface RiskLimitsUpdatePayload {
  max_risk_per_trade_pct?: string;
  max_position_weight_pct?: string;
  daily_loss_limit_pct?: string;
  max_daily_loss_rub?: string;
  max_trades_per_day?: number;
  cooldown_losses_trigger?: number;
  cooldown_minutes?: number;
  stock_commission_pct?: string;
  futures_commission_pct?: string;
  block_overnight_warn?: boolean;
  /** Stage 22-3B — audited anti-tilt toggle and optional operator reason (max 500 chars). */
  antitilt_enabled?: boolean;
  antitilt_reason?: string;
}

export interface RiskCheckItem {
  code: string;
  severity: RiskCheckSeverity;
  message: string;
  details?: Record<string, unknown> | null;
}

export interface OrderDiffSideSnapshot {
  cash_rub: string;
  position_lots: number;
  position_qty: number;
  position_value_rub: string;
  ticker_weight_pct: string;
  sector_weight_pct: string;
}

export interface OrderExecutionResult {
  order_id: string;
  ticker: string;
  side: OrderSide;
  order_type?: OrderType;
  limit_price?: string | null;
  lots: number;
  quantity: number;
  price: string;
  commission_rub: string;
  status: string;
  executed_at: string;
}

export interface PreTradeChecks {
  spread?: {
    spread_abs: string | null;
    spread_bps: string | null;
    spread_atr_pct: string | null;
    status: RiskCheckSeverity;
  };
  correlation?: {
    status: RiskCheckSeverity;
    group: string | null;
    max_effective_corr: string;
    peers: Array<{ ticker: string; corr: string | null; group: string | null; effective: string }>;
  };
  news_shock?: ActiveNewsShock | null;
  portfolio_heat?: {
    open_risk_rub: string;
    heat_pct: string;
    warn_pct: string;
    max_pct: string;
  };
  clearing?: { in_window: boolean; window: string | null };
}

export interface NewsShockEvent {
  id: string;
  title: string;
  sentiment: string;
  impact_score: number;
  shock_level: string;
  category: string;
  tickers: string[];
  primary_source: string;
  url: string;
  classified_by?: string;
  ts_published_utc: string;
}

export interface PostTradeMetric {
  ticker: string;
  side: "LONG" | "SHORT";
  entry_ts: string;
  exit_ts: string;
  entry_price: string;
  exit_price: string;
  lots: number;
  net_pnl_rub: string;
  commission_rub: string;
  order_diff_id: string | null;
  journal_tags: string[];
  discipline_score: number | null;
  planned_sl: string | null;
  planned_risk_rub: string | null;
  mae: string | null;
  mfe: string | null;
  mae_r: string | null;
  mfe_r: string | null;
  realized_r: string | null;
  fees_to_gross_pct: string | null;
  early_exit_high_mfe: boolean;
  stop_status: "OK" | "VIOLATED" | "NO_STOP";
  stop_violated: boolean;
  stop_reason: string | null;
}

export interface PostTradeFacts {
  trades_count: number;
  win_rate_pct?: string;
  net_pnl_rub?: string;
  avg_mae_r?: string | null;
  avg_mfe_r?: string | null;
  avg_realized_r?: string | null;
  stop_violated_count?: number;
  findings: Array<{ code: string; severity: string; fact: string }>;
}

export interface PostTradeCoachResponse {
  provider: string;
  facts: PostTradeFacts;
  coach_markdown: string;
  trades: PostTradeMetric[];
}

export interface OrderDiffView {
  id: string;
  broker_mode: BrokerMode;
  source: string;
  status: OrderDiffStatus;
  verdict: RiskCheckSeverity;
  ticker: string;
  ticker_name: string;
  sector: string;
  side: OrderSide;
  order_type?: OrderType;
  limit_price?: string | null;
  lots: number;
  quantity: number;
  lot_size: number;
  entry_price: string;
  stop_loss: string | null;
  take_profit: string | null;
  stop_distance_pct: string | null;
  take_distance_pct: string | null;
  notional_rub: string;
  commission_rub: string;
  total_cash_impact_rub: string;
  risk_rub: string | null;
  risk_pct: string | null;
  potential_profit_rub: string | null;
  risk_reward_ratio: string | null;
  before: OrderDiffSideSnapshot;
  after: OrderDiffSideSnapshot;
  stop_noise_prob_pct?: string | null;
  safe_stop_price?: string | null;
  noise_band_low?: string | null;
  noise_band_high?: string | null;
  round_trip_commission_rub?: string;
  estimated_spread_cost_rub?: string;
  total_friction_rub?: string;
  friction_pct_of_target?: string | null;
  commission_rate_pct?: string;
  is_short_entry?: boolean;
  personal_meta?: PersonalMetaPrediction | null;
  active_news_shock?: ActiveNewsShock | null;
  pre_trade_checks?: PreTradeChecks | null;
  checks: RiskCheckItem[];
  execution: OrderExecutionResult | null;
  reason: string | null;
  created_at: string;
  updated_at: string;
  executed_at: string | null;
  time_in_force: TimeInForce;
}

export interface OrderDiffCreatePayload {
  ticker: string;
  side: OrderSide;
  order_type?: OrderType;
  limit_price?: string | null;
  entry_price?: string | null;
  stop_loss?: string | null;
  take_profit?: string | null;
  risk_pct?: string | null;
  risk_rub?: string | null;
  notional_rub?: string | null;
  lots?: number | null;
  source?: string;
  reason?: string | null;
  time_in_force?: TimeInForce;
}

export interface MaxLotsView {
  ticker: string;
  account_id: string | null;
  max_buy_lots: number | null;
  max_sell_lots: number | null;
  max_buy_margin_lots: number | null;
  max_sell_margin_lots: number | null;
  dlong: string | null;
  dshort: string | null;
  dlong_min: string | null;
  dshort_min: string | null;
  data_status: MaxLotsDataStatus;
}

export interface TradeRecordView {
  id: number;
  account_id: string;
  ticker: string;
  side: OrderSide;
  quantity: number;
  lots: number;
  lot_size: number;
  price: string;
  notional_rub: string;
  commission_rub: string;
  executed_at: string;
}

/* ============================================================================
 * Stage 2 — Model Hub
 * ========================================================================== */


export interface TapePrint {
  ts: string;
  price: string;
  lots: number;
  side: "BUY" | "SELL";
  notional_rub: string;
}

export interface ActiveOrder {
  id: string;
  ticker: string;
  ticker_name: string;
  side: OrderSide;
  order_type: OrderType;
  lots: number;
  quantity: number;
  lot_size: number;
  limit_price: string;
  reserved_cash_rub: string;
  reserved_shares: number;
  status: ActiveOrderStatus;
  created_at: string;
  updated_at: string;
  filled_at: string | null;
  cancelled_at: string | null;
  diff_id: string | null;
}

export interface OrderUpdateEvent {
  event: "PLACED" | "FILLED" | "CANCELLED";
  order_id: string;
  ticker: string;
  side: OrderSide;
  order_type: OrderType;
  lots: number;
  quantity: number;
  price: string;
  status: ActiveOrderStatus;
  ts: string;
  message: string | null;
}

export interface CancelAllOrdersResponse {
  cancelled_count: number;
}


export type ExecutionVenue = "LOCAL_TERMINAL" | "BROKER_SERVER";
export type ConditionalOrderType =
  | "STOP_LIMIT"
  | "STOP_LOSS"
  | "TAKE_PROFIT"
  | "OCO"
  | "TRAILING_STOP"
  | "TRAILING_TAKE_PROFIT";
export type ConditionalOrderStatus =
  | "DRAFT"
  | "ACTIVE"
  | "TRIGGERED"
  | "FILLED"
  | "CANCELLED"
  | "CANCELLED_BY_OCO"
  | "REJECTED";

export interface ConditionalOrderView {
  id: string;
  ticker: string;
  trigger_ticker?: string | null;
  side: "buy" | "sell";
  order_type: ConditionalOrderType;
  status: ConditionalOrderStatus;
  lots: number;
  quantity: number;
  lot_size: number;
  trigger_price: string;
  limit_price: string | null;
  protective_spread_pct: string;
  trail_offset_pct: string | null;
  peak_price: string | null;
  oco_group_id: string | null;
  oco_leg_role: string | null;
  linked_order_id: string | null;
  estimated_notional_rub: string | null;
  estimated_commission_rub: string | null;
  max_slippage_rub: string | null;
  thesis: string;
  risk_notes: string[];
  broker_order_id: string | null;
  broker_stop_order_id?: string | null;
  execution_venue?: ExecutionVenue;
  trailing_indent?: string | null;
  trailing_spread?: string | null;
  indent_type?: string | null;
  created_at: string;
  updated_at: string;
}

export interface StopReplacePayload {
  target_price?: string | null;
  trailing_indent?: string | null;
  trailing_spread?: string | null;
  indent_type?: string | null;
  confirm: boolean;
  idempotency_key: string;
  source: "manual";
}

export interface StopReplaceResult {
  status: "REPLACED";
  previous_stop_order_id: string | null;
  stop: ConditionalOrderView;
}

export interface StopForceExecuteResult {
  status: "FORCE_EXECUTED";
  stop_id: string;
  order_id: string;
}

export interface CancelFilteredPayload {
  ticker?: string | null;
  side?: "BUY" | "SELL" | null;
  include_stops: boolean;
  confirm: boolean;
  idempotency_key?: string | null;
  source: "manual";
}

export interface CancelFilteredResult {
  cancelled_order_ids: string[];
  cancelled_stop_ids: string[];
  failed: Array<{ kind: "order" | "stop" | "local_stop" | string; id: string; error: string }>;
}

export interface ConditionalOrdersListResponse {
  orders: ConditionalOrderView[];
  count: number;
}

export interface ConditionalOrderDraftPayload {
  ticker: string;
  trigger_ticker?: string | null;
  side: "buy" | "sell";
  order_type: ConditionalOrderType;
  lots: number;
  trigger_price?: string;
  protective_spread_pct?: string;
  take_profit_price?: string;
  stop_loss_price?: string;
  trail_offset_pct?: string;
  reference_price?: string;
  execution_venue?: ExecutionVenue;
  thesis?: string;
}

export interface PocketItemInput {
  ticker: string;
  side: OrderSide;
  order_type: OrderType;
  lots: string;
  price?: string | null;
  time_in_force: TimeInForce;
  note?: string | null;
}

export interface PocketItemView extends PocketItemInput {
  id: string;
  created_at: string;
  updated_at: string;
}

export interface PocketVerdict {
  item_id: string;
  verdict: "ALLOW" | "WARN" | "BLOCK";
  risk_codes: string[];
  estimated_notional_rub: string;
  estimated_fees_rub: string;
}

export interface PocketValidationReport {
  broker_mode: BrokerMode;
  account_id: string;
  items: PocketVerdict[];
  total_estimated_notional_rub: string;
  total_estimated_fees_rub: string;
  aggregate_risk_codes: string[];
}

export interface PocketExecutionResult {
  status: "COMPLETED" | "PARTIAL_FAILURE" | "IDEMPOTENT_REPLAY";
  idempotency_key: string;
  submitted: Array<{ item_id: string; order_id: string; status: string }>;
  skipped_blocked: Array<{ item_id: string; risk_codes: string[] }>;
  failed: Array<{ item_id: string; error: string }>;
  replayed?: boolean;
}

export interface ConditionalOrderMutationResponse {
  order: ConditionalOrderView;
  orders: ConditionalOrderView[];
  oco_group_id?: string | null;
  count: number;
}

/* ============================================================================
 * Stage 28A/28B — Transactions Ledger & OTO Linked Orders
 * ========================================================================== */

export type BrokerTransactionStatus =
  | "ACCEPTED"
  | "FILLED"
  | "PARTIAL"
  | "REJECTED"
  | "BLOCKED_RISK"
  | "CANCELLED"
  | "ERROR";

export interface BrokerTransactionView {
  tx_id: string;
  ts_utc: string;
  broker_mode: string;
  account_id: string | null;
  source: string;
  action: string;
  ticker: string;
  side: "buy" | "sell" | null;
  lots: number | null;
  requested_price: string | null;
  reference_price: string | null;
  filled_price: string | null;
  slippage_bps: string | null;
  latency_ms: number | null;
  status: BrokerTransactionStatus;
  broker_order_id: string | null;
  error_code: string | null;
  error_message: string | null;
  idempotency_key: string | null;
}

export interface TransactionsSummary {
  total: number;
  accepted_or_filled: number;
  rejected_or_blocked: number;
  avg_latency_ms: string | null;
  median_slippage_bps: string | null;
}

export interface TransactionsListResponse {
  items: BrokerTransactionView[];
  total_count: number;
  summary: TransactionsSummary;
}

export interface TransactionsQueryParams {
  ticker?: string;
  status?: string;
  action?: string;
  source?: string;
  broker_mode?: string;
  only_errors?: boolean;
  since?: string;
  until?: string;
  limit?: number;
  offset?: number;
}

export type OtoOrderStatus =
  | "ARMED_WAITING_FILL"
  | "TRIGGERED_PROTECTED"
  | "PARTIAL_PROTECTED"
  | "CANCELLED_ENTRY"
  | "DISARMED_KILL_SWITCH"
  | "FAILED_PROTECTION";

export interface OtoOrderView {
  oto_id: string;
  created_at_utc: string;
  updated_at_utc: string;
  broker_mode: string;
  account_id: string | null;
  ticker: string;
  entry_side: OrderSide;
  entry_lots: number;
  entry_price: string;
  time_in_force: TimeInForce;
  entry_order_id: string;
  sl_price: string | null;
  tp_price: string | null;
  protective_spread_pct: string;
  trigger_venue: string;
  protection_venue: string;
  status: OtoOrderStatus;
  filled_lots: number;
  sl_order_id: string | null;
  tp_order_id: string | null;
  idempotency_key: string;
  last_error: string | null;
}

export interface OtoPreviewRequest {
  ticker: string;
  entry_side: OrderSide;
  entry_lots: number;
  entry_price: string;
  time_in_force?: TimeInForce;
  sl_price?: string | null;
  tp_price?: string | null;
  protective_spread_pct?: string;
}

export interface OtoPreviewResponse {
  ticker: string;
  entry_side: OrderSide;
  entry_lots: number;
  entry_price: string;
  sl_price: string | null;
  tp_price: string | null;
  protective_spread_pct: string;
  time_in_force: TimeInForce;
  trigger_venue: string;
  protection_venue: string;
  broker_mode: string;
  verdict: RiskCheckSeverity;
  checks: RiskCheckItem[];
  risk_rub: string | null;
  reward_rub: string | null;
  rr_ratio: string | null;
}

export interface OtoCreateRequest extends OtoPreviewRequest {
  idempotency_key: string;
  source?: "manual";
  confirm: true;
  confirm_live?: boolean;
  confirm_phrase?: string;
}

// Python Extensions SDK
