import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ActiveOrder } from "../types/api";

const replaceMock = vi.fn();
const chartMocks = vi.hoisted(() => ({ list: vi.fn(), presets: vi.fn(), create: vi.fn(), remove: vi.fn(), patch: vi.fn(), createPreset: vi.fn(), deletePreset: vi.fn() }));
const calendarMock = vi.hoisted(() => vi.fn());
vi.mock("../lib/orderReplaceApi", () => ({ replaceActiveOrder: (...args: unknown[]) => replaceMock(...args) }));
vi.mock("../lib/chartApi", async () => ({ listChartAnnotations: chartMocks.list, listIndicatorPresets: chartMocks.presets, listIndicatorMetadata: vi.fn().mockResolvedValue([]), createChartAnnotation: chartMocks.create, deleteChartAnnotation: chartMocks.remove, patchChartAnnotation: chartMocks.patch, createIndicatorPreset: chartMocks.createPreset, deleteIndicatorPreset: chartMocks.deletePreset }));
vi.mock("../lib/calendarApi", () => ({ fetchCalendarEvents: (...args: unknown[]) => calendarMock(...args) }));

import { OrderReplaceModal } from "../components/orders/OrderReplaceModal";
import { ChartToolsLayer } from "../components/chart/ChartToolsLayer";
import { __resetWindowLinkingForTests, publishLinkedTicker, subscribeLinkedTicker } from "../lib/windowLinking";
import { PortfolioCalendarModal } from "../components/calendar/PortfolioCalendarModal";

const order: ActiveOrder = {
  id: "ord-1", ticker: "SBER", ticker_name: "Сбер", side: "buy", order_type: "LIMIT",
  lots: 2, quantity: 20, lot_size: 10, limit_price: "300.10", reserved_cash_rub: "6002",
  reserved_shares: 0, status: "ACTIVE", created_at: "2026-12-23T12:00:00Z",
  updated_at: "2026-12-23T12:00:00Z", filled_at: null, cancelled_at: null, diff_id: null,
};

describe("Stage 20C order Replace", () => {
  beforeEach(() => replaceMock.mockReset());
  it("replaces a paper order and refreshes trading data", async () => {
    replaceMock.mockResolvedValueOnce({ previous_order_id: order.id, order });
    const refreshed = vi.fn();
    render(<OrderReplaceModal order={order} brokerMode="paper" onClose={vi.fn()} onReplaced={refreshed} />);
    fireEvent.change(screen.getByTestId("replace-price"), { target: { value: "301,20" } });
    fireEvent.click(screen.getByTestId("replace-submit"));
    await waitFor(() => expect(replaceMock).toHaveBeenCalledWith(order.id, { new_price: "301.20" }, expect.any(AbortSignal)));
    expect(refreshed).toHaveBeenCalled();
  });

  it("blocks readonly and requires live confirmation with a UUID", async () => {
    const { rerender } = render(<OrderReplaceModal order={order} brokerMode="tinvest_readonly" onClose={vi.fn()} onReplaced={vi.fn()} />);
    expect(screen.getByTestId("replace-submit")).toBeDisabled();
    rerender(<OrderReplaceModal order={order} brokerMode="tinvest_live" onClose={vi.fn()} onReplaced={vi.fn()} />);
    expect(screen.getByTestId("replace-submit")).toBeDisabled();
    replaceMock.mockResolvedValueOnce({ previous_order_id: order.id, order });
    fireEvent.click(screen.getByTestId("replace-live-confirm"));
    fireEvent.change(screen.getByTestId("replace-quantity"), { target: { value: "30" } });
    fireEvent.click(screen.getByTestId("replace-submit"));
    await waitFor(() => expect(replaceMock).toHaveBeenCalledWith(order.id, expect.objectContaining({ new_quantity: 30, confirm_live: true, idempotency_key: expect.any(String) }), expect.any(AbortSignal)));
  });

  it("does not blindly retry an unknown 502 outcome", async () => {
    const { ApiError } = await import("../lib/api");
    replaceMock.mockRejectedValueOnce(new ApiError(502, "REPLACE_OUTCOME_UNKNOWN"));
    render(<OrderReplaceModal order={order} brokerMode="paper" onClose={vi.fn()} onReplaced={vi.fn()} />);
    fireEvent.change(screen.getByTestId("replace-price"), { target: { value: "302" } });
    fireEvent.click(screen.getByTestId("replace-submit"));
    expect(await screen.findByText(/Не повторяйте запрос вслепую/)).toBeInTheDocument();
    expect(replaceMock).toHaveBeenCalledTimes(1);
  });
});

