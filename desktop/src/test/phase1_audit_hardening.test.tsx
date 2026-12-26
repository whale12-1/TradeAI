import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/marketExchangeApi", () => ({
  fetchExchangeSpec: vi.fn().mockResolvedValue({
    ticker: "SU26254RMFS1",
    board: "TQOB",
    trading_status: "OPEN",
    is_discrete_auction: false,
    price_limit_up: null,
    price_limit_down: null,
    step_price: null,
    price_step: "0.01",
    lot_size: 1,
    market_data_stale: false,
    supported_time_in_force: ["DAY", "IOC"],
    updated_at: "2026-12-26T00:00:00Z",
  }),
}));

vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return {
    ...actual,
    fetchConditionalOrders: vi.fn().mockResolvedValue({ orders: [], count: 0 }),
    fetchNews: vi.fn().mockResolvedValue({ items: [], count: 0, total_count: 0 }),
  };
});

vi.mock("../lib/executionApi", () => ({
  fetchMaxLots: vi.fn().mockResolvedValue(null),
  createExecutionOrderDiff: vi.fn(),
}));

vi.mock("../lib/bondOrderApi", () => ({
  priceBondFromYtm: vi.fn().mockResolvedValue({
    ticker: "SU26254RMFS1",
    target_ytm_pct: "14.50",
    price_pct: "88.12",
    nkd_rub: "15.00",
    dirty_cost_rub: "896.20",
    estimated_fee_rub: "0.45",
    total_rub: "896.65",
    lots: 1,
  }),
}));

vi.mock("../lib/notificationApi", () => ({
  markNotificationRead: vi.fn().mockResolvedValue({
    id: "n-1",
    event_type: "SYSTEM",
    severity: "INFO",
    category: "SYSTEM",
    title: "Notice",
    message: "Body",
    payload: {},
    is_read: true,
    created_at: "2026-12-26T00:00:00Z",
  }),
  markAllNotificationsRead: vi.fn().mockResolvedValue({ updated: 1 }),
  mergeNotifications: vi.fn((prev: Array<{ id: string }>, next: Array<{ id: string }>) => {
    const map = new Map(prev.map((item) => [item.id, item]));
    for (const item of next) map.set(item.id, item);
    return Array.from(map.values());
  }),
}));

import { AlertsPopover } from "../components/command/AlertsPopover";
import { BottomPanel } from "../components/BottomPanel";
import { OrderTicketPanel } from "../components/OrderTicketPanel";

describe("Phase 1 desktop audit hardening", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("shows AlertsPopover unread badge when only live notifications exist and closes on Escape", () => {
    const onToggle = vi.fn();
    render(
      <AlertsPopover
        activeTicker="SBER"
        alerts={[]}
        open={true}
        onToggle={onToggle}
        onRefresh={vi.fn()}
        notifications={[
          {
            id: "n-1",
            event_type: "SYSTEM",
            severity: "WARN",
            category: "SYSTEM",
            title: "Test",
            message: "Unread notice",
            payload: {},
            ticker: null,
            is_read: false,
            created_at: "2026-12-26T00:00:00Z",
          },
        ]}
      />,
    );

    expect(screen.getByTestId("topbar-alerts-badge")).toHaveTextContent("1");
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onToggle).toHaveBeenCalledTimes(1);
  });

  it("renders em-dash for null microstructure CVD and spread instead of fabricating 0", async () => {
    render(
      <BottomPanel
        ticker="SBER"
        orderbook={{
          ticker: "SBER",
          bids: [{ price: "300.00", quantity: 10, total_rub: "3000.00" }],
          asks: [{ price: "300.10", quantity: 10, total_rub: "3001.00" }],
          spread_abs: null,
          spread_pct: null,
          updated_at: "2026-12-26T00:00:00Z",
          source: "paper",
        }}
        microstructure={null}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
      />,
    );

    const badge = screen.getByTestId("tape-cvd-badge");
    expect(badge).toHaveTextContent("CVD — · —");
    expect(badge).not.toHaveTextContent("0 л.");
    await waitFor(() => expect(badge).toBeInTheDocument());
  });

  it("disables mutating BottomPanel controls in tinvest_readonly mode", async () => {
    render(
      <BottomPanel
        ticker="SBER"
        brokerMode="tinvest_readonly"
        orderbook={null}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
        onFlattenPosition={vi.fn()}
        onReversePosition={vi.fn()}
        onCancelAllOrders={vi.fn()}
        onCancelFiltered={vi.fn()}
      />,
    );

    expect(screen.getByTestId("btn-flatten-position")).toBeDisabled();
    expect(screen.getByTestId("btn-reverse-position")).toBeDisabled();
    expect(screen.getByTestId("btn-exec-cancel-all")).toBeDisabled();
    expect(screen.getByTestId("cancel-filtered-ticker")).toBeDisabled();
    await waitFor(() =>
      expect(screen.getByTestId("btn-flatten-position")).toBeDisabled(),
    );
  });

  it("stages bond YTM price_pct into Transaction Pocket from OrderTicketPanel", async () => {
    const onStagePocket = vi.fn().mockResolvedValue(undefined);
    render(
      <OrderTicketPanel
        ticker="SU26254RMFS1"
        referencePrice="88.00"
        tradingHalted={false}
        brokerMode="paper"
        onClose={vi.fn()}
        onApproveDiff={vi.fn()}
        onRejectDiff={vi.fn()}
        onStagePocket={onStagePocket}
      />,
    );

    fireEvent.click(screen.getByTestId("ticket-type-limit"));
    await waitFor(() => expect(screen.getByTestId("bond-mode-ytm")).toBeInTheDocument());
    fireEvent.click(screen.getByTestId("bond-mode-ytm"));
    fireEvent.change(screen.getByTestId("ticket-ytm-input"), { target: { value: "14,5" } });
    await waitFor(() =>
      expect(screen.getByTestId("bond-ytm-result")).toHaveTextContent("88,12"),
    );
    fireEvent.click(screen.getByTestId("ticket-stage-pocket"));
    await waitFor(() =>
      expect(onStagePocket).toHaveBeenCalledWith(
        expect.objectContaining({
          ticker: "SU26254RMFS1",
          price: "88.12",
          order_type: "LIMIT",
        }),
      ),
    );
  });
});
