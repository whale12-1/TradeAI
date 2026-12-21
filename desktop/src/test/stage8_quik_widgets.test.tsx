import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type {
  BondPurchaseCalc,
  BondSnapshot,
  ConditionalOrderView,
  ScreenerRow,
} from "../types/api";

const apiMocks = vi.hoisted(() => ({
  fetchQuikScreener: vi.fn(),
  fetchBonds: vi.fn(),
  refreshBonds: vi.fn(),
  calculateBondPurchase: vi.fn(),
  fetchConditionalOrders: vi.fn(),
  createConditionalOrderDraft: vi.fn(),
  approveConditionalOrder: vi.fn(),
  cancelConditionalOrder: vi.fn(),
  cancelAllConditionalOrders: vi.fn(),
  fetchNews: vi.fn(),
}));

vi.mock("../lib/api", () => apiMocks);

import { BondsScreenerView } from "../components/BondsScreenerView";
import { BottomPanel } from "../components/BottomPanel";
import { ConditionalOrdersModal } from "../components/ConditionalOrdersModal";
import { MarketScreenerView } from "../components/MarketScreenerView";

const MOCK_SCREENER_ROWS: ScreenerRow[] = [
  {
    ticker: "SBER",
    name: "Сбербанк",
    asset_class: "stock",
    board: "TQBR",
    last_price: "285.40",
    change_pct: "1.85",
    turnover_rub: "14500000000",
    spread_bps: "3.5",
    rvol: "2.15",
    vwap_dist_pct: "0.42",
    regime: "calm_trend_up",
    active_news_shock: true,
    ytm_pct: null,
    plugin_signals: {
      breakout_sig: {
        value: "LONG",
        tone: "positive",
        plugin_id: "my_breakout",
      },
    },
  },
  {
    ticker: "SiH6",
    name: "USD/RUB фьючерс",
    asset_class: "futures",
    board: "RFUD",
    last_price: "92450.00",
    change_pct: "-0.34",
    turnover_rub: "8200000000",
    spread_bps: "1.2",
    rvol: "1.10",
    vwap_dist_pct: "-0.18",
    regime: "choppy_range",
    active_news_shock: false,
    ytm_pct: null,
    plugin_signals: {
      breakout_sig: {
        value: "WAIT",
        tone: "neutral",
        plugin_id: "my_breakout",
      },
    },
  },
];

const MOCK_BONDS: BondSnapshot[] = [
  {
    secid: "SU26238RMFS4",
    isin: "RU000A1038V6",
    name: "ОФЗ 26238",
    short_name: "ОФЗ 26238",
    bond_type: "OFZ",
    credit_tier: "AAA",
    board: "TQOB",
    price_pct: "54.25",
    face_value_rub: "1000.00",
    accrued_interest_rub: "18.42",
    dirty_price_rub: "560.92",
    coupon_value_rub: "35.40",
    coupon_rate_pct: "7.10",
    coupon_period_days: 182,
    next_coupon_date: "2027-05-15",
    maturity_date: "2041-05-15",
    years_to_maturity: "14.40",
    ytm_pct: "15.85",
    duration_years: "8.10",
    spread_to_key_rate_bps: -215,
    turnover_rub: "1250000000",
    updated_at: "2026-12-19T12:00:00Z",
  },
  {
    secid: "RU000A108VDO",
    isin: "RU000A108VDO",
    name: "ВДО Лизинг БО-02",
    short_name: "ВДО Лизинг 02",
    bond_type: "CORP",
    credit_tier: "VDO",
    board: "TQCB",
    price_pct: "98.50",
    face_value_rub: "1000.00",
    accrued_interest_rub: "42.15",
    dirty_price_rub: "1027.15",
    coupon_value_rub: "21.37",
    coupon_rate_pct: "26.00",
    coupon_period_days: 30,
    next_coupon_date: "2027-01-10",
    maturity_date: "2028-12-10",
    years_to_maturity: "1.98",
    ytm_pct: "28.40",
    duration_years: "1.52",
    spread_to_key_rate_bps: 1040,
    turnover_rub: "64000000",
    updated_at: "2026-12-19T12:00:00Z",
  },
];

const MOCK_BOND_CALC: BondPurchaseCalc = {
  secid: "RU000A108VDO",
  lots: 10,
  commission_pct: "0.05",
  clean_cost_rub: "9850.00",
  accrued_interest_total_rub: "421.50",
  commission_rub: "5.14",
  total_debit_rub: "10276.64",
  annual_coupon_rub: "2600.00",
  tax_13_rub: "338.00",
  net_annual_coupon_rub: "2262.00",
  current_yield_pct: "26.40",
  ytm_pct: "28.40",
  years_to_maturity: "1.98",
};

