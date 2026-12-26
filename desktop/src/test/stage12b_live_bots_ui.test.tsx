import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { BotsTournamentTab } from "../components/BotsTournamentTab";
import * as api from "../lib/api";
import {
  decimalCompare,
  decimalSign,
  formatCanvasPriceByStep,
  priceStepDecimals,
} from "../lib/format";
import type { BotLiveSignal, PortfolioSearchReport } from "../types/api";

const MOCK_SIGNAL: BotLiveSignal = {
  id: "sig_live_1",
  dedup_key: "orb_rvol:SBER:1h:2026-12-20T10:00:00+00:00",
  bot_id: "orb_rvol",
  strategy_id: "orb_rvol",
  ticker: "SBER",
  timeframe: "1h",
  bar_ts: "2026-12-20T10:00:00+00:00",
  direction: "LONG",
  entry_price: "285.40",
  stop_loss: "281.00",
  take_profit: "294.00",
  atr: "2.20",
  mode: "SHADOW",
  reason: "ORB breakout + RVOL 1.8",
  ml_score: "0.62",
  regime_id: "calm_trend_up",
  regime_label_ru: "Спокойный рост",
  execution_status: "SHADOW_LOGGED",
  order_diff_id: null,
  created_at: "2026-12-20T10:00:05Z",
};

const MOCK_PORTFOLIO_REPORT: PortfolioSearchReport = {
  run_id: "ps_test_1",
  created_at: "2026-12-20T10:00:00Z",
  tickers: ["SBER", "LKOH"],
  timeframes: ["1h"],
  trials_evaluated: 4,
  promoted_shadow: 0,
  candidate_watch: 1,
  rejected_overfit: 2,
  rejected_costs: 1,
  duration_ms: 42,
  candidates: [
    {
      candidate_id: "pc_1",
      timeframe: "1h",
      params: {
        strategy_id: "orb_rvol",
        tp_atr_mult: "3.0",
        sl_atr_mult: "2.0",
        time_exit_bars: 16,
        session_filter: "all",
        rvol_min: "1.5",
        zscore_threshold: null,
        commission_pct: "0.05",
      },
      tickers: ["SBER", "LKOH"],
      verdict: "CANDIDATE_WATCH",
      verdict_reason_ru: "Watch",
      oos_trades: 18,
      oos_expectancy_r: "0.24",
      oos_gross_pnl_rub: "18000.00",
      oos_fees_rub: "2100.00",
      oos_slippage_rub: "900.00",
      oos_funding_rub: "0.00",
      oos_net_pnl_rub: "15000.00",
      portfolio_max_dd_pct: "3.40",
      portfolio_max_dd_rub: "34000.00",
      stress_2x_net_pnl_rub: "12000.00",
      stress_2x_positive: true,
      fees_to_gross_pct: "16.67",
      cost_dominated: false,
      profitable_tickers: 2,
      total_tickers: 2,
      positive_oos_folds: 2,
      total_oos_folds: 3,
      oos_t_stat: "1.95",
      daily_sharpe: "1.42",
      daily_t_stat: "1.81",
      avg_pairwise_corr: "0.31",
      concurrent_overlap_pct: "14.5",
      rejected_portfolio_heat: 3,
      oos_deflated_t_stat: "1.20",
      stat_insignificant: false,
      isolated_peak: false,
      filter_reasons: [],
      passes_filters: true,
      per_ticker: [],
    },
  ],
};

