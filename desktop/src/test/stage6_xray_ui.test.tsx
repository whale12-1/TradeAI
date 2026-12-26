import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { OrderDiffView, XraySummaryResponse } from "../types/api";

const apiMocks = vi.hoisted(() => ({
  fetchXraySummary: vi.fn(),
  importXrayDemo: vi.fn(),
  importXrayPaper: vi.fn(),
  importXrayTinvest: vi.fn(),
  trainXrayMetaModel: vi.fn(),
  clearXrayTrades: vi.fn(),
  fetchPostTradeTrades: vi.fn(),
  runPostTradeCoach: vi.fn(),
}));

vi.mock("../lib/api", () => apiMocks);
vi.mock("../lib/aiAdvisorApi", () => ({
  fetchPreTradeCoach: vi.fn((_req: unknown, signal?: AbortSignal) => new Promise(() => {
    signal?.addEventListener("abort", () => undefined, { once: true });
  })),
}));

import { AccountXrayTab } from "../components/AccountXrayTab";
import { OrderDiffCard } from "../components/OrderDiffCard";

const EMPTY_SUMMARY: XraySummaryResponse = {
  total_trades: 0,
  win_count: 0,
  loss_count: 0,
  win_rate_pct: "0.00",
  profit_factor: "0.00",
  gross_pnl_rub: "0.00",
  total_commission_rub: "0.00",
  actual_net_pnl_rub: "0.00",
  avg_win_rub: "0.00",
  avg_loss_rub: "0.00",
  avg_hold_minutes: 0,
  by_session: [],
  by_hour: [],
  by_ticker: [],
  by_hold_bucket: [],
  by_tilt_reentry: [],
  leaks: [],
  what_if: {
    actual_net_pnl_rub: "0.00",
    filtered_net_pnl_rub: "0.00",
    saved_rub: "0.00",
    excluded_trades_count: 0,
    excluded_leak_ids: [],
    equity_curve: [],
  },
  has_trades: false,
  source_counts: { demo: 0, paper: 0, tinvest: 0 },
  model_status: {
    status: "not_trained",
    is_trained: false,
    engine: "catboost",
    min_trades: 30,
    trades_count: 0,
    train_count: 0,
    val_count: 0,
    train_time_ms: null,
    val_auc: null,
    val_accuracy: null,
    val_precision_top_bucket: null,
    val_pnl_baseline_rub: "0.00",
    val_pnl_filtered_rub: "0.00",
    val_pnl_saved_rub: "0.00",
    model_path: null,
    trained_at: null,
  },
};

