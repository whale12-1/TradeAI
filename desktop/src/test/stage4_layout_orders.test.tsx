import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { BottomPanel } from "../components/BottomPanel";
import { OrderDiffCard } from "../components/OrderDiffCard";
import { TopBar } from "../components/TopBar";
import {
  DEFAULT_PANEL_LAYOUT,
  PANEL_BOUNDS,
  PANEL_STORAGE_KEY,
  usePanelLayout,
} from "../lib/usePanelLayout";
import type { ActiveOrder, OrderDiffView, Orderbook, TapePrint } from "../types/api";

const SAMPLE_ORDERBOOK: Orderbook = {
  ticker: "SBER",
  bids: [{ price: "284.90", quantity: 100, total_rub: "284900.00" }],
  asks: [{ price: "285.10", quantity: 80, total_rub: "228080.00" }],
  spread_abs: "0.20",
  spread_pct: "0.0702",
  updated_at: "2026-12-19T12:00:00Z",
  source: "moex_sim",
};

const SAMPLE_TAPE: TapePrint[] = [
  {
    ts: "2026-12-19T12:00:05Z",
    price: "285.10",
    lots: 12,
    side: "BUY",
    notional_rub: "34212.00",
  },
  {
    ts: "2026-12-19T12:00:04Z",
    price: "284.90",
    lots: 5,
    side: "SELL",
    notional_rub: "14245.00",
  },
];

const SAMPLE_ORDERS: ActiveOrder[] = [
  {
    id: "ord-1",
    ticker: "SBER",
    ticker_name: "Сбербанк",
    side: "buy",
    order_type: "LIMIT",
    lots: 4,
    quantity: 40,
    lot_size: 10,
    limit_price: "282.50",
    reserved_cash_rub: "11305.65",
    reserved_shares: 0,
    status: "ACTIVE",
    created_at: "2026-12-19T11:50:00Z",
    updated_at: "2026-12-19T11:50:00Z",
    filled_at: null,
    cancelled_at: null,
    diff_id: "diff-limit-1",
  },
  {
    id: "ord-2",
    ticker: "GAZP",
    ticker_name: "Газпром",
    side: "sell",
    order_type: "LIMIT",
    lots: 2,
    quantity: 20,
    lot_size: 10,
    limit_price: "145.00",
    reserved_cash_rub: "0.00",
    reserved_shares: 20,
    status: "ACTIVE",
    created_at: "2026-12-19T11:55:00Z",
    updated_at: "2026-12-19T11:55:00Z",
    filled_at: null,
    cancelled_at: null,
    diff_id: null,
  },
];

function makeOrderDiff(overrides?: Partial<OrderDiffView>): OrderDiffView {
  return {
    id: "diff-s4-1",
    broker_mode: "paper",
    source: "copilot",
    status: "DRAFT",
    verdict: "OK",
    ticker: "SBER",
    ticker_name: "Сбербанк",
    sector: "Финансы",
    side: "buy",
    order_type: "MARKET",
    limit_price: null,
    lots: 5,
    quantity: 50,
    lot_size: 10,
    entry_price: "285.00",
    stop_loss: "275.00",
    take_profit: "305.00",
    stop_distance_pct: "-3.51",
    take_distance_pct: "7.02",
    notional_rub: "14250.00",
    commission_rub: "7.13",
    total_cash_impact_rub: "-14257.13",
    risk_rub: "500.00",
    risk_pct: "0.05",
    potential_profit_rub: "1000.00",
    risk_reward_ratio: "2.00",
    before: {
      cash_rub: "500000.00",
      position_lots: 0,
      position_qty: 0,
      position_value_rub: "0.00",
      ticker_weight_pct: "0.00",
      sector_weight_pct: "0.00",
    },
    after: {
      cash_rub: "485742.87",
      position_lots: 5,
      position_qty: 50,
      position_value_rub: "14250.00",
      ticker_weight_pct: "1.43",
      sector_weight_pct: "1.43",
    },
    checks: [{ code: "KILL_SWITCH", severity: "OK", message: "Kill Switch выключен." }],
    execution: null,
    reason: "Тест Stage 4",
    created_at: "2026-12-19T12:00:00Z",
    updated_at: "2026-12-19T12:00:00Z",
    executed_at: null,
    ...overrides,
  };
}

