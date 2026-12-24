import { createRef } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { BacktestLabTab } from "../components/BacktestLabTab";
import { BottomPanel } from "../components/BottomPanel";
import { CopilotPanel } from "../components/CopilotPanel";
import { OrderDiffCard } from "../components/OrderDiffCard";
import type {
  BacktestResult,
  BacktestStrategyMeta,
  MicrostructureSnapshot,
  OrderDiffView,
  Orderbook,
  RiskLimits,
  TapePrint,
} from "../types/api";

const mockFetchBacktestStrategies = vi.fn();
const mockRunBacktest = vi.fn();

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return {
    ...actual,
    fetchBacktestStrategies: (...args: unknown[]) => mockFetchBacktestStrategies(...args),
    runBacktest: (...args: unknown[]) => mockRunBacktest(...args),
  };
});

const SAMPLE_ORDERBOOK: Orderbook = {
  ticker: "SBER",
  bids: [
    { price: "285.00", quantity: 500, total_rub: "1425000.00" },
    { price: "284.90", quantity: 50, total_rub: "142450.00" },
  ],
  asks: [
    { price: "285.10", quantity: 60, total_rub: "171060.00" },
    { price: "285.20", quantity: 400, total_rub: "1140800.00" },
  ],
  spread_abs: "0.10",
  spread_pct: "0.0351",
  updated_at: "2026-12-19T12:00:00Z",
  source: "moex_live",
};

const SAMPLE_TAPE: TapePrint[] = [
  {
    ts: "2026-12-19T12:00:05Z",
    price: "285.10",
    lots: 10,
    side: "BUY",
    notional_rub: "28510.00",
  },
];

const SAMPLE_MICRO: MicrostructureSnapshot = {
  ticker: "SBER",
  spread_bps: "3.5",
  imbalance_ratio: "0.42",
  bid_volume: 550,
  ask_volume: 460,
  tape_buy_pressure_pct: "64.8",
  tape_prints_per_min: "18.2",
  median_level_volume: "120",
  wall_threshold_multiple: "3.0",
  walls: [
    {
      side: "BID",
      price: "285.00",
      lots: 500,
      notional_rub: "1425000.00",
      multiple_of_median: "3.4",
      distance_bps: "1.8",
    },
    {
      side: "ASK",
      price: "285.20",
      lots: 400,
      notional_rub: "1140800.00",
      multiple_of_median: "3.1",
      distance_bps: "5.2",
    },
  ],
  updated_at: "2026-12-19T12:00:05Z",
};

const SAMPLE_RISK_LIMITS: RiskLimits = {
  trading_halted: false,
  max_risk_per_trade_pct: "1.0",
  max_position_weight_pct: "25.0",
  max_position_pct: "25.0",
  daily_loss_limit_pct: "3.0",
  max_daily_loss_rub: "30000",
  max_trades_per_day: 8,
  cooldown_losses_trigger: 3,
  cooldown_minutes: 30,
  stock_commission_pct: "0.05",
  futures_commission_pct: "0.01",
};

