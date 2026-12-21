/**
 * Stage 18A/18B option contract domain & API types.
 * Zero financial math in JS/TS: all prices, strikes, Greeks and step values are decimal strings.
 */

export type OptionType = "CALL" | "PUT";

export type OptionSide = "BUY" | "SELL";

export type OptionSettlementType = "SETTLEMENT" | "DELIVERY";

export type OptionPricingModel = "BLACK_76" | "BLACK_SCHOLES";

export type OptionPresetId =
  | "long_call"
  | "long_put"
  | "covered_call"
  | "protective_put"
  | "bull_call_spread"
  | "bear_put_spread"
  | "long_straddle"
  | "short_strangle"
  | "iron_condor"
  | "long_butterfly";

export type OptionIvRegime = "LOW_IV" | "NORMAL" | "ELEVATED" | "PANIC_IV";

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

export interface OptionUnderlyingItem {
  code: string;
  label_ru: string;
  asset_code: string;
  underlying_type: string;
  model: OptionPricingModel;
  contracts_count: number;
  expirations: string[];
  underlying_price: string | null;
}

export interface OptionUnderlyingsResponse {
  source: string;
  source_status: string;
  error_ru: string | null;
  updated_at: string | null;
  underlyings: OptionUnderlyingItem[];
}

export interface OptionChainLegQuote {
  ticker: string;
  option_type: OptionType;
  bid: string | null;
  ask: string | null;
  last: string | null;
  mark_price: string | null;
  settle_price: string | null;
  oi: number;
  volume: number;
  iv_pct: string | null;
  delta: string | null;
  gamma: string | null;
  vega: string | null;
  theta: string | null;
  rho: string | null;
  theoretical_price: string | null;
  im_seller: string | null;
  im_buyer: string | null;
}

export interface OptionChainRow {
  strike: string;
  is_atm: boolean;
  call: OptionChainLegQuote | null;
  put: OptionChainLegQuote | null;
}

export interface OptionSmilePoint {
  strike: string;
  iv_pct: string;
  call_iv_pct: string | null;
  put_iv_pct: string | null;
}

export interface OptionChainResponse {
  underlying: string;
  label_ru: string;
  underlying_asset: string | null;
  model: OptionPricingModel;
  board: string;
  source: string;
  source_status: string;
  error_ru: string | null;
  expiry_date: string | null;
  expirations: string[];
  dte_days: number;
  underlying_price: string | null;
  central_strike: string | null;
  point_value: string;
  atm_iv_pct: string | null;
  skew_25d_pct: string | null;
  put_call_oi_ratio: string | null;
  rows: OptionChainRow[];
  smile: OptionSmilePoint[];
  updated_at: string | null;
}

export interface OptionLeg {
  option_type: OptionType;
  side: OptionSide;
  strike: string;
  expiry_date: string;
  premium: string;
  iv_pct: string;
  quantity: number;
  point_value: string;
  ticker?: string | null;
}

export interface OptionUnderlyingLeg {
  side: OptionSide;
  entry_price: string;
  quantity: number;
  point_value: string;
}

export interface OptionPayoffPoint {
  underlying_price: string;
  expiry_pnl_rub: string;
  t0_pnl_rub: string;
  half_life_pnl_rub: string;
}

export interface OptionStrategyAnalysis {
  underlying_price: string;
  iv_shift_pct: string;
  model: OptionPricingModel;
  nearest_expiry: string | null;
  dte_days: number;
  net_premium_rub: string;
  net_delta: string;
  net_gamma: string;
  net_vega: string;
  net_theta: string;
  net_rho: string;
  max_profit_rub: string | null;
  max_loss_rub: string | null;
  breakevens: string[];
  margin_estimate_rub: string;
  has_uncovered_short: boolean;
  payoff_curve: OptionPayoffPoint[];
}

export interface OptionStrategyPresetCatalogItem {
  id: OptionPresetId;
  name_ru: string;
  category: "directional" | "income" | "volatility" | "hedging";
  description_ru: string;
  risk_profile_ru: string;
}

export interface OptionPresetResponse {
  preset: OptionPresetId;
  underlying: string;
  expiry_date: string | null;
  model: OptionPricingModel;
  underlying_price: string | null;
  legs: OptionLeg[];
  underlying_leg: OptionUnderlyingLeg | null;
  catalog: OptionStrategyPresetCatalogItem[];
}

export interface OptionRiskCheck {
  code: string;
  severity: "OK" | "WARN" | "BLOCK";
  message: string;
}

export interface OptionStrategyRiskPreview {
  verdict: "ALLOW" | "WARN" | "BLOCK";
  checks: OptionRiskCheck[];
  margin_estimate_rub: string;
  max_loss_rub: string | null;
  max_profit_rub: string | null;
  risk_budget_rub: string;
  has_uncovered_short: boolean;
  execution_blocked: boolean;
  note_ru: string;
}

export interface OptionIvSnapshot {
  ts_utc: string;
  underlying: string;
  expiry_date: string;
  dte: number;
  underlying_price: string;
  atm_iv_pct: string;
  skew_25d_pct: string | null;
  put_call_oi_ratio: string | null;
  iv_regime: OptionIvRegime;
}

export interface OptionIvRadarItem {
  underlying: string;
  latest: OptionIvSnapshot | null;
  iv_percentile: string | null;
  iv_regime: OptionIvRegime;
}

export interface OptionIvRadarResponse {
  underlyings: OptionIvRadarItem[];
  snapshots_count: number;
  recent_snapshots: OptionIvSnapshot[];
  last_collected_at: string | null;
  note_ru: string;
}
