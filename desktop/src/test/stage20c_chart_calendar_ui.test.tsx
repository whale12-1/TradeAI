import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ActiveOrder } from "../types/api";

const replaceMock = vi.fn();
vi.mock("../lib/orderReplaceApi", () => ({ replaceActiveOrder: (...args: unknown[]) => replaceMock(...args) }));

import { OrderReplaceModal } from "../components/orders/OrderReplaceModal";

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