function createMemoryStorage(): Storage {
  const store = new Map<string, string>();
  return {
    get length() {
      return store.size;
    },
    clear: () => store.clear(),
    getItem: (key: string) => store.get(key) ?? null,
    key: (index: number) => Array.from(store.keys())[index] ?? null,
    removeItem: (key: string) => {
      store.delete(key);
    },
    setItem: (key: string, value: string) => {
      store.set(key, String(value));
    },
  };
}

describe("usePanelLayout", () => {
  beforeEach(() => {
    Object.defineProperty(window, "localStorage", {
      value: createMemoryStorage(),
      configurable: true,
      writable: true,
    });
  });

  it("uses defaults, clamps values, persists to localStorage, and resets", () => {
    const { result } = renderHook(() => usePanelLayout());

    expect(result.current.leftWidth).toBe(DEFAULT_PANEL_LAYOUT.leftWidth);
    expect(result.current.copilotWidth).toBe(DEFAULT_PANEL_LAYOUT.copilotWidth);
    expect(result.current.bottomHeight).toBe(DEFAULT_PANEL_LAYOUT.bottomHeight);

    act(() => {
      result.current.setPanelSize("left", 999);
      result.current.setPanelSize("copilot", 120);
      result.current.setPanelSize("bottom", 600);
    });

    expect(result.current.leftWidth).toBe(PANEL_BOUNDS.leftWidth.max);
    expect(result.current.copilotWidth).toBe(PANEL_BOUNDS.copilotWidth.min);
    expect(result.current.bottomHeight).toBe(PANEL_BOUNDS.bottomHeight.max);

    const saved = JSON.parse(window.localStorage.getItem(PANEL_STORAGE_KEY) || "{}");
    expect(saved).toEqual({
      leftWidth: PANEL_BOUNDS.leftWidth.max,
      copilotWidth: PANEL_BOUNDS.copilotWidth.min,
      bottomHeight: PANEL_BOUNDS.bottomHeight.max,
    });

    act(() => {
      result.current.resetPanel("left");
      result.current.resetPanel("copilot");
      result.current.resetPanel("bottom");
    });

    expect(result.current.leftWidth).toBe(DEFAULT_PANEL_LAYOUT.leftWidth);
    expect(result.current.copilotWidth).toBe(DEFAULT_PANEL_LAYOUT.copilotWidth);
    expect(result.current.bottomHeight).toBe(DEFAULT_PANEL_LAYOUT.bottomHeight);
  });

  it("clamps corrupted or out-of-bounds values loaded from localStorage", () => {
    window.localStorage.setItem(
      PANEL_STORAGE_KEY,
      JSON.stringify({ leftWidth: 50, copilotWidth: 9999, bottomHeight: 10 }),
    );
    const { result } = renderHook(() => usePanelLayout());

    expect(result.current.leftWidth).toBe(PANEL_BOUNDS.leftWidth.min);
    expect(result.current.copilotWidth).toBe(PANEL_BOUNDS.copilotWidth.max);
    expect(result.current.bottomHeight).toBe(PANEL_BOUNDS.bottomHeight.min);
  });
});

