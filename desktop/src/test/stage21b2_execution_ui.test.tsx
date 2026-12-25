import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MarketScreenerView } from "../components/MarketScreenerView";
import { OrderTicketPanel } from "../components/OrderTicketPanel";
import { DomProPanel } from "../components/dom/DomProPanel";
import { formatPrice } from "../lib/format";
import type { ExchangeSpecView, OrderDiffView, Orderbook } from "../types/api";

const apiMocks = vi.hoisted(() => ({
  domClickOrder: vi.fn(),
  domPreviewBracket: vi.fn(),
  fetchQuikScreener: vi.fn(),
  downloadScreenerCsv: vi.fn(),
}));
vi.mock("../lib/api", async () => ({
  ...(await vi.importActual<typeof import("../lib/api")>("../lib/api")),
  ...apiMocks,
}));

const exchangeMocks = vi.hoisted(() => ({ fetchExchangeSpec: vi.fn() }));
vi.mock("../lib/marketExchangeApi", () => exchangeMocks);

const executionMocks = vi.hoisted(() => ({
  fetchMaxLots: vi.fn(),
  createExecutionOrderDiff: vi.fn(),
}));
vi.mock("../lib/executionApi", () => executionMocks);

const bondMocks = vi.hoisted(() => ({ priceBondFromYtm: vi.fn() }));
vi.mock("../lib/bondOrderApi", () => bondMocks);

const ORDERBOOK: Orderbook = {
  ticker: "SBER",
  bids: [{ price: "280.00", quantity: 10, total_rub: "28000" }],
  asks: [{ price: "280.10", quantity: 10, total_rub: "28010" }],
  spread_abs: "0.10",
  spread_pct: "0.0357",
  updated_at: "2026-12-24T10:00:00Z",
  source: "paper",
};

function exchangeSpec(overrides: Partial<ExchangeSpecView> = {}): ExchangeSpecView {
  return {
    ticker: "SBER",
    board: "TQBR",
    asset_class: "stock",
    lot_size: 10,
    price_step: "0.01",
    step_price: "0.01",
    point_value: "1",
    initial_margin_rub: null,
    clearing_windows_msk: [],
    price_limit_up: null,
    price_limit_down: null,
    open_interest: null,
    open_interest_delta: null,
    trading_status: null,
    is_discrete_auction: false,
    market_data_updated_at: null,
    market_data_stale: true,
    supported_time_in_force: ["DAY", "IOC", "FOK"],
    dlong: null,
    dshort: "0",
    ...overrides,
  };
}

function draft(overrides: Partial<OrderDiffView> = {}): OrderDiffView {
  return {
    id: "diff-21b2",
    broker_mode: "paper",
    source: "manual_ticket",
    status: "DRAFT",
    verdict: "OK",
    ticker: "SBER",
    ticker_name: "Сбербанк",
    sector: "Финансы",
    side: "buy",
    order_type: "LIMIT",
    limit_price: "280.00",
    lots: 1,
    quantity: 10,
    lot_size: 10,
    entry_price: "280.00",
    stop_loss: null,
    take_profit: null,
    stop_distance_pct: null,
    take_distance_pct: null,
    notional_rub: "2800.00",
    commission_rub: "1.40",
    total_cash_impact_rub: "-2801.40",
    risk_rub: null,
    risk_pct: null,
    potential_profit_rub: null,
    risk_reward_ratio: null,
    before: { cash_rub: "10000", position_lots: 0, position_qty: 0, position_value_rub: "0", ticker_weight_pct: "0", sector_weight_pct: "0" },
    after: { cash_rub: "7198.60", position_lots: 1, position_qty: 10, position_value_rub: "2800", ticker_weight_pct: "28", sector_weight_pct: "28" },
    checks: [],
    execution: null,
    reason: null,
    created_at: "2026-12-24T10:00:00Z",
    updated_at: "2026-12-24T10:00:00Z",
    executed_at: null,
    time_in_force: "DAY",
    ...overrides,
  };
}

