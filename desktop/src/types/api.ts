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

export type Timeframe = "1m" | "5m" | "15m" | "1h" | "4h" | "1d";

export type AssetClass = "stock" | "futures" | "index";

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

export type WsMessage = WsMarketSnapshot | WsErrorMessage | WsPongMessage;

/* ============================================================================
 * Stage 2 — RiskEngine, Order Diff, Trades Journal
 * ========================================================================== */

export type OrderSide = "buy" | "sell";
export type OrderType = "MARKET" | "LIMIT";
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

export type ModelHubMode = "fallback" | "local_gguf" | "ollama" | "cloud_byok";
export type ModelCompatibilityCode =
  | "optimal"
  | "heavy"
  | "vision"
  | "cpu_only"
  | "insufficient";

export interface ModelCatalogItem {
  id: string;
  name: string;
  params_b: string;
  quantization: string;
  size_gb: string;
  context_length: number;
  supports_vision: boolean;
  download_url: string;
  sha256: string | null;
  compatibility: ModelCompatibilityCode;
  compatibility_label: string;
  estimated_ram_gb: string;
  recommended_gpu_layers: number;
  note: string;
  installed: boolean;
  installed_model_id: string | null;
}

export interface RegisteredModelView {
  id: string;
  name: string;
  source: string;
  file_path: string | null;
  lora_path: string | null;
  download_url: string | null;
  sha256: string | null;
  size_bytes: number | null;
  params_b: string | null;
  quantization: string | null;
  context_length: number;
  gpu_layers: number;
  supports_vision: boolean;
  is_active: boolean;
  notes: string | null;
  created_at: string;
  updated_at: string;
}

export type DownloadJobStatus =
  | "queued"
  | "downloading"
  | "verifying"
  | "completed"
  | "cancelled"
  | "failed";

export interface DownloadJobView {
  job_id: string;
  name: string;
  url: string;
  target_path: string;
  status: DownloadJobStatus;
  bytes_downloaded: number;
  total_bytes: number | null;
  progress_pct: string;
  speed_mbps: string;
  sha256_expected: string | null;
  sha256_actual: string | null;
  error: string | null;
  model_id: string | null;
}

export interface ModelHubStatus {
  active_mode: ModelHubMode;
  active_model_id: string | null;
  active_model_name: string | null;
  server_running: boolean;
  server_pid: number | null;
  server_url: string | null;
  server_port: number | null;
  llama_server_path: string | null;
  llama_server_found: boolean;
  ollama_url: string;
  ollama_running: boolean;
  ollama_models: string[];
  ollama_model: string | null;
  cloud_base_url: string | null;
  cloud_model: string | null;
  cloud_key_configured: boolean;
  cloud_key_masked: string;
  battery_saver_enabled: boolean;
  ctx_size: number;
  n_gpu_layers: number;
  max_active_slots: number;
  hardware: HardwareTelemetry;
  registered_models: RegisteredModelView[];
  download_jobs: DownloadJobView[];
}

export interface RegisterLocalModelPayload {
  name: string;
  file_path: string;
  lora_path?: string | null;
  context_length?: number;
  gpu_layers?: number;
  supports_vision?: boolean;
  notes?: string | null;
}

export interface StartModelDownloadPayload {
  catalog_id?: string | null;
  name: string;
  url: string;
  sha256?: string | null;
  supports_vision?: boolean;
  params_b?: string | null;
  quantization?: string | null;
  context_length?: number;
  gpu_layers?: number;
}

export interface CloudConfigUpdatePayload {
  enabled?: boolean;
  battery_saver_enabled?: boolean;
  base_url?: string | null;
  model?: string | null;
  api_key?: string | null;
  clear_api_key?: boolean;
  ollama_url?: string | null;
  ollama_model?: string | null;
  llama_server_path?: string | null;
  ctx_size?: number;
  n_gpu_layers?: number;
}

/* ============================================================================
 * Stage 2 — AI Copilot & Snip-to-Copilot
 * ========================================================================== */

export interface AttachmentMeta {
  ticker?: string | null;
  timeframe?: string | null;
  visible_range?: string | null;
  source?: "chart" | "screen_snip";
  has_screenshot?: boolean;
  mime_type?: string | null;
  width?: number | null;
  height?: number | null;
}

export interface ToolTraceEntry {
  tool: string;
  label: string;
  status: "ok" | "error" | "blocked";
  args: Record<string, unknown>;
  summary: string;
}

export interface CopilotMessageView {
  id: string;
  role: "user" | "assistant" | "system";
  content: string;
  mentions: string[];
  tool_trace: ToolTraceEntry[];
  order_diff: OrderDiffView | null;
  attachment_meta: AttachmentMeta | null;
  chart_annotations?: ChartAnnotation[];
  ml_summary?: Record<string, unknown> | null;
  backtest_summary?: BacktestResult | null;
  provider: string | null;
  created_at: string;
}