function makeOrderDiff(overrides?: Partial<OrderDiffView>): OrderDiffView {
  return {
    id: "diff-s5-1",
    broker_mode: "paper",
    source: "copilot",
    status: "DRAFT",
    verdict: "WARN",
    ticker: "IMOEXF",
    ticker_name: "Фьючерс IMOEX",
    sector: "Фьючерсы",
    side: "sell",
    order_type: "MARKET",
    limit_price: null,
    lots: 2,
    quantity: 2,
    lot_size: 1,
    entry_price: "3000.00",
    stop_loss: "3050.00",
    take_profit: "2900.00",
    stop_distance_pct: "1.67",
    take_distance_pct: "-3.33",
    notional_rub: "60000.00",
    commission_rub: "6.00",
    total_cash_impact_rub: "0.00",
    risk_rub: "1000.00",
    risk_pct: "0.10",
    potential_profit_rub: "2000.00",
    risk_reward_ratio: "2.00",
    before: {
      cash_rub: "500000.00",
      position_lots: 0,
      position_qty: 0,
      position_value_rub: "0.00",
      ticker_weight_pct: "0.00",
      sector_weight_pct: "0.00",
    },
    after: {
      cash_rub: "499994.00",
      position_lots: -2,
      position_qty: -2,
      position_value_rub: "-60000.00",
      ticker_weight_pct: "6.00",
      sector_weight_pct: "6.00",
    },
    round_trip_commission_rub: "12.00",
    estimated_spread_cost_rub: "48.00",
    total_friction_rub: "60.00",
    friction_pct_of_target: "30.0",
    is_short_entry: true,
    checks: [
      { code: "THIN_SESSION_MARKET", severity: "WARN", message: "Вечерняя сессия — низкая ликвидность." },
      { code: "HIGH_FRICTION_RATIO", severity: "WARN", message: "Трение превышает 25% от цели." },
      { code: "ANTITILT_COOLDOWN", severity: "BLOCK", message: "Активна пауза после серии стопов." },
    ],
    execution: null,
    reason: "Шорт по пробою ORL",
    created_at: "2026-12-19T12:00:00Z",
    updated_at: "2026-12-19T12:00:00Z",
    executed_at: null,
    time_in_force: "DAY",
    ...overrides,
  };
}

const STRATEGIES: BacktestStrategyMeta[] = [
  { id: "ema_cross", name: "EMA Cross", description_ru: "EMA", default_params: {} },
  { id: "rsi_pullback", name: "RSI Pullback", description_ru: "RSI", default_params: {} },
  { id: "volume_breakout", name: "Volume Breakout", description_ru: "VOL", default_params: {} },
  { id: "bollinger_mean_reversion", name: "Bollinger Mean Reversion", description_ru: "BB", default_params: {} },
  { id: "vwap_reversion", name: "VWAP Reversion", description_ru: "VWAP", default_params: {} },
  { id: "orb_breakout", name: "ORB Breakout", description_ru: "ORB", default_params: {} },
  { id: "rvol_momentum", name: "RVOL Momentum", description_ru: "RVOL", default_params: {} },
];

const INTRADAY_RESULT: BacktestResult = {
  ticker: "SBER",
  strategy: "orb_breakout",
  strategy_name: "ORB Breakout",
  period_years: 1,
  start_date: "2026-11-01",
  end_date: "2026-12-19",
  bars_count: 1400,
  skip_high_vol_stress: false,
  stress_bars_skipped: 0,
  initial_capital_rub: "1000000.00",
  final_equity_rub: "1042500.00",
  total_return_pct: "4.25",
  cagr_pct: null,
  buy_and_hold_pct: "1.10",
  alpha_vs_bh_pct: "3.15",
  risk_free_benchmark_pct: "18.00",
  max_drawdown_pct: "1.90",
  sharpe_ratio: "2.15",
  win_rate_pct: "58.0",
  profit_factor: "1.75",
  trades_count: 12,
  total_commission_rub: "1450.75",
  eod_flat_exits: 4,
  timeframe: "5m",
  eod_flat: true,
  equity_curve: [
    { date: "2026-11-01T07:00:00Z", equity_rub: "1000000", buy_and_hold_rub: "1000000", drawdown_pct: "0" },
    { date: "2026-12-19T15:00:00Z", equity_rub: "1042500", buy_and_hold_rub: "1011000", drawdown_pct: "-0.5" },
  ],
  trades: [
    {
      entry_date: "2026-12-10T07:30:00Z",
      exit_date: "2026-12-10T15:40:00Z",
      entry_price: "284.00",
      exit_price: "286.50",
      lots: 10,
      quantity: 100,
      exit_reason: "eod_flat",
      pnl_rub: "250.00",
      pnl_pct: "0.88",
      commission_rub: "28.53",
    },
  ],
  ml_filter_note_ru: null,
};

beforeEach(() => {
  vi.clearAllMocks();
  mockFetchBacktestStrategies.mockResolvedValue(STRATEGIES);
  mockRunBacktest.mockResolvedValue(INTRADAY_RESULT);
});