describe("Stage 12B — Live Bot Signals, Portfolio Search UI & Decimal Hygiene", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api, "fetchBotsTournament").mockResolvedValue({
      bots: [],
      strategies: [],
      available_timeframes: ["5m", "15m", "1h", "4h", "1d"],
      global_kill_switch: false,
      last_run: null,
      last_search: null,
      drift_events: [],
      total_bots: 0,
    });
    vi.spyOn(api, "fetchBotsAnalytics").mockResolvedValue({
      has_data: false,
      group_id: null,
      ticker: null,
      timeframe: null,
      created_at: null,
      initial_capital_rub: "0.00",
      total_net_pnl_rub: "0.00",
      total_gross_pnl_rub: "0.00",
      total_costs_rub: "0.00",
      total_fees_rub: "0.00",
      total_slippage_rub: "0.00",
      cost_share_pct: null,
      cost_flag: "OK",
      combined_max_dd_pct: "0.00",
      combined_max_dd_rub: "0.00",
      combined_end_equity_rub: "0.00",
      combined_equity_curve: [],
      bots: [],
      correlation: { bot_ids: [], bot_names: [], dates: [], matrix: [] },
    });
    vi.spyOn(api, "fetchLatestBotsSearch").mockResolvedValue({
      has_data: false,
      run_id: null,
      status: null,
      created_at: null,
      request: null,
      summary: null,
      candidates: [],
      trials: [],
      total_trials: 0,
    });
  });

  it("renders live bot signals strip and triggers 1-click DRAFT OrderDiff callback", async () => {
    const onAccept = vi.fn();
    render(
      <BotsTournamentTab
        ticker="SBER"
        liveSignals={[MOCK_SIGNAL]}
        onAcceptBotSignal={onAccept}
      />,
    );

    expect(screen.getByTestId("bots-live-signals-feed")).toBeInTheDocument();
    expect(screen.getByTestId("live-signal-card-sig_live_1")).toHaveTextContent("Спокойный рост");
    fireEvent.click(screen.getByTestId("accept-bot-signal-sig_live_1"));
    expect(onAccept).toHaveBeenCalledWith(MOCK_SIGNAL);
    await waitFor(() =>
      expect(screen.queryByText(/Загрузка турнира ботов/)).not.toBeInTheDocument(),
    );
  });

  it("runs portfolio Walk-Forward search and displays shared-equity metrics", async () => {
    const spy = vi.spyOn(api, "runBotsPortfolioSearch").mockResolvedValue(MOCK_PORTFOLIO_REPORT);
    render(<BotsTournamentTab ticker="SBER" />);

    fireEvent.click(screen.getByTestId("bots-tab-search"));
    fireEvent.change(screen.getByTestId("bots-portfolio-funding"), {
      target: { value: "symmetric" },
    });
    fireEvent.change(screen.getByTestId("bots-portfolio-exec-mode"), {
      target: { value: "limit_pullback" },
    });
    fireEvent.click(screen.getByTestId("bots-portfolio-search-btn"));

    await waitFor(() => expect(spy).toHaveBeenCalledTimes(1));
    expect(spy).toHaveBeenCalledWith(
      expect.objectContaining({
        funding_preset: "symmetric",
        execution_mode: "limit_pullback",
      }),
    );

    const report = await screen.findByTestId("bots-portfolio-report");
    expect(report).toHaveTextContent("1.81");
    expect(report).toHaveTextContent("1.95");
    expect(report).toHaveTextContent("1.42");
    expect(report).toHaveTextContent("0.31");
    expect(report).toHaveTextContent("3");
  });

  it("formats sub-kopeck price steps and compares decimals without float leakage", () => {
    expect(priceStepDecimals("0.0005")).toBe(4);
    expect(priceStepDecimals("0.001")).toBe(3);
    expect(priceStepDecimals("0.005")).toBe(3);
    expect(formatCanvasPriceByStep(3.8215, "0.0005")).toBe("3.8215");
    expect(formatCanvasPriceByStep(13.205, "0.001")).toBe("13.205");
    expect(formatCanvasPriceByStep(285.4, "0.01")).toBe("285.40");

    expect(decimalSign("-0.0001")).toBe(-1);
    expect(decimalSign("0.00")).toBe(0);
    expect(decimalSign("123.45")).toBe(1);
    expect(decimalCompare("0.51", "0.5")).toBe(1);
    expect(decimalCompare("-0.30", "-0.3")).toBe(0);
    expect(decimalCompare("-0.4", "-0.3")).toBe(-1);
  });
});
