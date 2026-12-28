import { createRef } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { BondCalculatorDrawer } from "../components/bonds/BondCalculatorDrawer";
import { BondGCurveChart } from "../components/bonds/BondGCurveChart";
import { AlertsPopover } from "../components/command/AlertsPopover";
import { CommandPalette } from "../components/command/CommandPalette";
import { CopilotPanel } from "../components/CopilotPanel";
import { DomProPanel } from "../components/dom/DomProPanel";
import { TradeJournalPanel } from "../components/journal/TradeJournalPanel";
import { buildWorkspaceAiContext } from "../lib/aiContext";
import type { BondPurchaseCalc, BondSnapshot, GCurveResponse, Orderbook } from "../types/api";

const apiMocks = vi.hoisted(() => ({
  domClickOrder: vi.fn(),
  domPreviewBracket: vi.fn(),
  fetchUnifiedJournalTrades: vi.fn(),
  patchUnifiedJournalNote: vi.fn(),
  createAlert: vi.fn(),
  deleteAlert: vi.fn(),
  searchMarketInstruments: vi.fn(),
}));

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return {
    ...actual,
    domClickOrder: apiMocks.domClickOrder,
    domPreviewBracket: apiMocks.domPreviewBracket,
    fetchUnifiedJournalTrades: apiMocks.fetchUnifiedJournalTrades,
    patchUnifiedJournalNote: apiMocks.patchUnifiedJournalNote,
    createAlert: apiMocks.createAlert,
    deleteAlert: apiMocks.deleteAlert,
    searchMarketInstruments: apiMocks.searchMarketInstruments,
  };
});

const SAMPLE_OB: Orderbook = {
  ticker: "SBER",
  bids: [{ price: "284.00", quantity: 10, total_rub: "28400" }],
  asks: [{ price: "284.20", quantity: 8, total_rub: "22736" }],
  spread_abs: "0.20",
  spread_pct: "0.0704",
  updated_at: "2026-12-21T10:00:00Z",
  source: "paper",
};

const SAMPLE_BOND: BondSnapshot = {
  secid: "SU26248RMFS3",
  isin: "RU000A108EH4",
  name: "ОФЗ 26248",
  short_name: "ОФЗ 26248",
  bond_type: "OFZ",
  credit_tier: "AAA",
  board: "TQOB",
  price_pct: "87.55",
  face_value_rub: "1000",
  accrued_interest_rub: "21.40",
  dirty_price_rub: "896.90",
  coupon_value_rub: "61.08",
  coupon_rate_pct: "12.25",
  coupon_period_days: 182,
  next_coupon_date: "2027-03-21",
  maturity_date: "2040-05-16",
  years_to_maturity: "13.40",
  ytm_pct: "15.80",
  duration_years: "6.50",
  spread_to_key_rate_bps: 180,
  g_spread_bps: 32,
  turnover_rub: "1180000000",
  updated_at: "2026-12-21T10:00:00Z",
};

const SAMPLE_GCURVE: GCurveResponse = {
  source: "ofz_fit_fallback",
  as_of: "2026-12-21T10:00:00Z",
  key_rate_pct: "14.00",
  points: [
    { tenor_years: "1.0", ytm_pct: "14.40" },
    { tenor_years: "5.0", ytm_pct: "15.20" },
    { tenor_years: "10.0", ytm_pct: "15.60" },
  ],
  bonds: [
    {
      secid: "SU26248RMFS3",
      short_name: "ОФЗ 26248",
      bond_type: "OFZ",
      credit_tier: "AAA",
      duration_years: "6.50",
      ytm_pct: "15.80",
      g_spread_bps: 32,
    },
  ],
};

const SAMPLE_CALC: BondPurchaseCalc = {
  secid: "SU26248RMFS3",
  lots: 10,
  commission_pct: "0.05",
  clean_cost_rub: "8755.00",
  accrued_interest_total_rub: "214.00",
  commission_rub: "4.48",
  total_debit_rub: "8973.48",
  annual_coupon_rub: "1225.00",
  tax_13_rub: "159.25",
  net_annual_coupon_rub: "1065.75",
  current_yield_pct: "13.99",
  ytm_pct: "15.80",
  years_to_maturity: "13.40",
  modified_duration_years: "5.62",
  convexity: "42.10",
  g_spread_bps: 32,
  rate_shocks: [
    { shift_bps: -200, shift_label: "-2%", new_ytm_pct: "13.80", new_price_pct: "99.10", price_change_pct: "13.19", pnl_rub: "1155.00" },
    { shift_bps: 200, shift_label: "+2%", new_ytm_pct: "17.80", new_price_pct: "77.90", price_change_pct: "-11.02", pnl_rub: "-965.00" },
  ],
  upcoming_coupons: [
    { payment_date: "2027-03-21", coupon_per_bond_rub: "61.08", total_coupon_rub: "610.80", net_coupon_rub: "531.40" },
  ],
};

