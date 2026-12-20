import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type {
  BotAnalyticsResponse,
  BotCandidateAdoptResponse,
  BotReplayMetrics,
  BotReplayResponse,
  BotSearchBreakdowns,
  BotSearchCandidate,
  BotSearchFilterConfig,
  BotSearchFunnelSummary,
  BotSearchResponse,
  BotSearchRunResponse,
  BotSearchSummary,
  BotTournamentBot,
  BotTournamentResponse,
  BotTradeView,
  Candle,
  Orderbook,
} from "../types/api";

const apiMocks = vi.hoisted(() => ({
  fetchBotsTournament: vi.fn(),
  fetchBotsAnalytics: vi.fn(),
  runBotsReplay: vi.fn(),
  setBotMode: vi.fn(),
  fetchBotTrades: vi.fn(),
  runBotsSearch: vi.fn(),
  fetchBotsSearchRun: vi.fn(),
  fetchLatestBotsSearch: vi.fn(),
  adoptBotCandidate: vi.fn(),
  fetchBotsDrift: vi.fn(),
  fetchCandles: vi.fn(),
  fetchNews: vi.fn(),
  fetchConditionalOrders: vi.fn(),
  cancelConditionalOrder: vi.fn(),
  cancelAllConditionalOrders: vi.fn(),
  fetchQuikScreener: vi.fn(),
  downloadScreenerCsv: vi.fn(),
  buildScreenerCsvExportPath: vi.fn(),
}));

vi.mock("../lib/api", () => apiMocks);

vi.mock("lightweight-charts", () => ({
  ColorType: { Solid: "solid" },
  CrosshairMode: { Normal: 0 },
  LineStyle: { Solid: 0, Dotted: 1, Dashed: 2 },
  createChart: vi.fn(() => ({
    addCandlestickSeries: vi.fn(() => ({
      setData: vi.fn(),
      setMarkers: vi.fn(),
      createPriceLine: vi.fn(() => ({ id: Math.random() })),
      removePriceLine: vi.fn(),
      coordinateToPrice: vi.fn(() => 285.5),
    })),
    addHistogramSeries: vi.fn(() => ({ setData: vi.fn() })),
    addLineSeries: vi.fn(() => ({ setData: vi.fn(), applyOptions: vi.fn() })),
    priceScale: vi.fn(() => ({ applyOptions: vi.fn() })),
    timeScale: vi.fn(() => ({
      applyOptions: vi.fn(),
      fitContent: vi.fn(),
      setVisibleLogicalRange: vi.fn(),
      getVisibleLogicalRange: vi.fn(() => ({ from: 0, to: 1 })),
      subscribeVisibleTimeRangeChange: vi.fn(),
      subscribeVisibleLogicalRangeChange: vi.fn(),
      unsubscribeVisibleTimeRangeChange: vi.fn(),
      unsubscribeVisibleLogicalRangeChange: vi.fn(),
    })),
    subscribeCrosshairMove: vi.fn(),
    subscribeClick: vi.fn(),
    applyOptions: vi.fn(),
    takeScreenshot: vi.fn(),
    remove: vi.fn(),
  })),
}));

import { BotsTournamentTab } from "../components/BotsTournamentTab";
import { BottomPanel } from "../components/BottomPanel";
import { MultiChartView } from "../components/MultiChartView";

function makeMetrics(overrides: Partial<BotReplayMetrics> = {}): BotReplayMetrics {
  return {
    strategy_id: "orb_rvol",
    strategy_name_ru: "ORB + RVOL",
    ticker: "SBER",
    timeframe: "1h",
    gated: true,
    use_news_gate: true,
    use_ml_gate: false,
    initial_capital_rub: "1000000.00",
    final_equity_rub: "980000.00",
    trades_count: 22,
    wins_count: 8,
    win_rate_pct: "36.36",
    expectancy_r: "0.14",
    net_pnl_rub: "12000.00",
    gross_pnl_rub: "28000.00",
    commission_rub: "10000.00",
    slippage_cost_rub: "6000.00",
    total_costs_rub: "16000.00",
    fees_rub: "10000.00",
    slippage_rub: "6000.00",
    fees_to_gross_pct: "57.14",
    cost_share_pct: "57.14",
    cost_dominated: false,
    cost_flag: "OK",
    max_dd_pct: "4.20",
    max_dd_rub: "42000.00",
    days_traded: 12,
    avg_bars_held: "3.50",
    blocked_signals: 4,
    blocked_reasons: { SPREAD_TO_ATR: 4 },
    session_breakdown: {},
    daily_pnl: { "2026-12-15": "12000.00" },
    equity_curve: [{ date: "2026-12-15", equity_rub: "980000.00", drawdown_pct: "-4.20" }],
    status: "HOLD",
    status_reason_ru: "Expectancy в серой зоне.",
    ...overrides,
  };
}

const TOURNAMENT_BOT_ORB: BotTournamentBot = {
  bot_id: "orb_rvol",
  strategy_id: "orb_rvol",
  name_ru: "ORB + RVOL",
  description_ru: "Пробой Opening Range на RVOL ≥ 1.5",
  mode: "STOPPED",
  decision: "HOLD",
  decision_reason_ru: "Expectancy в серой зоне.",
  note: null,
  daily_pnl_rub: "12000.00",
  daily_stop_limit_rub: "5000.00",
  daily_date: "2026-12-15",
  last_ticker: "SBER",
  last_timeframe: "1h",
  last_run_at: "2026-12-20T10:00:00Z",
  raw: makeMetrics({ gated: false, trades_count: 37, expectancy_r: "-0.21", net_pnl_rub: "2000.00" }),
  gated: makeMetrics(),
  delta: {
    net_pnl_rub: "10000.00",
    expectancy_r: "0.35",
    trades_count: -15,
    win_rate_pct: "4.00",
    max_dd_pct: "-1.10",
    cost_share_pct: "-12.00",
  },
  status: "HOLD",
  status_reason_ru: "Expectancy в серой зоне.",
};

const TOURNAMENT_BOT_VWAP: BotTournamentBot = {
  ...TOURNAMENT_BOT_ORB,
  bot_id: "vwap_pullback",
  strategy_id: "vwap_pullback",
  name_ru: "VWAP/EMA20 Pullback",
  description_ru: "Откат к VWAP/EMA20 по тренду",
  decision: "FROZEN",
  raw: makeMetrics({ strategy_id: "vwap_pullback", gated: false, trades_count: 8 }),
  gated: makeMetrics({ strategy_id: "vwap_pullback", trades_count: 6, expectancy_r: "-0.54" }),
  delta: {
    net_pnl_rub: "-24000.00",
    expectancy_r: "-0.21",
    trades_count: -2,
    win_rate_pct: "-2.00",
    max_dd_pct: "0.50",
    cost_share_pct: "10.00",
  },
  status: "FROZEN",
  status_reason_ru: "Отрицательное Expectancy.",
};

const TOURNAMENT_BOT_MR: BotTournamentBot = {
  ...TOURNAMENT_BOT_ORB,
  bot_id: "mean_reversion_zscore",
  strategy_id: "mean_reversion_zscore",
  name_ru: "Mean Reversion ±2σ",
  description_ru: "Возврат к VWAP от ±2σ",
  raw: makeMetrics({ strategy_id: "mean_reversion_zscore", gated: false, trades_count: 1 }),
  gated: makeMetrics({ strategy_id: "mean_reversion_zscore", trades_count: 1 }),
  delta: null,
};

