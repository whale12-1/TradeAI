import { createRef } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { OrderDiffCard } from "../components/OrderDiffCard";
import { CopilotPanel } from "../components/CopilotPanel";
import { LeftSidebar } from "../components/LeftSidebar";
import type {
  ChartAnnotation,
  ChartContext,
  CopilotMessageView,
  HardwareTelemetry,
  MarketRegimeView,
  OrderDiffView,
  Quote,
} from "../types/api";

const SAMPLE_HW: HardwareTelemetry = {
  os_name: "Windows 11",
  cpu_model: "AMD Ryzen 7 8845H",
  physical_cores: 8,
  logical_cores: 16,
  ram_total_gb: 27.8,
  ram_used_gb: 13.5,
  ram_free_gb: 14.3,
  ram_percent: 48.6,
  gpus: [
    {
      name: "AMD Radeon 780M Graphics",
      vram_total_gb: 4.0,
      vram_free_gb: null,
      driver_version: "32.0",
      cuda_available: false,
      backend: "vulkan/igpu",
    },
  ],
  torch_version: "2.5.1+cpu",
  cuda_available: false,
  recommended_llm_slot: "1 слот: Vulkan",
  max_active_llm_slots: 1,
  ml_device_policy: "cpu",
};

function makeDiff(overrides?: Partial<OrderDiffView>): OrderDiffView {
  return {
    id: "diff-s3",
    broker_mode: "paper",
    source: "copilot",
    status: "DRAFT",
    verdict: "OK",
    ticker: "SBER",
    ticker_name: "Сбербанк",
    sector: "Финансы",
    side: "buy",
    lots: 5,
    quantity: 50,
    lot_size: 10,
    entry_price: "285.00",
    stop_loss: "279.00",
    take_profit: "310.00",
    stop_distance_pct: "-2.11",
    take_distance_pct: "8.77",
    notional_rub: "14250.00",
    commission_rub: "7.13",
    total_cash_impact_rub: "-14257.13",
    risk_rub: "300.00",
    risk_pct: "0.03",
    potential_profit_rub: "1250.00",
    risk_reward_ratio: "4.17",
    before: {
      cash_rub: "450000.00",
      position_lots: 10,
      position_qty: 100,
      position_value_rub: "28500.00",
      ticker_weight_pct: "2.85",
      sector_weight_pct: "10.00",
    },
    after: {
      cash_rub: "435742.87",
      position_lots: 15,
      position_qty: 150,
      position_value_rub: "42750.00",
      ticker_weight_pct: "4.28",
      sector_weight_pct: "11.43",
    },
    stop_noise_prob_pct: "68",
    safe_stop_price: "272.50",
    checks: [{ code: "KILL_SWITCH", severity: "OK", message: "Kill Switch выключен." }],
    execution: null,
    reason: "Stage 3 noise check",
    created_at: "2026-12-19T12:00:00Z",
    updated_at: "2026-12-19T12:00:00Z",
    executed_at: null,
    time_in_force: "DAY",
    ...overrides,
  };
}

describe("OrderDiffCard noise badge", () => {
  it("renders amber noise badge when stop_noise_prob_pct > 55 with safe_stop_price tooltip and signed negative stop distance", () => {
    render(<OrderDiffCard diff={makeDiff()} tradingHalted={false} />);

    const badge = screen.getByTestId("diff-noise-badge");
    expect(badge).toHaveTextContent("Шум: 68%");
    expect(badge).toHaveAttribute("data-high-noise", "true");
    expect(badge.className).toContain("#F59E0B");
    expect(badge).toHaveAttribute("title", expect.stringContaining("272,50"));
    expect(screen.getByText(/−2,11%/)).toBeInTheDocument();
  });

  it("renders neutral muted noise badge when stop_noise_prob_pct <= 55", () => {
    render(
      <OrderDiffCard
        diff={makeDiff({ stop_noise_prob_pct: "32", safe_stop_price: null })}
        tradingHalted={false}
      />,
    );

    const badge = screen.getByTestId("diff-noise-badge");
    expect(badge).toHaveTextContent("Шум: 32%");
    expect(badge).toHaveAttribute("data-high-noise", "false");
    expect(badge.className).toContain("--text-secondary");
  });
});

