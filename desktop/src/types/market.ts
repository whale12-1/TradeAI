/** Market, broker, portfolio, screener, bonds and universe API types (Stage 18A split). */

import type {
  AlertEventView,
  CopilotMessageView,
  MarketRegimeView,
  MicrostructureSnapshot,
  ModelHubStatus,
  ModulesStatusResponse,
  MoexSessionCode,
  SessionGuardStatus,
  StorageUsageResponse,
  WorkspacesListResponse,
} from "./api";
import type { BotLiveSignal } from "./autopilot";
import type { WsNotificationMessage } from "./notifications";
import type {
  ActiveOrder,
  NewsShockEvent,
  OrderDiffView,
  OrderUpdateEvent,
  RiskLimits,
  TapePrint,
  TradeRecordView,
} from "./orders";

export type BrokerMode = "paper" | "tinvest_sandbox" | "tinvest_readonly" | "tinvest_live";

export type ReconciliationStatusValue = "OK" | "DRIFT_DETECTED" | "ERROR";

export interface ReconciliationDiscrepancy {
  kind: "ORPHAN_BROKER_ORDER" | "MISSING_LOCAL_ORDER" | "POSITION_DRIFT";
  ticker: string | null;
  order_id: string | null;
  local_value: string | null;
  broker_value: string | null;
  message: string;
}

export interface ReconciliationStatus {
  status: ReconciliationStatusValue;
  last_reconciled_at: string | null;
  discrepancies_count: number;
  trigger: string | null;
  broker_mode?: BrokerMode;
  discrepancies?: ReconciliationDiscrepancy[];
  synced_actions?: string[];
  error_message?: string | null;
}

export type Timeframe = "1m" | "5m" | "15m" | "1h" | "4h" | "1d" | "1w";

export const TIMEFRAMES: readonly Timeframe[] = ["1m", "5m", "15m", "1h", "4h", "1d", "1w"];

export function isTimeframe(value: unknown): value is Timeframe {
  return typeof value === "string" && (TIMEFRAMES as readonly string[]).includes(value);
}

export type AssetClass = "stock" | "futures" | "index" | "bond" | "etf" | "option";

export type DecimalInput = string | number | null | undefined;

export interface Quote {
  ticker: string;
  name: string;
  sector: string;
  lot_size: number;
  last_price: string | null;
  prev_close: string | null;
  change_abs: string | null;
  change_pct: string | null;
  volume: string | null;
  updated_at: string;
  is_index: boolean;
  asset_class?: AssetClass;
  board?: string;
  short_allowed?: boolean;
  default_commission_pct?: string;
}

export interface Candle {
  ticker: string;
  timeframe: Timeframe;
  ts: string;
  open: string;
  high: string;
  low: string;
  close: string;
  volume: string;
  ema20: string | null;
  ema50: string | null;
}

export interface OrderbookLevel {
  price: string;
  quantity: number;
  total_rub: string;
}

export interface Orderbook {
  ticker: string;
  bids: OrderbookLevel[];
  asks: OrderbookLevel[];
  spread_abs: string | null;
  spread_pct: string | null;
  updated_at: string;
  source: string;
}

export interface Position {
  ticker: string;
  name: string;
  quantity: number;
  lots: number;
  lot_size: number;
  avg_price: string;
  last_price: string | null;
  market_value: string | null;
  unrealized_pnl: string | null;
  unrealized_pnl_pct: string | null;
  daily_pnl: string | null;
}

export interface PortfolioSummary {
  broker_mode: BrokerMode;
  account_id: string;
  account_name: string;
  cash_rub: string;
  positions_value_rub: string;
  total_equity_rub: string;
  daily_pnl_rub: string;
  daily_pnl_pct: string;
  unrealized_pnl_rub: string;
  commission_rate_pct: string;
  trading_halted: boolean;
  liquid_portfolio_rub?: string | null;
  starting_margin_rub?: string;
  minimal_margin_rub?: string;
  free_margin_rub?: string | null;
  leverage_ratio?: string;
  variation_margin_rub?: string;
  accrued_interest_rub?: string;
  margin_enabled?: boolean;
  positions: Position[];
  updated_at: string;
}

export interface BrokerConnectionInfo {
  mode: BrokerMode;
  connected: boolean;
  account_id: string | null;
  account_name: string | null;
  token_masked: string | null;
  is_sandbox: boolean;
  verified_at: string | null;
  message: string | null;
}