export interface CopilotChatRequest {
  message: string;
  active_ticker: string;
  timeframe: Timeframe;
  mentions?: string[];
  screenshot_base64?: string | null;
  attachment_meta?: AttachmentMeta | null;
  chart_context?: ChartContext | null;
}

export interface CopilotChatResponse {
  user_message: CopilotMessageView;
  assistant_message: CopilotMessageView;
}

export interface ScreenCaptureResult {
  supported: boolean;
  data_base64: string | null;
  mime_type: string;
  width: number;
  height: number;
  byte_size: number;
  message: string;
}

/* ============================================================================
 * Stage 3 — PyTorch ML Diagnostics, Backtest Lab & Bidirectional Chart-Copilot
 * ========================================================================== */

export type RegimeId =
  | "calm_trend_up"
  | "calm_trend_down"
  | "choppy_range"
  | "high_vol_stress";

export interface MarketRegimeView {
  ticker: string;
  regime: RegimeId;
  label_ru: string;
  confidence_pct: number;
  changed_at: string;
  strategy_hint_ru: string;
  atr_pct: number;
  trend_slope_pct: number;
  volatility_pct: number;
}

export interface AnalogueHorizonStats {
  horizon_days: number;
  sample_count: number;
  positive_pct: number;
  p10_pct: number;
  p50_pct: number;
  p90_pct: number;
  median_mae_pct: number;
}

export interface AnalogueMatchView {
  ticker: string;
  date: string;
  similarity_pct: number;
  outcome_5d_pct: number | null;
  outcome_10d_pct: number | null;
  outcome_20d_pct: number | null;
  max_drawdown_10d_pct: number | null;
  preview_series: number[];
  match_index: number;
}

export interface AnaloguesReportView {
  ticker: string;
  query_start_date: string;
  query_end_date: string;
  mode: "cnn_embedding" | "feature_fallback";
  total_candidates: number;
  top_k: number;
  horizons: AnalogueHorizonStats[];
  matches: AnalogueMatchView[];
  summary_ru: string;
}

export interface StopNoiseView {
  ticker: string;
  entry_price: string;
  stop_loss: string;
  side: OrderSide;
  atr_14: string;
  atr_14_pct: number;
  stop_distance_atr: number;
  noise_hit_prob_pct: number;
  noise_hit_prob_1d_pct: number;
  noise_hit_prob_3d_pct: number;
  noise_hit_prob_5d_pct: number;
  safe_stop_price: string;
  noise_band_low: string;
  noise_band_high: string;
  in_noise_zone: boolean;
  comment_ru: string;
}

export interface SectorConcentrationItem {
  sector: string;
  tickers: string[];
  weight_pct: number;
}

export interface PortfolioDiagnosticsView {
  tickers: string[];
  window_days: number;
  matrix: number[][];
  avg_correlation: number;
  diversification_warning: boolean;
  warning_text_ru: string | null;
  sector_concentration: SectorConcentrationItem[];
}

export interface TickerDiagnosticsResponse {
  ticker: string;
  regime: MarketRegimeView | null;
  analogues: AnaloguesReportView | null;
  stop_noise: StopNoiseView | null;
  ml_status_mode: "cnn_embedding" | "feature_fallback";
  disclaimer_ru: string;
}

export type BacktestStrategyId =
  | "ema_cross"
  | "rsi_pullback"
  | "volume_breakout"
  | "bollinger_mean_reversion"
  | "vwap_reversion"
  | "orb_breakout"
  | "rvol_momentum";

export interface BacktestStrategyMeta {
  id: BacktestStrategyId;
  name: string;
  description_ru: string;
  default_params: Record<string, unknown>;
}

export interface BacktestRequest {
  ticker: string;
  strategy: BacktestStrategyId;
  period_years?: number;
  timeframe?: Timeframe;
  eod_flat?: boolean;
  initial_capital_rub?: string;
  stop_loss_pct?: string | null;
  take_profit_pct?: string | null;
  commission_rate_pct?: string;
  slippage_pct?: string;
  risk_free_rate_pct?: string;
  skip_high_vol_stress?: boolean;
  params?: Record<string, unknown>;
}

export interface BacktestTrade {
  entry_date: string;
  exit_date: string;
  entry_price: string;
  exit_price: string;
  lots: number;
  quantity: number;
  exit_reason: "signal" | "stop_loss" | "take_profit" | "end_of_period" | "eod_flat";
  pnl_rub: string;
  pnl_pct: string;
  commission_rub: string;
}

export interface BacktestEquityPoint {
  date: string;
  equity_rub: string;
  buy_and_hold_rub: string;
  drawdown_pct: string;
}

