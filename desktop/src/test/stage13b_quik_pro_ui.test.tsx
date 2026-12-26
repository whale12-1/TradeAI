import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return {
    ...actual,
    moveActiveOrderPrice: vi.fn(async () => ({
      id: "ord-drag-1",
      ticker: "SBER",
      ticker_name: "Сбербанк",
      side: "buy",
      order_type: "LIMIT",
      lots: 5,
      quantity: 50,
      lot_size: 10,
      limit_price: "299.00",
      reserved_cash_rub: "14950.00",
      reserved_shares: 0,
      status: "ACTIVE",
      created_at: "2026-12-18T09:00:00Z",
      updated_at: "2026-12-18T09:01:00Z",
      filled_at: null,
      cancelled_at: null,
      diff_id: null,
    })),
    fetchRiskAudit: vi.fn(async () => ({
      items: [
        {
          id: 1,
          event_type: "order_blocked",
          reason: "Kill Switch активен",
          previous_value: "diff-1",
          created_at: "2026-12-18T10:00:00Z",
        },
      ],
      count: 1,
    })),
    downloadAuditExport: vi.fn(async () => "audit_risk_audit_20261218.csv"),
    fetchConditionalOrders: vi.fn(async () => ({ orders: [], count: 0 })),
    fetchNews: vi.fn(async () => ({ items: [], total_count: 0, count: 0 })),
  };
});

import { BottomPanel } from "../components/BottomPanel";
import { StatusBar } from "../components/StatusBar";
import { HotkeysModal } from "../components/HotkeysModal";
import { DEFAULT_HOTKEY_BINDINGS, isEditableTarget } from "../lib/hotkeys";
import * as api from "../lib/api";