const DEMO_SUMMARY: XraySummaryResponse = {
  total_trades: 180,
  win_count: 92,
  loss_count: 88,
  win_rate_pct: "51.11",
  profit_factor: "1.18",
  gross_pnl_rub: "28500.00",
  total_commission_rub: "14200.00",
  actual_net_pnl_rub: "14300.00",
  avg_win_rub: "1650.00",
  avg_loss_rub: "-1290.00",
  avg_hold_minutes: 42,
  by_session: [
    {
      key: "MAIN",
      label_ru: "Основная",
      trades_count: 110,
      win_count: 66,
      win_rate_pct: "60.00",
      profit_factor: "1.65",
      gross_pnl_rub: "39000.00",
      commission_rub: "8200.00",
      net_pnl_rub: "30800.00",
      avg_pnl_rub: "280.00",
    },
    {
      key: "EVENING",
      label_ru: "Вечерняя",
      trades_count: 45,
      win_count: 15,
      win_rate_pct: "33.33",
      profit_factor: "0.52",
      gross_pnl_rub: "-9500.00",
      commission_rub: "4000.00",
      net_pnl_rub: "-13500.00",
      avg_pnl_rub: "-300.00",
    },
  ],
  by_hour: [],
  by_ticker: [],
  by_hold_bucket: [],
  by_tilt_reentry: [],
  leaks: [
    {
      id: "leak_reentry_15m",
      title_ru: "Повторный вход < 15 мин",
      description_ru: "Тильт-перевходы сразу после убытка",
      segment_type: "tilt",
      segment_key: "reentry_15m",
      trades_count: 28,
      win_rate_pct: "28.57",
      net_pnl_rub: "-18450.00",
      commission_rub: "2950.00",
    },
    {
      id: "leak_evening",
      title_ru: "Вечерняя сессия",
      description_ru: "Низкая ликвидность и широкий спред",
      segment_type: "session",
      segment_key: "EVENING",
      trades_count: 45,
      win_rate_pct: "33.33",
      net_pnl_rub: "-13500.00",
      commission_rub: "4000.00",
    },
  ],
  what_if: {
    actual_net_pnl_rub: "14300.00",
    filtered_net_pnl_rub: "46250.00",
    saved_rub: "31950.00",
    excluded_trades_count: 61,
    excluded_leak_ids: ["leak_reentry_15m", "leak_evening"],
    equity_curve: [
      { idx: 1, ts: "2026-10-01T10:15:00Z", actual_equity_rub: "1200.00", filtered_equity_rub: "1200.00" },
      { idx: 2, ts: "2026-10-02T19:40:00Z", actual_equity_rub: "-4500.00", filtered_equity_rub: "1200.00" },
      { idx: 3, ts: "2026-10-05T12:10:00Z", actual_equity_rub: "14300.00", filtered_equity_rub: "46250.00" },
    ],
  },
  has_trades: true,
  source_counts: { demo: 180, paper: 0, tinvest: 0 },
  model_status: {
    status: "not_trained",
    is_trained: false,
    engine: "catboost",
    min_trades: 30,
    trades_count: 180,
    train_count: 0,
    val_count: 0,
    train_time_ms: null,
    val_auc: null,
    val_accuracy: null,
    val_precision_top_bucket: null,
    val_pnl_baseline_rub: "0.00",
    val_pnl_filtered_rub: "0.00",
    val_pnl_saved_rub: "0.00",
    model_path: null,
    trained_at: null,
  },
};

const TRAINED_SUMMARY: XraySummaryResponse = {
  ...DEMO_SUMMARY,
  model_status: {
    status: "trained",
    is_trained: true,
    engine: "catboost",
    min_trades: 30,
    trades_count: 180,
    train_count: 135,
    val_count: 45,
    train_time_ms: 840,
    val_auc: 0.74,
    val_accuracy: 0.689,
    val_precision_top_bucket: 0.78,
    val_pnl_baseline_rub: "3100.00",
    val_pnl_filtered_rub: "14900.00",
    val_pnl_saved_rub: "11800.00",
    model_path: "data/models/personal_meta.cbm",
    trained_at: "2026-12-19T18:00:00Z",
  },
};

function makeOrderDiff(overrides: Partial<OrderDiffView> = {}): OrderDiffView {
  return {
    id: "diff-stage6-1",
    broker_mode: "paper",
    source: "copilot",
    status: "DRAFT",
    verdict: "WARN",
    ticker: "SBER",
    ticker_name: "Сбербанк",
    sector: "Финансы",
    side: "buy",
    order_type: "LIMIT",
    limit_price: "285.00",
    lots: 5,
    quantity: 50,
    lot_size: 10,
    entry_price: "285.00",
    stop_loss: "280.00",
    take_profit: "296.00",
    stop_distance_pct: "-1.75",
    take_distance_pct: "3.86",
    notional_rub: "14250.00",
    commission_rub: "7.13",
    total_cash_impact_rub: "14257.13",
    risk_rub: "250.00",
    risk_pct: "0.25",
    potential_profit_rub: "550.00",
    risk_reward_ratio: "2.20",
    before: {
      cash_rub: "1000000.00",
      position_lots: 0,
      position_qty: 0,
      position_value_rub: "0.00",
      ticker_weight_pct: "0.00",
      sector_weight_pct: "0.00",
    },
    after: {
      cash_rub: "985742.87",
      position_lots: 5,
      position_qty: 50,
      position_value_rub: "14250.00",
      ticker_weight_pct: "1.43",
      sector_weight_pct: "1.43",
    },
    checks: [],
    execution: null,
    reason: "Тест мета-модели",
    created_at: "2026-12-19T19:00:00Z",
    updated_at: "2026-12-19T19:00:00Z",
    executed_at: null,
    time_in_force: "DAY",
    ...overrides,
  };
}