export interface BrokerStatus {
  mode: BrokerMode;
  available_modes: BrokerMode[];
  allow_live_trading?: boolean;
  is_live?: boolean;
  trading_halted?: boolean;
  connections?: BrokerConnectionInfo[];
  tinvest: BrokerConnectionInfo | null;
  reconciliation_status?: ReconciliationStatus | null;
  readonly_locked?: boolean;
  token_saved?: boolean;
  message?: string | null;
}

export interface BrokerConnectPayload {
  token: string;
  preferred_mode?: BrokerMode;
}

export interface GpuInfo {
  name: string;
  vram_total_gb: number | null;
  vram_free_gb: number | null;
  driver_version: string | null;
  cuda_available: boolean;
  backend: string;
}

export interface MlDiagnosticsStatus {
  stage: number;
  device: string;
  torch_available: boolean;
  torch_version: string | null;
  ready: boolean;
  note: string;
}

export interface HardwareTelemetry {
  os_name: string;
  cpu_model: string;
  physical_cores: number | null;
  logical_cores: number;
  ram_total_gb: number;
  ram_used_gb: number;
  ram_free_gb: number;
  ram_percent: number;
  process_rss_mb?: number | null;
  gpus: GpuInfo[];
  torch_version: string | null;
  cuda_available: boolean;
  recommended_llm_slot: string;
  max_active_llm_slots: number;
  ml_device_policy: string;
  ml_status?: MlDiagnosticsStatus;
}

export interface MarketStats {
  market_dir?: string;
  rows_1d?: number;
  rows_1h?: number;
  rows_1m?: number;
  total_rows?: number;
  unique_tickers?: number;
  size_bytes_1d?: number;
  size_bytes_1h?: number;
  size_bytes_1m?: number;
  total_size_bytes?: number;
  latest_ts_1d?: string | null;
  latest_ts_1h?: string | null;
  latest_ts_1m?: string | null;
  latest_ts?: string | null;
  row_counts?: Record<string, number>;
  [key: string]: unknown;
}

export interface HealthResponse {
  status: string;
  app?: string;
  version: string;
  broker_mode: BrokerMode;
  trading_halted: boolean;
  auth_required: boolean;
  market_stats?: MarketStats;
}

export interface RiskStatus {
  trading_halted: boolean;
  reason?: string | null;
  updated_at?: string | null;
  cancelled_orders_count?: number;
  notice?: string | null;
  max_position_pct?: string | null;
  max_daily_loss_rub?: string | null;
}

export interface WsMarketSnapshot {
  type: "snapshot" | "tick";
  ticker?: string;
  quotes?: Quote[];
  orderbook?: Orderbook | null;
  tape?: TapePrint[];
  microstructure?: MicrostructureSnapshot | null;
  order_update?: OrderUpdateEvent | null;
  order_updates?: OrderUpdateEvent[];
  bot_signals?: BotLiveSignal[];
  alert_events?: AlertEventView[];
  news_shock_events?: NewsShockEvent[];
  portfolio_summary?: PortfolioSummary | null;
  trading_halted?: boolean;
  reconciliation_status?: ReconciliationStatus | null;
  source?: string;
  feed_status?:
    | "moex_live"
    | "market_closed"
    | "simulator"
    | "tinvest_live"
    | "tinvest_sandbox"
    | "broker_degraded"
    | "STALE";
  server_ts_ms?: number;
  quote_age_sec?: number | null;
  is_stale?: boolean;
  broker_error?: string | null;
  simulator_enabled?: boolean;
  session_is_open?: boolean;
  ts?: string;
}

export interface WsErrorMessage {
  type: "error";
  detail?: string;
  message?: string;
}

export interface WsPongMessage {
  type: "pong";
  client_ts_ms?: number;
  server_ts_ms?: number;
  server_ts?: string;
}

export interface WsTransactionEventMessage {
  type: "transaction_event";
  data: import("./orders").BrokerTransactionView;
}

export interface WsNotificationEventMessage {
  type: "notification_event";
  data: import("../lib/notificationsInboxApi").NotificationInboxItem;
}

export type WsMessage =
  | WsMarketSnapshot
  | WsErrorMessage
  | WsPongMessage
  | WsNotificationMessage
  | WsTransactionEventMessage
  | WsNotificationEventMessage;

/* ============================================================================
 * Stage 2 — RiskEngine, Order Diff, Trades Journal
 * ========================================================================== */