describe("Stage 19B: QUIK Pro Ergonomics UI", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.searchMarketInstruments.mockResolvedValue({ items: [] });
    apiMocks.domPreviewBracket.mockResolvedValue({
      ticker: "SBER",
      lots: 5,
      entry_price: "284.00",
      stop_loss: "281.16",
      take_profit: "291.10",
      stop_venue: "BROKER_SERVER",
      atr: null,
      risk_rub: "1420.00",
      reward_rub: "3550.00",
      rr_ratio: "2.50",
    });
    apiMocks.domClickOrder.mockResolvedValue({
      executed: false,
      stop_venue: "BROKER_SERVER",
      diff: { id: "diff-dom-1", lots: 5, stop_loss: "281.16", take_profit: "291.10" },
    });
    apiMocks.fetchUnifiedJournalTrades.mockResolvedValue({
      items: [
        {
          id: "paper-1",
          trade_id: 1,
          source: "MANUAL",
          bot_id: null,
          ticker: "SBER",
          ticker_name: "Сбербанк",
          side: "buy",
          lots: 1,
          entry_price: "284.00",
          exit_price: null,
          commission_rub: "1.42",
          slippage_bps: "0.00",
          realized_pnl_rub: "350.00",
          r_multiple: "1.20",
          hold_duration_sec: null,
          executed_at: "2026-12-21T10:00:00Z",
          tags: ["По плану"],
          note: "Хороший вход",
        },
      ],
      summary: {
        total_trades: 1,
        closed_trades: 1,
        winrate_pct: "100.00",
        profit_factor: "99.99",
        realized_pnl_rub: "350.00",
        total_commission_rub: "1.42",
        avg_r_multiple: "1.20",
      },
    });
    apiMocks.patchUnifiedJournalNote.mockImplementation(async (_id, payload) => ({
      id: "paper-1",
      trade_id: 1,
      source: "MANUAL",
      bot_id: null,
      ticker: "SBER",
      ticker_name: "Сбербанк",
      side: "buy",
      lots: 1,
      entry_price: "284.00",
      exit_price: null,
      commission_rub: "1.42",
      slippage_bps: "0.00",
      realized_pnl_rub: "350.00",
      r_multiple: "1.20",
      hold_duration_sec: null,
      executed_at: "2026-12-21T10:00:00Z",
      tags: payload.tags ?? ["По плану"],
      note: payload.note ?? "",
    }));
  });

  it("DomProPanel switches 1R, blocks 1-Click in tinvest_live, and previews Auto SL/TP OrderDiff", async () => {
    const onDiff = vi.fn();
    const { rerender } = render(
      <DomProPanel
        ticker="SBER"
        orderbook={SAMPLE_OB}
        brokerMode="tinvest_live"
        tradingHalted={false}
        onOrderDiffCreated={onDiff}
      />,
    );

    const oneClickBtn = screen.getByTestId("dom-pro-mode-oneclick");
    expect(oneClickBtn).toBeDisabled();
    expect(oneClickBtn.getAttribute("title")).toContain("подтверждение обязательно");

    rerender(
      <DomProPanel
        ticker="SBER"
        orderbook={SAMPLE_OB}
        brokerMode="paper"
        tradingHalted={false}
        onOrderDiffCreated={onDiff}
      />,
    );

    fireEvent.click(screen.getByTestId("dom-pro-lots-1r"));
    fireEvent.click(screen.getByTestId("dom-bid-row-0").querySelector("button")!);

    await waitFor(() => {
      expect(apiMocks.domClickOrder).toHaveBeenCalledWith(
        expect.objectContaining({
          ticker: "SBER",
          side: "buy",
          sizing_mode: "one_r",
          auto_bracket: true,
          one_click: false,
        }),
        expect.any(AbortSignal),
      );
      expect(onDiff).toHaveBeenCalled();
    });
  });

  it("BondGCurveChart and BondCalculatorDrawer render curve, dots, shocks, and trigger selection", () => {
    const onSelectBond = vi.fn();
    const onAskCopilot = vi.fn();
    const onPriceChange = vi.fn();

    render(
      <div>
        <BondGCurveChart
          data={SAMPLE_GCURVE}
          selectedSecid="SU26248RMFS3"
          onSelectBond={onSelectBond}
        />
        <BondCalculatorDrawer
          bond={SAMPLE_BOND}
          lotsInput="10"
          pricePctInput="87,55"
          commissionInput="0,05"
          calcResult={SAMPLE_CALC}
          calcLoading={false}
          calcError={null}
          onChangeLots={vi.fn()}
          onChangePricePct={onPriceChange}
          onChangeCommission={vi.fn()}
          onRecalculate={vi.fn()}
          onAskCopilot={onAskCopilot}
        />
      </div>,
    );

    expect(screen.getByTestId("gcurve-svg-line")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("gcurve-dot-SU26248RMFS3"));
    expect(onSelectBond).toHaveBeenCalledWith("SU26248RMFS3");

    expect(screen.getByTestId("bond-calc-ytm")).toHaveTextContent("15,80%");
    expect(screen.getByTestId("bond-rate-shocks")).toBeInTheDocument();
    expect(screen.getByTestId("bond-upcoming-coupons")).toBeInTheDocument();

    fireEvent.change(screen.getByTestId("bond-calc-price-input"), { target: { value: "85,00" } });
    expect(onPriceChange).toHaveBeenCalledWith("85,00");

    fireEvent.click(screen.getByTestId("bond-ask-copilot-btn"));
    expect(onAskCopilot).toHaveBeenCalledTimes(1);
  });

  it("TradeJournalPanel loads trades, filters, and saves note", async () => {
    render(<TradeJournalPanel open={true} onClose={vi.fn()} />);

    const row = await screen.findByTestId("journal-row-paper-1");
    expect(row).toHaveTextContent("SBER");
    fireEvent.click(row);

    const textarea = screen.getByTestId("journal-note-input");
    fireEvent.change(textarea, { target: { value: "Соблюдён план" } });
    fireEvent.click(screen.getByTestId("journal-save-note-btn"));

    await waitFor(() => {
      expect(apiMocks.patchUnifiedJournalNote).toHaveBeenCalledWith(1, {
        tags: ["По плану"],
        note: "Соблюдён план",
      });
    });
  });

  it("AlertsPopover renders badge and opens quick create form", () => {
    render(
      <AlertsPopover
        activeTicker="SBER"
        lastPrice="284.00"
        alerts={[
          {
            id: "a1",
            ticker: "SBER",
            rule_type: "price_above",
            threshold: "290.00",
            mode: "one_shot",
            status: "TRIGGERED",
            cooldown_sec: 300,
            note: null,
            trigger_count: 1,
            last_triggered_at: "2026-12-21T10:00:00Z",
            created_at: "2026-12-21T09:00:00Z",
            updated_at: "2026-12-21T10:00:00Z",
          },
        ]}
        open={true}
        onToggle={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );

    expect(screen.getByTestId("topbar-alerts-badge")).toHaveTextContent("1");
    expect(screen.getByTestId("alerts-popover-rule")).toBeInTheDocument();
  });

  it("CommandPalette finds Stage 19B quick actions and Copilot renders WorkspaceAiContext chips", () => {
    const onOpenJournal = vi.fn();
    render(
      <CommandPalette
        open={true}
        onClose={vi.fn()}
        quotes={[]}
        activeTicker="SBER"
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
        onExportLora={vi.fn()}
        onToggleKillSwitch={vi.fn()}
        onResetPaper={vi.fn()}
        onOpenJournal={onOpenJournal}
      />,
    );

    fireEvent.click(screen.getByText("Журнал сделок"));
    expect(onOpenJournal).toHaveBeenCalledTimes(1);

    const ctx = buildWorkspaceAiContext({
      workspace: "bonds",
      activeTicker: "SU26248RMFS3",
      summaryLine: "Облигации · SU26248 · YTM 15,80% · G-spread +32 б.п.",
    });
    render(
      <CopilotPanel
        open={true}
        activeTicker="SU26248RMFS3"
        timeframe="1d"
        hardware={null}
        mlStatus={null}
        inputRef={createRef<HTMLTextAreaElement>()}
        onClose={vi.fn()}
        workspaceAiContext={ctx}
      />,
    );
    expect(screen.getByTestId("copilot-workspace-summary")).toHaveTextContent("G-spread +32 б.п.");
    expect(screen.getByTestId("copilot-quick-prompts")).toHaveTextContent("G-Curve");
  });
});