describe("Stage 6 — AccountXrayTab", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.fetchXraySummary.mockResolvedValue(EMPTY_SUMMARY);
    apiMocks.importXrayDemo.mockResolvedValue(DEMO_SUMMARY);
    apiMocks.importXrayPaper.mockResolvedValue(DEMO_SUMMARY);
    apiMocks.importXrayTinvest.mockRejectedValue(new Error("Т-Инвестиции не подключены"));
    apiMocks.trainXrayMetaModel.mockResolvedValue(TRAINED_SUMMARY);
    apiMocks.clearXrayTrades.mockResolvedValue(EMPTY_SUMMARY);
    apiMocks.fetchPostTradeTrades.mockResolvedValue({ items: [] });
    apiMocks.runPostTradeCoach.mockResolvedValue({
      facts: {},
      provider: "deterministic",
      coach_markdown: "ok",
    });
  });

  it("shows empty state, imports demo trades, renders KPIs, SVG curve, leaks and sessions", async () => {
    render(<AccountXrayTab />);

    expect(await screen.findByTestId("xray-empty-state")).toBeInTheDocument();
    const trainBtn = screen.getByTestId("xray-train-btn");
    expect(trainBtn).toBeDisabled();

    fireEvent.click(screen.getByTestId("xray-import-demo-btn"));

    await waitFor(() => {
      expect(apiMocks.importXrayDemo).toHaveBeenCalledWith(180);
    });

    expect(await screen.findByTestId("xray-equity-svg")).toBeInTheDocument();
    expect(screen.getByTestId("xray-kpi-actual")).toHaveTextContent("+14");
    expect(screen.getByTestId("xray-kpi-whatif")).toHaveTextContent("+46");
    expect(screen.getByTestId("xray-kpi-whatif")).toHaveTextContent("Экономия:");
    expect(screen.getByTestId("xray-kpi-whatif")).toHaveTextContent("+31");
    expect(screen.getByTestId("xray-kpi-wr")).toHaveTextContent("51,1%");
    expect(screen.getByTestId("xray-kpi-pf")).toHaveTextContent("1,18");
    expect(screen.getByTestId("xray-kpi-comm")).toHaveTextContent("14");

    const leakCards = screen.getAllByTestId("xray-leak-card");
    expect(leakCards).toHaveLength(2);
    expect(leakCards[0]).toHaveTextContent("Повторный вход < 15 мин");
    expect(leakCards[0]).toHaveTextContent("28 сделок");
    expect(leakCards[0]).toHaveTextContent("WR 28%");

    expect(screen.getByTestId("xray-session-row-MAIN")).toHaveTextContent("Основная");
    expect(screen.getByTestId("xray-session-row-EVENING")).toHaveTextContent("Вечерняя");
    expect(screen.getByTestId("xray-train-btn")).not.toBeDisabled();
  });

  it("trains personal ML model and displays CatBoost badge and OOS ROC-AUC", async () => {
    const onModelTrained = vi.fn();
    apiMocks.fetchXraySummary.mockResolvedValue(DEMO_SUMMARY);

    render(<AccountXrayTab onModelTrained={onModelTrained} />);

    const trainBtn = await screen.findByTestId("xray-train-btn");
    expect(trainBtn).not.toBeDisabled();

    fireEvent.click(trainBtn);

    await waitFor(() => {
      expect(apiMocks.trainXrayMetaModel).toHaveBeenCalledTimes(1);
    });

    expect(await screen.findByTestId("xray-model-engine-badge")).toHaveTextContent("CatBoost");
    expect(screen.getByTestId("xray-model-auc")).toHaveTextContent("0,74");
    expect(screen.getByTestId("xray-model-status")).toHaveTextContent("68,9%");
    expect(screen.getByTestId("xray-model-status")).toHaveTextContent("840");
    expect(onModelTrained).toHaveBeenCalledWith(TRAINED_SUMMARY);
  });

  it("shows inline error banner when T-Invest import fails", async () => {
    render(<AccountXrayTab />);
    await screen.findByTestId("xray-empty-state");

    fireEvent.click(screen.getByTestId("xray-import-tinvest-btn"));

    const banner = await screen.findByTestId("xray-error-banner");
    expect(banner).toHaveTextContent("Т-Инвестиции не подключены");
  });
});

