import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const pocket = vi.hoisted(() => ({ list: vi.fn(), validate: vi.fn(), execute: vi.fn(), remove: vi.fn() }));
vi.mock("../lib/pocketApi", () => ({ listPocketItems: pocket.list, validatePocket: pocket.validate, executePocket: pocket.execute, deletePocketItem: pocket.remove, createPocketItem: vi.fn() }));

import { TransactionPocketPanel } from "../components/pocket/TransactionPocketPanel";
import { ConditionalOrdersModal } from "../components/ConditionalOrdersModal";
import { OrderTicketPanel } from "../components/OrderTicketPanel";

describe("Stage 21C-4 Transaction Pocket", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    pocket.list.mockResolvedValue({ items: [{ id: "p1", ticker: "SBER", side: "buy", order_type: "LIMIT", lots: "2", price: "300", time_in_force: "DAY", note: null, created_at: "x", updated_at: "x" }], count: 1 });
  });
  it("requires the exact LIVE phrase and renders partial results", async () => {
    pocket.execute.mockResolvedValue({ status: "PARTIAL_FAILURE", idempotency_key: "k", submitted: [], skipped_blocked: [], failed: [{ item_id: "p1", error: "BROKER_DOWN" }] });
    render(<TransactionPocketPanel brokerMode="tinvest_live" />);
    expect(await screen.findByText(/SBER/)).toBeInTheDocument();
    const execute = screen.getByText("Исполнить"); expect(execute).toBeDisabled();
    fireEvent.change(screen.getByTestId("pocket-confirm-phrase"), { target: { value: "EXECUTE_POCKET" } });
    fireEvent.click(execute);
    expect(await screen.findByTestId("pocket-execution-result")).toHaveTextContent("BROKER_DOWN");
    expect(pocket.execute).toHaveBeenCalledWith(expect.objectContaining({ confirm: true, source: "manual", confirm_phrase: "EXECUTE_POCKET", idempotency_key: expect.any(String) }), expect.any(AbortSignal));
  });
  it("stages a manual ticket without creating an Order Diff", async () => {
    const stage = vi.fn().mockResolvedValue(undefined);
    render(<OrderTicketPanel ticker="SBER" referencePrice="300" tradingHalted={false} onApproveDiff={vi.fn()} onRejectDiff={vi.fn()} onStagePocket={stage} />);
    fireEvent.click(screen.getByTestId("ticket-type-limit"));
    fireEvent.click(screen.getByTestId("ticket-stage-pocket"));
    await waitFor(() => expect(stage).toHaveBeenCalledWith(expect.objectContaining({ ticker: "SBER", lots: "1", price: "300", time_in_force: "DAY" })));
  });
});

describe("Stage 21C-4 cross-ticker stops", () => {
  it("forces local venue and blocks LIVE cross-ticker drafts", async () => {
    render(<ConditionalOrdersModal open initialTicker="SBER" referencePrice="300" brokerMode="tinvest_live" onClose={vi.fn()} />);
    fireEvent.change(screen.getByTestId("cond-trigger-ticker-input"), { target: { value: "GAZP" } });
    expect(screen.getByTestId("conditional-venue-badge")).toHaveTextContent("Локальная");
    fireEvent.click(screen.getByTestId("cond-draft-btn"));
    expect(await screen.findByTestId("cond-error-banner")).toHaveTextContent("запрещён в LIVE");
  });
});