const TOURNAMENT_BOT_DIP: BotTournamentBot = {
  ...TOURNAMENT_BOT_ORB,
  bot_id: "dip_buy_sweep",
  strategy_id: "dip_buy_sweep",
  name_ru: "Dip Buy Sweep",
  description_ru: "Выкуп пролива с длинной нижней тенью",
  raw: makeMetrics({
    strategy_id: "dip_buy_sweep",
    gated: false,
    trades_count: 13,
    cost_dominated: true,
    cost_flag: "COST_DOMINATED",
    fees_to_gross_pct: "263.40",
    cost_share_pct: "263.40",
    gross_pnl_rub: "37000.00",
    net_pnl_rub: "-61000.00",
  }),
  gated: makeMetrics({
    strategy_id: "dip_buy_sweep",
    trades_count: 13,
    cost_dominated: true,
    cost_flag: "COST_DOMINATED",
    fees_to_gross_pct: "263.40",
    cost_share_pct: "263.40",
    gross_pnl_rub: "37000.00",
    net_pnl_rub: "-61000.00",
  }),
  delta: null,
  decision: "FROZEN",
  status: "FROZEN",
  status_reason_ru: "COST_DOMINATED: издержки 263.40% валового результата.",
  cost_dominated: true,
  cost_flag: "COST_DOMINATED",
  fees_to_gross_pct: "263.40",
};

const DRIFT_EVENTS = [
  {
    id: 2,
    bot_id: "orb_rvol",
    event_type: "LOSS_STREAK",
    severity: "CRITICAL",
    action: "PAUSED",
    previous_mode: "SHADOW",
    new_mode: "PAUSED",
    reason_ru: "Drift Guard: серия из 3 убыточных сделок подряд (лимит 3).",
    metrics: { loss_streak: 3 },
    created_at: "2026-12-20T10:04:00Z",
  },
  {
    id: 1,
    bot_id: "dip_buy_sweep",
    event_type: "COST_DOMINATED",
    severity: "WARN",
    action: "BLOCKED_PROMOTION",
    previous_mode: "STOPPED",
    new_mode: null,
    reason_ru: "COST_DOMINATED: издержки 263.40% валового результата — авто-промоут заблокирован.",
    metrics: { fees_to_gross_pct: "263.40" },
    created_at: "2026-12-20T10:03:00Z",
  },
];

const TOURNAMENT: BotTournamentResponse = {
  total_bots: 4,
  global_kill_switch: false,
  last_run: {
    group_id: "grp_1",
    ticker: "SBER",
    timeframe: "1h",
    bars_count: 914,
    use_gates: true,
    created_at: "2026-12-20T10:00:00Z",
  },
  last_search: {
    run_id: "search_abc123",
    status: "COMPLETED",
    created_at: "2026-12-20T10:02:00Z",
    summary: { trials_evaluated: 48, promoted_shadow: 1 },
  },
  drift_events: DRIFT_EVENTS,
  strategies: [
    {
      id: "orb_rvol",
      name_ru: "ORB + RVOL",
      description_ru: "Пробой Opening Range на RVOL ≥ 1.5",
      default_params: { rvol_min: "1.5" },
    },
  ],
  bots: [TOURNAMENT_BOT_ORB, TOURNAMENT_BOT_VWAP, TOURNAMENT_BOT_MR, TOURNAMENT_BOT_DIP],
};

const ANALYTICS: BotAnalyticsResponse = {
  has_data: true,
  group_id: "grp_1",
  ticker: "SBER",
  timeframe: "1h",
  created_at: "2026-12-20T10:00:00Z",
  initial_capital_rub: "4000000.00",
  total_net_pnl_rub: "-40000.00",
  total_costs_rub: "64000.00",
  cost_share_pct: "57.14",
  combined_max_dd_pct: "5.40",
  combined_equity_curve: [
    { date: "2026-12-15", equity_rub: "3960000.00", drawdown_pct: "-5.40" },
  ],
  bots: [
    {
      bot_id: "orb_rvol",
      name_ru: "ORB + RVOL",
      ticker: "SBER",
      timeframe: "1h",
      run_id: "run_1",
      initial_capital_rub: "1000000.00",
      net_pnl_rub: "12000.00",
      expectancy_r: "0.14",
      win_rate_pct: "36.36",
      max_dd_pct: "4.20",
      cost_share_pct: "57.14",
      total_costs_rub: "16000.00",
      status: "HOLD",
      daily_pnl: { "2026-12-15": "12000.00" },
      equity_curve: [],
    },
  ],
  correlation: {
    bot_ids: ["orb_rvol", "vwap_pullback"],
    bot_names: ["ORB + RVOL", "VWAP/EMA20 Pullback"],
    dates: ["2026-12-15"],
    matrix: [
      ["1.00", "-0.42"],
      ["-0.42", "1.00"],
    ],
  },
};

const TRADE: BotTradeView = {
  id: 1,
  run_id: "run_1",
  group_id: "grp_1",
  bot_id: "orb_rvol",
  ticker: "SBER",
  timeframe: "1h",
  direction: "LONG",
  is_gated: true,
  entry_ts: "2026-12-15T10:00:00Z",
  exit_ts: "2026-12-15T13:00:00Z",
  entry_price: "285.4000",
  exit_price: "288.9000",
  lots: 76,
  quantity: 760,
  exit_reason: "TP",
  pnl_rub: "2660.00",
  pnl_r: "1.20",
  commission_rub: "109.50",
  slippage_cost_rub: "48.20",
  total_costs_rub: "157.70",
  session: "main",
  entry_reason: "Пробой ORH на RVOL 2.0",
};

const REPLAY_RESPONSE: BotReplayResponse = {
  group_id: "grp_2",
  ticker: "SBER",
  timeframe: "1h",
  bars_count: 914,
  start_ts: "2026-10-20T06:00:00Z",
  end_ts: "2026-12-19T15:00:00Z",
  use_gates: true,
  news_gate_active: false,
  ml_gate_active: false,
  created_at: "2026-12-20T10:05:00Z",
  results: [],
};

const ORDERBOOK: Orderbook = {
  ticker: "SBER",
  bids: [
    { price: "285.30", quantity: 40, total_rub: "11412.00" },
    { price: "285.20", quantity: 20, total_rub: "5704.00" },
  ],
  asks: [
    { price: "285.60", quantity: 35, total_rub: "9996.00" },
    { price: "285.70", quantity: 15, total_rub: "4285.50" },
  ],
  spread_abs: "0.30",
  spread_pct: "0.1051",
  updated_at: "2026-12-20T10:00:00Z",
  source: "moex_live",
};

const SAMPLE_CANDLE: Candle = {
  ticker: "IMOEXF",
  timeframe: "1h",
  ts: "2026-12-19T15:00:00Z",
  open: "2750.00",
  high: "2760.00",
  low: "2740.00",
  close: "2755.00",
  volume: "12000",
  ema20: null,
  ema50: null,
};

const SEARCH_SUMMARY: BotSearchSummary = {
  run_id: "search_wf_001",
  created_at: "2026-12-20T11:00:00Z",
  tickers: ["SBER", "LKOH"],
  timeframes: ["5m", "15m", "1h"],
  folds_requested: 3,
  embargo_bars: 20,
  trials_total: 9720,
  trials_evaluated: 48,
  trials_skipped: 0,
  skipped_datasets: [],
  promoted_shadow: 1,
  candidate_watch: 1,
  rejected_overfit: 1,
  rejected_costs: 1,
  cost_dominated_trials: 1,
  cost_dominated_pairs: ["LKOH 1h", "SBER 1h"],
  oos_survivors: 2,
  duration_ms: 2570,
};

