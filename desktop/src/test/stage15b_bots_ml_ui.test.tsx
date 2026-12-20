import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { BotsTournamentTab } from "../components/BotsTournamentTab";

vi.mock("../lib/api", () => ({
  fetchBotsTournament: vi.fn().mockResolvedValue({
    total_bots: 11,
    active_shadow: 0,
    active_paper: 0,
    frozen_count: 0,
    available_timeframes: ["5m", "15m", "1h", "4h", "1d"],
    bots: [],
  }),
  fetchBotsAnalytics: vi.fn().mockResolvedValue({
    has_data: false,
    bots: [],
    sessions: [],
    best_by_session: [],
  }),
  fetchLatestBotsSearch: vi.fn().mockResolvedValue({
    has_data: false,
    run_id: null,
    status: null,
    created_at: null,
    request: null,
    summary: null,
    candidates: [],
    trials: [],
    total_trials: 0,
  }),
  fetchBotTrades: vi.fn().mockResolvedValue({ bot_id: "", count: 0, trades: [] }),
  adoptBotCandidate: vi.fn(),
  runBotsReplay: vi.fn(),
  runBotsSearch: vi.fn(),
  setBotMode: vi.fn(),
  runBotsPortfolioSearch: vi.fn().mockResolvedValue({
    run_id: "port_15b_test",
    created_at: "2026-12-20T12:00:00Z",
    tickers: ["IMOEXF", "CNYRUBF"],
    timeframes: ["4h"],
    trials_evaluated: 2,
    promoted_shadow: 0,
    candidate_watch: 2,
    rejected_overfit: 0,
    rejected_costs: 0,
    duration_ms: 42,
    candidates: [
      {
        candidate_id: "cand_ml_ok",
        timeframe: "4h",
        params: {
          strategy_id: "keltner_impulse",
          tp_atr_mult: "4.0",
          sl_atr_mult: "2.0",
          time_exit_bars: 24,
          session_filter: "all",
          rvol_min: null,
          zscore_threshold: null,
          commission_pct: "0.01",
        },
        tickers: ["IMOEXF", "CNYRUBF"],
        verdict: "CANDIDATE_WATCH",
        verdict_reason_ru: "Тестовый кандидат ML",
        oos_trades: 30,
        oos_expectancy_r: "0.25",
        oos_gross_pnl_rub: "50000.00",
        oos_fees_rub: "1000.00",
        oos_slippage_rub: "2000.00",
        oos_funding_rub: "1500.00",
        oos_net_pnl_rub: "45500.00",
        portfolio_max_dd_pct: "3.20",
        portfolio_max_dd_rub: "32000.00",
        stress_2x_net_pnl_rub: "41000.00",
        stress_2x_positive: true,
        fees_to_gross_pct: "9.00",
        cost_dominated: false,
        profitable_tickers: 2,
        total_tickers: 2,
        positive_oos_folds: 2,
        total_oos_folds: 3,
        oos_t_stat: "1.40",
        daily_sharpe: "1.10",
        daily_t_stat: "1.35",
        avg_pairwise_corr: "0.18",
        concurrent_overlap_pct: "25.00",
        rejected_portfolio_heat: 0,
        oos_deflated_t_stat: "1.20",
        stat_insignificant: false,
        isolated_peak: false,
        filter_reasons: [],
        passes_filters: true,
        meta_labeling_mode: "meta_gate",
        meta_model_kind: "l2_logistic",
        baseline_daily_t_stat: "0.90",
        ml_daily_t_stat: "1.35",
        delta_daily_t_stat: "0.45",
        baseline_max_dd_pct: "4.50",
        ml_max_dd_pct: "3.20",
        baseline_oos_net_pnl_rub: "30000.00",
        ml_filtered_signals_count: 11,
        ml_purged_train_events: 3,
        ml_improved_oos: true,
        per_ticker: [],
      },
      {
        candidate_id: "cand_ml_flat",
        timeframe: "4h",
        params: {
          strategy_id: "composite_regime_orchestrator",
          tp_atr_mult: "4.0",
          sl_atr_mult: "2.0",
          time_exit_bars: 24,
          session_filter: "all",
          rvol_min: null,
          zscore_threshold: null,
          commission_pct: "0.01",
        },
        tickers: ["IMOEXF", "CNYRUBF"],
        verdict: "REJECTED_OVERFIT",
        verdict_reason_ru: "Нет улучшения ML",
        oos_trades: 12,
        oos_expectancy_r: "-0.10",
        oos_gross_pnl_rub: "-5000.00",
        oos_fees_rub: "500.00",
        oos_slippage_rub: "600.00",
        oos_funding_rub: "300.00",
        oos_net_pnl_rub: "-6400.00",
        portfolio_max_dd_pct: "5.00",
        portfolio_max_dd_rub: "50000.00",
        stress_2x_net_pnl_rub: "-7800.00",
        stress_2x_positive: false,
        fees_to_gross_pct: null,
        cost_dominated: true,
        profitable_tickers: 0,
        total_tickers: 2,
        positive_oos_folds: 0,
        total_oos_folds: 2,
        oos_t_stat: "-0.50",
        daily_sharpe: "-0.30",
        daily_t_stat: "-0.40",
        avg_pairwise_corr: "0.20",
        concurrent_overlap_pct: "10.00",
        rejected_portfolio_heat: 0,
        oos_deflated_t_stat: null,
        stat_insignificant: true,
        isolated_peak: false,
        filter_reasons: [],
        passes_filters: false,
        meta_labeling_mode: "meta_gate",
        meta_model_kind: "l2_logistic",
        baseline_daily_t_stat: "-0.20",
        ml_daily_t_stat: "-0.40",
        delta_daily_t_stat: "-0.20",
        baseline_max_dd_pct: "4.80",
        ml_max_dd_pct: "5.00",
        baseline_oos_net_pnl_rub: "-4000.00",
        ml_filtered_signals_count: 5,
        ml_purged_train_events: 1,
        ml_improved_oos: false,
        per_ticker: [],
      },
    ],
  }),
}));

