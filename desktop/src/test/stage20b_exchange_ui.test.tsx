import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AccountMarginModal } from "../components/broker/AccountMarginModal";
import { TopBar } from "../components/TopBar";
import { BottomPanel } from "../components/BottomPanel";
import { OrderTicketPanel } from "../components/OrderTicketPanel";
import { StatusBar } from "../components/StatusBar";
import { DomProPanel } from "../components/dom/DomProPanel";
import { MarketScreenerView } from "../components/MarketScreenerView";
import { OrderDiffCard } from "../components/OrderDiffCard";
import { MarketTransportIndicator } from "../components/market/MarketTransportIndicator";
import type { OrderDiffView, Orderbook } from "../types/api";

const brokerMocks = vi.hoisted(() => ({
  fetchBrokerAccounts: vi.fn(),
  fetchMarginLimits: vi.fn(),
  selectBrokerAccount: vi.fn(),
}));

vi.mock("../lib/brokerAccountApi", () => brokerMocks);

const exchangeMocks = vi.hoisted(() => ({
  fetchMarketTransportStatus: vi.fn(),
  fetchExchangeSpec: vi.fn(),
}));
vi.mock("../lib/marketExchangeApi", () => exchangeMocks);

const apiMocks = vi.hoisted(() => ({
  fetchQuikScreener: vi.fn(),
  downloadScreenerCsv: vi.fn(),
  domClickOrder: vi.fn(),
  domPreviewBracket: vi.fn(),
}));
vi.mock("../lib/api", async () => ({ ...(await vi.importActual<typeof import("../lib/api")>("../lib/api")), ...apiMocks }));

const OB: Orderbook = { ticker: "SiH7", bids: [{ price: "89900", quantity: 1, total_rub: "89900" }], asks: [{ price: "111000", quantity: 1, total_rub: "111000" }], spread_abs: "21100", spread_pct: "1", updated_at: "2026-12-23T12:00:00Z", source: "moex" };

const DIFF: OrderDiffView = {
  id: "diff-20b", broker_mode: "paper", source: "manual_ticket", ticker: "SiH7", ticker_name: "Si", sector: "FORTS", side: "buy", order_type: "LIMIT", limit_price: "111000", lots: 1, quantity: 1, lot_size: 1, entry_price: "111000", stop_loss: null, take_profit: null, stop_distance_pct: null, take_distance_pct: null, notional_rub: "111000", commission_rub: "1", total_cash_impact_rub: "-111001", commission_rate_pct: "0.01", risk_rub: null, risk_pct: null, potential_profit_rub: null, risk_reward_ratio: null, status: "DRAFT", verdict: "BLOCK",
  before: { cash_rub: "200000", position_lots: 0, position_qty: 0, position_value_rub: "0", ticker_weight_pct: "0", sector_weight_pct: "0" }, after: { cash_rub: "88999", position_lots: 1, position_qty: 1, position_value_rub: "111000", ticker_weight_pct: "55", sector_weight_pct: "55" },
  checks: [{ code: "PRICE_LIMIT_BREACH", severity: "BLOCK", message: "За планками" }, { code: "DISCRETE_AUCTION", severity: "WARN", message: "Активен аукцион" }], execution: null, reason: "test", created_at: "2026-12-23T12:00:00Z", updated_at: "2026-12-23T12:00:00Z", executed_at: null,
    time_in_force: "DAY",
};