function makeCandidate(overrides: Partial<BotSearchCandidate>): BotSearchCandidate {
  return {
    candidate_id: "cand_promoted",
    ticker: "SBER",
    timeframe: "15m",
    params: {
      strategy_id: "orb_rvol",
      tp_atr_mult: "3.0",
      sl_atr_mult: "2.0",
      time_exit_bars: 16,
      session_filter: "main_only",
      rvol_min: "1.5",
      zscore_threshold: null,
      commission_pct: "0.05",
    },
    verdict: "PROMOTED_SHADOW",
    verdict_reason_ru: "IS 0.42R → OOS 0.51R · стабильность 100% · издержки 55.8%.",
    composite_score: "18.40",
    penalties: [],
    folds: [],
    fold_boundaries: [],
    is_trades: 12,
    oos_trades: 9,
    is_expectancy_r: "0.42",
    oos_expectancy_r: "0.51",
    is_net_pnl_rub: "21400.00",
    oos_net_pnl_rub: "16800.00",
    is_gross_pnl_rub: "38000.00",
    oos_gross_pnl_rub: "30100.00",
    is_fees_to_gross_pct: "43.68",
    oos_fees_to_gross_pct: "44.19",
    is_max_dd_pct: "3.10",
    oos_max_dd_pct: "2.80",
    cost_dominated: false,
    is_cost_dominated: false,
    cost_flag: "OK",
    stability_pct: "100.00",
    daily_win_pct: "66.67",
    degradation_pct: "-21.43",
    is_days: 8,
    oos_days: 6,
    fold_count: 3,
    adopted: false,
    adopted_bot_id: null,
    adopted_at: null,
    ...overrides,
  };
}

const SEARCH_CANDIDATE_COSTS = makeCandidate({
  candidate_id: "cand_costs",
  ticker: "LKOH",
  timeframe: "1h",
  verdict: "REJECTED_COSTS",
  verdict_reason_ru: "COST_DOMINATED: издержки 263.49% валового OOS-результата.",
  composite_score: "-12.10",
  penalties: ["COST_DOMINATED на OOS (263.49%)"],
  is_expectancy_r: "-0.85",
  oos_expectancy_r: "-0.85",
  oos_net_pnl_rub: "-60881.69",
  oos_gross_pnl_rub: "37239.86",
  oos_fees_to_gross_pct: "263.49",
  is_fees_to_gross_pct: "263.49",
  cost_dominated: true,
  is_cost_dominated: true,
  cost_flag: "COST_DOMINATED",
  stability_pct: "0.00",
});


const SEARCH_CANDIDATE_WATCH = makeCandidate({
  candidate_id: "cand_watch",
  ticker: "SBER",
  timeframe: "5m",
  verdict: "CANDIDATE_WATCH",
  verdict_reason_ru: "Потенциал есть, но: мало OOS-сделок 3 < 8.",
  composite_score: "-4.20",
  penalties: ["малая выборка OOS: 3 < 8"],
  oos_expectancy_r: "0.22",
  oos_trades: 3,
  oos_net_pnl_rub: "4200.00",
  oos_gross_pnl_rub: "6900.00",
  oos_fees_to_gross_pct: "39.13",
  stability_pct: "33.33",
});

const SEARCH_RESPONSE: BotSearchResponse = {
  run_id: SEARCH_SUMMARY.run_id,
  created_at: SEARCH_SUMMARY.created_at,
  tickers: SEARCH_SUMMARY.tickers,
  timeframes: SEARCH_SUMMARY.timeframes,
  folds_requested: SEARCH_SUMMARY.folds_requested,
  embargo_bars: SEARCH_SUMMARY.embargo_bars,
  trials_total: SEARCH_SUMMARY.trials_total,
  trials_evaluated: SEARCH_SUMMARY.trials_evaluated,
  trials_skipped: SEARCH_SUMMARY.trials_skipped,
  skipped_datasets: SEARCH_SUMMARY.skipped_datasets,
  promoted_shadow: SEARCH_SUMMARY.promoted_shadow,
  candidate_watch: SEARCH_SUMMARY.candidate_watch,
  rejected_overfit: SEARCH_SUMMARY.rejected_overfit,
  rejected_costs: SEARCH_SUMMARY.rejected_costs,
  cost_dominated_trials: SEARCH_SUMMARY.cost_dominated_trials,
  cost_dominated_pairs: SEARCH_SUMMARY.cost_dominated_pairs,
  oos_survivors: SEARCH_SUMMARY.oos_survivors,
  duration_ms: SEARCH_SUMMARY.duration_ms,
  candidates: [makeCandidate({}), SEARCH_CANDIDATE_WATCH, SEARCH_CANDIDATE_COSTS],
  trials: [],
  summary: SEARCH_SUMMARY,
  auto_promoted: [],
};

const SEARCH_RUN_RESPONSE: BotSearchRunResponse = {
  has_data: true,
  run_id: SEARCH_SUMMARY.run_id,
  status: "COMPLETED",
  created_at: SEARCH_SUMMARY.created_at,
  request: { max_trials: 48 },
  summary: SEARCH_SUMMARY,
  candidates: [makeCandidate({ adopted: true, adopted_bot_id: "orb_rvol" }), SEARCH_CANDIDATE_COSTS],
  trials: [],
  total_trials: 2,
};

const ADOPT_RESPONSE: BotCandidateAdoptResponse = {
  candidate_id: "cand_promoted",
  bot_id: "orb_rvol",
  mode: "SHADOW",
  previous_mode: "STOPPED",
  note: "Применено из вкладки Walk-Forward · SBER 15m · OOS 0.51R · PROMOTED_SHADOW",
  source: "ADOPTED",
  config: {
    bot_id: "orb_rvol",
    candidate_id: "cand_promoted",
    strategy_id: "orb_rvol",
    ticker: "SBER",
    timeframe: "15m",
    tp_atr_mult: "3.0",
    sl_atr_mult: "2.0",
    time_exit_bars: 16,
    session_filter: "main_only",
    rvol_min: "1.5",
    zscore_threshold: null,
    commission_pct: "0.05",
    source: "ADOPTED",
    adopted_at: "2026-12-20T11:05:00Z",
  },
  audit_event_id: 42,
};

const EMPTY_SEARCH_RUN: BotSearchRunResponse = {
  has_data: false,
  run_id: null,
  status: null,
  created_at: null,
  request: null,
  summary: null,
  candidates: [],
  trials: [],
  total_trials: 0,
};

const SEARCH_FILTERS_CONSERVATIVE: BotSearchFilterConfig = {
  min_trades: 12,
  min_oos_trades: 10,
  min_distinct_days_oos: 5,
  min_folds_positive: 2,
  max_fees_to_gross_pct: "60.00",
  min_oos_is_ratio: "0.50",
  max_is_oos_delta: "0.30",
  exclude_cost_dominated: true,
  require_positive_stress_2x: true,
};

