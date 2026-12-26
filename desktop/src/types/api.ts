/**
 * TradeCursor API types (Stage 18A modularized).
 * Domain types live in ./market, ./orders, ./autopilot, and ./options and are re-exported
 * here for 100% backwards compatibility.
 */

export * from "./market";
export * from "./orders";
export * from "./autopilot";
export * from "./options";
export * from "./brokerAccount";
export * from "./executionGuard";
export * from "./exchange";
export * from "./notifications";
export * from "./proxySettings";
export type { LinkGroup } from "../lib/windowLinking";

import type {
  AssetClass,
  Candle,
  HardwareTelemetry,
  PortfolioSummary,
  Position,
  ScreenerPluginSignal,
  Timeframe,
} from "./market";
import type {
  ActiveOrder,
  OrderDiffView,
  OrderSide,
  OrderType,
  RiskCheckItem,
  RiskCheckSeverity,
  TradeRecordView,
} from "./orders";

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
  artifacts?: import("./aiOperator").AiActionArtifact[];
  citations?: import("./aiWorkspace").AiCitation[];
  pinnable_widget?: import("./aiWorkspace").AiWidgetSpecV1 | null;
  reasoning_steps?: import("./aiWorkspace").ReasoningStepEvent[];
  active_skill?: string | null;
  trace_id?: string | null;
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
  workspace_context?: {
    workspace: string;
    active_ticker: string;
    summary_line: string;
    selection?: Record<string, string | number | null> | null;
  } | null;
  attached_widgets?: import("./aiWorkspace").AttachedWidgetContext[];
  primary_widgets?: import("./aiWorkspace").AttachedWidgetContext[];
  secondary_widgets?: import("./aiWorkspace").SecondaryWidgetContext[];
  document_ids?: string[];
  global_data_enabled?: boolean;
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
  /** Stage 22-3A/22-3B — master anti-tilt toggle mirrored from `get_session_status`. */
  antitilt_enabled?: boolean;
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

export type WorkspaceViewType =
  | "trading"
  | "quik_table"
  | "bonds"
  | "analytics"
  | "autopilot"
  | "options"
  | string;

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
  layout_version?: number;
  layout:
    | import("../lib/workspaceLayoutApi").ModularWorkspaceLayoutV1
    | WorkspaceLayout
    | Record<string, unknown>
    | null;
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

export type AlertRuleType =
  | "price_above"
  | "price_below"
  | "change_pct_above"
  | "iv_above"
  | "vwap_cross"
  | "rvol_above";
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
  triggered_value?: string | null;
  last_triggered_at: string | null;
  created_at: string;
  updated_at: string;
}

/* ============================================================================
 * Stage 19B — Unified Trade Journal & DOM Pro
 * ========================================================================== */

export type UnifiedJournalSource = "MANUAL" | "AUTOPILOT";

export interface UnifiedJournalTrade {
  id: string;
  trade_id: number | null;
  source: UnifiedJournalSource;
  bot_id: string | null;
  ticker: string;
  ticker_name: string;
  side: OrderSide;
  lots: number;
  entry_price: string;
  exit_price: string | null;
  commission_rub: string;
  slippage_bps: string | null;
  realized_pnl_rub: string | null;
  r_multiple: string | null;
  hold_duration_sec: number | null;
  executed_at: string;
  tags: string[];
  note: string;
}

export interface UnifiedJournalSummary {
  total_trades: number;
  closed_trades: number;
  winrate_pct: string | null;
  profit_factor: string | null;
  realized_pnl_rub: string;
  total_commission_rub: string;
  avg_r_multiple: string | null;
}

export interface UnifiedJournalResponse {
  items: UnifiedJournalTrade[];
  summary: UnifiedJournalSummary;
}

export interface DomBracketPreview {
  ticker: string;
  lots: number;
  entry_price: string;
  stop_loss: string | null;
  take_profit: string | null;
  stop_venue: string;
  atr: string | null;
  risk_rub: string | null;
  reward_rub: string | null;
  rr_ratio: string | null;
}

export interface DomClickResponse {
  executed: boolean;
  stop_venue: string;
  diff?: OrderDiffView;
  blocked_reason?: string;
  detail?: string;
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