describe("Stage 15B BotsTournamentTab ML Meta-Labeling & Funding", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("sends per_instrument_asymmetric and ML Meta-Labeling mode and renders A/B drawer", async () => {
    const api = await import("../lib/api");
    render(<BotsTournamentTab ticker="IMOEXF" />);

    const searchTabBtn = await screen.findByRole("button", { name: /Поиск и Walk-Forward/i });
    fireEvent.click(searchTabBtn);

    const fundingSel = (await screen.findByTestId("bots-portfolio-funding")) as HTMLSelectElement;
    expect(fundingSel.value).toBe("per_instrument_asymmetric");

    const mlSel = screen.getByTestId("bots-portfolio-ml-mode") as HTMLSelectElement;
    fireEvent.change(mlSel, { target: { value: "meta_gate" } });

    const runBtn = screen.getByTestId("bots-portfolio-search-btn");
    fireEvent.click(runBtn);

    await waitFor(() => {
      expect(api.runBotsPortfolioSearch).toHaveBeenCalledWith(
        expect.objectContaining({
          funding_preset: "per_instrument_asymmetric",
          enable_meta_labeling: "meta_gate",
        }),
      );
    });

    await screen.findByTestId("bots-portfolio-report");
    expect(screen.getByText("ML Улучшил")).toBeTruthy();
    expect(screen.getByText("Без эффекта")).toBeTruthy();

    fireEvent.click(screen.getByTestId("portfolio-cand-cand_ml_ok"));
    const drawer = await screen.findByTestId("portfolio-candidate-drawer");
    expect(drawer.textContent).toContain("Отфильтровано: 11");
    expect(drawer.textContent).toContain("Purged train: 3");
    expect(drawer.textContent).toContain("0.90");
    expect(drawer.textContent).toContain("1.35");
  });
});
