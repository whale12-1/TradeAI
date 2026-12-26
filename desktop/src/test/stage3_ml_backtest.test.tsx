import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { BacktestLabTab } from "../components/BacktestLabTab";
import { BottomPanel } from "../components/BottomPanel";
import { MlDiagnosticsTab } from "../components/MlDiagnosticsTab";
import type {
  BacktestResult,
  BacktestStrategyMeta,
  MarketRegimeView,
  PortfolioDiagnosticsView,
  TickerDiagnosticsResponse,
} from "../types/api";

const mockFetchTickerDiagnostics = vi.fn();
const mockFetchPortfolioDiagnostics = vi.fn();
const mockFetchMlRegimes = vi.fn();
const mockFetchBacktestStrategies = vi.fn();
const mockRunBacktest = vi.fn();

vi.mock("../lib/api", () => ({
  fetchTickerDiagnostics: (...args: unknown[]) => mockFetchTickerDiagnostics(...args),
  fetchPortfolioDiagnostics: (...args: unknown[]) => mockFetchPortfolioDiagnostics(...args),
  fetchMlRegimes: (...args: unknown[]) => mockFetchMlRegimes(...args),
  fetchBacktestStrategies: (...args: unknown[]) => mockFetchBacktestStrategies(...args),
  runBacktest: (...args: unknown[]) => mockRunBacktest(...args),
  fetchNews: vi.fn().mockResolvedValue({ items: [], count: 0 }),
  fetchNewsSources: vi.fn().mockResolvedValue({ sources: [], count: 0 }),
  fetchRecorderStatus: vi.fn().mockResolvedValue({
    enabled: true,
    market_snapshots_count: 0,
    news_events_count: 0,
    labeled_count: 0,
    pending_count: 0,
    disk_bytes: 0,
    disk_kb: 0,
    disk_mb: 0,
    max_days: 90,
    max_mb: 512,
    ml_ready: false,
    ml_readiness_note_ru: "Сбор данных",
    category_summary: [],
    last_snapshot_at: null,
    last_labeled_at: null,
  }),
}));

const SAMPLE_IMOEX_REGIME: MarketRegimeView = {
  ticker: "IMOEX",
  regime: "calm_trend_up",
  label_ru: "Спокойный рост",
  confidence_pct: 78,
  changed_at: "2026-04-01T10:00:00Z",
  strategy_hint_ru: "Работа по тренду",
  atr_pct: 1.2,
  trend_slope_pct: 0.45,
  volatility_pct: 18.5,
};

const SAMPLE_TICKER_REGIME: MarketRegimeView = {
  ticker: "SBER",
  regime: "high_vol_stress",
  label_ru: "Стресс волатильности",
  confidence_pct: 84,
  changed_at: "2026-04-02T10:00:00Z",
  strategy_hint_ru: "Снижать размер позиции",
  atr_pct: 3.1,
  trend_slope_pct: -0.9,
  volatility_pct: 42.0,
};

function makeMatch(idx: number) {
  return {
    ticker: idx % 2 === 0 ? "SBER" : "LKOH",
    date: `2025-0${idx + 1}-15`,
    similarity_pct: 92 - idx * 3,
    outcome_5d_pct: idx % 2 === 0 ? 1.5 : -0.8,
    outcome_10d_pct: idx % 2 === 0 ? 3.2 : -1.4,
    outcome_20d_pct: idx % 2 === 0 ? 5.6 : -2.1,
    max_drawdown_10d_pct: -2.4,
    preview_series: [
      97, 97.5, 98, 97.8, 98.2, 98.5, 99, 98.7, 99.1, 99.4, 99.2, 99.6, 99.8, 100.1, 99.9,
      100, 100.6, 101.2, 100.9, 101.8, 102.3, 102.1, 102.8, 103.0, 103.4, idx % 2 === 0 ? 103.8 : 98.5,
    ],
    match_index: 15,
  };
}

const BASE_DIAGNOSTICS: TickerDiagnosticsResponse = {
  ticker: "SBER",
  regime: SAMPLE_TICKER_REGIME,
  ml_status_mode: "cnn_embedding",
  disclaimer_ru: "Справочный расчёт",
  analogues: {
    ticker: "SBER",
    query_start_date: "2026-03-01",
    query_end_date: "2026-04-01",
    mode: "cnn_embedding",
    total_candidates: 420,
    top_k: 5,
    horizons: [
      {
        horizon_days: 5,
        sample_count: 20,
        positive_pct: 55,
        p10_pct: -2.5,
        p50_pct: 0.9,
        p90_pct: 4.1,
        median_mae_pct: -1.4,
      },
      {
        horizon_days: 10,
        sample_count: 20,
        positive_pct: 62,
        p10_pct: -4.2,
        p50_pct: 2.3,
        p90_pct: 7.8,
        median_mae_pct: -2.2,
      },
      {
        horizon_days: 20,
        sample_count: 20,
        positive_pct: 70,
        p10_pct: -6.0,
        p50_pct: 4.8,
        p90_pct: 12.4,
        median_mae_pct: -3.1,
      },
    ],
    matches: [0, 1, 2, 3, 4].map(makeMatch),
    summary_ru: "Исторические окна умеренно позитивны на горизонте 10–20 дней.",
  },
  stop_noise: null,
};

