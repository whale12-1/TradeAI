import { createRef } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const setVisibleLogicalRangeMock = vi.fn();
const fitContentMock = vi.fn();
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
        logicalToCoordinate: vi.fn((idx: number) => idx * 20 + 40),
        coordinateToLogical: vi.fn((x: number) => Math.max(0, Math.floor((x - 40) / 20))),
        subscribeVisibleTimeRangeChange: subscribeVisibleTimeRangeChangeMock,
        subscribeVisibleLogicalRangeChange: subscribeVisibleLogicalRangeChangeMock,
        unsubscribeVisibleTimeRangeChange: unsubscribeVisibleTimeRangeChangeMock,
        unsubscribeVisibleLogicalRangeChange: unsubscribeVisibleLogicalRangeChangeMock,
      })),
      subscribeCrosshairMove: vi.fn(),
      subscribeClick: vi.fn(),
      applyOptions: vi.fn(),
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
});

describe("TopBar honest closed-market status & simulator toggle", () => {
  const baseProps = {
    brokerMode: "paper" as const,
    portfolio: null,
    liveSummary: null,
    hardware: null,
    tradingHalted: false,
    killSwitchBusy: false,
    wsConnected: true,
    copilotOpen: true,
    onOpenConnectModal: vi.fn(),
    onToggleKillSwitch: vi.fn(),
    onFocusModelHub: vi.fn(),
  };

  it("shows Биржа закрыта · пауза (never LIVE) and toggles simulator on/off", () => {
    const onToggleSimulator = vi.fn();
    const { rerender } = render(
      <TopBar
        {...baseProps}
        feedStatus="market_closed"
        simulatorEnabled={false}
        sessionIsOpen={false}
        onToggleSimulator={onToggleSimulator}
      />,
    );

    const badge = screen.getByTestId("feed-status-badge");
    expect(badge).toHaveTextContent("Биржа закрыта · пауза");
    expect(badge).not.toHaveTextContent("LIVE");
    expect(badge.className).not.toContain("emerald");

    const toggleBtn = screen.getByTestId("simulator-toggle-btn");
    expect(toggleBtn).toHaveTextContent("Симулятор");
    fireEvent.click(toggleBtn);
    expect(onToggleSimulator).toHaveBeenCalledWith(true);

    rerender(
      <TopBar
        {...baseProps}
        feedStatus="simulator"
        simulatorEnabled={true}
        sessionIsOpen={false}
        onToggleSimulator={onToggleSimulator}
      />,
    );
    const simBadge = screen.getByTestId("feed-status-badge");
    expect(simBadge).toHaveTextContent("Симулятор");
    expect(simBadge.className).toContain("amber");
    fireEvent.click(screen.getByTestId("simulator-toggle-btn"));
    expect(onToggleSimulator).toHaveBeenCalledWith(false);
  });

  it("shows green LIVE only when connected and feed is live", () => {
    render(
      <TopBar
        {...baseProps}
        feedStatus="moex_live"
        simulatorEnabled={false}
        sessionIsOpen={true}
      />,
    );
    const badge = screen.getByTestId("feed-status-badge");
    expect(badge).toHaveTextContent("LIVE");
    expect(screen.queryByTestId("simulator-toggle-btn")).not.toBeInTheDocument();
  });
});

describe("CopilotPanel Stage 6 provider badge & @xray chip", () => {
  it("makes Fallback badge clickable and sends message from @xray chip", () => {
    const inputRef = createRef<HTMLTextAreaElement>();
    const onOpenModelHub = vi.fn();
    const onSendMessage = vi.fn().mockResolvedValue(undefined);

    render(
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
      />,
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