const SEARCH_FUNNEL_SUMMARY: BotSearchFunnelSummary = {
  candidates: 3,
  raw_signals_count: 23,
  blocked_by_session: 2,
  blocked_by_spread_atr: 9,
  blocked_by_news_shock: 1,
  blocked_by_ml_gate: 0,
  blocked_by_risk_or_cooldown: 1,
  executed_trades_count: 9,
  by_strategy: {
    orb_rvol: {
      raw_signals_count: 18,
      blocked_by_session: 0,
      blocked_by_spread_atr: 4,
      blocked_by_news_shock: 0,
      blocked_by_ml_gate: 0,
      blocked_by_risk_or_cooldown: 0,
      executed_trades_count: 6,
    },
    mean_reversion_zscore: {
      raw_signals_count: 0,
      blocked_by_session: 0,
      blocked_by_spread_atr: 0,
      blocked_by_news_shock: 0,
      blocked_by_ml_gate: 0,
      blocked_by_risk_or_cooldown: 0,
      executed_trades_count: 0,
    },
  },
  top_filter_reasons: [{ code: "MIN_OOS_TRADES", label: "мало OOS-сделок", count: 2 }],
};

const SEARCH_BREAKDOWNS: BotSearchBreakdowns = {
  by_strategy: [
    {
      key: "orb_rvol",
      trials: 12,
      promoted_shadow: 1,
      candidate_watch: 4,
      rejected_overfit: 3,
      rejected_costs: 4,
      cost_dominated: 4,
      best_score: "18.40",
      oos_trades: 48,
      oos_net_pnl_rub: "16800.00",
      oos_expectancy_r: "0.42",
      stress_2x_net_pnl_rub: "5200.00",
      top_rejection_reasons: [{ code: "MIN_OOS_TRADES", label: "мало OOS-сделок", count: 3 }],
    },
  ],
  by_timeframe: [
    {
      key: "15m",
      trials: 24,
      promoted_shadow: 1,
      candidate_watch: 6,
      rejected_overfit: 6,
      rejected_costs: 11,
      cost_dominated: 8,
      best_score: "18.40",
      oos_trades: 90,
      oos_net_pnl_rub: "26000.00",
      oos_expectancy_r: "0.35",
      stress_2x_net_pnl_rub: "9800.00",
      top_rejection_reasons: [],
    },
  ],
  by_ticker: [
    {
      key: "LKOH",
      trials: 12,
      promoted_shadow: 0,
      candidate_watch: 2,
      rejected_overfit: 4,
      rejected_costs: 6,
      cost_dominated: 6,
      best_score: "-4.20",
      oos_trades: 21,
      oos_net_pnl_rub: "-12000.00",
      oos_expectancy_r: "-0.25",
      stress_2x_net_pnl_rub: "-24000.00",
      top_rejection_reasons: [],
    },
  ],
  top_rejection_reasons: [
    { code: "MIN_OOS_TRADES", label: "мало OOS-сделок", count: 5 },
    { code: "COST_DOMINATED", label: "издержки", count: 3 },
  ],
};

const SEARCH_DIAG_CANDIDATE: BotSearchCandidate = makeCandidate({
  candidate_id: "cand_diag",
  verdict: "CANDIDATE_WATCH",
  verdict_reason_ru: "Потенциал есть, но: мало OOS-сделок 6 < 10.",
  filter_reasons: [
    "MIN_OOS_TRADES: мало OOS-сделок 6 < 10",
    "VERDICT_CANDIDATE_WATCH: Потенциал есть, но: мало OOS-сделок 6 < 10.",
  ],
  passes_filters: false,
  is_expectancy_r: "0.52",
  oos_expectancy_r: "0.44",
  oos_trades: 6,
  is_distinct_trading_days: 7,
  oos_distinct_trading_days: 4,
  folds_with_trades: 3,
  folds_positive_net: 2,
  max_single_fold_pnl_share_pct: "62.50",
  median_r: "0.41",
  p25_r: "-0.85",
  p75_r: "1.20",
  max_consecutive_losses: 3,
  max_consecutive_wins: 2,
  avg_mae_r: "-0.62",
  avg_mfe_r: "1.45",
  stress_2x_net_pnl_rub: "5200.00",
  stress_2x_expectancy_r: "0.16",
  stress_2x_positive: true,
  is_funnel: {
    raw_signals_count: 9,
    blocked_by_session: 0,
    blocked_by_spread_atr: 1,
    blocked_by_news_shock: 0,
    blocked_by_ml_gate: 0,
    blocked_by_risk_or_cooldown: 0,
    executed_trades_count: 8,
  },
  oos_funnel: {
    raw_signals_count: 8,
    blocked_by_session: 0,
    blocked_by_spread_atr: 2,
    blocked_by_news_shock: 0,
    blocked_by_ml_gate: 0,
    blocked_by_risk_or_cooldown: 0,
    executed_trades_count: 6,
  },
  folds: [
    {
      fold_index: 0,
      is_trades: 6,
      oos_trades: 4,
      is_expectancy_r: "0.52",
      oos_expectancy_r: "0.44",
      is_net_pnl_rub: "12000.00",
      oos_net_pnl_rub: "7800.00",
      is_gross_pnl_rub: "20000.00",
      oos_gross_pnl_rub: "14100.00",
      is_fees_to_gross_pct: "40.00",
      oos_fees_to_gross_pct: "44.68",
      is_max_dd_pct: "2.10",
      oos_max_dd_pct: "1.90",
      is_cost_dominated: false,
      oos_cost_dominated: false,
      is_win_rate_pct: "50.00",
      oos_win_rate_pct: "50.00",
      is_days: 5,
      oos_days: 4,
      oos_profitable_days: 3,
      is_distinct_days: 5,
      oos_distinct_days: 4,
      is_stress_2x_net_pnl_rub: "4000.00",
      oos_stress_2x_net_pnl_rub: "-1200.00",
    },
  ],
  fold_boundaries: [
    {
      fold_index: 0,
      train_start: 0,
      train_end: 240,
      embargo_bars: 20,
      test_start: 260,
      test_end: 500,
      train_start_ts: "2026-10-01T07:00:00Z",
      train_end_ts: "2026-10-20T07:00:00Z",
      test_start_ts: "2026-11-01T07:00:00Z",
      test_end_ts: "2026-11-20T07:00:00Z",
    },
  ],
});

const SEARCH_STRESS_NEG_CANDIDATE: BotSearchCandidate = makeCandidate({
  candidate_id: "cand_stress_neg",
  verdict: "CANDIDATE_WATCH",
  verdict_reason_ru: "Потенциал есть, но: стресс 2× отрицателен.",
  filter_reasons: [
    "STRESS_2X_NEGATIVE: стресс 2× издержек -900.00 ₽ ≤ 0",
    "VERDICT_CANDIDATE_WATCH: Потенциал есть, но: стресс 2× отрицателен.",
  ],
  passes_filters: false,
  stress_2x_net_pnl_rub: "-900.00",
  stress_2x_expectancy_r: "-0.05",
  stress_2x_positive: false,
});

const SEARCH_RESPONSE_DIAG: BotSearchResponse = {
  ...SEARCH_RESPONSE,
  run_id: "search_wf_diag",
  preset: "conservative_shadow",
  filter_config: SEARCH_FILTERS_CONSERVATIVE,
  funnel_summary: SEARCH_FUNNEL_SUMMARY,
  breakdowns: SEARCH_BREAKDOWNS,
  candidates: [SEARCH_DIAG_CANDIDATE, SEARCH_CANDIDATE_COSTS, SEARCH_STRESS_NEG_CANDIDATE],
  summary: {
    ...SEARCH_SUMMARY,
    run_id: "search_wf_diag",
    preset: "conservative_shadow",
    filter_config: SEARCH_FILTERS_CONSERVATIVE,
    funnel_summary: SEARCH_FUNNEL_SUMMARY,
    breakdowns: SEARCH_BREAKDOWNS,
  },
};

