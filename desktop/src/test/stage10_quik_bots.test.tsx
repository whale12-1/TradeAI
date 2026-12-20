import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type {
  BotAnalyticsResponse,
  BotReplayMetrics,
  BotReplayResponse,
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
    cost_share_pct: "57.14",
    max_dd_pct: "4.20",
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
  raw: makeMetrics({ strategy_id: "dip_buy_sweep", gated: false, trades_count: 13 }),
  gated: makeMetrics({ strategy_id: "dip_buy_sweep", trades_count: 13 }),
  delta: null,
  decision: "FROZEN",
  status: "FROZEN",
  status_reason_ru: "Отрицательное Expectancy.",
};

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

beforeEach(() => {
  vi.clearAllMocks();
  apiMocks.fetchBotsTournament.mockResolvedValue(TOURNAMENT);
  apiMocks.fetchBotsAnalytics.mockResolvedValue(ANALYTICS);
  apiMocks.runBotsReplay.mockResolvedValue(REPLAY_RESPONSE);
  apiMocks.setBotMode.mockResolvedValue({ ...TOURNAMENT_BOT_ORB, mode: "SHADOW" });
  apiMocks.fetchBotTrades.mockResolvedValue({ bot_id: "orb_rvol", count: 1, trades: [TRADE] });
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