describe("CopilotPanel Stage 3 mentions, context chips, and chart annotations", () => {
  it("autocompletes @ml, @regimes, @selection, and @backtest", () => {
    const inputRef = createRef<HTMLTextAreaElement>();
    render(
      <CopilotPanel
        open={true}
        activeTicker="SBER"
        timeframe="1d"
        hardware={SAMPLE_HW}
        mlStatus={null}
        inputRef={inputRef}
        onClose={vi.fn()}
      />,
    );

    const input = screen.getByTestId("copilot-input");

    fireEvent.change(input, { target: { value: "@ml", selectionStart: 3 } });
    expect(screen.getByTestId("mention-autocomplete").textContent).toContain("@ml");

    fireEvent.change(input, { target: { value: "@reg", selectionStart: 4 } });
    expect(screen.getByTestId("mention-autocomplete").textContent).toContain("@regimes");

    fireEvent.change(input, { target: { value: "@sel", selectionStart: 4 } });
    expect(screen.getByTestId("mention-autocomplete").textContent).toContain("@selection");

    fireEvent.change(input, { target: { value: "@back", selectionStart: 5 } });
    expect(screen.getByTestId("mention-autocomplete").textContent).toContain("@backtest");
  });

  it("displays live chart context chips and allows clearing selection", () => {
    const inputRef = createRef<HTMLTextAreaElement>();
    const onClearSelection = vi.fn();
    const chartContext: ChartContext = {
      ticker: "SBER",
      timeframe: "1d",
      user_levels: [
        { id: "l1", price: "280.00", label: "Поддержка", kind: "support" },
        { id: "l2", price: "295.00", label: "Сопротивление", kind: "resistance" },
      ],
      selection: {
        from: "2026-11-01",
        to: "2026-11-15",
        bars_count: 15,
        high: "292.00",
        low: "278.50",
        change_pct: null,
      },
    };

    render(
      <CopilotPanel
        open={true}
        activeTicker="SBER"
        timeframe="1d"
        hardware={SAMPLE_HW}
        mlStatus={null}
        inputRef={inputRef}
        onClose={vi.fn()}
        chartContext={chartContext}
        onClearSelection={onClearSelection}
      />,
    );

    const chips = screen.getByTestId("copilot-chart-context-chips");
    expect(chips).toHaveTextContent("График: SBER 1D · 2 уровня");
    const selChip = screen.getByTestId("copilot-selection-chip");
    expect(selChip).toHaveTextContent("Выделено: 15 баров");

    fireEvent.click(screen.getByRole("button", { name: "Убрать выделение из контекста" }));
    expect(onClearSelection).toHaveBeenCalledTimes(1);
  });

  it("renders 'Показать уровни на графике' button for assistant messages with chart_annotations", () => {
    const inputRef = createRef<HTMLTextAreaElement>();
    const onShowAnnotations = vi.fn();
    const annotations: ChartAnnotation[] = [
      { price: "274.20", label: "Граница шума", kind: "noise_bound", color: "#f59e0b" },
    ];
    const messages: CopilotMessageView[] = [
      {
        id: "m1",
        role: "assistant",
        content: "Добавил границу шума для SBER.",
        mentions: ["@ml"],
        tool_trace: [],
        order_diff: null,
        attachment_meta: null,
        chart_annotations: annotations,
        provider: "fallback",
        created_at: "2026-12-19T12:00:00Z",
      },
    ];

    render(
      <CopilotPanel
        open={true}
        activeTicker="SBER"
        timeframe="1d"
        hardware={SAMPLE_HW}
        mlStatus={null}
        inputRef={inputRef}
        onClose={vi.fn()}
        messages={messages}
        onShowAnnotations={onShowAnnotations}
      />,
    );

    const btn = screen.getByTestId("copilot-show-annotations-btn");
    expect(btn).toHaveTextContent("Показать уровни на графике");
    fireEvent.click(btn);
    expect(onShowAnnotations).toHaveBeenCalledWith(annotations);
  });
});

describe("LeftSidebar regime dot", () => {
  it("renders regime indicator dot with Russian label and rounded confidence tooltip", () => {
    const quotes: Quote[] = [
      {
        ticker: "SBER",
        name: "Сбербанк",
        sector: "Финансы",
        lot_size: 10,
        last_price: "285.00",
        prev_close: "280.00",
        change_abs: "5.00",
        change_pct: "1.79",
        volume: "1000",
        updated_at: "2026-12-19T12:00:00Z",
        is_index: false,
      },
      {
        ticker: "GAZP",
        name: "Газпром",
        sector: "Энергетика",
        lot_size: 10,
        last_price: "130.00",
        prev_close: "132.00",
        change_abs: "-2.00",
        change_pct: "-1.52",
        volume: "2000",
        updated_at: "2026-12-19T12:00:00Z",
        is_index: false,
      },
    ];
    const regimes: Record<string, MarketRegimeView> = {
      SBER: {
        ticker: "SBER",
        regime: "calm_trend_up",
        label_ru: "Спокойный рост",
        confidence_pct: 78.4,
        changed_at: "2026-12-19",
        strategy_hint_ru: "Следование тренду",
        atr_pct: 1.8,
        trend_slope_pct: 0.4,
        volatility_pct: 20.1,
      },
      GAZP: {
        ticker: "GAZP",
        regime: "choppy_range",
        label_ru: "Боковик / пила",
        confidence_pct: 64.6,
        changed_at: "2026-12-19",
        strategy_hint_ru: "Возврат к среднему",
        atr_pct: 2.3,
        trend_slope_pct: -0.1,
        volatility_pct: 27.5,
      },
    };

    render(
      <LeftSidebar
        quotes={quotes}
        portfolio={null}
        brokerMode="paper"
        activeTicker="SBER"
        resetBusy={false}
        regimes={regimes}
        onSelectTicker={vi.fn()}
        onResetPaper={vi.fn()}
      />,
    );

    const sberDot = screen.getByTestId("regime-dot-SBER");
    expect(sberDot).toHaveAttribute("title", "Спокойный рост (78%)");
    expect(sberDot.className).toContain("bg-emerald-400");

    const gazpDot = screen.getByTestId("regime-dot-GAZP");
    expect(gazpDot).toHaveAttribute("title", "Боковик / пила (65%)");
    expect(gazpDot.className).toContain("bg-amber-400");
  });
});