export interface BacktestResult {
  ticker: string;
  strategy: BacktestStrategyId;
  strategy_name: string;
  period_years: number;
  start_date: string;
  end_date: string;
  bars_count: number;
  skip_high_vol_stress: boolean;
  stress_bars_skipped: number;
  initial_capital_rub: string;
  final_equity_rub: string;
  total_return_pct: string;
  cagr_pct: string | null;
  buy_and_hold_pct: string;
  alpha_vs_bh_pct: string;
  risk_free_benchmark_pct: string;
  max_drawdown_pct: string;
  sharpe_ratio: string | null;
  win_rate_pct: string | null;
  profit_factor: string | null;
  trades_count: number;
  total_commission_rub?: string;
  eod_flat_exits?: number;
  timeframe?: Timeframe | string;
  eod_flat?: boolean;
  equity_curve: BacktestEquityPoint[];
  trades: BacktestTrade[];
  ml_filter_note_ru: string | null;
}

export interface ChartVisibleRange {
  from: string;
  to: string;
}

export interface ChartSelection {
  from: string;
  to: string;
  bars_count: number;
  high?: string | null;
  low?: string | null;
  change_pct?: string | null;
}

export interface UserChartLevel {
  id: string;
  price: string;
  label: string;
  kind: "support" | "resistance" | "custom";
}

export interface ChartContext {
  ticker: string;
  timeframe: Timeframe;
  visible_range?: ChartVisibleRange | null;
  selection?: ChartSelection | null;
  user_levels: UserChartLevel[];
}

export interface ChartAnnotation {
  price: string;
  label: string;
  kind: "level" | "noise_bound" | "target" | "stop_suggestion";
  color: string;
}

/* ============================================================================
 * Stage 4 — LIMIT Orders, Live Tape, Market Refresh, AI Journal & LoRA Dataset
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

export interface ReviewFactor {
  key: string;
  label: string;
  delta: number;
  status: "ok" | "warn" | "bad" | "info";
  detail: string;
}

export interface JournalTradeView {
  trade_id: number;
  account_id: string;
  ticker: string;
  ticker_name: string;
  side: OrderSide;
  lots: number;
  quantity: number;
  lot_size: number;
  price: string;
  notional_rub: string;
  commission_rub: string;
  executed_at: string;
  order_diff_id: string | null;
  stop_loss: string | null;
  take_profit: string | null;
  risk_pct: string | null;
  risk_rub: string | null;
  risk_reward_ratio: string | null;
  tags: string[];
  note: string;
  ai_review_markdown: string | null;
  discipline_score: number | null;
  journal_updated_at: string | null;
}

export interface JournalEntryUpsertPayload {
  tags: string[];
  note: string;
  order_diff_id?: string | null;
}

export interface JournalAiReviewResponse {
  trade_id: number;
  discipline_score: number;
  ai_review_markdown: string;
  provider: string;
  factors: ReviewFactor[];
  updated_at: string;
}

export interface CopilotFeedbackPayload {
  rating: "good" | "bad";
  corrected_answer?: string | null;
  note?: string | null;
}

export interface CopilotFeedbackView {
  id: number;
  message_id: string;
  rating: "good" | "bad";
  corrected_answer: string | null;
  note: string | null;
  created_at: string;
  updated_at: string;
}

export interface ChatMLSample {
  messages: Array<Record<string, unknown>>;
  tools: Array<Record<string, unknown>>;
  meta: Record<string, unknown>;
}

export interface DatasetStats {
  total: number;
  by_category: Record<string, number>;
}

export interface DatasetPreviewResponse {
  total: number;
  limit: number;
  by_category: Record<string, number>;
  samples: ChatMLSample[];
}

export interface DatasetExportResponse {
  path: string;
  filename: string;
  size_bytes: number;
  sample_count: number;
  by_category: Record<string, number>;
}

/* ============================================================================
 * Stage 5 — Intraday MOEX/FORTS, Overlays, Microstructure & Session Guard
 * ========================================================================== */

export type IntradayPositionState =
  | "above_vwap"
  | "below_vwap"
  | "orb_breakout_up"
  | "orb_breakout_down"
  | "neutral";

export type OrbSignal = "BREAKOUT_UP" | "BREAKOUT_DOWN" | "INSIDE" | "UNKNOWN";

export interface IntradayOverlayPoint {
  ts: string;
  vwap: string | null;
  vwap_upper_1s: string | null;
  vwap_lower_1s: string | null;
  vwap_upper_2s: string | null;
  vwap_lower_2s: string | null;
  rvol: string | null;
  atr_intraday: string | null;
}

export interface IntradayOverlaysResponse {
  ticker: string;
  timeframe: Timeframe;
  session_date: string | null;
  vwap: string | null;
  vwap_upper_1s: string | null;
  vwap_lower_1s: string | null;
  orh: string | null;
  orl: string | null;
  rvol: string | null;
  atr_intraday: string | null;
  position_state: IntradayPositionState;
  points: IntradayOverlayPoint[];
}

export interface IntradayScannerRow {
  ticker: string;
  name: string;
  asset_class: AssetClass;
  board: string;
  last_price: string | null;
  change_pct: string | null;
  turnover_rub?: string | null;
  vwap: string | null;
  vwap_deviation_pct: string | null;
  orh: string | null;
  orl: string | null;
  rvol: string | null;
  atr_intraday: string | null;
  position_state: IntradayPositionState;
  in_play_score: string;
  orb_signal: OrbSignal;
}