describe("BottomPanel Stage 5 Microstructure & Risk Limits", () => {
  it("renders microstructure strip, imbalance bar, tape pressure, and wall badges", () => {
    render(
      <BottomPanel
        ticker="SBER"
        orderbook={SAMPLE_ORDERBOOK}
        microstructure={SAMPLE_MICRO}
        tape={SAMPLE_TAPE}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
      />,
    );

    const strip = screen.getByTestId("microstructure-strip");
    expect(strip).toHaveTextContent("3,5 б.п.");
    expect(strip).toHaveTextContent("+0,42");
    expect(strip).toHaveTextContent("64,8%");
    expect(strip).toHaveTextContent("18,2 принтов/мин");
    expect(strip).toHaveTextContent("Плотности: 2");

    const badges = screen.getAllByTestId("orderbook-wall-badge");
    expect(badges).toHaveLength(2);
    expect(badges[0]).toHaveTextContent("×3,4");
    expect(badges[1]).toHaveTextContent("×3,1");
    expect(screen.getByTestId("orderbook-panel")).toHaveTextContent("1 425 000 ₽");
  });

  it("handles null microstructure gracefully with em-dash fallbacks", () => {
    render(
      <BottomPanel
        ticker="SBER"
        orderbook={SAMPLE_ORDERBOOK}
        microstructure={null}
        tape={[]}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
      />,
    );

    const strip = screen.getByTestId("microstructure-strip");
    expect(strip).toHaveTextContent("— б.п.");
    expect(strip).toHaveTextContent("Плотности: 0");
    expect(screen.queryAllByTestId("orderbook-wall-badge")).toHaveLength(0);
  });

  it("renders and saves anti-tilt and commission risk limit fields", async () => {
    const onSaveRiskLimits = vi.fn().mockResolvedValue(undefined);
    render(
      <BottomPanel
        ticker="SBER"
        orderbook={SAMPLE_ORDERBOOK}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
        riskLimits={SAMPLE_RISK_LIMITS}
        onSaveRiskLimits={onSaveRiskLimits}
      />,
    );

    fireEvent.click(screen.getByTestId("bottom-tab-journal"));

    fireEvent.change(screen.getByTestId("risk-limit-max-trades"), { target: { value: "12" } });
    fireEvent.change(screen.getByTestId("risk-limit-cooldown-losses"), { target: { value: "2" } });
    fireEvent.change(screen.getByTestId("risk-limit-cooldown-minutes"), { target: { value: "45" } });
    fireEvent.change(screen.getByTestId("risk-limit-stock-commission"), { target: { value: "0,04" } });
    fireEvent.change(screen.getByTestId("risk-limit-futures-commission"), { target: { value: "0,015" } });

    fireEvent.click(screen.getByTestId("risk-limits-save-btn"));

    await waitFor(() => {
      expect(onSaveRiskLimits).toHaveBeenCalledWith({
        max_risk_per_trade_pct: "1.0",
        max_position_weight_pct: "25.0",
        daily_loss_limit_pct: "3.0",
        max_trades_per_day: 12,
        cooldown_losses_trigger: 2,
        cooldown_minutes: 45,
        stock_commission_pct: "0.04",
        futures_commission_pct: "0.015",
      });
    });
  });
});

describe("OrderDiffCard Stage 5 Short, Friction & Risk Badges", () => {
  it("renders short badge, friction row highlighted amber, and new Russian risk badges", () => {
    render(<OrderDiffCard diff={makeOrderDiff()} tradingHalted={false} />);

    expect(screen.getByTestId("order-side-badge")).toHaveTextContent("ПРОДАЖА / ШОРТ");
    expect(screen.getByTestId("order-short-pill")).toHaveTextContent("FORTS/ШОРТ");

    const friction = screen.getByTestId("order-diff-friction");
    expect(friction).toHaveTextContent("Трение (круг):");
    expect(friction).toHaveTextContent("12,00");
    expect(friction).toHaveTextContent("48,00");
    expect(friction).toHaveTextContent("60,00");
    expect(friction).toHaveTextContent("30,0% от цели");
    expect(friction).toHaveAttribute("data-high-friction", "true");
    expect(friction.innerHTML).toContain("#F59E0B");

    expect(screen.getByTestId("risk-check-badge-THIN_SESSION_MARKET")).toHaveTextContent("Тонкий рынок");
    expect(screen.getByTestId("risk-check-badge-HIGH_FRICTION_RATIO")).toHaveTextContent("Высокое трение");
    expect(screen.getByTestId("risk-check-badge-ANTITILT_COOLDOWN")).toHaveTextContent("Анти-тильт пауза");
  });

  it("renders plain ПРОДАЖА when sell is not a short entry", () => {
    render(
      <OrderDiffCard
        diff={makeOrderDiff({ is_short_entry: false, friction_pct_of_target: "5.0", checks: [] })}
        tradingHalted={false}
      />,
    );

    expect(screen.getByTestId("order-side-badge")).toHaveTextContent("ПРОДАЖА");
    expect(screen.queryByTestId("order-short-pill")).not.toBeInTheDocument();
    expect(screen.getByTestId("order-diff-friction").className).not.toContain("amber");
  });
});

