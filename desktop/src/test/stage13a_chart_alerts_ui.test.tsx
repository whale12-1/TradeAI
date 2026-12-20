import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

const mockCreatePriceLine = vi.fn(() => ({ applyOptions: vi.fn() }));
const mockRemovePriceLine = vi.fn();
const mockSeries = {
  setData: vi.fn(),
  update: vi.fn(),
  applyOptions: vi.fn(),
  setMarkers: vi.fn(),
  createPriceLine: mockCreatePriceLine,
  removePriceLine: mockRemovePriceLine,
  priceToCoordinate: vi.fn((price: number) => 300 - price),
  coordinateToPrice: vi.fn((y: number) => 300 - y * 0.2),
};

vi.mock("lightweight-charts", () => ({
  ColorType: { Solid: "solid" },
  CrosshairMode: { Normal: 0 },
  LineStyle: { Solid: 0, Dotted: 1, Dashed: 2 },
  createChart: vi.fn(() => ({
    addCandlestickSeries: vi.fn(() => mockSeries),
    addHistogramSeries: vi.fn(() => mockSeries),
    addLineSeries: vi.fn(() => mockSeries),
    timeScale: vi.fn(() => ({
      applyOptions: vi.fn(),
      fitContent: vi.fn(),
      setVisibleLogicalRange: vi.fn(),
      subscribeVisibleLogicalRangeChange: vi.fn(),
      unsubscribeVisibleLogicalRangeChange: vi.fn(),
      timeToCoordinate: vi.fn(() => 50),
      logicalToCoordinate: vi.fn(() => 50),
    })),
    priceScale: vi.fn(() => ({ applyOptions: vi.fn() })),
    applyOptions: vi.fn(),
    subscribeCrosshairMove: vi.fn(),
    unsubscribeCrosshairMove: vi.fn(),
    subscribeClick: vi.fn(),
    unsubscribeClick: vi.fn(),
    takeScreenshot: vi.fn(() => document.createElement("canvas")),
    remove: vi.fn(),
  })),
}));

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return {
    ...actual,
    previewRiskSize: vi.fn(async () => ({
      ticker: "SBER",
      side: "buy",
      entry_price: "300.00",
      stop_loss: "295.00",
      take_profit: "310.00",
      lots: 20,
      quantity: 200,
      lot_size: 10,
      point_value: "1",
      notional_rub: "60000.00",
      risk_rub: "1000.00",
      risk_pct: "0.10",
      potential_profit_rub: "2000.00",
      rr_ratio: "2.00",
      open_risk_rub: "0.00",
      open_risk_pct: "0.00",
      portfolio_heat_pct: "0.10",
      warnings: ["Тестовое предупреждение"],
      checks: [],
      verdict: "WARN",
    })),
    createOrderDiff: vi.fn(async () => ({
      id: "diff-rf-1",
      broker_mode: "paper",
      source: "chart_risk_first",
      status: "DRAFT",
      verdict: "OK",
      ticker: "SBER",
      ticker_name: "Сбербанк",
      sector: "Финансы",
      side: "buy",
      order_type: "LIMIT",
      limit_price: "300.00",
      lots: 20,
      quantity: 200,
      lot_size: 10,
      entry_price: "300.00",
      stop_loss: "295.00",
      take_profit: "310.00",
      notional_rub: "60000.00",
      commission_rub: "30.00",
      total_cash_impact_rub: "-60030.00",
      before: {
        cash_rub: "1000000.00",
        position_lots: 0,
        position_qty: 0,
        position_value_rub: "0.00",
        ticker_weight_pct: "0.00",
        sector_weight_pct: "0.00",
      },
      after: {
        cash_rub: "939970.00",
        position_lots: 20,
        position_qty: 200,
        position_value_rub: "60000.00",
        ticker_weight_pct: "6.00",
        sector_weight_pct: "6.00",
      },
      checks: [],
      created_at: "2026-12-18T10:00:00Z",
      updated_at: "2026-12-18T10:00:00Z",
    })),
    createAlert: vi.fn(async () => ({
      id: "alrt-1",
      ticker: "SBER",
      rule_type: "price_above",
      threshold: "305.00",
      mode: "one_shot",
      status: "ACTIVE",
      cooldown_sec: 300,
      note: null,
      trigger_count: 0,
      last_triggered_at: null,
      created_at: "2026-12-18T10:00:00Z",
      updated_at: "2026-12-18T10:00:00Z",
    })),
    updateAlert: vi.fn(async () => ({
      id: "alrt-1",
      ticker: "SBER",
      rule_type: "price_above",
      threshold: "305.00",
      mode: "one_shot",
      status: "DISABLED",
      cooldown_sec: 300,
      note: null,
      trigger_count: 0,
      last_triggered_at: null,
      created_at: "2026-12-18T10:00:00Z",
      updated_at: "2026-12-18T10:00:00Z",
    })),
    deleteAlert: vi.fn(async () => ({ deleted: true })),
  };
});