describe("Stage 21B-2 desktop execution contracts", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    exchangeMocks.fetchExchangeSpec.mockResolvedValue(exchangeSpec());
    executionMocks.fetchMaxLots.mockResolvedValue({
      ticker: "SBER",
      account_id: null,
      max_buy_lots: 0,
      max_sell_lots: null,
      max_buy_margin_lots: 12,
      max_sell_margin_lots: null,
      dlong: null,
      dshort: "0",
      dlong_min: null,
      dshort_min: null,
      data_status: "stale",
    });
    executionMocks.createExecutionOrderDiff.mockResolvedValue(draft());
    apiMocks.domPreviewBracket.mockResolvedValue({ ticker: "SBER", lots: 1, entry_price: "280.00", stop_loss: null, take_profit: null, stop_venue: "BROKER_SERVER", atr: null, risk_rub: null, reward_rub: null, rr_ratio: null });
  });

  it("preserves zero while formatting null as an em dash", () => {
    expect(formatPrice(null)).toBe("—");
    expect(formatPrice("0")).toBe("0,00");
  });

  it("shows stale max-lots fallback and disables null/zero chips and unsupported POST_ONLY", async () => {
    render(<DomProPanel ticker="SBER" orderbook={ORDERBOOK} brokerMode="paper" tradingHalted={false} />);
    expect(await screen.findByTestId("dom-max-lots-status")).toHaveTextContent("устарело");
    expect(screen.getByTestId("dom-max-buy")).toBeDisabled();
    expect(screen.getByTestId("dom-max-sell")).toBeDisabled();
    expect(screen.getByTestId("dom-max-margin")).toHaveTextContent("12 / —");
    const postOnly = screen.getByTestId("dom-tif-select").querySelector('option[value="POST_ONLY"]');
    expect(postOnly).toBeDisabled();
    expect(await screen.findByTestId("dom-dshort")).toHaveTextContent("0");
  });

  it("propagates the selected broker-supported TIF into OrderDiff", async () => {
    exchangeMocks.fetchExchangeSpec.mockResolvedValue(exchangeSpec({ supported_time_in_force: ["DAY", "IOC", "FOK", "POST_ONLY"] }));
    executionMocks.createExecutionOrderDiff.mockResolvedValue(draft({ time_in_force: "POST_ONLY" }));
    render(<OrderTicketPanel ticker="SBER" referencePrice="280.00" tradingHalted={false} onApproveDiff={vi.fn()} onRejectDiff={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("ticket-type-limit"));
    fireEvent.change(screen.getByTestId("ticket-tif-select"), { target: { value: "POST_ONLY" } });
    fireEvent.click(screen.getByTestId("ticket-preview-btn"));
    await waitFor(() => expect(executionMocks.createExecutionOrderDiff).toHaveBeenCalledWith(expect.objectContaining({ time_in_force: "POST_ONLY" }), expect.any(AbortSignal)));
    expect(await screen.findByTestId("order-tif-badge")).toHaveTextContent("POST_ONLY");
  });

  it("debounces and aborts stale bond YTM pricing, then stages exact server price_pct", async () => {
    exchangeMocks.fetchExchangeSpec.mockResolvedValue(exchangeSpec({ ticker: "SU26248RMFS3", board: "TQOB", asset_class: "bond" }));
    let firstSignal: AbortSignal | undefined;
    bondMocks.priceBondFromYtm
      .mockImplementationOnce((_ticker: string, _ytm: string, _lots: number, signal: AbortSignal) => {
        firstSignal = signal;
        return new Promise(() => undefined);
      })
      .mockResolvedValueOnce({ price_pct: "87.4321", clean_price_rub: "874.32", nkd_rub: "21.40", dirty_price_rub: "895.72", total_cost_rub: "896.17", estimated_fee_rub: "0.45" });
    executionMocks.createExecutionOrderDiff.mockResolvedValue(draft({ ticker: "SU26248RMFS3", entry_price: "87.4321", limit_price: "87.4321" }));
    render(<OrderTicketPanel ticker="SU26248RMFS3" referencePrice="87.55" tradingHalted={false} onApproveDiff={vi.fn()} onRejectDiff={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("ticket-type-limit"));
    fireEvent.click(await screen.findByTestId("bond-mode-ytm"));
    fireEvent.change(screen.getByTestId("ticket-ytm-input"), { target: { value: "15,80" } });
    await waitFor(() => expect(bondMocks.priceBondFromYtm).toHaveBeenCalledTimes(1), { timeout: 1000 });
    fireEvent.change(screen.getByTestId("ticket-ytm-input"), { target: { value: "15,70" } });
    await waitFor(() => expect(firstSignal?.aborted).toBe(true));
    await waitFor(() => expect(bondMocks.priceBondFromYtm).toHaveBeenCalledTimes(2), { timeout: 1000 });
    expect(await screen.findByTestId("bond-ytm-result")).toHaveTextContent("87,4321");
    expect(screen.getByTestId("bond-ytm-result")).toHaveTextContent("896,17");
    fireEvent.click(screen.getByTestId("ticket-preview-btn"));
    await waitFor(() => expect(executionMocks.createExecutionOrderDiff).toHaveBeenCalledWith(expect.objectContaining({ ticker: "SU26248RMFS3", limit_price: "87.4321" }), expect.any(AbortSignal)));
  });

  it("renders optional dlong/dshort screener columns with null and zero preserved", async () => {
    apiMocks.fetchQuikScreener.mockResolvedValue({ rows: [{ ticker: "SBER", name: "Сбербанк", asset_class: "stock", board: "TQBR", last_price: "280", change_pct: "0", turnover_rub: "0", spread_bps: 0, rvol: "0", vwap_dist_pct: "0", regime: null, active_news_shock: false, ytm_pct: null, dlong: null, dshort: "0", plugin_signals: {} }], count: 1, total_count: 1, universe_counts: { stocks: 1, futures: 0, bonds: 0 } });
    render(<MarketScreenerView activeTicker="SBER" onSelectTicker={vi.fn()} onOpenConditionalOrder={vi.fn()} onAskCopilot={vi.fn()} />);
    await screen.findByTestId("screener-row-SBER");
    fireEvent.click(screen.getByTestId("screener-columns-btn"));
    fireEvent.click(screen.getByTestId("screener-col-toggle-dlong"));
    fireEvent.click(screen.getByTestId("screener-col-toggle-dshort"));
    expect(screen.getByTestId("screener-dlong-SBER")).toHaveTextContent("—");
    expect(screen.getByTestId("screener-dshort-SBER")).toHaveTextContent("0,0000");
  });

  it("keeps typed limit price and bond YTM entry across live reference-price ticks (Stage 22-QA regression)", async () => {
    exchangeMocks.fetchExchangeSpec.mockResolvedValue(
      exchangeSpec({ ticker: "SU26248RMFS3", board: "TQOB", asset_class: "bond" }),
    );
    bondMocks.priceBondFromYtm.mockResolvedValue({
      price_pct: "87.4321",
      clean_price_rub: "874.32",
      nkd_rub: "21.40",
      dirty_price_rub: "895.72",
      total_cost_rub: "896.17",
      estimated_fee_rub: "0.45",
    });

    const { rerender } = render(
      <OrderTicketPanel
        ticker="SU26248RMFS3"
        referencePrice="87.55"
        tradingHalted={false}
        onApproveDiff={vi.fn()}
        onRejectDiff={vi.fn()}
      />,
    );
    fireEvent.click(await screen.findByTestId("ticket-type-limit"));
    fireEvent.click(await screen.findByTestId("bond-mode-ytm"));
    fireEvent.change(screen.getByTestId("ticket-ytm-input"), { target: { value: "15,80" } });
    await waitFor(() => expect(bondMocks.priceBondFromYtm).toHaveBeenCalledTimes(1), { timeout: 1000 });
    expect(await screen.findByTestId("bond-ytm-result")).toHaveTextContent("87,4321");

    // A live quote tick must not drop the operator's YTM entry or its server pricing.
    rerender(
      <OrderTicketPanel
        ticker="SU26248RMFS3"
        referencePrice="87.90"
        tradingHalted={false}
        onApproveDiff={vi.fn()}
        onRejectDiff={vi.fn()}
      />,
    );
    expect(screen.getByTestId("ticket-ytm-input")).toHaveValue("15,80");
    expect(screen.getByTestId("bond-ytm-result")).toHaveTextContent("87,4321");
    expect(bondMocks.priceBondFromYtm).toHaveBeenCalledTimes(1);

    // Price mode: typed limit price survives ticks, only an empty field is prefilled.
    fireEvent.click(screen.getByTestId("bond-mode-price"));
    fireEvent.change(screen.getByTestId("ticket-limit-price-input"), { target: { value: "86,50" } });
    rerender(
      <OrderTicketPanel
        ticker="SU26248RMFS3"
        referencePrice="88.10"
        tradingHalted={false}
        onApproveDiff={vi.fn()}
        onRejectDiff={vi.fn()}
      />,
    );
    expect(screen.getByTestId("ticket-limit-price-input")).toHaveValue("86,50");

    fireEvent.change(screen.getByTestId("ticket-limit-price-input"), { target: { value: "" } });
    rerender(
      <OrderTicketPanel
        ticker="SU26248RMFS3"
        referencePrice="88.25"
        tradingHalted={false}
        onApproveDiff={vi.fn()}
        onRejectDiff={vi.fn()}
      />,
    );
    expect(screen.getByTestId("ticket-limit-price-input")).toHaveValue("88,25");
  });
});