export interface MarketRefreshResponse {
  updated_tickers: string[];
  new_bars_1d: number;
  new_bars_1h: number;
  new_bars_1m?: number;
  last_bar_ts: string | null;
  errors: Record<string, string>;
}

export interface ReindexStatus {
  running: boolean;
  status: string;
  progress_pct?: number;
  epoch?: number;
  total_epochs?: number;
  message?: string | null;
  error?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  [key: string]: unknown;
}


export interface ScreenerPluginSignal {
  value: string;
  tone: "neutral" | "positive" | "negative" | "warning" | "info" | string;
  plugin_id: string;
}

/** Five Obsidian semantic tones emitted by the backend screener format rules. */
export type ScreenerTone = "positive" | "negative" | "warning" | "accent" | "neutral";

export interface ScreenerRow {
  ticker: string;
  name: string;
  asset_class: "stock" | "futures" | "bond" | string;
  board: string;
  last_price: string | null;
  change_pct: string | null;
  turnover_rub: string | null;
  spread_bps: string | null;
  rvol: string | null;
  vwap_dist_pct: string | null;
  regime: string | null;
  active_news_shock: boolean;
  ytm_pct: string | null;
  price_limit_up?: string | null;
  price_limit_down?: string | null;
  open_interest?: number | null;
  open_interest_delta?: number | null;
  trading_status?: string | null;
  is_discrete_auction?: boolean | null;
  dlong?: string | null;
  dshort?: string | null;
  plugin_signals: Record<string, ScreenerPluginSignal>;
  /** Server-resolved conditional formatting row tone (lower priority wins). */
  row_tone?: ScreenerTone | null;
  /** Server-resolved per-column tones keyed by allowlisted screener field name. */
  cell_tones?: Record<string, ScreenerTone>;
}

/** Saved screener formula filter preset (`/api/v1/quik/screener/filters`). */
export interface ScreenerFilterPreset {
  id: string;
  name: string;
  expr: string;
  created_at: string;
  updated_at: string;
}

export interface ScreenerFilterPresetsResponse {
  filters: ScreenerFilterPreset[];
  count: number;
}

export interface ScreenerFilterPresetCreate {
  id?: string | null;
  name: string;
  expr: string;
}

export interface ScreenerFilterPresetUpdate {
  name?: string | null;
  expr?: string | null;
}

/** Read-only formula validation result (`POST /api/v1/quik/screener/filters/validate`). */
export interface ScreenerFilterValidateResponse {
  valid: boolean;
  expr: string;
  fields_used: string[];
  node_count: number;
  max_depth: number;
}

/** Persisted screener conditional formatting rule (`/api/v1/quik/screener/format-rules`). */
export interface ScreenerFormatRule {
  id: string;
  name: string;
  enabled: boolean;
  target_column: string;
  expr: string;
  tone: ScreenerTone;
  priority: number;
  created_at: string;
  updated_at: string;
}

export interface ScreenerFormatRulesResponse {
  rules: ScreenerFormatRule[];
  count: number;
}

export interface ScreenerFormatRuleUpsert {
  id?: string | null;
  name: string;
  enabled: boolean;
  target_column: string;
  expr: string;
  tone: ScreenerTone;
  priority: number;
}

export interface UniverseCounts {
  stocks: number;
  futures: number;
  bonds: number;
}

export interface WideInstrument {
  ticker: string;
  name: string;
  short_name: string;
  asset_class: "stock" | "futures" | "bond" | "index" | string;
  board: string;
  engine: string;
  market: string;
  last_price: string | null;
  prev_close: string | null;
  change_pct: string | null;
  turnover_rub: string | null;
  bid: string | null;
  ask: string | null;
  spread_bps: number | null;
  numtrades: number | null;
  lot_size: number;
  open_interest: number | null;
  open_interest_delta?: number | null;
  price_limit_up?: string | null;
  price_limit_down?: string | null;
  trading_status?: string | null;
  is_discrete_auction?: boolean | null;
  ytm_pct: string | null;
  updated_at: string;
}

export interface MarketSearchResponse {
  items: WideInstrument[];
  count: number;
  universe_counts: UniverseCounts;
}

