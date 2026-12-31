import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const analytics = vi.hoisted(() => ({ compute: vi.fn(), vpvr: vi.fn(), compare: vi.fn() }));
const chart = vi.hoisted(() => ({ list: vi.fn(), presets: vi.fn(), metadata: vi.fn(), updatePreset: vi.fn(), create: vi.fn(), remove: vi.fn(), patch: vi.fn(), createPreset: vi.fn(), deletePreset: vi.fn() }));
const positions = vi.hoisted(() => ({ close: vi.fn(), reverse: vi.fn(), bracket: vi.fn() }));
const market = vi.hoisted(() => ({ clusters: vi.fn(), prints: vi.fn() }));
vi.mock("../lib/chartAnalyticsApi", () => ({ computeIndicators: analytics.compute, fetchVpvr: analytics.vpvr, fetchChartCompare: analytics.compare }));
vi.mock("../lib/chartApi", () => ({ listChartAnnotations: chart.list, listIndicatorPresets: chart.presets, listIndicatorMetadata: chart.metadata, createChartAnnotation: chart.create, deleteChartAnnotation: chart.remove, patchChartAnnotation: chart.patch, createIndicatorPreset: chart.createPreset, patchIndicatorPreset: chart.updatePreset, deleteIndicatorPreset: chart.deletePreset }));
vi.mock("lightweight-charts", () => ({ ColorType: { Solid: "solid" }, createChart: () => ({ addLineSeries: () => ({ setData: vi.fn() }), addHistogramSeries: () => ({ setData: vi.fn() }), timeScale: () => ({ fitContent: vi.fn() }), remove: vi.fn() }) }));
vi.mock("../lib/positionActionsApi", () => ({ closePosition: positions.close, reversePositionAction: positions.reverse, bracketPosition: positions.bracket }));
vi.mock("../lib/marketClustersApi", () => ({ fetchMarketClusters: market.clusters, fetchLargePrints: market.prints }));

import { ChartToolsLayer } from "../components/chart/ChartToolsLayer";
import { OrderReplaceModal } from "../components/orders/OrderReplaceModal";
import type { ActiveOrder } from "../types/api";
import { PositionActionModal } from "../components/orders/PositionActionModal";
import { DomClustersPrintsPanel } from "../components/dom/DomClustersPrintsPanel";