describe("Stage 20B exchange UI", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    brokerMocks.fetchBrokerAccounts.mockResolvedValue([
      { account_id: "acc-1", name: "Основной", account_type: "BROKER", status: "OPEN", access_level: "FULL_ACCESS", is_active: true, opened_at: null },
      { account_id: "acc-2", name: "ИИС", account_type: "IIS", status: "OPEN", access_level: "FULL_ACCESS", is_active: false, opened_at: null },
    ]);
    brokerMocks.fetchMarginLimits.mockResolvedValue({
      account_id: "acc-1", mode: "tinvest_live", as_of: null, source: "tinvest",
      npr1_rub: null, npr2_rub: "0", uds_pct: "12.50", margin_sufficiency_ratio: null,
      margin_status: "MARGIN_CALL", leverage_ratio: "2.10", cash_t0_rub: "0", cash_t1_rub: null,
      free_cash_rub: "1000", blocked_go_rub: null, blocked_orders_rub: "25.50",
      variation_margin_rub: null, data_issues: ["FORTS_GO_UNAVAILABLE"],
    });
    brokerMocks.selectBrokerAccount.mockResolvedValue({ account_id: "acc-2", name: "ИИС", account_type: "IIS", status: "OPEN", access_level: "FULL_ACCESS", is_active: true, opened_at: null });
    exchangeMocks.fetchMarketTransportStatus.mockResolvedValue({ feed_status: "broker", transport_mode: "grpc_stream", stream_connected: true, stream_reconnects: 2, last_fallback_reason: null });
    exchangeMocks.fetchExchangeSpec.mockResolvedValue({ ticker: "SiH7", board: "RFUD", asset_class: "futures", lot_size: 1, price_step: "1", step_price: "1", point_value: "1", initial_margin_rub: "10000", clearing_windows_msk: [], price_limit_up: "110000", price_limit_down: "90000", open_interest: 100, open_interest_delta: 5, trading_status: "D", is_discrete_auction: true, market_data_updated_at: "2026-12-23T12:00:00Z", market_data_stale: false });
    apiMocks.fetchQuikScreener.mockResolvedValue({ rows: [
      { ticker: "SiH7", name: "Si", asset_class: "futures", board: "RFUD", last_price: "100", change_pct: "1", turnover_rub: "1", spread_bps: "1", rvol: "1", vwap_dist_pct: "1", regime: null, active_news_shock: false, ytm_pct: null, open_interest: 10, open_interest_delta: -2, is_discrete_auction: true, plugin_signals: {} },
      { ticker: "BRH7", name: "BR", asset_class: "futures", board: "RFUD", last_price: "100", change_pct: "1", turnover_rub: "1", spread_bps: "1", rvol: "1", vwap_dist_pct: "1", regime: null, active_news_shock: false, ytm_pct: null, open_interest: 20, open_interest_delta: 4, is_discrete_auction: false, plugin_signals: {} },
    ], count: 2, total_count: 2, universe_counts: { stocks: 0, futures: 2, bonds: 0 }, asset_class: "all", preset: "all", sort_by: "turnover_rub", sort_dir: "desc" });
  });

  it("keeps index order entry hidden even when the previous ticker had its ticket open", async () => {
    const props = { orderbook: null, marketStats: undefined, hardware: null, mlStatus: null, events: [], onApproveOrderDiff: vi.fn(), onRejectOrderDiff: vi.fn() };
    const { rerender } = render(<BottomPanel {...props} ticker="SBER" />);
    fireEvent.click(screen.getByTestId("toggle-order-ticket-btn"));
    expect(screen.getByTestId("manual-order-ticket")).toBeVisible();
    rerender(<BottomPanel {...props} ticker="IMOEX" isIndex />);
    expect(screen.getByTestId("index-execution-blocked")).toBeVisible();
    expect(screen.queryByTestId("manual-order-ticket")).not.toBeInTheDocument();
    expect(screen.queryByTestId("toggle-order-ticket-btn")).not.toBeInTheDocument();
    expect(screen.getByTestId("toggle-dom-pro-btn")).toBeDisabled();
  });

  it("displays exact SPBDMFUT step value and both funding rates", async () => {
    exchangeMocks.fetchExchangeSpec.mockResolvedValueOnce({ ticker: "TSLAPERPA", board: "SPBDMFUT", lot_size: 1, price_step: "0.01", step_price: "0.8317", default_long_funding_bps_per_day: "6.50", default_short_funding_bps_per_day: "6.50" });
    render(<OrderTicketPanel ticker="TSLAPERPA" referencePrice="425.25" tradingHalted={false} onApproveDiff={vi.fn()} onRejectDiff={vi.fn()} />);
    const details = await screen.findByTestId("forts-contract-spec");
    expect(details).toHaveTextContent("SPBDMFUT");
    expect(screen.getByTestId("forts-step-value")).toHaveTextContent(/^0\.8317$/);
    expect(screen.getByTestId("contract-funding-long")).toHaveTextContent(/^6\.50$/);
    expect(screen.getByTestId("contract-funding-short")).toHaveTextContent(/^6\.50$/);
  });

  it("shows MARGIN_CALL, preserves zero, renders null as dash and switches a confirmed LIVE account", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const onAccountChanged = vi.fn().mockResolvedValue(undefined);
    render(<AccountMarginModal brokerMode="tinvest_live" onClose={vi.fn()} onAccountChanged={onAccountChanged} />);

    expect(await screen.findByText("Маржин-колл")).toBeInTheDocument();
    expect(screen.getByText("FORTS_GO_UNAVAILABLE")).toBeInTheDocument();
    expect(screen.getAllByText("—").length).toBeGreaterThan(0);
    expect(screen.getAllByText(/0,00/).length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole("button", { name: "Выбрать" }));
    await waitFor(() => expect(brokerMocks.selectBrokerAccount).toHaveBeenCalledWith("acc-2", expect.any(AbortSignal)));
    await waitFor(() => expect(onAccountChanged).toHaveBeenCalledTimes(1));
  });

  it("uses the existing TopBar balance block as the entry point and shows only an alert dot", () => {
    const onOpen = vi.fn();
    render(<TopBar portfolio={null} liveSummary={null} tradingHalted={false} killSwitchBusy={false} copilotOpen={false} onToggleKillSwitch={vi.fn()} onOpenAccountMargin={onOpen} marginStatus="CAUTION" showWindowControls={false} />);
    fireEvent.click(screen.getByTestId("topbar-account-margin"));
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("topbar-margin-alert")).toBeInTheDocument();
  });

  it("renders Push and REST transport states with reconnect and fallback details", async () => {
    const { unmount } = render(<StatusBar brokerMode="paper" wsConnected transportSlot={<MarketTransportIndicator />} />);
    expect(await screen.findByTestId("transport-status")).toHaveTextContent("Push");
    expect(screen.getByTestId("transport-status")).toHaveAttribute("title", expect.stringContaining("2"));
    unmount();
    exchangeMocks.fetchMarketTransportStatus.mockResolvedValue({ feed_status: "broker", transport_mode: "rest_polling", stream_connected: false, stream_reconnects: 3, last_fallback_reason: "STREAM_FAILED" });
    render(<StatusBar brokerMode="tinvest_sandbox" wsConnected transportSlot={<MarketTransportIndicator />} />);
    expect(await screen.findByTestId("transport-status")).toHaveTextContent("REST");
    expect(screen.getByTestId("transport-status")).toHaveAttribute("title", expect.stringContaining("STREAM_FAILED"));
  });

  it("shows confirmed price limits and discrete auction and aborts exchange request on ticker change", async () => {
    let firstSignal: AbortSignal | undefined;
    exchangeMocks.fetchExchangeSpec.mockImplementationOnce((_ticker: string, signal: AbortSignal) => { firstSignal = signal; return new Promise(() => undefined); }).mockResolvedValueOnce({ ticker: "BRH7", board: "RFUD", asset_class: "futures", lot_size: 1, price_step: "1", step_price: "1", point_value: "1", initial_margin_rub: null, clearing_windows_msk: [], price_limit_up: "120", price_limit_down: "80", open_interest: 10, open_interest_delta: 1, trading_status: "D", is_discrete_auction: true, market_data_updated_at: "2026-12-23T12:00:00Z", market_data_stale: false });
    const { rerender } = render(<DomProPanel ticker="SiH7" orderbook={OB} tradingHalted={false} />);
    rerender(<DomProPanel ticker="BRH7" orderbook={{ ...OB, ticker: "BRH7" }} tradingHalted={false} />);
    await waitFor(() => expect(firstSignal?.aborted).toBe(true));
    expect(await screen.findByTestId("dom-price-limits")).toHaveTextContent("80,00 — 120,00");
    expect(screen.getByTestId("dom-discrete-auction")).toBeInTheDocument();
  });

  it("maps the actual 20B-1 risk codes", () => {
    render(<OrderDiffCard diff={DIFF} />);
    expect(screen.getByTestId("risk-check-badge-PRICE_LIMIT_BREACH")).toHaveTextContent("Цена вне планок MOEX");
    expect(screen.getByTestId("risk-check-badge-DISCRETE_AUCTION")).toHaveTextContent("Дискретный аукцион");
  });

  it("adds OI columns, DA badge and requests server-side OI sorting", async () => {
    render(<MarketScreenerView activeTicker="SiH7" onSelectTicker={vi.fn()} onOpenConditionalOrder={vi.fn()} onAskCopilot={vi.fn()} />);
    await screen.findByTestId("screener-row-SiH7");
    fireEvent.click(screen.getByTestId("screener-columns-btn"));
    fireEvent.click(screen.getByTestId("screener-col-toggle-open_interest"));
    fireEvent.click(screen.getByTestId("screener-col-toggle-open_interest_delta"));
    fireEvent.click(screen.getByTestId("screener-th-open_interest"));
    await waitFor(() => expect(apiMocks.fetchQuikScreener).toHaveBeenCalledTimes(2));
    expect(apiMocks.fetchQuikScreener).toHaveBeenLastCalledWith(
      expect.objectContaining({ sort_by: "open_interest", sort_dir: "desc" }),
      expect.any(AbortSignal),
    );
    expect(screen.queryByTestId("screener-local-sort-note")).not.toBeInTheDocument();
    const rows = screen.getAllByRole("row").slice(1);
    expect(rows[0]).toHaveTextContent("10");
    expect(screen.getByTestId("screener-row-SiH7")).toHaveTextContent("ДА");
  });
});