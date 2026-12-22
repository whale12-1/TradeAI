export type AiAdvisorSource = "deterministic" | "llm";
export type CoachVerdict = "CLEAR" | "CAUTION" | "HIGH_RISK";

export interface DataIssue {
  section: string;
  reason: "unavailable" | "stale" | "insufficient" | "truncated";
}

export interface PreTradeCoachRequest {
  ticker: string;
  side: "buy" | "sell";
  quantity: string;
  entry_price?: string | null;
  stop_price?: string | null;
  take_profit?: string | null;
  workspace?: string | null;
}

export interface PreTradeCoachResponse {
  verdict: CoachVerdict;
  score: number;
  warnings: Array<{ code: string; message: string }>;
  summary: string;
  source: AiAdvisorSource;
  execution_blocked: true;
  as_of: string;
  data_issues: DataIssue[];
}

export interface JournalMetrics {
  closed_trades: number;
  winrate: string | null;
  profit_factor: string | null;
  avg_r: string | null;
  net_pnl_rub: string;
}

export interface Stage19cJournalReviewResponse {
  comparison: { MANUAL: JournalMetrics; AUTOPILOT: JournalMetrics };
  tag_breakdown: Array<{ tag: string; closed_trades: number; net_pnl_rub: string }>;
  commission_drag_pct: string | null;
  max_loss_streak: number;
  insights: string[];
  action_items: string[];
  summary: string;
  source: AiAdvisorSource;
  execution_blocked: true;
  as_of: string;
  data_issues: DataIssue[];
}

export interface DailyBriefResponse {
  terminal: {
    mode: string;
    account_id: string | null;
    total_equity_rub: string | null;
    daily_pnl_rub: string | null;
    kill_switch_active: boolean | null;
    process_rss_mb: number | null;
  };
  autopilot: {
    active_bots_count: number;
    allocation_mode: string;
    target_annual_vol_pct: string | null;
    cash_overlay_enabled: boolean;
  } | null;
  forward_test: {
    active_trading_days: number;
    target_days: number;
    fill_rate_pct: string | null;
    avg_slippage_bps: string | null;
    e2c_filtered_count: number;
  } | null;
  iv_radar: Array<{
    underlying: string;
    ts_utc: string | null;
    atm_iv_pct: string | null;
    iv_regime: string;
  }>;
  basis_radar: Array<{
    perp_ticker: string;
    spot_ticker: string;
    ts_utc: string | null;
    basis_pct: string | null;
    annualized_basis_pct: string | null;
  }>;
  top_ofz: Array<{ secid: string; short_name: string; g_spread_bps: number }>;
  alerts: { active: unknown[]; triggered_24h: unknown[] };
  highlights: string[];
  summary: string;
  source: AiAdvisorSource;
  execution_blocked: true;
  as_of: string;
  data_issues: DataIssue[];
}