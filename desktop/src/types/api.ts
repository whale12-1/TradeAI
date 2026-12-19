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