const SEARCH_RUN_RESPONSE_DIAG: BotSearchRunResponse = {
  has_data: true,
  run_id: "search_wf_diag",
  status: "COMPLETED",
  created_at: "2026-12-20T11:00:00Z",
  request: { preset: "conservative_shadow" },
  summary: SEARCH_RESPONSE_DIAG.summary ?? SEARCH_SUMMARY,
  preset: "conservative_shadow",
  filter_config: SEARCH_FILTERS_CONSERVATIVE,
  funnel_summary: SEARCH_FUNNEL_SUMMARY,
  breakdowns: SEARCH_BREAKDOWNS,
  candidates: [SEARCH_DIAG_CANDIDATE, SEARCH_CANDIDATE_COSTS, SEARCH_STRESS_NEG_CANDIDATE],
  trials: [],
  total_trials: 3,
};

beforeEach(() => {
  vi.clearAllMocks();
  apiMocks.fetchBotsTournament.mockResolvedValue(TOURNAMENT);
  apiMocks.fetchBotsAnalytics.mockResolvedValue(ANALYTICS);
  apiMocks.runBotsReplay.mockResolvedValue(REPLAY_RESPONSE);
  apiMocks.setBotMode.mockResolvedValue({ ...TOURNAMENT_BOT_ORB, mode: "SHADOW" });
  apiMocks.fetchBotTrades.mockResolvedValue({ bot_id: "orb_rvol", count: 1, trades: [TRADE] });
  apiMocks.runBotsSearch.mockResolvedValue(SEARCH_RESPONSE);
  apiMocks.fetchBotsSearchRun.mockResolvedValue(SEARCH_RUN_RESPONSE);
  apiMocks.fetchLatestBotsSearch.mockResolvedValue(EMPTY_SEARCH_RUN);
  apiMocks.adoptBotCandidate.mockResolvedValue(ADOPT_RESPONSE);
  apiMocks.fetchBotsDrift.mockResolvedValue({
    bot_id: null,
    count: DRIFT_EVENTS.length,
    events: DRIFT_EVENTS,
  });
  apiMocks.fetchCandles.mockResolvedValue([SAMPLE_CANDLE]);
  apiMocks.fetchNews.mockResolvedValue({ items: [], count: 0 });
  apiMocks.fetchConditionalOrders.mockResolvedValue({ orders: [], count: 0 });
  apiMocks.cancelConditionalOrder.mockResolvedValue({
    order: { id: "cond-1", status: "CANCELLED" },
    orders: [],
    count: 0,
  });
  apiMocks.cancelAllConditionalOrders.mockResolvedValue({ cancelled_count: 0 });
});

describe("Stage 10 — BotsTournamentTab", () => {
  it("renders 4 bots, switches Gated/Raw metrics, and shows the correlation panel", async () => {
    render(<BotsTournamentTab ticker="SBER" />);

    await waitFor(() => {
      expect(screen.getByTestId("bot-row-orb_rvol")).toBeInTheDocument();
    });
    expect(screen.getAllByTestId(/^bot-row-/)).toHaveLength(4);

    // Default view is gated.
    expect(screen.getByTestId("bots-mode-gated")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("bot-orb_rvol-trades")).toHaveTextContent("22");
    expect(screen.getByTestId("bot-orb_rvol-expectancy")).toHaveTextContent("0,14R");
    expect(screen.getByTestId("bot-orb_rvol-winrate")).toHaveTextContent("36,3%");
    expect(screen.getByTestId("bot-orb_rvol-dd")).toHaveTextContent("4,20%");
    expect(screen.getByTestId("bot-orb_rvol-costs")).toHaveTextContent("57,1%");
    expect(screen.getByTestId("bot-orb_rvol-delta")).toHaveTextContent("+10");
    expect(screen.getByTestId("bot-orb_rvol-decision")).toHaveTextContent("HOLD");
    expect(screen.getByTestId("bot-vwap_pullback-decision")).toHaveTextContent("FROZEN");

    // Column headers required by the task.
    const table = screen.getByTestId("bots-tournament-table");
    expect(table).toHaveTextContent("Статус");
    expect(table).toHaveTextContent("Сделок");
    expect(table).toHaveTextContent("Win Rate %");
    expect(table).toHaveTextContent("Expectancy (R)");
    expect(table).toHaveTextContent("Net P&L ₽");
    expect(table).toHaveTextContent("Max DD %");
    expect(table).toHaveTextContent("Доля издержек %");
    expect(table).toHaveTextContent("Gated − Raw");

    // Switch to raw metrics.
    fireEvent.click(screen.getByTestId("bots-mode-raw"));
    expect(screen.getByTestId("bots-mode-raw")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("bot-orb_rvol-trades")).toHaveTextContent("37");
    expect(screen.getByTestId("bot-orb_rvol-expectancy")).toHaveTextContent("−0,21R");

    // Correlation panel.
    const corr = screen.getByTestId("bots-correlation-panel");
    expect(corr).toHaveTextContent("Корреляция сделок");
    expect(screen.getByTestId("bot-corr-0-0")).toHaveTextContent("1,00");
    expect(screen.getByTestId("bot-corr-0-1")).toHaveTextContent("−0,42");
    expect(corr).toHaveTextContent("−40");
  });

  it("runs the offline replay, changes bot modes, and expands the trade feed", async () => {
    const onJournalEvent = vi.fn();
    render(<BotsTournamentTab ticker="SBER" onJournalEvent={onJournalEvent} />);
    await waitFor(() => expect(screen.getByTestId("bots-replay-btn")).toBeInTheDocument());

    fireEvent.click(screen.getByTestId("bots-replay-btn"));
    await waitFor(() => expect(apiMocks.runBotsReplay).toHaveBeenCalledWith({ ticker: "SBER" }));
    expect(onJournalEvent).toHaveBeenCalledWith(
      "ok",
      expect.stringContaining("Турнир ботов"),
    );

    fireEvent.click(screen.getByTestId("bots-action-shadow-orb_rvol"));
    await waitFor(() => expect(apiMocks.setBotMode).toHaveBeenCalledWith("orb_rvol", "SHADOW"));

    await waitFor(() =>
      expect(screen.getByTestId("bots-action-pause-orb_rvol")).not.toBeDisabled(),
    );
    fireEvent.click(screen.getByTestId("bots-action-pause-orb_rvol"));
    await waitFor(() => expect(apiMocks.setBotMode).toHaveBeenCalledWith("orb_rvol", "PAUSED"));

    await waitFor(() =>
      expect(screen.getByTestId("bots-action-kill-orb_rvol")).not.toBeDisabled(),
    );
    fireEvent.click(screen.getByTestId("bots-action-kill-orb_rvol"));
    await waitFor(() => expect(apiMocks.setBotMode).toHaveBeenCalledWith("orb_rvol", "KILLED"));

    // Expand trade feed (gated by default).
    fireEvent.click(screen.getByTestId("bots-action-trades-orb_rvol"));
    await waitFor(() =>
      expect(apiMocks.fetchBotTrades).toHaveBeenCalledWith("orb_rvol", { limit: 60, gated: true }),
    );
    await waitFor(() => expect(screen.getByTestId("bots-trades-feed")).toBeInTheDocument());
    expect(screen.getAllByTestId("bot-trade-row")).toHaveLength(1);
    expect(screen.getByTestId("bots-trades-feed")).toHaveTextContent("TP");
    expect(screen.getByTestId("bots-trades-feed")).toHaveTextContent("1,20R");

    // Switching to raw reloads the feed with gated=false.
    fireEvent.click(screen.getByTestId("bots-mode-raw"));
    await waitFor(() =>
      expect(apiMocks.fetchBotTrades).toHaveBeenCalledWith("orb_rvol", { limit: 60, gated: false }),
    );
  });

  it("blocks SHADOW launch when the global Kill Switch is active", async () => {
    apiMocks.fetchBotsTournament.mockResolvedValue({
      ...TOURNAMENT,
      global_kill_switch: true,
    });
    render(<BotsTournamentTab ticker="SBER" />);
    await waitFor(() => expect(screen.getByTestId("bot-row-orb_rvol")).toBeInTheDocument());
    expect(screen.getByTestId("bots-error")).toHaveTextContent("Kill Switch");
    expect(screen.getByTestId("bots-action-shadow-orb_rvol")).toBeDisabled();
  });
});