describe("Stage 21A chart analytics", () => {
  beforeEach(() => {
    vi.clearAllMocks(); chart.metadata.mockResolvedValue([]); chart.list.mockResolvedValue([]); chart.presets.mockResolvedValue([{ id: "default-bb-rsi", name: "BB + RSI", indicators: [{ kind: "BB", params: {} }, { kind: "RSI", params: {} }], is_default: true }]);
  });
  it("renders server panes, data issues, VPVR and compare empty state", async () => {
    analytics.compute.mockResolvedValue({ ticker: "SBER", timeframe: "4h", series: [{ id: "rsi", kind: "RSI", pane: "rsi", points: [{ ts: "2026-12-23T12:00:00Z", values: { value: "0" } }] }], data_issues: [{ code: "CVD_UNAVAILABLE" }, { code: "OI_UNAVAILABLE" }] });
    analytics.vpvr.mockResolvedValue({ bins: [], poc_price: null, vah_price: null, val_price: null, total_volume: "0", data_issues: [{ code: "NO_VOLUME" }] });
    analytics.compare.mockResolvedValue({ ticker: "SBER", benchmark: "IMOEX", timeframe: "4h", mode: "normalized_pct", points: [], data_issues: [{ code: "NO_COMMON_BARS" }] });
    render(<div className="relative"><ChartToolsLayer ticker="SBER" timeframe="4h" controlsOpen onClose={vi.fn()} onAnnotations={vi.fn()} onAnalytics={vi.fn()} /></div>);
    fireEvent.change(await screen.findByLabelText("Пресет индикаторов"), { target: { value: "default-bb-rsi" } });
    expect(await screen.findByTestId("indicator-subpanes")).toHaveTextContent("RSI");
    expect(screen.getByTestId("chart-data-issues")).toHaveTextContent("CVD_UNAVAILABLE");
    fireEvent.click(screen.getByTestId("vpvr-toggle")); await waitFor(() => expect(screen.getByText("Нет объёма")).toBeInTheDocument());
    fireEvent.click(screen.getByTestId("compare-toggle")); await waitFor(() => expect(screen.getByTestId("chart-data-issues")).toHaveTextContent("NO_COMMON_BARS"));
  });
  it("updates and deletes only the selected custom preset", async () => {
    const first = { id: "first", name: "First", indicators: [{ kind: "EMA", params: {} }], is_default: false };
    const second = { ...first, id: "second", name: "Second" };
    const sma = { kind: "SMA", params: {} };
    chart.presets.mockResolvedValue([first, second]);
    chart.metadata.mockResolvedValue([{ kind: "SMA", parameters: [], pane: "overlay", outputs: ["value"] }]);
    chart.updatePreset.mockResolvedValue({ ...second, indicators: [...second.indicators, sma] });
    chart.deletePreset.mockResolvedValue(undefined);
    analytics.compute.mockResolvedValue({ series: [], data_issues: [] });
    render(<ChartToolsLayer ticker="SBER" timeframe="1h" controlsOpen onClose={vi.fn()} onAnnotations={vi.fn()} />);
    const select = screen.getByTestId("chart-indicator-preset-select");
    expect(await screen.findByRole("option", { name: "Second" })).toBeInTheDocument();
    expect(screen.getByTestId("chart-indicator-preset-delete-btn")).toBeDisabled();
    await act(async () => { fireEvent.change(select, { target: { value: "second" } }); });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "SMA" })); });
    const update = screen.getByTestId("chart-indicator-preset-update-btn");
    await act(async () => { fireEvent.click(update); });
    expect(chart.updatePreset).toHaveBeenCalledTimes(1);
    expect(chart.updatePreset).toHaveBeenCalledWith("second", { indicators: [...second.indicators, sma] });
    await act(async () => { fireEvent.click(screen.getByTestId("chart-indicator-preset-delete-btn")); });
    expect(chart.deletePreset).toHaveBeenCalledTimes(1);
    expect(chart.deletePreset).toHaveBeenCalledWith("second");
    expect(screen.queryByRole("option", { name: "Second" })).not.toBeInTheDocument();
    expect(screen.getByRole("option", { name: "First" })).toBeInTheDocument();
  });

  it("aborts stale indicator results on timeframe change", async () => {
    const onAnalytics = vi.fn();
    let complete!: (value: unknown) => void;
    analytics.compute.mockImplementationOnce(() => new Promise((resolve) => { complete = resolve; }));
    const props = { ticker: "SBER", controlsOpen: true, onClose: vi.fn(), onAnnotations: vi.fn(), onAnalytics };
    const { rerender } = render(<ChartToolsLayer {...props} timeframe="1h" />);
    await screen.findByRole("option", { name: /BB \+ RSI/ });
    fireEvent.change(screen.getByTestId("chart-indicator-preset-select"), { target: { value: "default-bb-rsi" } });
    const signal = analytics.compute.mock.calls[0]?.[1] as AbortSignal | undefined;
    await act(async () => { rerender(<ChartToolsLayer {...props} timeframe="1d" />); });
    expect(signal?.aborted).toBe(true);
    await act(async () => { complete({ series: [], data_issues: [] }); });
    expect(onAnalytics).toHaveBeenLastCalledWith({ indicators: null, vpvr: null, compare: null });
  });
});

