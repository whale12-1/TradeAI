import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { IChartApi, ISeriesApi, UTCTimestamp } from "lightweight-charts";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ChartAnnotationView } from "../lib/chartApi";

const chartApiMocks = vi.hoisted(() => ({
  listChartAnnotations: vi.fn(),
  createChartAnnotation: vi.fn(),
  patchChartAnnotation: vi.fn(),
  deleteChartAnnotation: vi.fn(),
  listIndicatorPresets: vi.fn(),
  listIndicatorMetadata: vi.fn(),
  createIndicatorPreset: vi.fn(),
  deleteIndicatorPreset: vi.fn(),
}));

vi.mock("../lib/chartApi", () => chartApiMocks);

vi.mock("lightweight-charts", () => ({
  ColorType: { Solid: "solid" },
  CrosshairMode: { Normal: 0 },
  LineStyle: { Solid: 0, Dotted: 1, Dashed: 2 },
  createChart: vi.fn(() => ({
    addCandlestickSeries: vi.fn(() => ({
      setData: vi.fn(),
      setMarkers: vi.fn(),
      createPriceLine: vi.fn(() => ({})),
      removePriceLine: vi.fn(),
      coordinateToPrice: vi.fn((y: number) => 300 - y * 0.1),
      priceToCoordinate: vi.fn((p: number) => (300 - p) * 2),
    })),
    addHistogramSeries: vi.fn(() => ({ setData: vi.fn(), applyOptions: vi.fn() })),
    addLineSeries: vi.fn(() => ({ setData: vi.fn(), applyOptions: vi.fn() })),
    applyOptions: vi.fn(),
    priceScale: vi.fn(() => ({ applyOptions: vi.fn() })),
    timeScale: vi.fn(() => ({
      applyOptions: vi.fn(),
      fitContent: vi.fn(),
      setVisibleLogicalRange: vi.fn(),
      subscribeVisibleTimeRangeChange: vi.fn(),
      unsubscribeVisibleTimeRangeChange: vi.fn(),
      subscribeVisibleLogicalRangeChange: vi.fn(),
      unsubscribeVisibleLogicalRangeChange: vi.fn(),
      timeToCoordinate: vi.fn((t: number) => (t - 1700000000) / 100),
      coordinateToTime: vi.fn((x: number) => 1700000000 + Math.round(x) * 100),
      logicalToCoordinate: vi.fn((idx: number) => idx * 20),
      coordinateToLogical: vi.fn((x: number) => x / 20),
    })),
    subscribeCrosshairMove: vi.fn(),
    subscribeClick: vi.fn(),
    resize: vi.fn(),
    remove: vi.fn(),
  })),
}));

import { ChartDrawingOverlay } from "../components/chart/ChartDrawingOverlay";
import { CandleChart } from "../components/CandleChart";
import type { Candle } from "../types/market";

const SAMPLE_CANDLES: Candle[] = [
  {
    ticker: "SBER",
    timeframe: "1d",
    ts: "2023-11-14T22:13:20Z",
    open: "280.00",
    high: "290.00",
    low: "278.00",
    close: "285.00",
    volume: "1000",
    ema20: null,
    ema50: null,
  },
  {
    ticker: "SBER",
    timeframe: "1d",
    ts: "2023-11-15T22:13:20Z",
    open: "285.00",
    high: "300.00",
    low: "284.00",
    close: "295.00",
    volume: "1500",
    ema20: null,
    ema50: null,
  },
  {
    ticker: "SBER",
    timeframe: "1d",
    ts: "2023-11-16T22:13:20Z",
    open: "295.00",
    high: "310.00",
    low: "292.00",
    close: "305.00",
    volume: "1200",
    ema20: null,
    ema50: null,
  },
];

const MOCK_CHART = {
  timeScale: () => ({
    timeToCoordinate: (t: number) => (t - 1700000000) / 1000,
    logicalToCoordinate: (i: number) => i * 40,
  }),
} as unknown as IChartApi;

const MOCK_SERIES = {
  priceToCoordinate: (p: number) => (350 - p) * 2,
} as unknown as ISeriesApi<"Candlestick">;

const FIB_ANNOTATION: ChartAnnotationView = {
  id: "ann-fib-1",
  ticker: "SBER",
  timeframe: "1d",
  type: "fib_retracement",
  price: "200",
  price_end: "100",
  ts_start: "2023-11-14T22:13:20Z",
  ts_end: "2023-11-16T22:13:20Z",
  label: "Fib 1",
  style: "solid",
  color: "accent",
  locked: false,
  levels: [
    { ratio: "0", price: "100" },
    { ratio: "0.382", price: "138.2" },
    { ratio: "0.5", price: "150" },
    { ratio: "0.618", price: "161.8" },
    { ratio: "1", price: "200" },
  ],
  created_at: "2023-11-16T00:00:00Z",
  updated_at: "2023-11-16T00:00:00Z",
};

const CHANNEL_ANNOTATION: ChartAnnotationView = {
  id: "ann-chan-1",
  ticker: "SBER",
  timeframe: "1d",
  type: "parallel_channel",
  price: "280",
  price_end: "290",
  price_channel: "300",
  channel_price_start: "295",
  channel_price_end: "305",
  ts_start: "2023-11-14T22:13:20Z",
  ts_end: "2023-11-16T22:13:20Z",
  ts_channel: "2023-11-15T22:13:20Z",
  label: "Channel",
  style: "solid",
  color: "positive",
  locked: false,
  created_at: "2023-11-16T00:00:00Z",
  updated_at: "2023-11-16T00:00:00Z",
};

