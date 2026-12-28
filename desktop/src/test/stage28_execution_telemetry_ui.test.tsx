import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ForwardTestTelemetryCard } from "../components/autopilot/ForwardTestTelemetryCard";
import { TransactionsLedgerPanel } from "../components/execution/TransactionsLedgerPanel";
import { OrderTicketPanel } from "../components/OrderTicketPanel";
import { BottomPanel } from "../components/BottomPanel";
import type {
  BrokerTransactionView,
  ForwardTelemetryResponse,
  TransactionsListResponse,
} from "../types/api";

import * as apiModule from "../lib/api";
import * as exchangeModule from "../lib/marketExchangeApi";

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return {
    ...actual,
    resolveApiBase: vi.fn(),
    resolveSessionToken: vi.fn(),
  };
});

vi.mock("../lib/marketExchangeApi", () => ({
  fetchExchangeSpec: vi.fn(),
}));

const sampleTx: BrokerTransactionView = {
  tx_id: "tx-1",
  ts_utc: "2026-12-26T10:15:00+00:00",
  broker_mode: "paper",
  account_id: "paper-default",
  source: "manual",
  action: "PLACE_MARKET",
  ticker: "SBER",
  side: "buy",
  lots: 1,
  requested_price: "280.00",
  reference_price: "280.00",
  filled_price: "280.00",
  slippage_bps: "0",
  latency_ms: 14,
  status: "FILLED",
  broker_order_id: "ord-1",
  error_code: null,
  error_message: null,
  idempotency_key: "k-1",
};

const sampleBlockedTx: BrokerTransactionView = {
  ...sampleTx,
  tx_id: "tx-2",
  action: "RISK_BLOCK",
  status: "BLOCKED_RISK",
  filled_price: null,
  slippage_bps: null,
  latency_ms: null,
  error_code: "KILL_SWITCH",
  error_message: "Kill Switch активен",
};