describe("Stage 20C chart tools", () => {
  it("loads, creates and deletes annotations and applies available preset rows", async () => {
    chartMocks.list.mockResolvedValue([{ id: "a1", ticker: "SBER", timeframe: "5m", type: "horizontal_level", price: "300", price_end: null, ts_start: null, ts_end: null, label: "Уровень", style: "solid", color: "accent", locked: false, created_at: "x", updated_at: "x" }]);
    chartMocks.presets.mockResolvedValue([{ id: "p1", name: "EMA + VWAP", indicators: [{ kind: "EMA", params: { periods: "20,50,200" } }, { kind: "VWAP", params: {} }], is_default: true, created_at: "x", updated_at: "x" }]);
    chartMocks.create.mockResolvedValue({ id: "a2", ticker: "SBER", timeframe: null, type: "horizontal_level", price: "310", price_end: null, ts_start: null, ts_end: null, label: null, style: "solid", color: "accent", locked: false, created_at: "x", updated_at: "x" });
    chartMocks.remove.mockResolvedValue(undefined);
    const onPreset = vi.fn();
    render(<div className="relative"><ChartToolsLayer ticker="SBER" timeframe="5m" onClose={vi.fn()} onAnnotations={vi.fn()} onPreset={onPreset} /></div>);
    expect(await screen.findByText(/Уровень/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Цена уровня"), { target: { value: "310" } }); fireEvent.click(screen.getByTestId("annotation-create"));
    await waitFor(() => expect(chartMocks.create).toHaveBeenCalled());
    fireEvent.click(screen.getByTestId("annotation-delete-a1")); await waitFor(() => expect(chartMocks.remove).toHaveBeenCalledWith("a1"));
    fireEvent.change(screen.getByLabelText("Пресет индикаторов"), { target: { value: "p1" } });
    expect(onPreset).toHaveBeenCalledWith({ ema20: true, ema50: true, vwap: true }, ["EMA 200"]);
  });
});

describe("Stage 20C window linking", () => {
  it("syncs the same color locally and isolates other colors", () => {
    __resetWindowLinkingForTests(); const blue = vi.fn(); const red = vi.fn();
    const offBlue = subscribeLinkedTicker("blue", blue); const offRed = subscribeLinkedTicker("red", red);
    publishLinkedTicker("blue", "sber");
    expect(blue).toHaveBeenCalledWith("SBER"); expect(red).not.toHaveBeenCalled(); offBlue(); offRed();
  });
});

describe("Stage 20C portfolio calendar", () => {
  it("renders portfolio badges, nulls and partial data issues", async () => {
    calendarMock.mockResolvedValue({ events: [{ event_date: "2027-01-10", ticker: "SBER", event_type: "DIVIDEND", title: "Дивиденд", source: "MOEX", in_portfolio: true, amount_per_unit_rub: null, estimated_payout_rub: "100", net_payout_rub: null }], data_issues: [{ source: "options", code: "UNAVAILABLE", ticker: null, message: "Источник недоступен" }] });
    render(<PortfolioCalendarModal onClose={vi.fn()} onSelectTicker={vi.fn()} />);
    expect(await screen.findByText("Дивиденд")).toBeInTheDocument(); expect(screen.getByText("В портфеле")).toBeInTheDocument(); expect(screen.getAllByText("—").length).toBeGreaterThanOrEqual(2); expect(screen.getByTestId("calendar-data-issues")).toHaveTextContent("Источник недоступен");
    const signal = calendarMock.mock.calls[0]?.[1] as AbortSignal; expect(signal).toBeInstanceOf(AbortSignal);
  });
});