describe("Stage 10 — BottomPanel execution_pro & Боты tab", () => {
  it("creates a pre-filled LIMIT draft on orderbook click and gates by modules", async () => {
    const onPriceClick = vi.fn();
    const { rerender } = render(
      <BottomPanel
        ticker="SBER"
        orderbook={ORDERBOOK}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
        enabledModules={["intraday_micro", "execution_pro", "bot_runner"]}
        onOrderbookPriceClick={onPriceClick}
      />,
    );

    expect(screen.getByTestId("bottom-tab-bots")).toBeInTheDocument();
    const bidRows = screen.getAllByTestId("orderbook-bid-row");
    expect(bidRows.length).toBeGreaterThan(0);
    fireEvent.click(bidRows[0]!);
    expect(onPriceClick).toHaveBeenCalledWith("BID", "285.30");

    const askRows = screen.getAllByTestId("orderbook-ask-row");
    fireEvent.click(askRows[0]!);
    expect(onPriceClick).toHaveBeenCalledWith("ASK", "285.60");

    fireEvent.click(screen.getByTestId("bottom-tab-bots"));
    await waitFor(() => expect(screen.getByTestId("bots-tournament-tab")).toBeInTheDocument());

    // execution_pro and bot_runner disabled → no clickable orderbook rows and no Боты tab.
    rerender(
      <BottomPanel
        ticker="SBER"
        orderbook={ORDERBOOK}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
        enabledModules={["intraday_micro"]}
        onOrderbookPriceClick={onPriceClick}
      />,
    );
    expect(screen.queryAllByTestId("orderbook-bid-row")).toHaveLength(0);
    expect(screen.queryByTestId("bottom-tab-bots")).not.toBeInTheDocument();
  });
});

describe("Stage 10 — MultiChartView", () => {
  it("renders the compact 2-chart grid with synced timeframe and companion switch", async () => {
    render(
      <MultiChartView
        ticker="SBER"
        timeframe="1h"
        mainChart={<div data-testid="main-chart-node">main</div>}
      />,
    );

    expect(screen.getByTestId("multichart-view")).toBeInTheDocument();
    expect(screen.getByTestId("main-chart-node")).toBeInTheDocument();
    expect(screen.getByTestId("multichart-grid")).toHaveAttribute("data-split", "false");
    expect(screen.queryByTestId("multichart-companion")).not.toBeInTheDocument();

    const select = screen.getByTestId("multichart-companion-select");
    expect(select).toHaveValue("IMOEXF");
    const optionValues = Array.from(select.querySelectorAll("option")).map((o) => o.value);
    expect(optionValues).toEqual(["IMOEXF", "CNY"]);

    fireEvent.click(screen.getByTestId("multichart-toggle"));
    await waitFor(() =>
      expect(apiMocks.fetchCandles).toHaveBeenCalledWith("IMOEXF", "1h", 240),
    );
    await waitFor(() => expect(screen.getByTestId("multichart-companion")).toBeInTheDocument());
    expect(screen.getByTestId("multichart-grid")).toHaveAttribute("data-split", "true");
    expect(screen.getByTestId("multichart-toggle")).toHaveTextContent("1 график");
    expect(
      screen.getAllByTestId("chart-ticker").map((node) => node.textContent),
    ).toContain("IMOEXF");

    fireEvent.change(select, { target: { value: "CNY" } });
    await waitFor(() => expect(apiMocks.fetchCandles).toHaveBeenCalledWith("CNY", "1h", 240));
    await waitFor(() =>
      expect(
        screen.getAllByTestId("chart-ticker").map((node) => node.textContent),
      ).toContain("CNY"),
    );
  });
});