const DIAGNOSTICS_WITH_STOP: TickerDiagnosticsResponse = {
  ...BASE_DIAGNOSTICS,
  stop_noise: {
    ticker: "SBER",
    entry_price: "285.00",
    stop_loss: "281.00",
    side: "buy",
    atr_14: "5.20",
    atr_14_pct: 1.82,
    stop_distance_atr: 0.77,
    noise_hit_prob_pct: 72,
    noise_hit_prob_1d_pct: 38,
    noise_hit_prob_3d_pct: 59,
    noise_hit_prob_5d_pct: 72,
    safe_stop_price: "274.60",
    noise_band_low: "277.20",
    noise_band_high: "292.80",
    in_noise_zone: true,
    comment_ru: "Стоп внутри зоны дневного шума.",
  },
};

const PORTFOLIO_DIAG: PortfolioDiagnosticsView = {
  tickers: ["SBER", "VTBR"],
  window_days: 60,
  matrix: [
    [1.0, 0.84],
    [0.84, 1.0],
  ],
  avg_correlation: 0.84,
  diversification_warning: true,
  warning_text_ru: "Высокая корреляция банковского сектора (> 0,75)",
  sector_concentration: [
    { sector: "Финансы", tickers: ["SBER", "VTBR"], weight_pct: 100 },
  ],
};

const STRATEGIES: BacktestStrategyMeta[] = [
  { id: "ema_cross", name: "EMA Cross", description_ru: "Пересечение EMA", default_params: {} },
  { id: "rsi_pullback", name: "RSI Pullback", description_ru: "Откат RSI", default_params: {} },
  { id: "volume_breakout", name: "Volume Breakout", description_ru: "Пробой объёма", default_params: {} },
  {
    id: "bollinger_mean_reversion",
    name: "Bollinger Mean Reversion",
    description_ru: "Возврат к средней",
    default_params: {},
  },
];

const BACKTEST_RESULT: BacktestResult = {
  ticker: "SBER",
  strategy: "rsi_pullback",
  strategy_name: "RSI Pullback",
  period_years: 3,
  start_date: "2023-04-01",
  end_date: "2026-04-01",
  bars_count: 750,
  skip_high_vol_stress: true,
  stress_bars_skipped: 42,
  initial_capital_rub: "1000000.00",
  final_equity_rub: "1285400.00",
  total_return_pct: "28.54",
  cagr_pct: "8.73",
  buy_and_hold_pct: "19.10",
  alpha_vs_bh_pct: "9.44",
  risk_free_benchmark_pct: "18.00",
  max_drawdown_pct: "11.20",
  sharpe_ratio: "1.34",
  win_rate_pct: "61.5",
  profit_factor: "1.82",
  trades_count: 13,
  equity_curve: [
    { date: "2023-04-01", equity_rub: "1000000", buy_and_hold_rub: "1000000", drawdown_pct: "0" },
    { date: "2024-04-01", equity_rub: "1120000", buy_and_hold_rub: "1075000", drawdown_pct: "-2.1" },
    { date: "2025-04-01", equity_rub: "1195000", buy_and_hold_rub: "1140000", drawdown_pct: "-4.5" },
    { date: "2026-04-01", equity_rub: "1285400", buy_and_hold_rub: "1191000", drawdown_pct: "-1.0" },
  ],
  trades: [
    {
      entry_date: "2024-01-15",
      exit_date: "2024-02-02",
      entry_price: "270.00",
      exit_price: "297.00",
      lots: 10,
      quantity: 100,
      exit_reason: "take_profit",
      pnl_rub: "2700.00",
      pnl_pct: "10.00",
      commission_rub: "28.35",
    },
    {
      entry_date: "2024-06-10",
      exit_date: "2024-06-21",
      entry_price: "310.00",
      exit_price: "294.50",
      lots: 10,
      quantity: 100,
      exit_reason: "stop_loss",
      pnl_rub: "-1550.00",
      pnl_pct: "-5.00",
      commission_rub: "30.22",
    },
  ],
  ml_filter_note_ru: "Пропущено 42 стрессовых бара",
};

beforeEach(() => {
  vi.clearAllMocks();
  mockFetchTickerDiagnostics.mockImplementation((_tk: string, params?: { stop_loss?: string }) =>
    Promise.resolve(params?.stop_loss ? DIAGNOSTICS_WITH_STOP : BASE_DIAGNOSTICS),
  );
  mockFetchPortfolioDiagnostics.mockResolvedValue(PORTFOLIO_DIAG);
  mockFetchMlRegimes.mockResolvedValue([SAMPLE_IMOEX_REGIME, SAMPLE_TICKER_REGIME]);
  mockFetchBacktestStrategies.mockResolvedValue(STRATEGIES);
  mockRunBacktest.mockResolvedValue(BACKTEST_RESULT);
});