export interface OrderbookWall {
  side: "BID" | "ASK";
  price: string;
  lots: number;
  notional_rub: string;
  multiple_of_median: string;
  distance_bps: string;
}

export interface MicrostructureSnapshot {
  ticker: string;
  spread_bps: string | null;
  imbalance_ratio: string | null;
  bid_volume: number;
  ask_volume: number;
  tape_buy_pressure_pct: string | null;
  tape_prints_per_min: string | null;
  cvd_lots?: number;
  cvd_rub?: string;
  median_level_volume: string | null;
  wall_threshold_multiple: string;
  walls: OrderbookWall[];
  updated_at: string;
}

export type MoexSessionCode =
  | "MORNING"
  | "MAIN"
  | "CLOSING_AUCTION"
  | "EVENING"
  | "WEEKEND"
  | "CLOSED";

export interface SessionGuardStatus {
  session: MoexSessionCode;
  label_ru: string;
  is_thin: boolean;
  is_open: boolean;
  minutes_to_close: number | null;
  msk_time_iso: string;
  overnight_cash_hint: string | null;
  trades_today: number;
  max_trades_per_day: number;
  cooldown_active: boolean;
  cooldown_until_utc: string | null;
  cooldown_remaining_seconds: number;
  consecutive_losses: number;
  cooldown_losses_trigger: number;
  cooldown_minutes: number;
}

export interface CooldownResetResponse {
  status: string;
  audit_message: string;
  session_status: SessionGuardStatus;
}

/* ============================================================================
 * Stage 6 — Cursor Zone AI, Honest Closed-Market Feed & Account X-Ray / Meta-ML
 * ========================================================================== */

export type FeedStatusCode =
  | "moex_live"
  | "market_closed"
  | "simulator"
  | "tinvest_live"
  | "tinvest_sandbox";

export interface FeedStatusResponse {
  simulator_enabled: boolean;
  feed_status: FeedStatusCode | string;
  session: MoexSessionCode;
  label_ru: string;
  is_open: boolean;
}

export interface ZoneAnalysisRequest {
  timeframe: Timeframe;
  from_ts?: string | null;
  to_ts?: string | null;
}

export type ZonePatternType =
  | "downtrend"
  | "impulse_up"
  | "consolidation"
  | "dip_buy"
  | "distribution"
  | "sharp_gap";

export interface ZoneAnnotation {
  price: string;
  label: string;
  kind: "level" | "poc" | "support" | "resistance";
  color: string;
}

export interface ZoneVolumeBin {
  price_low: string;
  price_high: string;
  price_mid: string;
  volume: string;
  share_pct: string;
  is_poc?: string;
}

export interface ZoneAnalysisResponse {
  ticker: string;
  timeframe: Timeframe;
  from_ts: string | null;
  to_ts: string | null;
  bars_count: number;
  duration_label_ru: string;
  open: string | null;
  close: string | null;
  change_rub: string | null;
  change_pct: string | null;
  high: string | null;
  low: string | null;
  range_pct: string | null;
  close_position_pct: string | null;
  pattern_type: ZonePatternType;
  pattern_label_ru: string;
  pattern_facts: string[];
  total_volume: string;
  avg_volume: string;
  baseline_volume: string | null;
  vol_ratio: string | null;
  volume_poc_price: string | null;
  volume_trend: "rising" | "fading" | "flat";
  volume_trend_label_ru: string;
  volume_bins: ZoneVolumeBin[];
  support_level: string | null;
  resistance_level: string | null;
  ema20: string | null;
  ema50: string | null;
  ema_context_ru: string;
  vwap: string | null;
  vwap_dist_pct: string | null;
  rsi14_start: string | null;
  rsi14_end: string | null;
  atr14: string | null;
  move_in_atr: string | null;
  chart_annotations: ZoneAnnotation[];
  cnn_analogues_summary: string | null;
  related_news?: NewsItemView[];
}

export interface PersonalMetaFactor {
  key: string;
  label: string;
  contribution_pp: number;
}

export interface PersonalMetaPrediction {
  win_prob_pct: number;
  verdict: "STRONG" | "NEUTRAL" | "WEAK";
  engine: string;
  top_factors: PersonalMetaFactor[];
}

export interface XraySegmentRow {
  key: string;
  label_ru: string;
  trades_count: number;
  win_count: number;
  win_rate_pct: string;
  profit_factor: string;
  gross_pnl_rub: string;
  commission_rub: string;
  net_pnl_rub: string;
  avg_pnl_rub: string;
}

export interface XrayLeak {
  id: string;
  title_ru: string;
  description_ru: string;
  segment_type: string;
  segment_key: string;
  trades_count: number;
  win_rate_pct: string;
  net_pnl_rub: string;
  commission_rub: string;
}