describe("Stage 11 — BotsTournamentTab layout, honest costs, Walk-Forward search", () => {
  it("fixes the table layout, shows Gross P&L / Комиссии-Спред and the Drift Guard journal", async () => {
    render(<BotsTournamentTab ticker="SBER" />);
    await waitFor(() => expect(screen.getByTestId("bot-row-orb_rvol")).toBeInTheDocument());

    const table = screen.getByTestId("bots-tournament-table");
    expect(table).toHaveTextContent("Gross P&L ₽");
    expect(table).toHaveTextContent("Комиссии/Спред ₽");
    // The table lives in its own horizontal scroll container and the action column is sticky,
    // so the action buttons can never be squeezed by the correlation panel anymore.
    const scroll = screen.getByTestId("bots-table-scroll");
    expect(scroll.className).toContain("overflow-auto");
    expect(table.className).toContain("min-w-");
    const shadowBtn = screen.getByTestId("bots-action-shadow-orb_rvol");
    expect(shadowBtn.closest("td")?.className).toContain("sticky");
    expect(shadowBtn.closest("div")?.className).toContain("whitespace-nowrap");

    // Gross P&L and costs columns separate "стратегия плохая" from "тариф душит".
    expect(screen.getByTestId("bot-orb_rvol-gross")).toHaveTextContent("+28");
    expect(screen.getByTestId("bot-orb_rvol-fees")).toHaveTextContent("16");
    expect(screen.getByTestId("bot-orb_rvol-fees")).toHaveTextContent("10");
    expect(screen.getByTestId("bot-orb_rvol-fees")).toHaveTextContent("6");
    expect(screen.getByTestId("bot-dip_buy_sweep-costflag")).toHaveTextContent("COST_DOMINATED");
    expect(screen.getByTestId("bot-dip_buy_sweep-costs")).toHaveTextContent("263,4%");

    // The correlation panel lives in a separate responsive insights grid, not next to the table.
    const insights = screen.getByTestId("bots-insights-grid");
    expect(insights).toContainElement(screen.getByTestId("bots-correlation-panel"));
    expect(insights).not.toContainElement(table);
    expect(insights.className).toContain("grid");
    expect(insights.className).toContain("lg:grid-cols-2");

    // Drift Guard journal shows the auto-pause and the COST_DOMINATED block reasons.
    const drift = screen.getByTestId("bots-drift-panel");
    expect(drift).toHaveTextContent("Drift Guard");
    const events = screen.getAllByTestId("bot-drift-event");
    expect(events).toHaveLength(2);
    expect(drift).toHaveTextContent("Серия стопов");
    expect(drift).toHaveTextContent("SHADOW → PAUSED");
    expect(drift).toHaveTextContent("COST_DOMINATED");
  });


  it("runs the mass Walk-Forward search and adopts a PROMOTED_SHADOW candidate", async () => {
    const onJournalEvent = vi.fn();
    render(<BotsTournamentTab ticker="SBER" onJournalEvent={onJournalEvent} />);
    await waitFor(() => expect(screen.getByTestId("bots-tab-search")).toBeInTheDocument());

    fireEvent.click(screen.getByTestId("bots-tab-search"));
    expect(screen.getByTestId("bots-search-table")).toHaveTextContent("IS R");
    expect(screen.getByTestId("bots-search-table")).toHaveTextContent("OOS R");
    expect(screen.getByTestId("bots-search-table")).toHaveTextContent("Стабильность %");

    fireEvent.change(screen.getByTestId("bots-search-tickers"), {
      target: { value: "SBER, lkoh" },
    });
    fireEvent.change(screen.getByTestId("bots-search-tariff"), { target: { value: "0.1" } });
    fireEvent.change(screen.getByTestId("bots-search-max-trials"), {
      target: { value: "24" },
    });
    fireEvent.click(screen.getByTestId("bots-search-tf-1h"));
    fireEvent.click(screen.getByTestId("bots-search-run-btn"));

    await waitFor(() =>
      expect(apiMocks.runBotsSearch).toHaveBeenCalledWith({
        tickers: ["SBER", "LKOH"],
        timeframes: ["5m", "15m"],
        max_trials: 24,
        folds: 3,
        embargo_bars: 20,
        commission_pct_options: ["0.1"],
      }),
    );

    await waitFor(() =>
      expect(screen.getByTestId("bot-candidate-row-cand_promoted")).toBeInTheDocument(),
    );
    const summary = screen.getByTestId("bots-search-summary");
    expect(summary).toHaveTextContent("48");
    expect(summary).toHaveTextContent("9720");
    expect(summary).toHaveTextContent("PROMOTED_SHADOW: 1");
    expect(summary).toHaveTextContent("LKOH 1h");
    expect(onJournalEvent).toHaveBeenCalledWith(
      "ok",
      expect.stringContaining("Walk-Forward поиск"),
    );

    expect(screen.getByTestId("bot-candidate-verdict-cand_promoted")).toHaveTextContent(
      "PROMOTED_SHADOW",
    );
    expect(screen.getByTestId("bot-candidate-is-cand_promoted")).toHaveTextContent("0,42R");
    expect(screen.getByTestId("bot-candidate-oos-cand_promoted")).toHaveTextContent("0,51R");
    expect(screen.getByTestId("bot-candidate-stability-cand_promoted")).toHaveTextContent("100%");
    expect(screen.getByTestId("bot-candidate-verdict-cand_costs")).toHaveTextContent(
      "REJECTED_COSTS",
    );
    expect(screen.getByTestId("bot-candidate-fees-cand_costs")).toHaveTextContent("COST_DOMINATED");
    // Rejected candidates can never be pushed to SHADOW from the UI.
    expect(screen.getByTestId("bot-candidate-adopt-cand_costs")).toBeDisabled();
    expect(screen.getByTestId("bot-candidate-adopt-cand_watch")).not.toBeDisabled();

    const adoptBtn = screen.getByTestId("bot-candidate-adopt-cand_promoted");
    expect(adoptBtn).toHaveTextContent("Применить в SHADOW");
    fireEvent.click(adoptBtn);
    await waitFor(() =>
      expect(apiMocks.adoptBotCandidate).toHaveBeenCalledWith(
        "cand_promoted",
        "Применено из вкладки Walk-Forward",
      ),
    );
    await waitFor(() =>
      expect(screen.getByTestId("bot-candidate-adopt-cand_promoted")).toHaveTextContent("Применён"),
    );
    expect(screen.getByTestId("bots-search-note")).toHaveTextContent("SHADOW");
    expect(onJournalEvent).toHaveBeenCalledWith("ok", expect.stringContaining("cand_promoted"));
    // Tournament was refreshed after the adoption.
    expect(apiMocks.fetchBotsTournament.mock.calls.length).toBeGreaterThan(1);
  });


  it("restores the latest Walk-Forward run and blocks adoption under the global Kill Switch", async () => {
    apiMocks.fetchLatestBotsSearch.mockResolvedValue(SEARCH_RUN_RESPONSE);
    apiMocks.fetchBotsTournament.mockResolvedValue({
      ...TOURNAMENT,
      global_kill_switch: true,
    });
    render(<BotsTournamentTab ticker="SBER" />);
    await waitFor(() => expect(screen.getByTestId("bots-error")).toHaveTextContent("Kill Switch"));

    fireEvent.click(screen.getByTestId("bots-tab-search"));
    await waitFor(() =>
      expect(screen.getByTestId("bot-candidate-row-cand_promoted")).toBeInTheDocument(),
    );
    expect(screen.getByTestId("bots-search-summary")).toHaveTextContent("search_wf_001");
    // Already adopted candidate shows the adopted state and stays disabled.
    const adoptedBtn = screen.getByTestId("bot-candidate-adopt-cand_promoted");
    expect(adoptedBtn).toHaveTextContent("Применён");
    expect(adoptedBtn).toBeDisabled();
    expect(screen.getByTestId("bot-candidate-adopt-cand_costs")).toBeDisabled();
  });
});