import { CandleChart } from "../components/CandleChart";
import { AlertsPanel } from "../components/AlertsPanel";
import * as api from "../lib/api";
import type { Candle, Quote } from "../types/api";

const SAMPLE_QUOTE: Quote = {
  ticker: "SBER",
  name: "Сбербанк",
  sector: "Финансы",
  lot_size: 10,
  last_price: "300.00",
  prev_close: "298.00",
  change_abs: "2.00",
  change_pct: "0.67",
  volume: "100000",
  updated_at: "2026-12-18T10:00:00Z",
  is_index: false,
};

const SAMPLE_CANDLES: Candle[] = [
  {
    ticker: "SBER",
    timeframe: "1d",
    ts: "2026-12-17T00:00:00Z",
    open: "297.00",
    high: "301.00",
    low: "296.00",
    close: "299.00",
    volume: "50000",
    ema20: "295.00",
    ema50: "290.00",
  },
  {
    ticker: "SBER",
    timeframe: "1d",
    ts: "2026-12-18T00:00:00Z",
    open: "299.00",
    high: "302.00",
    low: "298.00",
    close: "300.00",
    volume: "60000",
    ema20: "296.00",
    ema50: "291.00",
  },
];

describe("Stage 13A — Risk-First CandleChart & AlertsPanel", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("renders RegimeId badge, positions/orders lines, and Risk-First sizing badge creating DRAFT OrderDiff", async () => {
    const onRiskOrderCreated = vi.fn();
    render(
      <CandleChart
        ticker="SBER"
        quote={SAMPLE_QUOTE}
        timeframe="1d"
        candles={SAMPLE_CANDLES}
        loading={false}
        error={null}
        onChangeTimeframe={vi.fn()}
        regime={{
          ticker: "SBER",
          regime: "calm_trend_up",
          label_ru: "Спокойный рост",
          confidence_pct: 78,
          changed_at: "2026-12-10",
          strategy_hint_ru: "Трендовые стратегии стабильнее.",
          atr_pct: 1.5,
          trend_slope_pct: 4.2,
          volatility_pct: 22.1,
        }}
        positions={[
          {
            ticker: "SBER",
            name: "Сбербанк",
            quantity: 20,
            lots: 2,
            lot_size: 10,
            avg_price: "295.00",
            last_price: "300.00",
            market_value: "6000.00",
            unrealized_pnl: "100.00",
            unrealized_pnl_pct: "1.69",
            daily_pnl: "50.00",
          },
        ]}
        activeOrders={[
          {
            id: "ord-1",
            ticker: "SBER",
            ticker_name: "Сбербанк",
            side: "buy",
            order_type: "LIMIT",
            lots: 1,
            quantity: 10,
            lot_size: 10,
            limit_price: "292.00",
            reserved_cash_rub: "2920.00",
            reserved_shares: 0,
            status: "ACTIVE",
            created_at: "2026-12-18T09:00:00Z",
            updated_at: "2026-12-18T09:00:00Z",
            filled_at: null,
            cancelled_at: null,
            diff_id: null,
          },
        ]}
        onRiskOrderCreated={onRiskOrderCreated}
      />,
    );

    const regimeBadge = screen.getByTestId("chart-regime-badge");
    expect(regimeBadge).toHaveTextContent("Спокойный рост");
    expect(regimeBadge.getAttribute("data-regime")).toBe("calm_trend_up");
    expect(mockCreatePriceLine).toHaveBeenCalled();

    // Open Risk-First draggable handles
    fireEvent.click(screen.getByTestId("chart-risk-first-btn"));
    expect(screen.getByTestId("risk-handle-entry")).toBeInTheDocument();
    expect(screen.getByTestId("risk-handle-sl")).toBeInTheDocument();
    expect(screen.getByTestId("risk-handle-tp")).toBeInTheDocument();

    // Wait for debounced backend risk-size preview
    await waitFor(() => {
      expect(api.previewRiskSize).toHaveBeenCalled();
      expect(screen.getByTestId("risk-first-badge")).toHaveTextContent("20");
      expect(screen.getByTestId("risk-first-badge")).toHaveTextContent("2,00");
      expect(screen.getByTestId("risk-first-badge")).toHaveTextContent("0,10%");
    });

    // Create DRAFT OrderDiff in 1 click
    fireEvent.click(screen.getByTestId("risk-first-create-diff-btn"));
    await waitFor(() => {
      expect(api.createOrderDiff).toHaveBeenCalled();
      expect(onRiskOrderCreated).toHaveBeenCalled();
    });
  });

  it("creates, toggles, deletes alerts and switches to history view", async () => {
    const onRefresh = vi.fn();
    const onToggleSound = vi.fn();
    render(
      <AlertsPanel
        activeTicker="SBER"
        lastPrice="300.00"
        alerts={[
          {
            id: "alrt-1",
            ticker: "SBER",
            rule_type: "price_above",
            threshold: "305.00",
            mode: "one_shot",
            status: "ACTIVE",
            cooldown_sec: 300,
            note: "Пробой",
            trigger_count: 0,
            last_triggered_at: null,
            created_at: "2026-12-18T10:00:00Z",
            updated_at: "2026-12-18T10:00:00Z",
          },
        ]}
        events={[
          {
            id: "aev-1",
            alert_id: "alrt-1",
            ticker: "SBER",
            rule_type: "price_above",
            threshold: "305.00",
            trigger_value: "305.50",
            message: "Алерт SBER: цена 305.5 ≥ 305",
            triggered_at: "2026-12-18T10:05:00Z",
          },
        ]}
        soundEnabled={true}
        onToggleSound={onToggleSound}
        onRefresh={onRefresh}
      />,
    );

    fireEvent.change(screen.getByTestId("alert-threshold-input"), {
      target: { value: "310,50" },
    });
    fireEvent.click(screen.getByTestId("alert-create-btn"));
    await waitFor(() => {
      expect(api.createAlert).toHaveBeenCalledWith(
        expect.objectContaining({
          ticker: "SBER",
          rule_type: "price_above",
          threshold: "310.50",
        }),
      );
      expect(onRefresh).toHaveBeenCalled();
    });

    fireEvent.click(screen.getByTestId("alert-toggle-alrt-1"));
    await waitFor(() => expect(api.updateAlert).toHaveBeenCalledWith("alrt-1", { status: "DISABLED" }));

    fireEvent.click(screen.getByTestId("alert-delete-alrt-1"));
    await waitFor(() => expect(api.deleteAlert).toHaveBeenCalledWith("alrt-1"));

    fireEvent.click(screen.getByTestId("alerts-sound-toggle"));
    expect(onToggleSound).toHaveBeenCalled();

    fireEvent.click(screen.getByTestId("alerts-subtab-history"));
    expect(screen.getByTestId("alert-event-row-aev-1")).toHaveTextContent("Алерт SBER");
  });
});