export interface XrayEquityPoint {
  idx: number;
  ts: string;
  actual_equity_rub: string;
  filtered_equity_rub: string;
}

export interface XrayWhatIf {
  actual_net_pnl_rub: string;
  filtered_net_pnl_rub: string;
  saved_rub: string;
  excluded_trades_count: number;
  excluded_leak_ids: string[];
  equity_curve: XrayEquityPoint[];
}

export interface XrayModelStatus {
  status: "trained" | "not_trained" | "not_enough_trades" | string;
  is_trained: boolean;
  engine: string;
  min_trades: number;
  trades_count: number;
  train_count: number;
  val_count: number;
  train_time_ms: number | null;
  val_auc: number | null;
  val_accuracy: number | null;
  val_precision_top_bucket: number | null;
  val_pnl_baseline_rub: string;
  val_pnl_filtered_rub: string;
  val_pnl_saved_rub: string;
  model_path: string | null;
  trained_at: string | null;
  message?: string;
}

export interface XraySummaryResponse {
  total_trades: number;
  win_count: number;
  loss_count: number;
  win_rate_pct: string;
  profit_factor: string;
  gross_pnl_rub: string;
  total_commission_rub: string;
  actual_net_pnl_rub: string;
  avg_win_rub: string;
  avg_loss_rub: string;
  avg_hold_minutes: number;
  by_session: XraySegmentRow[];
  by_hour: XraySegmentRow[];
  by_ticker: XraySegmentRow[];
  by_hold_bucket: XraySegmentRow[];
  by_tilt_reentry: XraySegmentRow[];
  leaks: XrayLeak[];
  what_if: XrayWhatIf;
  has_trades: boolean;
  source_counts: {
    demo: number;
    paper: number;
    tinvest: number;
    [key: string]: number;
  };
  model_status: XrayModelStatus;
  train_result?: Record<string, unknown>;
}

/* ============================================================================
 * Stage 7 — News Radar + Black-Box Recorder (Event-Study)
 * ========================================================================== */

export type NewsSourceType =
  | "moex_iss"
  | "cbr_rss"
  | "edisclosure_rss"
  | "rss"
  | "telegram_web";

export type NewsShockLevel = "HIGH" | "MEDIUM" | "LOW";
export type NewsSentiment = "POSITIVE" | "NEGATIVE" | "NEUTRAL";
export type NewsCategory =
  | "DIVIDENDS"
  | "EARNINGS"
  | "CBR_MACRO"
  | "SANCTIONS_REG"
  | "CORPORATE"
  | "MARKET"
  | string;

export interface NewsSourceRef {
  source: string;
  url: string;
  ts_published: string;
}

export interface NewsSourceView {
  id: string;
  name: string;
  source_type: NewsSourceType | string;
  url: string;
  enabled: boolean;
  is_builtin: boolean;
  last_fetched_at: string | null;
  last_error: string | null;
  items_count: number;
  created_at: string;
}

export interface NewsItemView {
  id: string;
  title: string;
  summary: string;
  url: string;
  primary_source: string;
  sources_list: NewsSourceRef[];
  repost_count: number;
  tickers: string[];
  category: NewsCategory;
  sentiment: NewsSentiment;
  impact_score: number;
  shock_level: NewsShockLevel;
  trigger_phrases: string[];
  classified_by: string;
  ts_published_utc: string;
  ts_received_utc: string;
  price_t0?: string | null;
  ret_5m_pct?: string | null;
  ret_15m_pct?: string | null;
  ret_60m_pct?: string | null;
  vol_spike_15m?: string | null;
  labeled_status?: "PENDING" | "LABELED" | string | null;
}

export interface ActiveNewsShock {
  id: string;
  title: string;
  sentiment: NewsSentiment | string;
  impact_score: number;
  shock_level?: NewsShockLevel | string;
  minutes_ago: number;
  category: NewsCategory;
  tickers?: string[];
  primary_source?: string;
  url?: string;
  ts_published_utc?: string;
}

export interface NewsChartMarker {
  id: string;
  ts: string;
  time_unix: number;
  title: string;
  category: NewsCategory;
  sentiment: NewsSentiment;
  impact_score: number;
  shock_level: NewsShockLevel;
  repost_count: number;
  primary_source: string;
  tickers: string[];
  url: string;
  ret_5m_pct?: string | null;
  ret_15m_pct?: string | null;
}

export interface NewsListResponse {
  items: NewsItemView[];
  count: number;
}

export interface NewsChartMarkersResponse {
  ticker: string;
  markers: NewsChartMarker[];
  count: number;
}

export interface NewsSourcesResponse {
  sources: NewsSourceView[];
  count: number;
}

export interface AddNewsSourcePayload {
  name: string;
  source_type: NewsSourceType | string;
  url: string;
  enabled?: boolean;
}