describe("Stage 11.2 — BotsTournamentTab diagnostics, filters and candidate drawer", () => {
  it("applies presets, sends tunable filters and renders funnel / breakdown diagnostics", async () => {
    apiMocks.runBotsSearch.mockResolvedValue(SEARCH_RESPONSE_DIAG);
    render(<BotsTournamentTab ticker="SBER" />);
    await waitFor(() => expect(screen.getByTestId("bots-tab-search")).toBeInTheDocument());
    fireEvent.click(screen.getByTestId("bots-tab-search"));

    // Presets fill the extended filters and mark themselves as active.
    fireEvent.click(screen.getByTestId("bots-search-preset-conservative_shadow"));
    expect(screen.getByTestId("bots-search-preset-conservative_shadow")).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    fireEvent.click(screen.getByTestId("bots-search-filters-toggle"));
    expect(screen.getByTestId("bots-search-filters")).toBeInTheDocument();
    expect(screen.getByTestId("bots-search-min-trades")).toHaveValue("12");
    expect(screen.getByTestId("bots-search-min-oos-trades")).toHaveValue("10");
    expect(screen.getByTestId("bots-search-min-distinct-days-oos")).toHaveValue("5");
    expect(screen.getByTestId("bots-search-max-fees-pct")).toHaveValue("60.00");
    expect(screen.getByTestId("bots-search-min-oos-is-ratio")).toHaveValue("0.50");
    expect(screen.getByTestId("bots-search-max-is-oos-delta")).toHaveValue("0.30");
    expect(screen.getByTestId("bots-search-exclude-cost-dominated")).toBeChecked();
    expect(screen.getByTestId("bots-search-require-stress-2x")).toBeChecked();

    // Editing a field switches to custom filters (preset flag is dropped).
    fireEvent.change(screen.getByTestId("bots-search-min-oos-trades"), {
      target: { value: "7" },
    });
    expect(screen.getByTestId("bots-search-preset-conservative_shadow")).toHaveAttribute(
      "aria-pressed",
      "false",
    );

    fireEvent.click(screen.getByTestId("bots-search-run-btn"));
    await waitFor(() =>
      expect(apiMocks.runBotsSearch).toHaveBeenCalledWith({
        tickers: ["SBER", "LKOH", "T", "GAZP"],
        timeframes: ["5m", "15m", "1h"],
        max_trials: 96,
        folds: 3,
        embargo_bars: 20,
        commission_pct_options: ["0.05"],
        filters: {
          min_trades: 12,
          min_oos_trades: 7,
          min_distinct_days_oos: 5,
          min_folds_positive: 2,
          max_fees_to_gross_pct: "60.00",
          min_oos_is_ratio: "0.50",
          max_is_oos_delta: "0.30",
          exclude_cost_dominated: true,
          require_positive_stress_2x: true,
        },
      }),
    );

    await waitFor(() => expect(screen.getByTestId("bots-search-funnel")).toBeInTheDocument());
    expect(screen.getByTestId("bots-search-funnel-orb_rvol")).toHaveTextContent("18 → 6");
    expect(screen.getByTestId("bots-search-funnel-orb_rvol")).toHaveTextContent("spread/ATR 4");
    expect(screen.getByTestId("bots-search-funnel-mean_reversion_zscore")).toHaveTextContent(
      "Сигналов не было",
    );
    expect(screen.getByTestId("bots-search-top-reasons")).toHaveTextContent("MIN_OOS_TRADES");
    expect(screen.getByTestId("bots-breakdown-strategy")).toHaveTextContent("ORB + RVOL");
    expect(screen.getByTestId("bots-breakdown-timeframe")).toHaveTextContent("15m");
    expect(screen.getByTestId("bots-breakdown-ticker")).toHaveTextContent("LKOH");
    expect(screen.getByTestId("bots-search-rejection-reasons")).toHaveTextContent("COST_DOMINATED");
    expect(screen.getByTestId("bots-search-applied-preset")).toHaveTextContent(
      "conservative_shadow",
    );

    // Applied filter_config hides COST_DOMINATED and negative stress-2× rows from the table.
    expect(screen.getByTestId("bot-candidate-row-cand_diag")).toBeInTheDocument();
    expect(screen.queryByTestId("bot-candidate-row-cand_costs")).not.toBeInTheDocument();
    expect(screen.queryByTestId("bot-candidate-row-cand_stress_neg")).not.toBeInTheDocument();
  });

  it("opens the candidate drawer with fold metrics, streak, stress 2× and filter_reasons", async () => {
    apiMocks.fetchLatestBotsSearch.mockResolvedValue(SEARCH_RUN_RESPONSE_DIAG);
    render(<BotsTournamentTab ticker="SBER" />);
    await waitFor(() => expect(screen.getByTestId("bots-tab-search")).toBeInTheDocument());
    fireEvent.click(screen.getByTestId("bots-tab-search"));
    await waitFor(() =>
      expect(screen.getByTestId("bot-candidate-row-cand_diag")).toBeInTheDocument(),
    );

    fireEvent.click(screen.getByTestId("bot-candidate-row-cand_diag"));
    const drawer = await screen.findByTestId("bot-candidate-drawer");
    expect(drawer).toHaveTextContent("cand_diag");
    expect(drawer).toHaveTextContent("CANDIDATE_WATCH");
    expect(screen.getByTestId("bot-candidate-drawer-distinct-days")).toHaveTextContent("4 / 7");
    expect(screen.getByTestId("bot-candidate-drawer-folds")).toHaveTextContent("3 / 2 / 62,5%");
    expect(screen.getByTestId("bot-candidate-drawer-median-r")).toHaveTextContent("0,41R");
    expect(screen.getByTestId("bot-candidate-drawer-median-r")).toHaveTextContent("−0,85R");
    expect(screen.getByTestId("bot-candidate-drawer-streak")).toHaveTextContent("3 / 2");
    expect(screen.getByTestId("bot-candidate-drawer-excursions")).toHaveTextContent("−0,62R");
    expect(screen.getByTestId("bot-candidate-drawer-stress")).toHaveTextContent("+16");
    expect(screen.getByTestId("bot-candidate-drawer-stress")).toHaveTextContent("+5");
    expect(screen.getByTestId("bot-candidate-drawer-stress-exp")).toHaveTextContent("0,16R");
    expect(screen.getByTestId("bot-candidate-drawer-funnel")).toHaveTextContent("8 → 6");
    expect(screen.getByTestId("bot-candidate-filter-reasons")).toHaveTextContent("MIN_OOS_TRADES");
    expect(screen.getByTestId("bot-candidate-filter-reasons")).toHaveTextContent(
      "VERDICT_CANDIDATE_WATCH",
    );
    expect(screen.getByTestId("bot-candidate-fold-0")).toHaveTextContent("emb 20");
    expect(screen.getByTestId("bot-candidate-fold-0")).toHaveTextContent("0,44R");
    expect(screen.getByTestId("bot-candidate-fold-0")).toHaveTextContent("−1");
    expect(screen.getByTestId("bot-candidate-folds")).toHaveTextContent("train → embargo → test");

    fireEvent.click(screen.getByTestId("bot-candidate-drawer-close"));
    expect(screen.queryByTestId("bot-candidate-drawer")).not.toBeInTheDocument();
  });

  it("keeps the verdict column wide without squeezing the SHADOW action column", async () => {
    render(<BotsTournamentTab ticker="SBER" />);
    await waitFor(() => expect(screen.getByTestId("bots-tab-search")).toBeInTheDocument());
    fireEvent.click(screen.getByTestId("bots-tab-search"));
    fireEvent.click(screen.getByTestId("bots-search-run-btn"));
    await waitFor(() =>
      expect(screen.getByTestId("bot-candidate-row-cand_promoted")).toBeInTheDocument(),
    );

    const verdictCell = screen.getByTestId("bot-candidate-verdict-cand_promoted");
    expect(verdictCell.className).toContain("min-w-[280px]");
    expect(verdictCell.className).toContain("whitespace-normal");
    expect(verdictCell.className).toContain("align-top");
    const reason = verdictCell.querySelector("div");
    expect(reason?.className).toContain("whitespace-normal");
    expect(reason?.className).toContain("break-words");

    const adoptBtn = screen.getByTestId("bot-candidate-adopt-cand_promoted");
    const adoptCell = adoptBtn.closest("td");
    expect(adoptCell?.className).toContain("min-w-[150px]");
    expect(adoptCell?.className).toContain("whitespace-nowrap");
    expect(adoptCell?.className).toContain("sticky");
    // The drawer only opens on a row click, never when the operator clicks the action button.
    fireEvent.click(adoptBtn);
    await waitFor(() =>
      expect(apiMocks.adoptBotCandidate).toHaveBeenCalledWith(
        "cand_promoted",
        "Применено из вкладки Walk-Forward",
      ),
    );
    expect(screen.queryByTestId("bot-candidate-drawer")).not.toBeInTheDocument();
  });

  it("renders the per-bot signal funnel in the tournament table", async () => {
    apiMocks.fetchBotsTournament.mockResolvedValue({
      ...TOURNAMENT,
      bots: TOURNAMENT.bots.map((bot) =>
        bot.bot_id === "mean_reversion_zscore"
          ? {
              ...bot,
              signal_funnel: {
                raw_signals_count: 5,
                blocked_by_session: 0,
                blocked_by_spread_atr: 5,
                blocked_by_news_shock: 0,
                blocked_by_ml_gate: 0,
                blocked_by_risk_or_cooldown: 0,
                executed_trades_count: 0,
              },
            }
          : bot,
      ),
    });
    render(<BotsTournamentTab ticker="SBER" />);
    await waitFor(() =>
      expect(screen.getByTestId("bot-mean_reversion_zscore-funnel")).toBeInTheDocument(),
    );
    expect(screen.getByTestId("bot-mean_reversion_zscore-funnel")).toHaveTextContent(
      "Сигналы 5 → блок 5 → сделок 0",
    );
  });
});