describe("BottomPanel Stage 4", () => {
  it("renders 'Стакан и Лента' with live tape prints and BUY/SELL colors", () => {
    render(
      <BottomPanel
        ticker="SBER"
        orderbook={SAMPLE_ORDERBOOK}
        tape={SAMPLE_TAPE}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
      />,
    );

    expect(screen.getByTestId("bottom-tab-orderbook")).toHaveTextContent("Стакан и Лента");
    expect(screen.getByTestId("tape-panel")).toBeInTheDocument();

    const rows = screen.getAllByTestId("tape-row");
    expect(rows).toHaveLength(2);
    expect(rows[0]!.textContent).toContain("BUY");
    expect(rows[0]!.textContent).toContain("285,10");
    expect(rows[0]!.innerHTML).toContain("text-emerald-400");

    expect(rows[1]!.textContent).toContain("SELL");
    expect(rows[1]!.textContent).toContain("284,90");
    expect(rows[1]!.innerHTML).toContain("text-red-400");
  });

  it("renders 'Заявки' tab badge and triggers cancel callbacks", async () => {
    const onCancelOrder = vi.fn().mockResolvedValue(undefined);
    const onCancelAllOrders = vi.fn().mockResolvedValue(undefined);

    render(
      <BottomPanel
        ticker="SBER"
        orderbook={SAMPLE_ORDERBOOK}
        activeOrders={SAMPLE_ORDERS}
        onCancelOrder={onCancelOrder}
        onCancelAllOrders={onCancelAllOrders}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
      />,
    );

    const ordersTab = screen.getByTestId("tab-orders");
    expect(ordersTab).toHaveTextContent("Заявки");
    expect(screen.getByTestId("orders-count-badge")).toHaveTextContent("2");

    fireEvent.click(ordersTab);

    const table = screen.getByTestId("active-orders-table");
    expect(table.textContent).toContain("SBER");
    expect(table.textContent).toContain("282,50");
    expect(table.textContent).toContain("GAZP");
    expect(table.textContent).toContain("20 шт.");

    fireEvent.click(screen.getByTestId("btn-cancel-order-ord-1"));
    await waitFor(() => {
      expect(onCancelOrder).toHaveBeenCalledWith("ord-1");
    });

    fireEvent.click(screen.getByTestId("btn-cancel-all-orders"));
    await waitFor(() => {
      expect(onCancelAllOrders).toHaveBeenCalledTimes(1);
    });
  });

  it("shows empty state in 'Заявки' tab when no active orders", () => {
    render(
      <BottomPanel
        ticker="SBER"
        orderbook={SAMPLE_ORDERBOOK}
        activeOrders={[]}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
      />,
    );

    expect(screen.queryByTestId("orders-count-badge")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("tab-orders"));
    expect(screen.getByTestId("orders-empty-state")).toBeInTheDocument();
    expect(screen.getByTestId("btn-cancel-all-orders")).toBeDisabled();
  });
});

describe("OrderDiffCard order type badge", () => {
  it("renders LIMIT price badge and MARKET badge distinctly", () => {
    const { rerender } = render(
      <OrderDiffCard
        diff={makeOrderDiff({
          order_type: "LIMIT",
          limit_price: "285.00",
          entry_price: "285.00",
        })}
      />,
    );

    expect(screen.getByTestId("order-type-badge")).toHaveTextContent("LIMIT · 285,00 ₽");

    rerender(
      <OrderDiffCard
        diff={makeOrderDiff({
          order_type: "MARKET",
          limit_price: null,
        })}
      />,
    );

    expect(screen.getByTestId("order-type-badge")).toHaveTextContent("MARKET");
  });
});

describe("TopBar refresh MOEX button", () => {
  it("calls onRefreshMarket and displays last bar timestamp in title", () => {
    const onRefreshMarket = vi.fn();
    render(
      <TopBar
        brokerMode="paper"
        portfolio={null}
        liveSummary={null}
        hardware={null}
        tradingHalted={false}
        killSwitchBusy={false}
        wsConnected={true}
        copilotOpen={true}
        onOpenConnectModal={vi.fn()}
        onToggleKillSwitch={vi.fn()}
        onFocusModelHub={vi.fn()}
        onRefreshMarket={onRefreshMarket}
        refreshingMarket={false}
        lastBarTs="2026-12-19T15:30:00Z"
      />,
    );

    const btn = screen.getByTestId("btn-refresh-moex");
    expect(btn).toHaveTextContent("Обновить MOEX");
    expect(btn.getAttribute("title")).toContain("последний бар:");
    fireEvent.click(btn);
    expect(onRefreshMarket).toHaveBeenCalledTimes(1);
  });
});
