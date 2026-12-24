import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { BottomPanel } from "../components/BottomPanel";
import { CommandPalette } from "../components/CommandPalette";
import { ConditionalOrdersModal } from "../components/ConditionalOrdersModal";
import { OrderTicketPanel } from "../components/OrderTicketPanel";
import type { OrderDiffView, Orderbook } from "../types/api";

const executionMocks = vi.hoisted(() => ({ createExecutionOrderDiff: vi.fn() }));
vi.mock("../lib/executionApi", () => executionMocks);

const MOCK_ORDERBOOK: Orderbook = {
  ticker: "SBER",
  bids: [{ price: "285.30", quantity: 50, total_rub: "142650.00" }],
  asks: [{ price: "285.50", quantity: 40, total_rub: "114200.00" }],
  spread_abs: "0.20",
  spread_pct: "0.0701",
  updated_at: "2026-12-20T10:00:00Z",
  source: "moex_live",
};

const MOCK_DIFF: OrderDiffView = {
  id: "diff-manual-1",
  broker_mode: "paper",
  source: "manual_ticket",
  ticker: "SBER",
  ticker_name: "Сбербанк",
  sector: "Финансы",
  side: "buy",
  order_type: "LIMIT",
  limit_price: "285.00",
  lots: 2,
  quantity: 20,
  lot_size: 10,
  entry_price: "285.00",
  stop_loss: "280.00",
  take_profit: "295.00",
  stop_distance_pct: "-1.75",
  take_distance_pct: "3.51",
  notional_rub: "5700.00",
  commission_rub: "2.85",
  total_cash_impact_rub: "-5702.85",
  commission_rate_pct: "0.05",
  risk_rub: "100.00",
  risk_pct: "0.01",
  potential_profit_rub: "200.00",
  risk_reward_ratio: "2.00",
  status: "DRAFT",
  verdict: "OK",
  before: {
    cash_rub: "450000.00",
    position_lots: 10,
    position_qty: 100,
    position_value_rub: "28500.00",
    ticker_weight_pct: "2.85",
    sector_weight_pct: "2.85",
  },
  after: {
    cash_rub: "444297.15",
    position_lots: 12,
    position_qty: 120,
    position_value_rub: "34200.00",
    ticker_weight_pct: "3.42",
    sector_weight_pct: "3.42",
  },
  checks: [{ code: "KILL_SWITCH", severity: "OK", message: "Kill Switch выключен." }],
  execution: null,
  reason: "Ручной тикет",
  created_at: "2026-12-20T10:00:00Z",
  updated_at: "2026-12-20T10:00:00Z",
  executed_at: null,
    time_in_force: "DAY",
};