describe("Stage 6 — OrderDiffCard personal_meta", () => {
  it("renders low score (35%) with rose tone, factor chips, and LOW_PERSONAL_EDGE badge", () => {
    const diff = makeOrderDiff({
      verdict: "WARN",
      personal_meta: {
        win_prob_pct: 35,
        verdict: "WEAK",
        engine: "catboost",
        top_factors: [
          { key: "reentry", label: "Повтор < 15 мин", contribution_pp: -16 },
          { key: "session", label: "Основная сессия", contribution_pp: 11 },
        ],
      },
      checks: [
        {
          code: "LOW_PERSONAL_EDGE",
          severity: "WARN",
          message: "Личная модель оценивает вероятность прибыли всего в 35%",
        },
      ],
    });

    render(<OrderDiffCard diff={diff} />);

    const box = screen.getByTestId("order-personal-meta");
    expect(box).toHaveAttribute("data-tone", "rose");
    expect(box).toHaveTextContent("Личный ML-скор: 35%");
    expect(box).toHaveTextContent("CatBoost");
    expect(box).toHaveTextContent("WEAK");
    expect(screen.getByTestId("order-personal-meta-low-edge")).toHaveTextContent("LOW_PERSONAL_EDGE");
    expect(screen.getByTestId("risk-check-badge-LOW_PERSONAL_EDGE")).toHaveTextContent(
      "Низкий личный edge",
    );

    const factors = screen.getAllByTestId("order-personal-meta-factor");
    expect(factors).toHaveLength(2);
    expect(factors[0]).toHaveTextContent("−16% Повтор < 15 мин");
    expect(factors[1]).toHaveTextContent("+11% Основная сессия");
  });

  it("renders high score (>= 58%) with emerald tone", () => {
    const diff = makeOrderDiff({
      verdict: "OK",
      personal_meta: {
        win_prob_pct: 64,
        verdict: "STRONG",
        engine: "hgb",
        top_factors: [
          { key: "session", label: "Основная сессия", contribution_pp: 11.5 },
        ],
      },
    });

    render(<OrderDiffCard diff={diff} />);

    const box = screen.getByTestId("order-personal-meta");
    expect(box).toHaveAttribute("data-tone", "emerald");
    expect(box).toHaveTextContent("Личный ML-скор: 64%");
    expect(box).toHaveTextContent("HGB");
    expect(box).toHaveTextContent("STRONG");
    expect(box).toHaveTextContent("+11,5% Основная сессия");
    expect(screen.queryByTestId("order-personal-meta-low-edge")).not.toBeInTheDocument();
  });

  it("hides personal_meta section when null or undefined", () => {
    const { rerender } = render(<OrderDiffCard diff={makeOrderDiff({ personal_meta: null })} />);
    expect(screen.queryByTestId("order-personal-meta")).not.toBeInTheDocument();

    rerender(<OrderDiffCard diff={makeOrderDiff({ personal_meta: undefined })} />);
    expect(screen.queryByTestId("order-personal-meta")).not.toBeInTheDocument();
  });
});