const MOCK_DRAFT_STOP_LIMIT: ConditionalOrderView = {
  id: "cond-1",
  ticker: "SBER",
  side: "sell",
  order_type: "STOP_LIMIT",
  status: "DRAFT",
  lots: 5,
  quantity: 50,
  lot_size: 10,
  trigger_price: "280.00",
  limit_price: "279.16",
  protective_spread_pct: "0.30",
  trail_offset_pct: null,
  peak_price: null,
  oco_group_id: null,
  oco_leg_role: null,
  linked_order_id: null,
  estimated_notional_rub: "14000.00",
  estimated_commission_rub: "7.00",
  max_slippage_rub: "42.00",
  thesis: "Защита позиции",
  risk_notes: ["Защитный спред 0,30% ограничивает проскальзывание при гэпе"],
  broker_order_id: null,
  created_at: "2026-12-19T12:00:00Z",
  updated_at: "2026-12-19T12:00:00Z",
};

const MOCK_ACTIVE_COND_ORDERS: ConditionalOrderView[] = [
  {
    ...MOCK_DRAFT_STOP_LIMIT,
    id: "cond-active-1",
    status: "ACTIVE",
  },
  {
    ...MOCK_DRAFT_STOP_LIMIT,
    id: "cond-trail-2",
    ticker: "GAZP",
    order_type: "TRAILING_STOP",
    status: "ACTIVE",
    trigger_price: "132.00",
    limit_price: "131.60",
    trail_offset_pct: "1.50",
    peak_price: "134.01",
  },
];

describe("Stage 8 — MarketScreenerView", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.fetchQuikScreener.mockResolvedValue({
      rows: MOCK_SCREENER_ROWS,
      count: MOCK_SCREENER_ROWS.length,
      asset_class: "all",
      preset: "all",
      sort_by: "turnover_rub",
      sort_dir: "desc",
    });
  });

  it("renders rows, dynamic plugin column badge, toggles columns, sorts, and triggers row actions", async () => {
    const onSelectTicker = vi.fn();
    const onOpenConditionalOrder = vi.fn();
    const onAskCopilot = vi.fn();

    render(
      <MarketScreenerView
        activeTicker="SBER"
        onSelectTicker={onSelectTicker}
        onOpenConditionalOrder={onOpenConditionalOrder}
        onAskCopilot={onAskCopilot}
      />,
    );

    expect(await screen.findByTestId("screener-row-SBER")).toBeInTheDocument();
    expect(screen.getByTestId("screener-row-SiH6")).toBeInTheDocument();
    expect(screen.getByTestId("screener-plugin-badge-SBER-breakout_sig")).toHaveTextContent("LONG");
    expect(screen.getByTestId("screener-th-breakout_sig")).toBeInTheDocument();

    // Toggle plugin column off via Колонки popover
    fireEvent.click(screen.getByTestId("screener-columns-btn"));
    fireEvent.click(screen.getByTestId("screener-col-toggle-breakout_sig"));
    expect(screen.queryByTestId("screener-th-breakout_sig")).not.toBeInTheDocument();

    // Toggle column back on
    fireEvent.click(screen.getByTestId("screener-col-toggle-breakout_sig"));
    expect(screen.getByTestId("screener-th-breakout_sig")).toBeInTheDocument();

    // Sort by change_pct
    fireEvent.click(screen.getByTestId("screener-th-change_pct"));
    await waitFor(() => {
      expect(apiMocks.fetchQuikScreener).toHaveBeenLastCalledWith(
        expect.objectContaining({
          sort_by: "change_pct",
          sort_dir: "desc",
        }),
        expect.any(AbortSignal),
      );
    });

    // Row actions
    fireEvent.click(screen.getByTestId("screener-action-chart-SiH6"));
    expect(onSelectTicker).toHaveBeenCalledWith("SiH6");

    fireEvent.click(screen.getByTestId("screener-action-cond-SBER"));
    expect(onOpenConditionalOrder).toHaveBeenCalledWith("SBER");

    fireEvent.click(screen.getByTestId("screener-action-copilot-SBER"));
    expect(onAskCopilot).toHaveBeenCalledWith(expect.stringContaining("SBER"));
  });
});

