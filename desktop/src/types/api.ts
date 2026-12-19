export type BrokerMode = "paper" | "tinvest_sandbox" | "tinvest_readonly";

export type Timeframe = "1d" | "1h";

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
  trading_halted?: boolean;
  connections?: BrokerConnectionInfo[];
  tinvest: BrokerConnectionInfo | null;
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
  total_rows?: number;
  unique_tickers?: number;
  size_bytes_1d?: number;
  size_bytes_1h?: number;
  total_size_bytes?: number;
  latest_ts_1d?: string | null;
  latest_ts_1h?: string | null;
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
  portfolio_summary?: PortfolioSummary | null;
  trading_halted?: boolean;
  source?: string;
  ts?: string;
}

export interface WsErrorMessage {
  type: "error";
  detail?: string;
  message?: string;
}

export type WsMessage = WsMarketSnapshot | WsErrorMessage;

/* ============================================================================
 * Stage 2 — RiskEngine, Order Diff, Trades Journal
 * ========================================================================== */

export type OrderSide = "buy" | "sell";
export type RiskCheckSeverity = "OK" | "WARN" | "BLOCK";
export type OrderDiffStatus = "DRAFT" | "APPROVED_EXECUTED" | "REJECTED" | "EXPIRED";

export interface RiskLimits {
  trading_halted: boolean;
  reason?: string | null;
  max_risk_per_trade_pct: string;
  max_position_weight_pct: string;
  max_position_pct: string;
  daily_loss_limit_pct: string;
  max_daily_loss_rub: string;
  updated_at?: string | null;
}

export interface RiskLimitsUpdatePayload {
  max_risk_per_trade_pct?: string;
  max_position_weight_pct?: string;
  daily_loss_limit_pct?: string;
  max_daily_loss_rub?: string;
}

export interface RiskCheckItem {
  code: string;
  severity: RiskCheckSeverity;
  message: string;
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
  lots: number;
  quantity: number;
  price: string;
  commission_rub: string;
  status: string;
  executed_at: string;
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