describe("Stage 28 Desktop Execution & Telemetry UI", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(apiModule.resolveApiBase).mockResolvedValue("http://127.0.0.1:8765");
    vi.mocked(apiModule.resolveSessionToken).mockResolvedValue("tok-stage28");
    vi.mocked(exchangeModule.fetchExchangeSpec).mockResolvedValue({
      ticker: "SBER",
      board: "TQBR",
      supported_time_in_force: ["DAY", "IOC", "FOK", "POST_ONLY"],
      price_limit_up: null,
      price_limit_down: null,
      is_discrete_auction: false,
      trading_status: "NORMAL_TRADING",
      market_data_stale: false,
    } as never);
  });

  it("renders one OTO row and refreshes protection without an active-order count change", async () => {
    let filled = false;
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ orders: [{
      oto_id: "oto-test", ticker: "SBER", entry_side: "buy", entry_price: "250.00",
      sl_price: "240.00", tp_price: "270.00", entry_lots: 1, filled_lots: filled ? 1 : 0,
      status: filled ? "TRIGGERED_PROTECTED" : "ARMED_WAITING_FILL",
    }], count: 1 })));
    try {
      render(<BottomPanel ticker="SBER" orderbook={null} marketStats={undefined} hardware={null} mlStatus={null} events={[]} />);
      fireEvent.click(screen.getByTestId("tab-orders"));
      fireEvent.click(screen.getByTestId("orders-subtab-oto"));
      expect(await screen.findByTestId("oto-order-row-oto-test")).toHaveTextContent("ARMED_WAITING_FILL");
      expect(screen.getAllByTestId("btn-cancel-oto-oto-test")).toHaveLength(1);
      filled = true;
      await waitFor(() => {
        expect(screen.getByTestId("oto-order-row-oto-test")).toHaveTextContent("TRIGGERED_PROTECTED");
        expect(screen.queryByTestId("btn-cancel-oto-oto-test")).not.toBeInTheDocument();
      }, { timeout: 4000 });
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("TransactionsLedgerPanel renders 0/null faithfully, filters errors, exports CSV with token, and deduplicates WS events", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/export.csv")) {
        expect(new Headers(init?.headers).get("X-Session-Token")).toBe("tok-stage28");
        return new Response("\ufefftx_id;status\r\ntx-2;BLOCKED_RISK\r\n", {
          status: 200,
          headers: { "Content-Disposition": 'attachment; filename="tx.csv"' },
        });
      }
      const isErr = url.includes("only_errors=true");
      const body: TransactionsListResponse = {
        items: isErr ? [sampleBlockedTx] : [sampleTx, sampleBlockedTx],
        total_count: isErr ? 1 : 2,
        summary: {
          total: isErr ? 1 : 2,
          accepted_or_filled: isErr ? 0 : 1,
          rejected_or_blocked: 1,
          avg_latency_ms: isErr ? null : "14.00",
          median_slippage_bps: isErr ? null : "0",
        },
      };
      return new Response(JSON.stringify(body), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);
    if (!URL.createObjectURL) {
      Object.defineProperty(URL, "createObjectURL", { value: vi.fn(() => "blob:tx"), writable: true });
    }
    if (!URL.revokeObjectURL) {
      Object.defineProperty(URL, "revokeObjectURL", { value: vi.fn(), writable: true });
    }

    render(<TransactionsLedgerPanel />);

    await screen.findByTestId("tx-row-tx-1");
    expect(screen.getByTestId("tx-row-tx-1")).toHaveTextContent("FILLED");
    expect(screen.getByTestId("tx-row-tx-1")).toHaveTextContent("14 мс");
    expect(screen.getByTestId("tx-row-tx-1")).toHaveTextContent("0");
    // Null filled price / slippage / latency render as —
    expect(screen.getByTestId("tx-row-tx-2")).toHaveTextContent("—");

    // Live WS event dedup: dispatching same tx_id updates in place without duplicating rows
    act(() => {
      window.dispatchEvent(
        new CustomEvent("tradecursor:transaction-event", {
          detail: { ...sampleTx, latency_ms: 21 },
        }),
      );
    });
    await waitFor(() => {
      expect(screen.getAllByTestId("tx-row-tx-1")).toHaveLength(1);
      expect(screen.getByTestId("tx-row-tx-1")).toHaveTextContent("21 мс");
    });

    // Error filter
    fireEvent.click(screen.getByTestId("tx-filter-errors"));
    await waitFor(() => {
      expect(screen.queryByTestId("tx-row-tx-1")).not.toBeInTheDocument();
      expect(screen.getByTestId("tx-row-tx-2")).toBeInTheDocument();
    });

    // CSV export
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    fireEvent.click(screen.getByTestId("transactions-export-csv"));
    await waitFor(() => {
      expect(clickSpy).toHaveBeenCalled();
    });
  });

  it("OrderTicketPanel shows OTO toggle only on LIMIT, shows honest venue badge, enforces readonly & live guards", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/orders/oto/preview")) {
        return new Response(
          JSON.stringify({
            ticker: "SBER",
            entry_side: "buy",
            entry_lots: 1,
            entry_price: "250.00",
            sl_price: "240.00",
            tp_price: "270.00",
            protective_spread_pct: "0.20",
            time_in_force: "DAY",
            trigger_venue: "LOCAL_TERMINAL_ON_FILL",
            protection_venue: "BROKER_SERVER",
            broker_mode: "tinvest_live",
            verdict: "OK",
            checks: [],
            risk_rub: "100.00",
            reward_rub: "200.00",
            rr_ratio: "2.00",
          }),
          { status: 200 },
        );
      }
      return new Response("{}", { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const { rerender } = render(
      <OrderTicketPanel
        ticker="SBER"
        referencePrice="250.00"
        tradingHalted={false}
        brokerMode="tinvest_live"
        onApproveDiff={async () => undefined}
        onRejectDiff={async () => undefined}
      />,
    );

    // Hidden on MARKET
    expect(screen.queryByTestId("ticket-oto-toggle")).not.toBeInTheDocument();

    // Visible on LIMIT
    fireEvent.click(screen.getByTestId("ticket-type-limit"));
    const toggle = await screen.findByTestId("ticket-oto-toggle");
    fireEvent.click(toggle);

    expect(screen.getByTestId("oto-venue-badge")).toHaveTextContent(
      "Триггер: Терминал (OrdersStream) → Защита: Сервер брокера",
    );

    fireEvent.change(screen.getByTestId("ticket-sl-input"), { target: { value: "240,00" } });
    fireEvent.change(screen.getByTestId("ticket-tp-input"), { target: { value: "270,00" } });
    fireEvent.click(screen.getByTestId("ticket-oto-preview-btn"));

    const submit = await screen.findByTestId("ticket-oto-submit");
    expect(submit).toBeDisabled();
    fireEvent.click(screen.getByTestId("ticket-oto-live-confirm"));
    expect(submit).toBeDisabled();
    fireEvent.change(screen.getByTestId("ticket-oto-live-phrase"), { target: { value: "LIVE" } });
    expect(submit).not.toBeDisabled();

    // Readonly disables toggle
    rerender(
      <OrderTicketPanel
        ticker="SBER"
        referencePrice="250.00"
        tradingHalted={false}
        brokerMode="tinvest_readonly"
        onApproveDiff={async () => undefined}
        onRejectDiff={async () => undefined}
      />,
    );
    expect(screen.getByTestId("ticket-oto-toggle")).toBeDisabled();
  });

  it("ForwardTestTelemetryCard renders INSUFFICIENT_SAMPLE nulls and SLIPPAGE_DRIFT sleeves", async () => {
    const payload: ForwardTelemetryResponse = {
      as_of_utc: "2026-12-26T12:00:00+00:00",
      read_only: true,
      observed_forward_days: 3,
      execution_quality: {
        transactions_count: 2,
        observed_median_slippage_bps: "7.50",
        observed_avg_latency_ms: "35.00",
        observed_perp_basis_ann_pct: "18.25",
        implied_daily_funding_bps: "5.00",
        basis_snapshots_count: 4,
      },
      sleeves: [
        {
          sleeve_id: "portable_alpha",
          label_ru: "Portable Alpha (Stage 17G)",
          target_mode: "PAPER/SHADOW",
          bot_ids: ["pa_core_vol_squeeze_1d"],
          active_bots_count: 1,
          model: {
            expected_annual_return_pct: "17.40",
            corridor_30d: { p5: "-2.80", p50: "1.35", p95: "5.60" },
            corridor_90d: { p5: "-3.50", p50: "4.10", p95: "12.20" },
            max_dd_ceiling_pct: "13.92",
            modeled_slippage_bps: "4.00",
            modeled_long_funding_bps_day: "5.00",
          },
          observed: {
            observed_trades_count: 6,
            realized_net_pnl_rub: "12500.00",
            realized_return_pct: "1.25",
            realized_max_dd_pct: "1.00",
            win_rate_pct: "66.67",
            avg_r: "0.50",
            observed_median_slippage_bps: "7.50",
            slippage_delta_bps: "3.50",
            observed_avg_latency_ms: "35.00",
            observed_perp_basis_ann_pct: "18.25",
            implied_daily_funding_bps: "5.00",
            funding_delta_bps: "0",
          },
          corridor_status: "SLIPPAGE_DRIFT",
        },
        {
          sleeve_id: "tactical_near_term",
          label_ru: "Тактика (Stage 26, анти-слив)",
          target_mode: "SHADOW",
          bot_ids: [],
          active_bots_count: 0,
          model: {
            expected_annual_return_pct: "14.17",
            corridor_30d: { p5: "-1.80", p50: "1.10", p95: "3.90" },
            corridor_90d: { p5: "-2.60", p50: "3.40", p95: "9.50" },
            max_dd_ceiling_pct: "6.06",
            modeled_slippage_bps: "4.00",
            modeled_long_funding_bps_day: "5.00",
          },
          observed: {
            observed_trades_count: 0,
            realized_net_pnl_rub: null,
            realized_return_pct: null,
            realized_max_dd_pct: null,
            win_rate_pct: null,
            avg_r: null,
            observed_median_slippage_bps: null,
            slippage_delta_bps: null,
            observed_avg_latency_ms: null,
            observed_perp_basis_ann_pct: null,
            implied_daily_funding_bps: null,
            funding_delta_bps: null,
          },
          corridor_status: "INSUFFICIENT_SAMPLE",
        },
      ],
      per_bot: [],
      readiness: {
        min_forward_days: 3,
        target_forward_days: 14,
        min_forward_days_ok: false,
        min_trades: 6,
        target_trades: 15,
        min_trades_ok: false,
        slippage_ok: false,
        drift_guard_clean: true,
        ready_for_paper_review: false,
        items: [
          { key: "min_forward_days", label_ru: "Минимум 14 торговых дней (факт: 3)", ok: false },
        ],
      },
    };
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response(JSON.stringify(payload), { status: 200 })),
    );

    render(<ForwardTestTelemetryCard />);
    await screen.findByTestId("forward-sleeve-portable_alpha");
    expect(screen.getByTestId("forward-status-portable_alpha")).toHaveTextContent("SLIPPAGE_DRIFT");
    expect(screen.getByTestId("forward-status-tactical_near_term")).toHaveTextContent(
      "INSUFFICIENT_SAMPLE",
    );
    expect(screen.getByTestId("forward-sleeve-tactical_near_term")).toHaveTextContent("—");
    expect(screen.getByTestId("forward-ready-badge")).toHaveTextContent("Идёт накопление данных");
  });
});
