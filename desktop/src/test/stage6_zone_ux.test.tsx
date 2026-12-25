import { createRef, useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const setVisibleLogicalRangeMock = vi.fn();
const fitContentMock = vi.fn();
const applyOptionsMock = vi.fn();
const createPriceLineMock = vi.fn(() => ({ id: Math.random() }));
const removePriceLineMock = vi.fn();
const subscribeVisibleTimeRangeChangeMock = vi.fn();
const subscribeVisibleLogicalRangeChangeMock = vi.fn();
const unsubscribeVisibleTimeRangeChangeMock = vi.fn();
const unsubscribeVisibleLogicalRangeChangeMock = vi.fn();

vi.mock("lightweight-charts", () => {
  return {
    ColorType: { Solid: "solid" },
    CrosshairMode: { Normal: 0 },
    LineStyle: { Solid: 0, Dotted: 1, Dashed: 2 },
    createChart: vi.fn(() => ({
      addCandlestickSeries: vi.fn(() => ({
        setData: vi.fn(),
        setMarkers: vi.fn(),
        createPriceLine: createPriceLineMock,
        removePriceLine: removePriceLineMock,
        coordinateToPrice: vi.fn(() => 285.5),
      })),
      addHistogramSeries: vi.fn(() => ({
        setData: vi.fn(),
      })),
      addLineSeries: vi.fn(() => ({
        setData: vi.fn(),
        applyOptions: vi.fn(),
      })),
      priceScale: vi.fn(() => ({
        applyOptions: vi.fn(),
      })),
      timeScale: vi.fn(() => ({
        applyOptions: vi.fn(),
        fitContent: fitContentMock,
        setVisibleLogicalRange: setVisibleLogicalRangeMock,
        getVisibleLogicalRange: vi.fn(() => ({ from: 0, to: 10 })),
        timeToCoordinate: vi.fn((t: number) => (t % 1000) / 2 + 50),
        coordinateToTime: vi.fn(() => null),
        logicalToCoordinate: vi.fn((idx: number) => idx * 20 + 40),
        coordinateToLogical: vi.fn((x: number) => Math.max(0, Math.floor((x - 40) / 20))),
        subscribeVisibleTimeRangeChange: subscribeVisibleTimeRangeChangeMock,
        subscribeVisibleLogicalRangeChange: subscribeVisibleLogicalRangeChangeMock,
        unsubscribeVisibleTimeRangeChange: unsubscribeVisibleTimeRangeChangeMock,
        unsubscribeVisibleLogicalRangeChange: unsubscribeVisibleLogicalRangeChangeMock,
      })),
      subscribeCrosshairMove: vi.fn(),
      subscribeClick: vi.fn(),
      applyOptions: applyOptionsMock,
      takeScreenshot: vi.fn(),
      remove: vi.fn(),
    })),
  };
});

vi.mock("../components/AccountXrayTab", () => ({
  AccountXrayTab: ({ expanded }: { expanded?: boolean }) => (
    <div data-testid="mock-xray-tab">AccountXrayTab (expanded={String(Boolean(expanded))})</div>
  ),
}));

import { BottomPanel } from "../components/BottomPanel";
import { CandleChart } from "../components/CandleChart";
import { CopilotPanel } from "../components/CopilotPanel";
import { TopBar } from "../components/TopBar";
import { StatusBar } from "../components/StatusBar";
import type {
  Candle,
  ChartSelection,
  HardwareTelemetry,
  Orderbook,
  Quote,
  ZoneAnnotation,
} from "../types/api";

const SAMPLE_QUOTE: Quote = {
  ticker: "SBER",
  name: "Сбербанк",
  sector: "Финансы",
  lot_size: 10,
  last_price: "285.40",
  prev_close: "282.00",
  change_abs: "3.40",
  change_pct: "1.21",
  volume: "1234567",
  updated_at: "2026-12-19T12:00:00Z",
  is_index: false,
  asset_class: "stock",
  board: "TQBR",
};

const INTRADAY_CANDLES: Candle[] = [
  {
    ticker: "SBER",
    timeframe: "5m",
    ts: "2026-12-17T07:00:00Z",
    open: "280.00",
    high: "281.00",
    low: "279.50",
    close: "280.80",
    volume: "10000",
    ema20: "280.20",
    ema50: "279.90",
  },
  {
    ticker: "SBER",
    timeframe: "5m",
    ts: "2026-12-18T07:00:00Z",
    open: "281.00",
    high: "282.50",
    low: "280.50",
    close: "282.10",
    volume: "14000",
    ema20: "281.00",
    ema50: "280.40",
  },
  {
    ticker: "SBER",
    timeframe: "5m",
    ts: "2026-12-19T07:00:00Z",
    open: "282.20",
    high: "284.00",
    low: "282.00",
    close: "283.60",
    volume: "22000",
    ema20: "282.30",
    ema50: "281.20",
  },
  {
    ticker: "SBER",
    timeframe: "5m",
    ts: "2026-12-19T07:05:00Z",
    open: "283.60",
    high: "285.80",
    low: "283.40",
    close: "285.40",
    volume: "30000",
    ema20: "283.20",
    ema50: "281.80",
  },
];

const SAMPLE_HW: HardwareTelemetry = {
  os_name: "Windows 11",
  cpu_model: "AMD Ryzen 7 8845H",
  physical_cores: 8,
  logical_cores: 16,
  ram_total_gb: 27.8,
  ram_used_gb: 13.5,
  ram_free_gb: 14.3,
  ram_percent: 48.6,
  gpus: [],
  torch_version: "2.5.1+cpu",
  cuda_available: false,
  recommended_llm_slot: "1 слот: Vulkan",
  max_active_llm_slots: 1,
  ml_device_policy: "cpu",
};

const SAMPLE_ORDERBOOK: Orderbook = {
  ticker: "SBER",
  bids: [{ price: "285.30", quantity: 120, total_rub: "342360.00" }],
  asks: [{ price: "285.40", quantity: 90, total_rub: "256860.00" }],
  spread_abs: "0.10",
  spread_pct: "0.035",
  updated_at: "2026-12-19T19:00:00Z",
  source: "moex_replay",
};

beforeEach(() => {
  setVisibleLogicalRangeMock.mockClear();
  fitContentMock.mockClear();
  applyOptionsMock.mockClear();
  createPriceLineMock.mockClear();
  removePriceLineMock.mockClear();
  subscribeVisibleTimeRangeChangeMock.mockClear();
  subscribeVisibleLogicalRangeChangeMock.mockClear();
  unsubscribeVisibleTimeRangeChangeMock.mockClear();
  unsubscribeVisibleLogicalRangeChangeMock.mockClear();
});

describe("CandleChart Stage 6 Zone UX & zoom presets", () => {
  it("renders Выделить зону button, zoom presets, and VWAP/ORB disabled tooltips on 1d", () => {
    render(
      <CandleChart
        ticker="SBER"
        quote={SAMPLE_QUOTE}
        timeframe="1d"
        candles={INTRADAY_CANDLES}
        loading={false}
        error={null}
        onChangeTimeframe={vi.fn()}
      />,
    );

    const selectZoneBtn = screen.getByTestId("chart-select-range-btn");
    expect(selectZoneBtn).toHaveTextContent("Выделить зону");
    expect(selectZoneBtn).toHaveAttribute("title", expect.stringContaining("Shift + мышь"));

    expect(screen.getByTestId("zoom-1d")).toHaveTextContent("1Д");
    expect(screen.getByTestId("zoom-3d")).toHaveTextContent("3Д");
    expect(screen.getByTestId("zoom-1w")).toHaveTextContent("Нед");
    expect(screen.getByTestId("zoom-all")).toHaveTextContent("Все");

    // Open glass Слои popover to inspect VWAP/ORB disabled states on 1d
    fireEvent.click(screen.getByTestId("chart-layers-btn"));
    const vwapBtn = screen.getByTestId("toggle-vwap");
    const orbBtn = screen.getByTestId("toggle-orb");
    expect(vwapBtn).toBeDisabled();
    expect(orbBtn).toBeDisabled();
    expect(vwapBtn).toHaveAttribute("title", "Доступно на 1m / 5m / 15m");
    expect(orbBtn).toHaveAttribute("title", "Доступно на 1m / 5m / 15m");

    fitContentMock.mockClear();
    fireEvent.click(screen.getByTestId("zoom-1d"));
    expect(setVisibleLogicalRangeMock).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByTestId("zoom-all"));
    expect(fitContentMock).toHaveBeenCalledTimes(1);
  });

  it("auto-zooms intraday timeframe to the last trading day", () => {
    render(
      <CandleChart
        ticker="SBER"
        quote={SAMPLE_QUOTE}
        timeframe="5m"
        candles={INTRADAY_CANDLES}
        loading={false}
        error={null}
        onChangeTimeframe={vi.fn()}
      />,
    );

    // Minimum readable intraday window expands short datasets cleanly to index 0
    expect(setVisibleLogicalRangeMock).toHaveBeenCalledWith({
      from: 0,
      to: INTRADAY_CANDLES.length + 1,
    });
  });

  it("renders floating zone bar with AI & POC actions and draws POC/support/resistance lines", () => {
    const selection: ChartSelection = {
      from: "2026-12-19T07:00:00Z",
      to: "2026-12-19T07:05:00Z",
      bars_count: 14,
      high: "285.80",
      low: "282.00",
      change_pct: "1.4",
    };
    const onAnalyzeSelection = vi.fn();
    const onAnalyzeZoneLevels = vi.fn();
    const onChangeSelection = vi.fn();
    const annotations: ZoneAnnotation[] = [
      { price: "284.10", label: "Volume POC", kind: "poc", color: "#f59e0b" },
      { price: "282.00", label: "Поддержка зоны", kind: "support", color: "#10b981" },
      { price: "285.80", label: "Сопротивление зоны", kind: "resistance", color: "#f43f5e" },
    ];

    render(
      <CandleChart
        ticker="SBER"
        quote={SAMPLE_QUOTE}
        timeframe="5m"
        candles={INTRADAY_CANDLES}
        loading={false}
        error={null}
        onChangeTimeframe={vi.fn()}
        selection={selection}
        aiAnnotations={annotations}
        onAnalyzeSelection={onAnalyzeSelection}
        onAnalyzeZoneLevels={onAnalyzeZoneLevels}
        onChangeSelection={onChangeSelection}
      />,
    );

    const floatingBar = screen.getByTestId("zone-floating-bar");
    expect(floatingBar).toHaveTextContent("14 свечей");
    expect(floatingBar).toHaveTextContent("+1,4%");

    fireEvent.click(screen.getByTestId("zone-ask-ai-btn"));
    expect(onAnalyzeSelection).toHaveBeenCalledWith(selection);

    fireEvent.click(screen.getByTestId("zone-poc-btn"));
    expect(onAnalyzeZoneLevels).toHaveBeenCalledWith(selection);

    fireEvent.click(screen.getByRole("button", { name: "Снять выделение" }));
    expect(onChangeSelection).toHaveBeenCalledWith(null);

    // POC line rendered with thicker width=2 and solid style
    expect(createPriceLineMock).toHaveBeenCalledWith(
      expect.objectContaining({
        price: 284.1,
        color: "#f59e0b",
        lineWidth: 2,
        lineStyle: 0,
      }),
    );
    expect(createPriceLineMock).toHaveBeenCalledWith(
      expect.objectContaining({
        price: 282,
        color: "#10b981",
      }),
    );
    expect(createPriceLineMock).toHaveBeenCalledWith(
      expect.objectContaining({
        price: 285.8,
        color: "#f43f5e",
      }),
    );
  });

  const dispatchPointer = (
    el: Element,
    type: "pointerdown" | "pointermove" | "pointerup" | "pointercancel",
    init: { pointerId: number; clientX: number; clientY: number; button?: number; shiftKey?: boolean },
  ) => {
    const ev = new MouseEvent(type, {
      bubbles: true,
      cancelable: true,
      button: init.button ?? 0,
      clientX: init.clientX,
      clientY: init.clientY,
      shiftKey: init.shiftKey ?? false,
    });
    Object.defineProperty(ev, "pointerId", { value: init.pointerId });
    fireEvent(el, ev);
  };

  it("finalizes zone selection on pointer drag (|dx| >= 6), disables panning, and shows floating bar", () => {
    function ControlledChart() {
      const [selection, setSelection] = useState<ChartSelection | null>(null);
      return (
        <CandleChart
          ticker="SBER"
          quote={SAMPLE_QUOTE}
          timeframe="5m"
          candles={INTRADAY_CANDLES}
          loading={false}
          error={null}
          onChangeTimeframe={vi.fn()}
          selection={selection}
          onChangeSelection={setSelection}
        />
      );
    }

    render(<ControlledChart />);

    const selectBtn = screen.getByTestId("chart-select-range-btn");
    fireEvent.click(selectBtn);
    expect(selectBtn).toHaveAttribute("aria-pressed", "true");
    expect(applyOptionsMock).toHaveBeenCalledWith({
      handleScroll: { pressedMouseMove: false },
    });

    const overlay = screen.getByTestId("zone-pointer-overlay");
    dispatchPointer(overlay, "pointerdown", { pointerId: 1, button: 0, clientX: 40, clientY: 120 });
    dispatchPointer(overlay, "pointermove", { pointerId: 1, clientX: 100, clientY: 120 });
    expect(screen.getByTestId("zone-drag-rect")).toBeInTheDocument();

    dispatchPointer(overlay, "pointerup", { pointerId: 1, button: 0, clientX: 100, clientY: 120 });

    // Auto-exits select_range mode and restores chart panning
    expect(selectBtn).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByTestId("zone-pointer-overlay")).not.toBeInTheDocument();
    expect(applyOptionsMock).toHaveBeenLastCalledWith({
      handleScroll: { pressedMouseMove: true },
    });

    // Floating bar appears immediately with bar count (percentage delta comes strictly from backend Decimal).
    const floatingBar = screen.getByTestId("zone-floating-bar");
    expect(floatingBar).toHaveTextContent("4 свечи");
    expect(floatingBar).not.toHaveTextContent("+1,9%");
  });

  it("finalizes zone selection on 2 short clicks (|dx| < 6) and resets on Escape", () => {
    function ControlledChart() {
      const [selection, setSelection] = useState<ChartSelection | null>(null);
      return (
        <CandleChart
          ticker="SBER"
          quote={SAMPLE_QUOTE}
          timeframe="5m"
          candles={INTRADAY_CANDLES}
          loading={false}
          error={null}
          onChangeTimeframe={vi.fn()}
          selection={selection}
          onChangeSelection={setSelection}
        />
      );
    }

    render(<ControlledChart />);

    const selectBtn = screen.getByTestId("chart-select-range-btn");
    fireEvent.click(selectBtn);
    let overlay = screen.getByTestId("zone-pointer-overlay");

    // 1st click locks start anchor and shows preview
    dispatchPointer(overlay, "pointerdown", { pointerId: 2, button: 0, clientX: 40, clientY: 120 });
    dispatchPointer(overlay, "pointerup", { pointerId: 2, button: 0, clientX: 42, clientY: 120 });
    expect(screen.getByTestId("chart-levels-strip")).toHaveTextContent("Кликните второй бар участка…");

    // Cursor move updates live shaded preview
    dispatchPointer(overlay, "pointermove", { pointerId: 2, clientX: 100, clientY: 120 });
    expect(screen.getByTestId("zone-drag-rect")).toBeInTheDocument();

    // 2nd short click finalizes range
    dispatchPointer(overlay, "pointerdown", { pointerId: 3, button: 0, clientX: 100, clientY: 120 });
    dispatchPointer(overlay, "pointerup", { pointerId: 3, button: 0, clientX: 102, clientY: 120 });

    expect(selectBtn).toHaveAttribute("aria-pressed", "false");
    const floatingBar = screen.getByTestId("zone-floating-bar");
    expect(floatingBar).toHaveTextContent("4 свечи");
    expect(floatingBar).not.toHaveTextContent("+1,9%");

    // Verify Escape cancels unfinished anchor cleanly
    fireEvent.click(selectBtn);
    overlay = screen.getByTestId("zone-pointer-overlay");
    dispatchPointer(overlay, "pointerdown", { pointerId: 4, button: 0, clientX: 40, clientY: 120 });
    dispatchPointer(overlay, "pointerup", { pointerId: 4, button: 0, clientX: 40, clientY: 120 });
    expect(screen.getByTestId("chart-levels-strip")).toHaveTextContent("Кликните второй бар участка…");

    fireEvent.keyDown(window, { key: "Escape" });
    expect(selectBtn).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByTestId("zone-pointer-overlay")).not.toBeInTheDocument();
  });

  it("disarms the chart ruler tool when Escape is pressed (Stage 22-QA regression)", () => {
    render(
      <CandleChart
        ticker="SBER"
        quote={SAMPLE_QUOTE}
        timeframe="5m"
        candles={INTRADAY_CANDLES}
        loading={false}
        error={null}
        onChangeTimeframe={vi.fn()}
      />,
    );

    const rulerBtn = screen.getByTestId("chart-ruler-btn");
    fireEvent.click(rulerBtn);
    expect(rulerBtn).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("chart-ruler-overlay")).toBeInTheDocument();

    fireEvent.keyDown(window, { key: "Escape" });
    expect(rulerBtn).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByTestId("chart-ruler-overlay")).not.toBeInTheDocument();
  });

  it("activates pointer overlay while Shift is held and restores panning on keyup", () => {
    function ControlledChart() {
      const [selection, setSelection] = useState<ChartSelection | null>(null);
      return (
        <CandleChart
          ticker="SBER"
          quote={SAMPLE_QUOTE}
          timeframe="5m"
          candles={INTRADAY_CANDLES}
          loading={false}
          error={null}
          onChangeTimeframe={vi.fn()}
          selection={selection}
          onChangeSelection={setSelection}
        />
      );
    }

    render(<ControlledChart />);
    fireEvent.keyDown(window, { key: "Shift" });
    const overlay = screen.getByTestId("zone-pointer-overlay");
    expect(applyOptionsMock).toHaveBeenCalledWith({
      handleScroll: { pressedMouseMove: false },
    });

    dispatchPointer(overlay, "pointerdown", { pointerId: 5, button: 0, clientX: 100, clientY: 120, shiftKey: true });
    dispatchPointer(overlay, "pointermove", { pointerId: 5, clientX: 40, clientY: 120, shiftKey: true });
    dispatchPointer(overlay, "pointerup", { pointerId: 5, button: 0, clientX: 40, clientY: 120, shiftKey: true });

    expect(screen.getByTestId("zone-floating-bar")).toHaveTextContent("4 свечи");
    fireEvent.keyUp(window, { key: "Shift" });
    expect(screen.queryByTestId("zone-pointer-overlay")).not.toBeInTheDocument();
    expect(applyOptionsMock).toHaveBeenLastCalledWith({
      handleScroll: { pressedMouseMove: true },
    });
  });
});