describe("Stage 8 — BondsScreenerView", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.fetchBonds.mockResolvedValue({
      bonds: MOCK_BONDS,
      count: MOCK_BONDS.length,
    });
    apiMocks.refreshBonds.mockResolvedValue({
      bonds: MOCK_BONDS,
      count: MOCK_BONDS.length,
    });
    apiMocks.calculateBondPurchase.mockResolvedValue(MOCK_BOND_CALC);
  });

  it("renders OFZ and VDO bonds with YTM and НКД and displays Decimal purchase breakdown", async () => {
    const onAskCopilot = vi.fn();
    render(<BondsScreenerView onAskCopilot={onAskCopilot} />);

    const ofzRow = await screen.findByTestId("bond-row-SU26238RMFS4");
    const vdoRow = screen.getByTestId("bond-row-RU000A108VDO");

    expect(ofzRow).toHaveTextContent("15,85%");
    expect(ofzRow).toHaveTextContent("18,42");
    expect(vdoRow).toHaveTextContent("28,40%");
    expect(vdoRow).toHaveTextContent("42,15");

    // Select VDO bond and verify calculator calls backend with exact params
    fireEvent.click(vdoRow);

    await waitFor(() => {
      expect(apiMocks.calculateBondPurchase).toHaveBeenCalledWith(
        {
          secid: "RU000A108VDO",
          lots: 10,
          commission_pct: "0.05",
        },
        expect.any(AbortSignal),
      );
    });

    const result = await screen.findByTestId("bond-calc-result");
    expect(within(result).getByTestId("bond-calc-total-debit")).toHaveTextContent("10 276,64");
    expect(result).toHaveTextContent("9 850,00");
    expect(result).toHaveTextContent("421,50");
    expect(result).toHaveTextContent("338,00");
    expect(result).toHaveTextContent("2 262,00");

    // Copilot prompt button
    fireEvent.click(screen.getByTestId("bond-ask-copilot-btn"));
    expect(onAskCopilot).toHaveBeenCalledWith(expect.stringContaining("RU000A108VDO"));

    // Refresh from MOEX
    fireEvent.click(screen.getByTestId("bonds-refresh-btn"));
    await waitFor(() => {
      expect(apiMocks.refreshBonds).toHaveBeenCalledTimes(1);
    });
  });
});

describe("Stage 8 — ConditionalOrdersModal", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.createConditionalOrderDraft.mockResolvedValue({
      order: MOCK_DRAFT_STOP_LIMIT,
      orders: [MOCK_DRAFT_STOP_LIMIT],
      count: 1,
    });
    apiMocks.approveConditionalOrder.mockResolvedValue({
      order: { ...MOCK_DRAFT_STOP_LIMIT, status: "ACTIVE" },
      orders: [{ ...MOCK_DRAFT_STOP_LIMIT, status: "ACTIVE" }],
      count: 1,
    });
  });

  it("drafts a STOP_LIMIT order, shows protective limit_price preview, and approves it", async () => {
    const onClose = vi.fn();
    const onChanged = vi.fn();

    render(
      <ConditionalOrdersModal
        open={true}
        initialTicker="SBER"
        referencePrice="285.00"
        tradingHalted={false}
        onClose={onClose}
        onChanged={onChanged}
      />,
    );

    expect(screen.getByTestId("conditional-orders-modal")).toBeInTheDocument();

    fireEvent.change(screen.getByTestId("cond-lots-input"), { target: { value: "5" } });
    fireEvent.change(screen.getByTestId("cond-trigger-price-input"), { target: { value: "280,00" } });
    fireEvent.change(screen.getByTestId("cond-thesis-input"), { target: { value: "Защита позиции" } });

    fireEvent.click(screen.getByTestId("cond-draft-btn"));

    await waitFor(() => {
      expect(apiMocks.createConditionalOrderDraft).toHaveBeenCalledWith({
        ticker: "SBER",
        side: "sell",
        order_type: "STOP_LIMIT",
        lots: 5,
        trigger_price: "280.00",
        protective_spread_pct: "0.30",
        execution_venue: "LOCAL_TERMINAL",
        thesis: "Защита позиции",
      });
    });

    const preview = await screen.findByTestId("cond-draft-preview");
    expect(preview).toHaveTextContent("DRAFT");
    expect(within(preview).getByTestId("cond-preview-limit-price")).toHaveTextContent("279,16");
    expect(preview).toHaveTextContent("Защитный спред 0,30%");

    fireEvent.click(screen.getByTestId("cond-approve-btn"));

    await waitFor(() => {
      expect(apiMocks.approveConditionalOrder).toHaveBeenCalledWith("cond-1");
      expect(onChanged).toHaveBeenCalled();
      expect(onClose).toHaveBeenCalled();
    });
  });

  it("disables approve button when tradingHalted is true", async () => {
    render(
      <ConditionalOrdersModal
        open={true}
        initialTicker="SBER"
        referencePrice="285.00"
        tradingHalted={true}
        onClose={vi.fn()}
      />,
    );

    expect(screen.getByTestId("cond-halted-banner")).toBeInTheDocument();
    fireEvent.change(screen.getByTestId("cond-trigger-price-input"), { target: { value: "280,00" } });
    fireEvent.click(screen.getByTestId("cond-draft-btn"));

    await screen.findByTestId("cond-draft-preview");
    expect(screen.getByTestId("cond-approve-btn")).toBeDisabled();
  });
});