describe("Stage 12A — Manual OrderTicket, Flatten/Reverse & Local Venue Badge", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("OrderTicketPanel builds LIMIT Order Diff preview and approves without Copilot", async () => {
    executionMocks.createExecutionOrderDiff.mockResolvedValue(MOCK_DIFF);
    const onApprove = vi.fn().mockResolvedValue(undefined);
    const onReject = vi.fn().mockResolvedValue(undefined);
    const onDraftCreated = vi.fn();

    render(
      <OrderTicketPanel
        ticker="SBER"
        referencePrice="285.50"
        tradingHalted={false}
        onDraftCreated={onDraftCreated}
        onApproveDiff={onApprove}
        onRejectDiff={onReject}
      />,
    );

    fireEvent.click(screen.getByTestId("ticket-type-limit"));
    fireEvent.change(screen.getByTestId("ticket-lots-input"), { target: { value: "2" } });
    fireEvent.change(screen.getByTestId("ticket-limit-price-input"), {
      target: { value: "285,00" },
    });
    fireEvent.change(screen.getByTestId("ticket-sl-input"), { target: { value: "280,00" } });
    fireEvent.change(screen.getByTestId("ticket-tp-input"), { target: { value: "295,00" } });
    fireEvent.click(screen.getByTestId("ticket-preview-btn"));

    await waitFor(() => expect(executionMocks.createExecutionOrderDiff).toHaveBeenCalledTimes(1));
    expect(executionMocks.createExecutionOrderDiff).toHaveBeenCalledWith(
      expect.objectContaining({
        ticker: "SBER",
        side: "buy",
        order_type: "LIMIT",
        lots: 2,
        limit_price: "285.00",
        stop_loss: "280.00",
        take_profit: "295.00",
      }),
      expect.any(AbortSignal),
    );
    expect(onDraftCreated).toHaveBeenCalledWith(MOCK_DIFF);
    expect(await screen.findByText(/5 700,00/)).toBeInTheDocument();
  });

  it("BottomPanel exposes Execution Pro bar (OrderTicket, Flatten, Reverse, Cancel All, broker error)", async () => {
    const onFlatten = vi.fn().mockResolvedValue(undefined);
    const onReverse = vi.fn().mockResolvedValue(undefined);
    const onCancelAll = vi.fn().mockResolvedValue(undefined);

    render(
      <BottomPanel
        ticker="SBER"
        orderbook={MOCK_ORDERBOOK}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
        feedStatus="broker_degraded"
        brokerError="T-Invest 503"
        onFlattenPosition={onFlatten}
        onReversePosition={onReverse}
        onCancelAllOrders={onCancelAll}
        onApproveOrderDiff={vi.fn().mockResolvedValue(undefined)}
        onRejectOrderDiff={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    expect(screen.getByTestId("execution-pro-bar")).toBeInTheDocument();
    expect(screen.getByTestId("broker-degraded-banner")).toHaveTextContent("T-Invest 503");
    expect(screen.getByTestId("orderbook-source-badge")).toHaveTextContent("Брокер недоступен");

    fireEvent.click(screen.getByTestId("btn-flatten-position"));
    await waitFor(() => expect(onFlatten).toHaveBeenCalledWith("SBER"));

    fireEvent.click(screen.getByTestId("btn-reverse-position"));
    await waitFor(() => expect(onReverse).toHaveBeenCalledWith("SBER"));

    fireEvent.click(screen.getByTestId("btn-exec-cancel-all"));
    await waitFor(() => expect(onCancelAll).toHaveBeenCalledTimes(1));

    fireEvent.click(screen.getByTestId("toggle-order-ticket-btn"));
    expect(screen.getByTestId("manual-order-ticket")).toBeInTheDocument();
  });

  it("ConditionalOrdersModal displays explicit Локальная (терминал) venue badge", () => {
    render(
      <ConditionalOrdersModal
        open
        initialTicker="SBER"
        referencePrice="285.40"
        tradingHalted={false}
        onClose={vi.fn()}
      />,
    );
    expect(screen.getByTestId("conditional-venue-badge")).toHaveTextContent("Локальная (терминал)");
  });

  it("CommandPalette includes Flatten and Reverse emergency actions", () => {
    const onFlatten = vi.fn();
    const onReverse = vi.fn();

    render(
      <CommandPalette
        open
        onClose={vi.fn()}
        quotes={[]}
        activeTicker="IMOEXF"
        activeTimeframe="1h"
        showVwap={false}
        showOrb={false}
        tradingHalted={false}
        brokerMode="paper"
        onSelectTicker={vi.fn()}
        onSelectTimeframe={vi.fn()}
        onToggleVwap={vi.fn()}
        onToggleOrb={vi.fn()}
        onRefreshMoex={vi.fn()}
        onOpenModelHub={vi.fn()}
        onCancelAllOrders={vi.fn()}
        onFlattenPosition={onFlatten}
        onReversePosition={onReverse}
        onExportLora={vi.fn()}
        onToggleKillSwitch={vi.fn()}
        onResetPaper={vi.fn()}
      />,
    );

    expect(screen.getByText(/Flatten: закрыть позицию IMOEXF/)).toBeInTheDocument();
    expect(screen.getByText(/Reverse: развернуть позицию IMOEXF/)).toBeInTheDocument();
  });
});