export interface NewsRefreshResponse {
  fetched?: number;
  inserted?: number;
  deduplicated?: number;
  errors?: Array<{ source?: string; error?: string; [key: string]: unknown }>;
  recorded?: number;
  labeling?: RecorderLabelResult | null;
  [key: string]: unknown;
}

export interface NewsSeedDemoResponse {
  inserted?: number;
  deduplicated?: number;
  recorded?: number;
  items_count?: number;
  labeling?: RecorderLabelResult | null;
  stats?: RecorderStatusResponse | null;
  [key: string]: unknown;
}

export interface RecorderCategorySummary {
  category: NewsCategory;
  count: number;
  labeled_count: number;
  avg_ret_5m_pct: string | null;
  avg_ret_15m_pct: string | null;
  avg_ret_60m_pct: string | null;
}

export interface RecorderLabelResult {
  checked: number;
  labeled: number;
  still_pending: number;
}

export interface RecorderStatusResponse {
  enabled: boolean;
  market_snapshots_count: number;
  news_events_count: number;
  labeled_count: number;
  pending_count: number;
  disk_bytes: number;
  disk_kb: number;
  disk_mb: number;
  max_days: number;
  max_mb: number;
  ml_ready: boolean;
  ml_readiness_note_ru: string;
  category_summary: RecorderCategorySummary[];
  last_snapshot_at: string | null;
  last_labeled_at: string | null;
}

export interface RecorderLabelNowResponse extends RecorderLabelResult {
  result: RecorderLabelResult;
  stats: RecorderStatusResponse;
}

// ============================================================================
// Stage 8: Modular Architecture, Profiles, Storage, Workspaces, QUIK, Python SDK
// ============================================================================

export type ModuleCategory = "trading" | "data" | "analytics" | "quik" | "automation";

export type ModuleId =
  | "intraday_micro"
  | "market_table"
  | "bonds_yield"
  | "conditional_orders"
  | "news_blackbox"
  | "ml_xray"
  | "python_sdk";

export interface ModuleItemStatus {
  id: ModuleId | string;
  name_ru: string;
  description_ru: string;
  category: ModuleCategory;
  default_enabled: boolean;
  enabled: boolean;
  copilot_tools: string[];
  copilot_tools_count: number;
  ui_slots: string[];
  storage_paths: string[];
  retention_days: number;
  storage_bytes?: number;
  storage_formatted?: string;
}

export interface ProfilePreset {
  id: string;
  name_ru: string;
  description_ru: string;
  enabled_modules: string[];
  disk_level: string;
  copilot_tools_count?: number;
}

export interface BrokerAdapterInfo {
  id: string;
  name_ru: string;
  status: "active" | "configurable" | "roadmap" | string;
  description_ru: string;
}

export interface ModulesStatusResponse {
  modules: ModuleItemStatus[];
  profiles: ProfilePreset[];
  active_profile: string | null;
  presets?: TerminalPreset[];
  active_preset?: TerminalPresetId | null;
  copilot_enabled?: boolean;
  bar_replay_enabled?: boolean;
  broker_adapters: BrokerAdapterInfo[];
  core_copilot_tools: string[];
  active_copilot_tools: string[];
  active_copilot_tools_count: number;
  total_copilot_tools_count: number;
  total_storage_bytes: number;
  total_storage_formatted: string;
  toggled?: {
    id: string;
    name_ru: string;
    enabled: boolean;
    active_profile: string | null;
    retention_days: number;
  };
}

export interface StorageModuleUsage {
  module_id: string;
  name_ru: string;
  paths: string[];
  bytes: number;
  formatted: string;
  files_count: number;
  retention_days: number;
  enabled: boolean;
}

export interface StorageUsageResponse {
  data_dir: string;
  modules: StorageModuleUsage[];
  total_bytes: number;
  total_formatted: string;
  total_files_count: number;
}

export interface StoragePurgeResponse {
  module_id: string;
  freed_bytes: number;
  freed_formatted: string;
  removed_files: number;
  paths: string[];
}

export interface RetentionUpdateResponse {
  module_id: string;
  retention_days: number;
  updated_at: string;
}

export type WorkspaceViewType = "trading" | "quik_table" | "bonds" | "analytics" | "autopilot" | string;

export interface WorkspaceLayout {
  sidebar_open?: boolean;
  copilot_open?: boolean;
  bottom_open?: boolean;
  bottom_tab?: string;
  active_ticker?: string;
  columns?: string[];
  [key: string]: unknown;
}

export interface UserWorkspace {
  id: string;
  name: string;
  description: string;
  view_type: WorkspaceViewType;
  layout: WorkspaceLayout;
  is_default: boolean;
  sort_order: number;
  created_at: string;
  updated_at: string;
}

export interface WorkspacesListResponse {
  workspaces: UserWorkspace[];
}

export interface CreateWorkspacePayload {
  name: string;
  description?: string;
  view_type?: WorkspaceViewType;
  layout?: WorkspaceLayout;
}