export interface BootstrapResponse {
  health: HealthResponse | null;
  modules_status: ModulesStatusResponse | null;
  workspaces: WorkspacesListResponse;
  portfolio: PortfolioSummary | null;
  broker_status: BrokerStatus | null;
  risk_status: { trading_halted: boolean; [key: string]: unknown } | null;
  risk_limits: RiskLimits | null;
  session_status: SessionGuardStatus | null;
  feed_status: {
    simulator_enabled: boolean;
    feed_status: string;
    session: MoexSessionCode;
    label_ru: string;
    is_open: boolean;
  } | null;
  hardware: {
    hardware: HardwareTelemetry;
    ml_status: MlDiagnosticsStatus;
  } | null;
  models_status: ModelHubStatus | null;
  tickers_summary: {
    watchlist: Quote[];
    universe_counts: UniverseCounts;
  };
  storage_summary: StorageUsageResponse | null;
  news_badge_count: number;
  active_orders: ActiveOrder[];
  copilot_history: CopilotMessageView[];
  ml_regimes: MarketRegimeView[];
  order_diffs: OrderDiffView[];
  trades: TradeRecordView[];
}

export interface ScreenerResponse {
  rows: ScreenerRow[];
  count: number;
  total_count?: number;
  limit?: number;
  offset?: number;
  universe_counts?: UniverseCounts;
  asset_class: string;
  preset: string;
  sort_by: string;
  sort_dir: string;
  /** Resolved server-side filter formula text (inline or from a preset). */
  filter_expr?: string | null;
}

// Bonds OFZ / VDO
export type BondType = "OFZ" | "CORP" | "FLOATER";
export type CreditTier = "AAA" | "AA" | "A" | "VDO";

export interface BondSnapshot {
  secid: string;
  isin: string;
  name: string;
  short_name: string;
  bond_type: BondType;
  credit_tier: CreditTier;
  board: "TQOB" | "TQCB" | string;
  price_pct: string;
  face_value_rub: string;
  accrued_interest_rub: string;
  dirty_price_rub: string;
  coupon_value_rub: string;
  coupon_rate_pct: string;
  coupon_period_days: number;
  next_coupon_date: string | null;
  maturity_date: string | null;
  years_to_maturity: string;
  ytm_pct: string;
  duration_years: string;
  spread_to_key_rate_bps: number;
  g_curve_ytm_pct?: string | null;
  g_spread_bps?: number | null;
  turnover_rub: string;
  updated_at: string;
}

export interface BondsListResponse {
  bonds: BondSnapshot[];
  count: number;
}

export interface BondRateShock {
  shift_bps: number;
  shift_label: string;
  new_ytm_pct: string;
  new_price_pct: string;
  price_change_pct: string;
  pnl_rub: string;
}

export interface BondCouponEvent {
  payment_date: string;
  coupon_per_bond_rub: string;
  total_coupon_rub: string;
  net_coupon_rub: string;
}

export interface GCurvePoint {
  tenor_years: string;
  ytm_pct: string;
}

export interface GCurveBondPoint {
  secid: string;
  short_name: string;
  bond_type: BondType;
  credit_tier: CreditTier | string;
  duration_years: string;
  ytm_pct: string;
  g_spread_bps: number;
}

export interface GCurveResponse {
  source: "moex_zcyc" | "ofz_fit_fallback" | "static_fallback";
  as_of: string;
  key_rate_pct: string;
  points: GCurvePoint[];
  bonds: GCurveBondPoint[];
}

export interface BondPurchaseCalc {
  secid: string;
  name?: string;
  lots: number;
  face_value_rub?: string;
  price_pct?: string;
  clean_price_rub?: string;
  dirty_price_rub?: string;
  accrued_interest_rub?: string;
  commission_pct: string;
  clean_cost_rub: string;
  accrued_interest_total_rub: string;
  dirty_cost_rub?: string;
  commission_rub: string;
  total_debit_rub: string;
  annual_coupon_rub: string;
  tax_13_rub: string;
  net_annual_coupon_rub: string;
  current_yield_pct: string;
  ytm_pct: string;
  years_to_maturity: string;
  macaulay_duration_years?: string;
  modified_duration_years?: string;
  convexity?: string;
  g_spread_bps?: number | null;
  g_curve_ytm_pct?: string | null;
  rate_shocks?: BondRateShock[];
  upcoming_coupons?: BondCouponEvent[];
}

export interface BondPriceFromYtmResult {
  price_pct: string;
  clean_price_rub: string;
  nkd_rub: string;
  dirty_price_rub: string;
  total_cost_rub: string;
  estimated_fee_rub: string;
}

// Conditional & Linked Orders
