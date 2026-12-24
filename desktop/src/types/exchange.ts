import type { TimeInForce } from "./orders";

export interface MarketTransportStatus {
  simulator_enabled?: boolean;
  feed_status: string;
  session?: "MORNING" | "MAIN" | "CLOSING_AUCTION" | "EVENING" | "WEEKEND" | "CLOSED";
  label_ru?: string;
  is_open?: boolean;
  transport_mode?: "grpc_stream" | "rest_polling" | "paper_sim";
  stream_connected?: boolean;
  stream_reconnects?: number;
  last_fallback_reason?: string | null;
}

export interface ExchangeSpecView {
  ticker: string;
  board: string;
  asset_class: string;
  lot_size: number;
  price_step: string;
  step_price: string;
  point_value: string;
  initial_margin_rub: string | null;
  clearing_windows_msk: Array<[string, string]>;
  price_limit_up: string | null;
  price_limit_down: string | null;
  open_interest: number | null;
  open_interest_delta: number | null;
  trading_status: string | null;
  is_discrete_auction: boolean | null;
  market_data_updated_at: string | null;
  market_data_stale: boolean;
  supported_time_in_force: TimeInForce[];
  dlong: string | null;
  dshort: string | null;
}