describe("Stage 21A clusters and prints", () => {
  beforeEach(() => vi.clearAllMocks());
  it("renders POC, cold state and large prints with filters", async () => {
    market.clusters.mockResolvedValue({ ticker: "SBER", clusters: [{ price_bucket: "300", buy_lots: 10, sell_lots: 4, delta_lots: 6, total_notional_rub: "4200", trades_count: 2, imbalance_side: "BUY", is_poc: true }], data_issues: [] });
    const { rerender } = render(<DomClustersPrintsPanel ticker="SBER" view="clusters" />); expect(await screen.findByText("POC")).toBeInTheDocument();
    market.prints.mockResolvedValue([{ ts: "2026-12-23T12:00:00Z", price: "300", lots: 100, side: "BUY", notional_rub: "30000", is_large_print: true }]); rerender(<DomClustersPrintsPanel ticker="SBER" view="prints" />); expect(await screen.findByTestId("large-print")).toHaveTextContent("BUY"); fireEvent.change(screen.getByLabelText("Сторона принта"), { target: { value: "SELL" } }); await waitFor(() => expect(market.prints).toHaveBeenLastCalledWith("SBER", { side: "SELL" }, expect.any(AbortSignal)));
  });
  it("shows TAPE_COLD and aborts stale requests", async () => {
    let signal: AbortSignal | undefined; market.clusters.mockImplementation((_ticker: string, value: AbortSignal) => { signal = value; return new Promise(() => undefined); });
    const { unmount } = render(<DomClustersPrintsPanel ticker="SBER" view="clusters" />); unmount(); expect(signal?.aborted).toBe(true);
    market.clusters.mockResolvedValue({ ticker: "SBER", clusters: [], data_issues: [{ code: "TAPE_COLD" }] }); render(<DomClustersPrintsPanel ticker="SBER" view="clusters" />); expect(await screen.findByTestId("clusters-empty-state")).toHaveTextContent("Лента ещё не прогрета");
  });
});

const position = { ticker: "SBER", name: "Сбер", quantity: 20, lots: 2, lot_size: 10, avg_price: "300.10", last_price: "301", market_value: "6020", unrealized_pnl: "20", unrealized_pnl_pct: "0.3", daily_pnl: "10" };
describe("Stage 21A position actions", () => {
  beforeEach(() => vi.clearAllMocks());
  it("renders both legs for CLOSED_OPEN_REJECTED", async () => {
    positions.reverse.mockResolvedValue({ action_id: "a", action: "REVERSE", ticker: "SBER", mode: "paper", account_id: "p", status: "PARTIAL", legs: [{ role: "CLOSE", order_id: "1", requested_lots: 2, filled_lots: 2, status: "FILLED", reason_code: null }, { role: "OPEN", order_id: null, requested_lots: 2, filled_lots: 0, status: "REJECTED", reason_code: "CLOSED_OPEN_REJECTED" }], remaining_position_lots: 0, reason_code: "CLOSED_OPEN_REJECTED" });
    render(<PositionActionModal position={position} brokerMode="paper" onClose={vi.fn()} onCompleted={vi.fn()} />); fireEvent.click(screen.getByText("Перевернуть")); fireEvent.click(screen.getByTestId("position-action-submit"));
    expect(await screen.findByTestId("position-action-result")).toHaveTextContent("CLOSE"); expect(screen.getByTestId("position-action-result")).toHaveTextContent("OPEN"); expect(screen.getByTestId("position-action-result")).toHaveTextContent("CLOSED_OPEN_REJECTED");
  });
  it("blocks readonly and invalid live/local or broker OCO", () => {
    const { rerender } = render(<PositionActionModal position={position} brokerMode="tinvest_readonly" onClose={vi.fn()} onCompleted={vi.fn()} />); expect(screen.getByTestId("position-action-submit")).toBeDisabled();
    rerender(<PositionActionModal position={position} brokerMode="tinvest_live" onClose={vi.fn()} onCompleted={vi.fn()} />); fireEvent.click(screen.getByText("Защита SL/TP")); fireEvent.change(screen.getByLabelText("Контур исполнения"), { target: { value: "LOCAL_TERMINAL" } }); fireEvent.click(screen.getByTestId("position-live-confirm")); expect(screen.getByTestId("position-action-submit")).toBeDisabled();
  });
});

describe("Stage 21A drag replace handoff", () => {
  it("prefills Replace without submitting it", () => {
    const order: ActiveOrder = { id: "o1", ticker: "SBER", ticker_name: "Сбер", side: "buy", order_type: "LIMIT", lots: 1, quantity: 10, lot_size: 10, limit_price: "300.10", reserved_cash_rub: "0", reserved_shares: 0, status: "ACTIVE", created_at: "x", updated_at: "x", filled_at: null, cancelled_at: null, diff_id: null };
    render(<OrderReplaceModal order={order} brokerMode="paper" initialPrice="301.25" onClose={vi.fn()} onReplaced={vi.fn()} />);
    expect(screen.getByTestId("replace-price")).toHaveValue("301.25");
  });
});