describe("TopBar compact Step 0 layout (no duplicate feed/simulator controls)", () => {
  it("omits duplicate market-closed/simulator controls and keeps Model Hub and Kill Switch shrink-0", () => {
    render(
      <>
        <TopBar
          portfolio={null}
          liveSummary={null}
          tradingHalted={false}
          killSwitchBusy={false}
          copilotOpen={true}
          onToggleKillSwitch={vi.fn()}
        />
        <StatusBar
          brokerMode="paper"
          wsConnected={true}
          feedStatus="market_closed"
          simulatorEnabled={false}
          onOpenModelHub={vi.fn()}
          sessionStatus={{
            session: "CLOSED",
            label_ru: "Торги MOEX закрыты",
            is_thin: false,
            is_open: false,
            minutes_to_close: null,
            msk_time_iso: "2026-12-19T22:00:00+03:00",
            overnight_cash_hint: null,
            trades_today: 1,
            max_trades_per_day: 6,
            cooldown_active: false,
            cooldown_until_utc: null,
            cooldown_remaining_seconds: 0,
            consecutive_losses: 0,
            cooldown_losses_trigger: 3,
            cooldown_minutes: 30,
          }}
        />
      </>,
    );

    expect(screen.queryByTestId("feed-status-badge")).not.toBeInTheDocument();
    expect(screen.queryByTestId("simulator-toggle-btn")).not.toBeInTheDocument();
    expect(screen.queryByText("Биржа закрыта · пауза")).not.toBeInTheDocument();

    expect(screen.getByTestId("session-guard-badge")).toHaveTextContent("Закрыто");
    expect(screen.getByTestId("trades-counter")).toHaveTextContent("Сделок: 1/6");
    expect(screen.getByTestId("ws-status-dot")).toHaveAttribute("title", "WebSocket подключён");

    const modelsBtn = screen.getByTestId("model-hub-card");
    const killBtn = screen.getByTestId("kill-switch-btn");
    expect(modelsBtn.className).toContain("shrink-0");
    expect(modelsBtn.className).not.toContain("hidden");
    expect(killBtn.className).toContain("shrink-0");
  });
});

