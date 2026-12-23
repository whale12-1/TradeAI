import type { BrokerMode } from "./market";

export type DecimalString = string;
export type BrokerAccountType = "BROKER" | "IIS" | "SANDBOX" | "PAPER" | "OTHER";
export type BrokerAccountStatus = "OPEN" | "CLOSED" | "NEW" | "UNKNOWN";
export type BrokerAccountAccess = "FULL_ACCESS" | "READ_ONLY" | "NO_ACCESS" | "UNKNOWN";

export interface BrokerAccount {
  account_id: string;
  name: string;
  account_type: BrokerAccountType;
  status: BrokerAccountStatus;
  access_level: BrokerAccountAccess;
  is_active: boolean;
  opened_at: string | null;
}

export interface MarginLimitsView {
  account_id: string | null;
  mode: BrokerMode;
  as_of: string | null;
  source: "tinvest" | "paper" | "unavailable";
  npr1_rub: DecimalString | null;
  npr2_rub: DecimalString | null;
  uds_pct: DecimalString | null;
  margin_sufficiency_ratio: DecimalString | null;
  margin_status: "NORMAL" | "CAUTION" | "MARGIN_CALL" | "UNAVAILABLE";
  leverage_ratio: DecimalString | null;
  cash_t0_rub: DecimalString | null;
  cash_t1_rub: DecimalString | null;
  free_cash_rub: DecimalString | null;
  blocked_go_rub: DecimalString | null;
  blocked_orders_rub: DecimalString | null;
  variation_margin_rub: DecimalString | null;
  data_issues: string[];
}