export interface UpdateWorkspacePayload {
  name?: string;
  description?: string;
  view_type?: WorkspaceViewType;
  layout?: WorkspaceLayout;
  sort_order?: number;
}

// QUIK Screener
export interface ScreenerPluginSignal {
  value: string;
  tone: "neutral" | "positive" | "negative" | "warning" | "info" | string;
  plugin_id: string;
}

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
  plugin_signals: Record<string, ScreenerPluginSignal>;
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
  turnover_rub: string;
  updated_at: string;
}

export interface BondsListResponse {
  bonds: BondSnapshot[];
  count: number;
}

export interface BondPurchaseCalc {
  secid: string;
  lots: number;
  commission_pct: string;
  clean_cost_rub: string;
  accrued_interest_total_rub: string;
  commission_rub: string;
  total_debit_rub: string;
  annual_coupon_rub: string;
  tax_13_rub: string;
  net_annual_coupon_rub: string;
  current_yield_pct: string;
  ytm_pct: string;
  years_to_maturity: string;
}

// Conditional & Linked Orders
export type ExecutionVenue = "LOCAL_TERMINAL" | "BROKER_SERVER";
export type ConditionalOrderType =
  | "STOP_LIMIT"
  | "STOP_LOSS"
  | "TAKE_PROFIT"
  | "OCO"
  | "TRAILING_STOP";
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
  created_at: string;
  updated_at: string;
}

export interface ConditionalOrdersListResponse {
  orders: ConditionalOrderView[];
  count: number;
}