describe("Stage 13B — QUIK Pro Workspace UI", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("supports DOM Pro lot selector, own limit badge drag-move, CVD badge, and tape size filter", async () => {
    const onOrderbookPriceClick = vi.fn();
    const onReplaceOrder = vi.fn();
    render(
      <BottomPanel
        ticker="SBER"
        orderbook={{
          ticker: "SBER",
          bids: [
            { price: "300.00", quantity: 100, total_rub: "300000.00" },
            { price: "299.00", quantity: 120, total_rub: "358800.00" },
          ],
          asks: [{ price: "300.10", quantity: 90, total_rub: "270090.00" }],
          spread_abs: "0.10",
          spread_pct: "0.03",
          updated_at: "2026-12-18T10:00:00Z",
          source: "paper",
        }}
        microstructure={{
          ticker: "SBER",
          spread_bps: "3.3",
          imbalance_ratio: "0.15",
          bid_volume: 220,
          ask_volume: 90,
          tape_buy_pressure_pct: "65.0",
          tape_prints_per_min: "12.0",
          cvd_lots: 18,
          cvd_rub: "54000.00",
          median_level_volume: "100",
          wall_threshold_multiple: "2.8",
          walls: [],
          updated_at: "2026-12-18T10:00:00Z",
        }}
        tape={[
          {
            ts: "2026-12-18T10:00:01Z",
            price: "300.00",
            lots: 1,
            side: "BUY",
            notional_rub: "3000.00",
          },
          {
            ts: "2026-12-18T10:00:02Z",
            price: "300.10",
            lots: 100,
            side: "BUY",
            notional_rub: "300100.00",
          },
        ]}
        activeOrders={[
          {
            id: "ord-drag-1",
            ticker: "SBER",
            ticker_name: "Сбербанк",
            side: "buy",
            order_type: "LIMIT",
            lots: 5,
            quantity: 50,
            lot_size: 10,
            limit_price: "300.00",
            reserved_cash_rub: "15000.00",
            reserved_shares: 0,
            status: "ACTIVE",
            created_at: "2026-12-18T09:00:00Z",
            updated_at: "2026-12-18T09:00:00Z",
            filled_at: null,
            cancelled_at: null,
            diff_id: null,
          },
        ]}
        onOrderbookPriceClick={onOrderbookPriceClick}
        onReplaceOrder={onReplaceOrder}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
      />,
    );

    // CVD badge rendered directly from backend
    expect(screen.getByTestId("tape-cvd-badge")).toHaveTextContent("CVD 18 л.");

    // Select 5 lots preset and click BID row
    fireEvent.click(screen.getByTestId("dom-lots-5"));
    const bidRows = screen.getAllByTestId("orderbook-bid-row");
    fireEvent.click(bidRows[1]!);
    expect(onOrderbookPriceClick).toHaveBeenCalledWith("BID", "299.00", 5);

    // Drag own LIMIT badge from 300.00 to 299.00
    const badge = screen.getByTestId("dom-own-limit-ord-drag-1");
    fireEvent.dragStart(badge);
    fireEvent.dragOver(bidRows[1]!);
    fireEvent.drop(bidRows[1]!);
    expect(onReplaceOrder).toHaveBeenCalledWith(expect.objectContaining({ id: "ord-drag-1" }), "299.00");
    expect(api.moveActiveOrderPrice).not.toHaveBeenCalled();

    // Tape size filter hides small print
    expect(screen.getAllByTestId("tape-row")).toHaveLength(2);
    fireEvent.change(screen.getByTestId("tape-size-filter"), {
      target: { value: "250000" },
    });
    const rowsAfter = screen.getAllByTestId("tape-row");
    expect(rowsAfter).toHaveLength(1);
    expect(rowsAfter[0]!.getAttribute("data-large-print")).toBe("true");
    await waitFor(() => {
      expect(api.fetchConditionalOrders).toHaveBeenCalled();
      expect(api.fetchNews).toHaveBeenCalled();
    });
  });

  it("shows RiskAuditEvent subtab and triggers CSV/JSON export", async () => {
    render(
      <BottomPanel
        ticker="SBER"
        orderbook={null}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
      />,
    );

    fireEvent.click(screen.getByTestId("bottom-tab-journal"));
    fireEvent.click(screen.getByTestId("journal-subtab-risk_audit"));
    await waitFor(() => {
      expect(api.fetchRiskAudit).toHaveBeenCalled();
      expect(screen.getByTestId("risk-audit-row-1")).toHaveTextContent("Kill Switch активен");
    });

    fireEvent.click(screen.getByTestId("audit-export-csv"));
    await waitFor(() => {
      expect(api.downloadAuditExport).toHaveBeenCalledWith("risk_audit", "csv");
    });
  });

  it("renders StatusBar health telemetry with STALE, ping ms, and clock drift warning", () => {
    render(
      <StatusBar
        brokerMode="paper"
        wsConnected={true}
        wsPingMs={24}
        quoteAgeSec={45}
        isFeedStale={true}
        clockDriftMs={3500}
        onOpenHotkeysModal={vi.fn()}
      />,
    );

    expect(screen.getByTestId("feed-stale-badge")).toHaveTextContent("STALE");
    expect(screen.getByTestId("ws-ping-badge")).toHaveTextContent("24 мс");
    expect(screen.getByTestId("clock-drift-badge")).toHaveTextContent("Δ4с");
    expect(screen.getByTestId("topbar-hotkeys-btn")).toBeInTheDocument();
  });

  it("guards hotkeys inside editable inputs and saves bindings in HotkeysModal", () => {
    const input = document.createElement("input");
    const textarea = document.createElement("textarea");
    const select = document.createElement("select");
    const div = document.createElement("div");
    expect(isEditableTarget(input)).toBe(true);
    expect(isEditableTarget(textarea)).toBe(true);
    expect(isEditableTarget(select)).toBe(true);
    expect(isEditableTarget(div)).toBe(false);

    const onSave = vi.fn();
    render(
      <HotkeysModal
        open={true}
        bindings={DEFAULT_HOTKEY_BINDINGS}
        onSave={onSave}
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByTestId("hotkeys-save-btn"));
    expect(onSave).toHaveBeenCalledWith(DEFAULT_HOTKEY_BINDINGS);
  });
});
