/**
 * Stage 18A/18B option contract domain types.
 * Zero financial math in JS/TS: all prices, strikes, Greeks and step values are decimal strings.
 */

export type OptionType = "CALL" | "PUT";

export type OptionSettlementType = "SETTLEMENT" | "DELIVERY";

export interface OptionContractSpec {
  ticker: string;
  underlying: string;
  strike: string;
  expiry_date: string;
  option_type: OptionType;
  settlement_type: OptionSettlementType;
  central_strike: string | null;
  lot: number;
  price_step: string;
  step_price: string;
  board: string;
  currency: string;
}

export interface OptionChainSnapshot {
  underlying: string;
  expiry_date: string;
  spot_price: string | null;
  central_strike: string | null;
  contracts: OptionContractSpec[];
  updated_at: string | null;
}

export interface AssetClassSummary {
  asset_class: string;
  label_ru: string;
  board: string;
  instruments_count: number;
  cached_candles_count: number;
  cache_ready: boolean;
}

export interface AssetClassesResponse {
  total_instruments: number;
  classes: AssetClassSummary[];
}