describe("Stage 8 — BottomPanel gating & conditional orders", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.fetchNews.mockResolvedValue({ items: [], count: 0 });
    apiMocks.fetchConditionalOrders.mockResolvedValue({
      orders: MOCK_ACTIVE_COND_ORDERS,
      count: MOCK_ACTIVE_COND_ORDERS.length,
    });
    apiMocks.cancelConditionalOrder.mockResolvedValue({
      order: { ...MOCK_ACTIVE_COND_ORDERS[0]!, status: "CANCELLED" },
      orders: MOCK_ACTIVE_COND_ORDERS,
      count: 2,
    });
    apiMocks.cancelAllConditionalOrders.mockResolvedValue({ cancelled_count: 2 });
  });

  it("hides optional tabs when enabledModules only has bonds_investor modules and auto-switches to orders", async () => {
    const { rerender } = render(
      <BottomPanel
        ticker="SBER"
        orderbook={null}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
        enabledModules={null}
      />,
    );

    // Wait for initial mount fetches to settle cleanly
    await waitFor(() => {
      expect(apiMocks.fetchNews).toHaveBeenCalled();
      expect(apiMocks.fetchConditionalOrders).toHaveBeenCalled();
    });

    // Default: all tabs visible
    expect(screen.getByTestId("bottom-tab-orderbook")).toBeInTheDocument();
    expect(screen.getByTestId("bottom-tab-ml")).toBeInTheDocument();
    expect(screen.getByTestId("bottom-tab-backtest")).toBeInTheDocument();
    expect(screen.getByTestId("bottom-tab-xray")).toBeInTheDocument();
    expect(screen.getByTestId("bottom-tab-news")).toBeInTheDocument();

    // Switch to bonds_investor profile modules
    rerender(
      <BottomPanel
        ticker="SBER"
        orderbook={null}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
        enabledModules={["market_table", "bonds_yield"]}
      />,
    );

    expect(screen.queryByTestId("bottom-tab-orderbook")).not.toBeInTheDocument();
    expect(screen.queryByTestId("bottom-tab-ml")).not.toBeInTheDocument();
    expect(screen.queryByTestId("bottom-tab-backtest")).not.toBeInTheDocument();
    expect(screen.queryByTestId("bottom-tab-xray")).not.toBeInTheDocument();
    expect(screen.queryByTestId("bottom-tab-news")).not.toBeInTheDocument();

    // Core tabs remain & orders panel auto-activated
    expect(screen.getByTestId("tab-orders")).toBeInTheDocument();
    expect(screen.getByTestId("bottom-tab-journal")).toBeInTheDocument();
    expect(screen.getByTestId("orders-panel")).toBeInTheDocument();

    // Conditional orders button hidden when conditional_orders module disabled
    expect(screen.queryByTestId("orders-subtab-conditional")).not.toBeInTheDocument();
  });

  it("renders conditional orders sub-tab, lists orders, opens modal, and cancels order", async () => {
    const onOpenModal = vi.fn();

    render(
      <BottomPanel
        ticker="SBER"
        orderbook={null}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
        enabledModules={["conditional_orders"]}
        onOpenConditionalOrderModal={onOpenModal}
      />,
    );

    expect(screen.getByTestId("orders-panel")).toBeInTheDocument();

    // Open conditional modal button
    fireEvent.click(screen.getByTestId("open-conditional-order-btn"));
    expect(onOpenModal).toHaveBeenCalledWith("SBER");

    // Switch to conditional sub-tab
    fireEvent.click(screen.getByTestId("orders-subtab-conditional"));

    const table = await screen.findByTestId("conditional-orders-table");
    expect(table).toHaveTextContent("STOP_LIMIT");
    expect(table).toHaveTextContent("TRAILING_STOP");
    expect(table).toHaveTextContent("279,16");
    expect(table).toHaveTextContent("134,01");

    // Cancel single conditional order
    fireEvent.click(screen.getByTestId("btn-cancel-conditional-cond-active-1"));
    await waitFor(() => {
      expect(apiMocks.cancelConditionalOrder).toHaveBeenCalledWith("cond-active-1");
    });

    // Cancel all conditional orders
    fireEvent.click(screen.getByTestId("cancel-all-conditional-btn"));
    await waitFor(() => {
      expect(apiMocks.cancelAllConditionalOrders).toHaveBeenCalledTimes(1);
    });
  });
});