describe("CopilotPanel Stage 6 provider badge & @xray chip", () => {
  it("makes Fallback badge clickable in StatusBar and sends message from @xray chip in CopilotPanel", () => {
    const inputRef = createRef<HTMLTextAreaElement>();
    const onOpenModelHub = vi.fn();
    const onSendMessage = vi.fn().mockResolvedValue(undefined);

    render(
      <>
        <CopilotPanel
          open={true}
          activeTicker="SBER"
          timeframe="5m"
          hardware={SAMPLE_HW}
          mlStatus={null}
          inputRef={inputRef}
          onClose={vi.fn()}
          onOpenModelHub={onOpenModelHub}
          onSendMessage={onSendMessage}
        />
        <StatusBar
          brokerMode="paper"
          wsConnected={true}
          hardware={SAMPLE_HW}
          onOpenModelHub={onOpenModelHub}
        />
      </>,
    );

    const providerBadge = screen.getByTestId("copilot-provider-badge");
    expect(providerBadge).toHaveTextContent("Fallback");
    expect(providerBadge).toHaveAttribute(
      "title",
      "Сейчас базовый анализатор — нажмите, чтобы подключить Ollama / GGUF",
    );
    fireEvent.click(providerBadge);
    expect(onOpenModelHub).toHaveBeenCalledTimes(1);

    const xrayChip = screen.getByTestId("chip-xray-audit");
    expect(xrayChip).toHaveTextContent("Где я теряю деньги @xray?");
    fireEvent.click(xrayChip);
    expect(onSendMessage).toHaveBeenCalledWith(
      "Где я теряю деньги @xray?",
      expect.arrayContaining(["@xray", "@SBER"]),
    );
  });

  it("autocompletes @xray mention", () => {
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
    fireEvent.change(input, { target: { value: "@xr", selectionStart: 3 } });
    expect(screen.getByTestId("mention-autocomplete")).toHaveTextContent("@xray");
  });

  it("renders _italic_ without mangling snake_case identifiers", () => {
    const inputRef = createRef<HTMLTextAreaElement>();
    const { container } = render(
      <CopilotPanel
        open={true}
        activeTicker="SBER"
        timeframe="1d"
        hardware={SAMPLE_HW}
        mlStatus={null}
        inputRef={inputRef}
        onClose={vi.fn()}
        messages={[
          {
            id: "msg-md-1",
            role: "assistant",
            content:
              "Проверь _ключевую ставку_ ЦБ и **жирный _акцент_**. Идентификаторы risk_engine, active_news_shock, слово_ещё_слово и `my_code_var` не ломаются.",
            mentions: [],
            tool_trace: [],
            order_diff: null,
            attachment_meta: null,
            provider: "fallback_deterministic",
            created_at: "2026-12-19T12:00:00Z",
          },
        ]}
      />,
    );

    const emNodes = Array.from(container.querySelectorAll("em")).map((el) => el.textContent);
    expect(emNodes).toEqual(["ключевую ставку", "акцент"]);
    expect(container.textContent).toContain("risk_engine");
    expect(container.textContent).toContain("active_news_shock");
    expect(container.textContent).toContain("слово_ещё_слово");
    const codeNode = container.querySelector("code");
    expect(codeNode).toHaveTextContent("my_code_var");
  });
});

describe("BottomPanel Stage 6 Рентген tab & honest source badge", () => {
  it("renders Рентген tab, honest closed-market badge, and orderbook simulator pill", () => {
    const onToggleSimulator = vi.fn();
    render(
      <BottomPanel
        ticker="SBER"
        orderbook={SAMPLE_ORDERBOOK}
        hardware={SAMPLE_HW}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
        feedStatus="market_closed"
        simulatorEnabled={false}
        onToggleSimulator={onToggleSimulator}
      />,
    );

    const sourceBadge = screen.getByTestId("orderbook-source-badge");
    expect(sourceBadge).toHaveTextContent("Биржа закрыта · пауза");
    expect(sourceBadge).not.toHaveTextContent("moex_live");

    const simPill = screen.getByTestId("orderbook-simulator-toggle");
    fireEvent.click(simPill);
    expect(onToggleSimulator).toHaveBeenCalledWith(true);

    const xrayTab = screen.getByTestId("bottom-tab-xray");
    expect(xrayTab).toHaveTextContent("Рентген");
    fireEvent.click(xrayTab);
    expect(screen.getByTestId("mock-xray-tab")).toBeInTheDocument();
  });
});