describe("BacktestLabTab Stage 5 Intraday EOD Flat", () => {
  it("switches to intraday mode, runs orb_breakout with 5m and eod_flat=true, and renders KPIs + EOD Flat", async () => {
    render(<BacktestLabTab ticker="SBER" />);

    await waitFor(() => {
      expect(mockFetchBacktestStrategies).toHaveBeenCalled();
    });

    fireEvent.click(screen.getByTestId("bt-mode-intraday"));

    const select = screen.getByTestId("bt-strategy-select") as HTMLSelectElement;
    expect(select.textContent).toContain("VWAP Reversion");
    expect(select.textContent).toContain("ORB Breakout");
    expect(select.textContent).toContain("RVOL Momentum");

    const eodToggle = screen.getByTestId("bt-eod-flat-toggle") as HTMLInputElement;
    expect(eodToggle.checked).toBe(true);

    fireEvent.change(select, { target: { value: "orb_breakout" } });
    fireEvent.click(screen.getByTestId("bt-run-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("bt-kpi-row")).toBeInTheDocument();
    });

    expect(mockRunBacktest).toHaveBeenCalledWith(
      expect.objectContaining({
        ticker: "SBER",
        strategy: "orb_breakout",
        timeframe: "5m",
        eod_flat: true,
      }),
    );

    expect(screen.getByTestId("bt-kpi-commission")).toHaveTextContent("1 450,75 ₽");
    expect(screen.getByTestId("bt-eod-flat-count")).toHaveTextContent("EOD-закрытий: 4");
    expect(screen.getByText("EOD Flat")).toBeInTheDocument();
  });
});

describe("CopilotPanel Stage 5 Quick Chips & Mentions", () => {
  it("renders intraday/micro quick chips and @intraday / @IMOEXF autocomplete entries", () => {
    const inputRef = createRef<HTMLTextAreaElement>();
    render(
      <CopilotPanel
        open={true}
        activeTicker="SBER"
        timeframe="5m"
        hardware={null}
        mlStatus={null}
        inputRef={inputRef}
        onClose={vi.fn()}
      />,
    );

    const input = screen.getByTestId("copilot-input") as HTMLTextAreaElement;

    fireEvent.click(screen.getByTestId("quick-chip-intraday"));
    expect(input.value).toBe("Что в игре @intraday?");

    fireEvent.click(screen.getByTestId("quick-chip-micro"));
    expect(input.value).toBe("Плотности и VWAP @micro");

    fireEvent.change(input, { target: { value: "@int", selectionStart: 4 } });
    expect(screen.getByTestId("mention-autocomplete")).toHaveTextContent("@intraday");

    fireEvent.change(input, { target: { value: "@mic", selectionStart: 4 } });
    expect(screen.getByTestId("mention-autocomplete")).toHaveTextContent("@micro");

    fireEvent.change(input, { target: { value: "@ses", selectionStart: 4 } });
    expect(screen.getByTestId("mention-autocomplete")).toHaveTextContent("@session");

    fireEvent.change(input, { target: { value: "@IMO", selectionStart: 4 } });
    expect(screen.getByTestId("mention-autocomplete")).toHaveTextContent("@IMOEXF");
  });
});