describe("MlDiagnosticsTab", () => {
  it("renders regimes, switches horizons, renders 5 SVG analogues, checks stop noise and emits chart annotations", async () => {
    const onShowNoiseBound = vi.fn();

    render(
      <MlDiagnosticsTab
        ticker="SBER"
        regimes={{ IMOEX: SAMPLE_IMOEX_REGIME }}
        selectionStartDate="2026-03-01"
        selectionEndDate="2026-04-01"
        onShowNoiseBound={onShowNoiseBound}
      />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("ml-ticker-regime-badge")).toHaveTextContent("Стресс волатильности");
    });

    expect(screen.getByTestId("ml-imoex-regime-badge")).toHaveTextContent("Спокойный рост");
    expect(screen.getByTestId("ml-mode-pill")).toHaveTextContent("1D-CNN");
    expect(screen.getByTestId("ml-selection-badge")).toHaveTextContent("Выделенный участок");

    // 5 analogue mini-charts
    expect(screen.getAllByTestId("ml-analogue-svg")).toHaveLength(5);

    // Correlation heatmap & warning
    await waitFor(() => {
      expect(screen.getByTestId("ml-corr-matrix")).toBeInTheDocument();
    });
    expect(screen.getByTestId("ml-diversification-warning")).toHaveTextContent("0,75");

    // Switch horizons 5 / 10 / 20
    fireEvent.click(screen.getByTestId("ml-horizon-5"));
    expect(screen.getByText(/P10: −2,5%/)).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("ml-horizon-20"));
    expect(screen.getByText(/P10: −6,0%/)).toBeInTheDocument();

    // Check stop noise & show on chart
    fireEvent.change(screen.getByTestId("ml-stop-input"), { target: { value: "281,0" } });
    fireEvent.click(screen.getByTestId("ml-check-stop-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("ml-stop-noise-result")).toHaveTextContent("72%");
    });
    expect(mockFetchTickerDiagnostics).toHaveBeenLastCalledWith(
      "SBER",
      expect.objectContaining({ stop_loss: "281.0" }),
    );

    fireEvent.click(screen.getByTestId("ml-show-noise-btn"));
    expect(onShowNoiseBound).toHaveBeenCalledTimes(1);
    const emitted = onShowNoiseBound.mock.calls[0]?.[0];
    expect(emitted).toHaveLength(3);
    expect(emitted[2]).toMatchObject({ kind: "stop_suggestion", price: "274.60" });
  });
});

describe("BacktestLabTab", () => {
  it("runs rsi_pullback with ML filter, displays KPIs & SVG equity curve, and toggles trades on chart", async () => {
    const onShowBacktestTrades = vi.fn();

    render(
      <BacktestLabTab
        ticker="SBER"
        onShowBacktestTrades={onShowBacktestTrades}
        showingBacktestTrades={false}
      />,
    );

    await waitFor(() => {
      expect(mockFetchBacktestStrategies).toHaveBeenCalled();
    });

    fireEvent.change(screen.getByTestId("bt-strategy-select"), {
      target: { value: "rsi_pullback" },
    });
    fireEvent.click(screen.getByTestId("bt-ml-filter-toggle"));
    fireEvent.click(screen.getByTestId("bt-run-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("bt-kpi-row")).toBeInTheDocument();
    });

    expect(mockRunBacktest).toHaveBeenCalledWith(
      expect.objectContaining({
        ticker: "SBER",
        strategy: "rsi_pullback",
        skip_high_vol_stress: true,
        stop_loss_pct: "5.0",
        take_profit_pct: "10.0",
      }),
    );

    expect(screen.getByTestId("bt-kpi-row")).toHaveTextContent("+28,54%");
    expect(screen.getByTestId("bt-kpi-row")).toHaveTextContent("−42 стр.");
    expect(screen.getByTestId("bt-equity-svg")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("bt-show-trades-btn"));
    expect(onShowBacktestTrades).toHaveBeenCalledWith(BACKTEST_RESULT.trades, "SBER");
  });
});

describe("BottomPanel expand toggle", () => {
  it("toggles height between compact and expanded", async () => {
    const { container } = render(
      <BottomPanel
        ticker="SBER"
        orderbook={null}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
      />,
    );

    const section = container.querySelector("section");
    expect(section?.className).toContain("h-[232px]");

    fireEvent.click(screen.getByTestId("bottom-panel-expand-btn"));
    expect(section?.className).toContain("h-[390px]");

    fireEvent.click(screen.getByTestId("bottom-panel-expand-btn"));
    expect(section?.className).toContain("h-[232px]");

    await waitFor(() => expect(section).toBeInTheDocument());
  });
});
