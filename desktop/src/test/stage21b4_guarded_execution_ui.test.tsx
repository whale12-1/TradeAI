import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const guarded = vi.hoisted(() => ({ replace: vi.fn(), force: vi.fn(), preview: vi.fn(), flatten: vi.fn() }));
vi.mock("../lib/guardedExecutionApi", () => ({
  replaceStop: guarded.replace,
  forceExecuteStop: guarded.force,
  previewFlattenAll: guarded.preview,
  executeFlattenAll: guarded.flatten,
}));

import { StopActionModal } from "../components/orders/StopActionModal";
import { FlattenAllModal } from "../components/orders/FlattenAllModal";
import { DomProPanel } from "../components/dom/DomProPanel";
import type { ActiveOrder, ConditionalOrderView, Orderbook } from "../types/api";

const stop: ConditionalOrderView = {
  id: "s1", ticker: "SBER", side: "sell", order_type: "TRAILING_TAKE_PROFIT", status: "ACTIVE",
  lots: 1, quantity: 10, lot_size: 10, trigger_price: "300.10", limit_price: null,
  protective_spread_pct: "0", trail_offset_pct: null, peak_price: null, oco_group_id: null,
  oco_leg_role: null, linked_order_id: null, estimated_notional_rub: null,
  estimated_commission_rub: null, max_slippage_rub: null, thesis: "", risk_notes: [],
  broker_order_id: null, broker_stop_order_id: "broker-s1", execution_venue: "BROKER_SERVER",
  trailing_indent: "1.5", trailing_spread: "0.2", indent_type: "PERCENT", created_at: "x", updated_at: "x",
};

describe("Stage 21B-4 stop actions", () => {
  beforeEach(() => { vi.clearAllMocks(); guarded.replace.mockResolvedValue({ status: "REPLACED", previous_stop_order_id: "old", stop }); });
  it("blocks readonly and requires explicit LIVE confirmation", () => {
    const { rerender } = render(<StopActionModal stop={stop} brokerMode="tinvest_readonly" onClose={vi.fn()} onCompleted={vi.fn()} />);
    expect(screen.getByTestId("stop-action-submit")).toBeDisabled();
    rerender(<StopActionModal stop={stop} brokerMode="tinvest_live" onClose={vi.fn()} onCompleted={vi.fn()} />);
    expect(screen.getByTestId("stop-action-submit")).toBeDisabled();
    fireEvent.click(screen.getByText("Подтверждаю LIVE-операцию"));
    expect(screen.getByTestId("stop-action-submit")).toBeEnabled();
  });
  it("sends exact manual confirmed replacement fields", async () => {
    render(<StopActionModal stop={stop} brokerMode="paper" initialPrice="301.25" onClose={vi.fn()} onCompleted={vi.fn()} />);
    fireEvent.click(screen.getByTestId("stop-action-submit"));
    await waitFor(() => expect(guarded.replace).toHaveBeenCalled());
    const call = guarded.replace.mock.calls[0]!;
    expect(call[0]).toBe("s1");
    expect(call[1]).toMatchObject({ target_price: "301.25", trailing_indent: "1.5", trailing_spread: "0.2", indent_type: "PERCENT", confirm: true, source: "manual" });
    expect(call[1].idempotency_key).toEqual(expect.any(String));
  });
});

describe("Stage 21B-4 Flatten All", () => {
  beforeEach(() => { vi.clearAllMocks(); guarded.preview.mockResolvedValue({ preview: true, read_only: true, summary: { positions: [], active_orders: [], server_stops: [stop], local_stops: [] } }); });
  it("previews in readonly but blocks execution", async () => {
    render(<FlattenAllModal brokerMode="tinvest_readonly" onClose={vi.fn()} onCompleted={vi.fn()} />);
    expect(await screen.findByText("Серверные стопы")).toBeInTheDocument();
    expect(screen.getByTestId("flatten-execute")).toBeDisabled();
  });
  it("requires FLATTEN in LIVE and renders partial failures", async () => {
    guarded.flatten.mockResolvedValue({ preview: false, status: "PARTIAL_FAILURE", cancelled_order_ids: [], cancelled_server_stop_ids: ["s1"], cancelled_local_stop_ids: [], closing_orders: [], failed: [{ stage: "close_position", id: "SBER", error: "BROKER_DOWN" }] });
    render(<FlattenAllModal brokerMode="tinvest_live" onClose={vi.fn()} onCompleted={vi.fn()} />);
    await screen.findByText("Серверные стопы");
    fireEvent.change(screen.getByTestId("flatten-confirm-phrase"), { target: { value: "FLATTEN" } });
    fireEvent.click(screen.getByTestId("flatten-execute"));
    expect(await screen.findByTestId("flatten-result")).toHaveTextContent("PARTIAL_FAILURE");
    expect(screen.getByTestId("flatten-result")).toHaveTextContent("BROKER_DOWN");
  });
});

describe("Stage 21B-4 DOM preview drag", () => {
  it("hands a dropped active order to confirmation without an execution API", () => {
    const order: ActiveOrder = { id: "o1", ticker: "SBER", ticker_name: "Сбер", side: "buy", order_type: "LIMIT", lots: 1, quantity: 10, lot_size: 10, limit_price: "300", reserved_cash_rub: "0", reserved_shares: 0, status: "ACTIVE", created_at: "x", updated_at: "x", filled_at: null, cancelled_at: null, diff_id: null };
    const book: Orderbook = { ticker: "SBER", bids: [{ price: "300", quantity: 10, total_rub: "3000" }, { price: "299", quantity: 10, total_rub: "2990" }], asks: [], spread_abs: null, spread_pct: null, updated_at: "x", source: "test" };
    const onReplaceOrder = vi.fn();
    const onCancelOrder = vi.fn().mockResolvedValue(undefined);
    render(<DomProPanel ticker="SBER" orderbook={book} tradingHalted={false} activeOrders={[order]} onReplaceOrder={onReplaceOrder} onCancelOrder={onCancelOrder} />);
    const cancel = screen.getByTestId("dom-cancel-order-o1");
    expect(cancel.parentElement?.closest("button")).toBeNull();
    fireEvent.click(cancel);
    expect(onCancelOrder).toHaveBeenCalledWith("o1");
    fireEvent.dragStart(screen.getByText("1л"));
    fireEvent.drop(screen.getByTestId("dom-bid-row-1"));
    expect(onReplaceOrder).toHaveBeenCalledWith(order, "299");
  });
});