describe("Phase 2 chart drawing tools", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    chartApiMocks.listChartAnnotations.mockResolvedValue([]);
    chartApiMocks.listIndicatorPresets.mockResolvedValue([]);
    chartApiMocks.listIndicatorMetadata.mockResolvedValue([]);
    chartApiMocks.createChartAnnotation.mockImplementation(async (payload: Record<string, unknown>) => ({
      id: "ann-new-1",
      ...payload,
      levels: [],
      created_at: "2026-12-26T00:00:00Z",
      updated_at: "2026-12-26T00:00:00Z",
    }));
    chartApiMocks.patchChartAnnotation.mockResolvedValue({ ...FIB_ANNOTATION, locked: true });
    chartApiMocks.deleteChartAnnotation.mockResolvedValue(undefined);
  });

  it("renders server-computed Decimal Fibonacci levels and parallel channel rails", () => {
    const onSelect = vi.fn();
    const onPatch = vi.fn();
    const onDelete = vi.fn();
    render(
      <ChartDrawingOverlay
        annotations={[FIB_ANNOTATION, CHANNEL_ANNOTATION]}
        chart={MOCK_CHART}
        series={MOCK_SERIES}
        candles={[
          { time: 1700000000 as UTCTimestamp },
          { time: 1700086400 as UTCTimestamp },
          { time: 1700172800 as UTCTimestamp },
        ]}
        containerWidth={800}
        containerHeight={400}
        syncVersion={0}
        interactive={true}
        activeTool={null}
        pendingPoints={[]}
        previewPoint={null}
        selectedId="ann-fib-1"
        onSelect={onSelect}
        onPatch={onPatch}
        onDelete={onDelete}
        resolveAnchorFromClient={() => null}
      />,
    );

    expect(screen.getByTestId("drawing-shape-ann-fib-1")).toHaveAttribute(
      "data-shape-type",
      "fib_retracement",
    );
    expect(screen.getByTestId("drawing-shape-ann-chan-1")).toHaveAttribute(
      "data-shape-type",
      "parallel_channel",
    );
    // Exact server-computed Decimal Fib values formatted with Russian decimal comma
    expect(screen.getByTestId("fib-level-ann-fib-1-0.618")).toHaveTextContent("61,8% · 161,8");
    expect(screen.getByTestId("fib-level-ann-fib-1-0.382")).toHaveTextContent("38,2% · 138,2");

    fireEvent.click(screen.getByTestId("drawing-toggle-lock-btn"));
    expect(onPatch).toHaveBeenCalledWith("ann-fib-1", { locked: true });
    fireEvent.click(screen.getByTestId("drawing-delete-btn"));
    expect(onDelete).toHaveBeenCalledWith("ann-fib-1");
  });

  it("supports 2-click trendline creation, 3-click channel payload, Escape cancel, and ruler isolation", async () => {
    render(
      <CandleChart
        ticker="SBER"
        quote={null}
        timeframe="1d"
        candles={SAMPLE_CANDLES}
        loading={false}
        error={null}
        onChangeTimeframe={vi.fn()}
      />,
    );

    // Open ChartToolsLayer & arm trendline
    fireEvent.click(screen.getByTestId("chart-tools-btn"));
    await waitFor(() => expect(screen.getByTestId("draw-tool-trendline")).toBeInTheDocument());
    fireEvent.click(screen.getByTestId("draw-tool-trendline"));
    expect(screen.getByTestId("chart-drawing-status")).toHaveTextContent("Тренд (1/2)");

    const capture = screen.getByTestId("chart-drawing-capture");
    fireEvent.click(capture, { clientX: 100, clientY: 120 });
    expect(screen.getByTestId("chart-drawing-status")).toHaveTextContent("Тренд (2/2)");
    fireEvent.click(capture, { clientX: 220, clientY: 80 });

    await waitFor(() =>
      expect(chartApiMocks.createChartAnnotation).toHaveBeenCalledWith(
        expect.objectContaining({
          ticker: "SBER",
          timeframe: "1d",
          type: "trendline",
          price: expect.any(String),
          price_end: expect.any(String),
          ts_start: expect.any(String),
          ts_end: expect.any(String),
        }),
      ),
    );

    // Arm parallel_channel -> Escape cancels cleanly
    fireEvent.click(screen.getByTestId("chart-tools-btn"));
    await waitFor(() => expect(screen.getByTestId("draw-tool-parallel_channel")).toBeInTheDocument());
    fireEvent.click(screen.getByTestId("draw-tool-parallel_channel"));
    expect(screen.getByTestId("chart-drawing-status")).toHaveTextContent("Канал (1/3)");
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByTestId("chart-drawing-capture")).not.toBeInTheDocument();

    // Arming Ruler disarms drawing mode
    fireEvent.click(screen.getByTestId("chart-tools-btn"));
    await waitFor(() => expect(screen.getByTestId("draw-tool-rectangle")).toBeInTheDocument());
    fireEvent.click(screen.getByTestId("draw-tool-rectangle"));
    fireEvent.click(screen.getByTestId("chart-ruler-btn"));
    expect(screen.queryByTestId("chart-drawing-capture")).not.toBeInTheDocument();
    expect(screen.getByTestId("chart-ruler-btn")).toHaveAttribute("aria-pressed", "true");
  });
});