export interface ConditionalOrderDraftPayload {
  ticker: string;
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

export interface ConditionalOrderMutationResponse {
  order: ConditionalOrderView;
  orders: ConditionalOrderView[];
  oco_group_id?: string | null;
  count: number;
}

// Python Extensions SDK
export interface PluginOverlay {
  plugin_id: string;
  ticker: string;
  label: string;
  price: string;
  color: string;
  style: "solid" | "dashed" | "dotted" | string;
}

export interface PluginBadge {
  plugin_id: string;
  ticker: string;
  column: string;
  value: string;
  tone: "neutral" | "positive" | "negative" | "warning" | "info" | string;
}

export interface PluginDraftProposal {
  ticker: string;
  side: string;
  quantity_lots: number;
  entry_price: string | null;
  stop_loss: string | null;
  take_profit: string | null;
  thesis: string;
  status: string;
  order_diff_id?: string | null;
}

export interface PluginRunResult {
  plugin_id: string;
  status: "OK" | "ERROR" | "TIMEOUT" | "BLOCKED" | string;
  elapsed_ms: number;
  logs: string[];
  overlays: PluginOverlay[];
  badges: PluginBadge[];
  draft_proposals: PluginDraftProposal[];
  error: string | null;
  ran_at: string;
}

export interface PluginSummary {
  id: string;
  filename: string;
  name: string;
  version: string;
  author: string;
  description: string;
  target_assets: string[];
  permissions: string[];
  enabled: boolean;
  ast_valid: boolean;
  validation_errors: string[];
  last_result: PluginRunResult | null;
}

export interface PluginsListResponse {
  plugins: PluginSummary[];
  count: number;
  screener_badges: Record<string, Record<string, ScreenerPluginSignal>>;
}

export interface PluginSourceResponse {
  id: string;
  filename: string;
  source: string;
  ast_valid: boolean;
  validation_errors: string[];
}

export interface PluginSourceUpdateResponse {
  id: string;
  filename: string;
  ast_valid: boolean;
  validation_errors: string[];
  plugin: PluginSummary;
}

export interface PluginOverlaysResponse {
  ticker: string;
  overlays: PluginOverlay[];
  count: number;
}

// ---------------------------------------------------------------------------
// Stage 10: trading bots tournament, replay, and analytics
// ---------------------------------------------------------------------------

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

export interface RiskSizeRequest {
  ticker: string;
  side: OrderSide;
  entry_price: string;
  stop_loss: string;
  take_profit?: string | null;
  risk_rub?: string | null;
  risk_pct?: string | null;
}

export interface RiskSizeResponse {
  ticker: string;
  side: OrderSide;
  entry_price: string;
  stop_loss: string;
  take_profit: string | null;
  lots: number;
  quantity: number;
  lot_size: number;
  point_value: string;
  notional_rub: string;
  risk_rub: string;
  risk_pct: string | null;
  potential_profit_rub: string | null;
  rr_ratio: string | null;
  open_risk_rub: string;
  open_risk_pct: string;
  portfolio_heat_pct: string;
  warnings: string[];
  checks: RiskCheckItem[];
  verdict: RiskCheckSeverity;
}

export type AlertRuleType = "price_above" | "price_below" | "vwap_cross" | "rvol_above";
export type AlertTriggerMode = "one_shot" | "repeatable";
export type AlertStatus = "ACTIVE" | "TRIGGERED" | "DISABLED";

export interface AlertCreatePayload {
  ticker: string;
  rule_type: AlertRuleType;
  threshold?: string | null;
  mode?: AlertTriggerMode;
  cooldown_sec?: number;
  note?: string | null;
}

export interface AlertUpdatePayload {
  threshold?: string | null;
  mode?: AlertTriggerMode;
  status?: AlertStatus;
  cooldown_sec?: number;
  note?: string | null;
}

export interface AlertView {
  id: string;
  ticker: string;
  rule_type: AlertRuleType;
  threshold: string | null;
  mode: AlertTriggerMode;
  status: AlertStatus;
  cooldown_sec: number;
  note: string | null;
  trigger_count: number;
  last_triggered_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface AlertEventView {
  id: string;
  alert_id: string;
  ticker: string;
  rule_type: AlertRuleType;
  threshold: string | null;
  trigger_value: string;
  message: string;
  triggered_at: string;
}

/* ============================================================================
 * Stage 13B — Color Linking & Risk Audit Export
 * ========================================================================== */

export type LinkGroup = "none" | "blue" | "green" | "amber";

export interface RiskAuditEventView {
  id: number;
  event_type: string;
  reason: string;
  previous_value: string | null;
  created_at: string;
}

export interface RiskAuditResponse {
  items: RiskAuditEventView[];
  count: number;
}

/* ============================================================================
 * Stage 15A — Terminal Presets & Isolated Bar Replay Simulator
 * ========================================================================== */

export type TerminalPresetId = "pure_terminal" | "ai_pilot" | "full_algo";

export interface TerminalPreset {
  id: TerminalPresetId;
  name_ru: string;
  short_label_ru: string;
  description_ru: string;
  enabled_modules: string[];
  copilot_enabled: boolean;
  bar_replay_enabled: boolean;
  active: boolean;
}

export interface ReplayCreatePayload {
  ticker: string;
  timeframe: Timeframe;
  start_date?: string | null;
  end_date?: string | null;
  initial_capital_rub?: string;
  warmup_bars?: number;
  slippage_bps?: string;
}

export interface ReplayOrderPayload {
  side: OrderSide;
  order_type: OrderType;
  lots: number;
  limit_price?: string | null;
  stop_loss?: string | null;
  take_profit?: string | null;
}

export interface ReplayConditionalOrder {
  id: string;
  ticker: string;
  side: OrderSide;
  kind: "STOP_LOSS" | "TAKE_PROFIT";
  trigger_price: string;
  lots: number;
  status: "ACTIVE" | "FILLED" | "CANCELLED";
  oco_group_id: string | null;
  created_at: string;
  filled_at: string | null;
}

export interface ReplayEquityPoint {
  ts: string;
  equity_rub: string;
  drawdown_pct: string;
}

export interface ReplaySessionState {
  session_id: string;
  ticker: string;
  timeframe: Timeframe;
  status: "ACTIVE" | "FINISHED";
  cursor_idx: number;
  total_bars: number;
  remaining_bars: number;
  finished: boolean;
  virtual_now_utc: string;
  current_bar: Candle;
  bars: Candle[];
  regime: MarketRegimeView | null;
  portfolio: PortfolioSummary;
  positions: Position[];
  active_orders: ActiveOrder[];
  conditional_orders: ReplayConditionalOrder[];
  trades: TradeRecordView[];
  equity_curve: ReplayEquityPoint[];
  last_events: string[];
}

export interface ReplayOrderResponse {
  order: {
    order_id: string;
    ticker: string;
    side: OrderSide;
    lots: number;
    quantity: number;
    price: string;
    commission_rub: string;
    status: string;
    executed_at: string;
  };
  risk_verdict: RiskCheckSeverity;
  risk_checks: RiskCheckItem[];
  session: ReplaySessionState;
}

export interface ReplayPostTradeItem {
  ticker: string;
  side: "LONG" | "SHORT";
  entry_ts: string;
  exit_ts: string;
  entry_price: string;
  exit_price: string;
  lots: number;
  gross_pnl_rub: string;
  commission_rub: string;
  net_pnl_rub: string;
  planned_sl: string | null;
  planned_tp: string | null;
  mae_r: string | null;
  mfe_r: string | null;
  realized_r: string | null;
  stop_status: "OK" | "VIOLATED" | "NO_STOP";
  stop_violated: boolean;
}

export interface ReplayFinishReport {
  session_id: string;
  ticker: string;
  timeframe: Timeframe;
  bars_replayed: number;
  initial_capital_rub: string;
  final_equity_rub: string;
  gross_pnl_rub: string;
  fees_rub: string;
  net_pnl_rub: string;
  max_dd_rub: string;
  max_dd_pct: string;
  trades_count: number;
  wins_count: number;
  win_rate_pct: string | null;
  avg_mae_r: string | null;
  avg_mfe_r: string | null;
  avg_realized_r: string | null;
  trades: ReplayPostTradeItem[];
  facts: Record<string, unknown>;
  coach_markdown: string;
}

// ---------------------------------------------------------------- Stage 16C Autopilot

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

