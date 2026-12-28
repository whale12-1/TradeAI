import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type {
  ConditionalOrderView,
  NewsShockEvent,
  OrderDiffView,
  PostTradeCoachResponse,
  PostTradeMetric,
} from "../types/api";

const apiMocks = vi.hoisted(() => ({
  fetchConditionalOrders: vi.fn(),
  fetchNews: vi.fn(),
  fetchPostTradeTrades: vi.fn(),
  runPostTradeCoach: vi.fn(),
}));

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return {
    ...actual,
    fetchConditionalOrders: apiMocks.fetchConditionalOrders,
    fetchNews: apiMocks.fetchNews,
    fetchPostTradeTrades: apiMocks.fetchPostTradeTrades,
    runPostTradeCoach: apiMocks.runPostTradeCoach,
  };
});

import { BottomPanel } from "../components/BottomPanel";
import { NewsShockBanner } from "../components/NewsShockBanner";
import { OrderDiffCard } from "../components/OrderDiffCard";
import { PostTradePanel } from "../components/PostTradePanel";
import {
  __resetLinkSyncForTests,
  publishLinkedTicker,
  subscribeLinkedTicker,
} from "../lib/windowLinking";
import { buildDetachQuery, openDetachedWindow, parseDetachParams } from "../lib/tearoff";

function makeCondOrder(overrides: Partial<ConditionalOrderView>): ConditionalOrderView {
  return {
    id: "cond-1",
    ticker: "SBER",
    side: "sell",
    order_type: "STOP_LOSS",
    status: "ACTIVE",
    lots: 3,
    quantity: 30,
    lot_size: 10,
    trigger_price: "300.00",
    limit_price: "299.90",
    protective_spread_pct: "0.20",
    trail_offset_pct: null,
    peak_price: null,
    oco_group_id: null,
    oco_leg_role: null,
    linked_order_id: null,
    estimated_notional_rub: "9000.00",
    estimated_commission_rub: "4.50",
    max_slippage_rub: "18.00",
    thesis: "test",
    risk_notes: [],
    broker_order_id: null,
    broker_stop_order_id: "srv-stop-1",
    execution_venue: "BROKER_SERVER",
    created_at: "2026-12-21T07:00:00Z",
    updated_at: "2026-12-21T07:00:00Z",
    ...overrides,
  };
}

function makeOrderDiff(): OrderDiffView {
  return {
    id: "diff-14b-1",
    broker_mode: "paper",
    source: "copilot",
    status: "DRAFT",
    verdict: "WARN",
    ticker: "USDRUBF",
    ticker_name: "USDRUBF",
    sector: "Валюта",
    side: "buy",
    order_type: "LIMIT",
    limit_price: "92.50",
    lots: 2,
    quantity: 2,
    lot_size: 1,
    entry_price: "92.50",
    stop_loss: "91.80",
    take_profit: "94.00",
    stop_distance_pct: "-0.76",
    take_distance_pct: "1.62",
    notional_rub: "185000.00",
    commission_rub: "18.50",
    total_cash_impact_rub: "185018.50",
    risk_rub: "1400.00",
    risk_pct: "0.14",
    potential_profit_rub: "3000.00",
    risk_reward_ratio: "2.14",
    before: {
      cash_rub: "1000000.00",
      position_lots: 0,
      position_qty: 0,
      position_value_rub: "0.00",
      ticker_weight_pct: "0.00",
      sector_weight_pct: "0.00",
    },
    after: {
      cash_rub: "814981.50",
      position_lots: 2,
      position_qty: 2,
      position_value_rub: "185000.00",
      ticker_weight_pct: "18.50",
      sector_weight_pct: "18.50",
    },
    checks: [
      {
        code: "WIDE_SPREAD_VETO",
        severity: "WARN",
        message: "Широкий спред 22.0 bps",
      },
      {
        code: "MACRO_CONCENTRATION",
        severity: "WARN",
        message: "Общий макрофактор FX_RUB с CNYRUBF",
      },
    ],
    pre_trade_checks: {
      spread: {
        spread_abs: "0.20",
        spread_bps: "22.0",
        spread_atr_pct: "14.5",
        status: "WARN",
      },
      correlation: {
        status: "WARN",
        group: "FX_RUB",
        max_effective_corr: "0.85",
        peers: [{ ticker: "CNYRUBF", corr: "0.85", group: "FX_RUB", effective: "0.85" }],
      },
      portfolio_heat: {
        open_risk_rub: "12000.00",
        heat_pct: "1.20",
        warn_pct: "3.00",
        max_pct: "5.00",
      },
      news_shock: {
        id: "shock-1",
        title: "ЦБ РФ внепланово прокомментировал валютный рынок",
        sentiment: "NEGATIVE",
        impact_score: 88,
        minutes_ago: 6,
        category: "MACRO",
      },
      clearing: {
        in_window: true,
        window: "14:00–14:05 МСК",
      },
    },
    execution: null,
    reason: "Проверка пред-сделочного контекста",
    created_at: "2026-12-21T07:05:00Z",
    updated_at: "2026-12-21T07:05:00Z",
    executed_at: null,
    time_in_force: "DAY",
  };
}

describe("Stage 14B — DOM venue badges, pre-trade veto, news shocks, post-trade & tear-off", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    __resetLinkSyncForTests();
    apiMocks.fetchNews.mockResolvedValue({ items: [], total_count: 0, count: 0 });
    apiMocks.fetchConditionalOrders.mockResolvedValue({
      orders: [
        makeCondOrder({
          id: "srv-bid",
          execution_venue: "BROKER_SERVER",
          trigger_price: "300.00",
          lots: 2,
        }),
        makeCondOrder({
          id: "loc-ask",
          execution_venue: "LOCAL_TERMINAL",
          trigger_price: "300.10",
          lots: 4,
        }),
      ],
      count: 2,
    });
  });

  it("shows Серв/Лок venue badges with BROKER_SERVER/LOCAL_TERMINAL tooltips in DOM", async () => {
    render(
      <BottomPanel
        ticker="SBER"
        orderbook={{
          ticker: "SBER",
          bids: [{ price: "300.00", quantity: 100, total_rub: "300000.00" }],
          asks: [{ price: "300.10", quantity: 90, total_rub: "270090.00" }],
          spread_abs: "0.10",
          spread_pct: "0.03",
          updated_at: "2026-12-21T07:00:00Z",
          source: "tinvest_sandbox",
        }}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
      />,
    );

    const srvBadge = await screen.findByTestId("dom-venue-badge-srv-bid");
    const locBadge = await screen.findByTestId("dom-venue-badge-loc-ask");
    expect(srvBadge).toHaveTextContent("Серв");
    expect(locBadge).toHaveTextContent("Лок");
    expect(srvBadge.parentElement?.getAttribute("title")).toContain("BROKER_SERVER");
    expect(locBadge.parentElement?.getAttribute("title")).toContain("LOCAL_TERMINAL");
  });

  it("renders automatic pre_trade_checks context inside OrderDiffCard", () => {
    render(<OrderDiffCard diff={makeOrderDiff()} />);

    expect(screen.getByTestId("pre-trade-context")).toBeInTheDocument();
    expect(screen.getByTestId("pre-trade-spread")).toHaveTextContent("22.0 bps");
    expect(screen.getByTestId("pre-trade-spread")).toHaveTextContent("14.5% ATR");
    expect(screen.getByTestId("pre-trade-correlation")).toHaveTextContent("CNYRUBF");
    expect(screen.getByTestId("pre-trade-correlation")).toHaveTextContent("FX_RUB");
    expect(screen.getByTestId("pre-trade-heat")).toHaveTextContent("1.20%");
    expect(screen.getByTestId("pre-trade-news")).toHaveTextContent("валютный рынок");
    expect(screen.getByTestId("pre-trade-clearing")).toHaveTextContent("14:00–14:05 МСК");
  });

  it("keeps news in flow and makes only its dismiss control interactive", () => {
    const onDismiss = vi.fn();
    const events: NewsShockEvent[] = [
      {
        id: "n-1",
        title: "ЦБ повысил ставку до 21%",
        sentiment: "NEGATIVE",
        impact_score: 94,
        shock_level: "HIGH",
        category: "MACRO",
        tickers: ["SBER", "VTBR"],
        primary_source: "CBR",
        url: "https://example.com/news",
        ts_published_utc: "2026-12-21T07:10:00Z",
      },
    ];

    const { rerender } = render(<NewsShockBanner events={events} onDismiss={onDismiss} />);
    expect(screen.getByRole("alert")).toHaveClass("static", "shrink-0", "pointer-events-none");
    expect(screen.getByTestId("news-shock-toast-n-1")).not.toHaveClass("pointer-events-auto");
    expect(screen.getByTestId("news-shock-toast-n-1")).toHaveTextContent("ЦБ повысил ставку");
    expect(screen.getByTestId("news-shock-toast-n-1")).toHaveTextContent("SBER, VTBR");

    const dismiss = screen.getByRole("button", { name: "Скрыть уведомление" });
    expect(dismiss).toHaveClass("pointer-events-auto");
    fireEvent.click(dismiss);
    expect(onDismiss).toHaveBeenCalledWith("n-1");

    rerender(<NewsShockBanner events={[]} onDismiss={onDismiss} />);
    expect(screen.queryByTestId("news-shock-banner")).not.toBeInTheDocument();
  });

  it("renders PostTradePanel MAE/MFE/R/Stop badges and runs AI coach report", async () => {
    const trades: PostTradeMetric[] = [
      {
        ticker: "SBER",
        side: "LONG",
        entry_ts: "2026-12-20T09:00:00Z",
        exit_ts: "2026-12-20T10:00:00Z",
        entry_price: "285.00",
        exit_price: "291.00",
        lots: 2,
        net_pnl_rub: "118.00",
        commission_rub: "2.00",
        order_diff_id: "diff-1",
        journal_tags: ["breakout"],
        discipline_score: 5,
        planned_sl: "282.00",
        planned_risk_rub: "60.00",
        mae: "1.20",
        mfe: "7.50",
        mae_r: "0.40",
        mfe_r: "2.50",
        realized_r: "1.97",
        fees_to_gross_pct: "1.67",
        early_exit_high_mfe: false,
        stop_status: "OK",
        stop_violated: false,
        stop_reason: "Выход в пределах планового стопа",
      },
      {
        ticker: "GAZP",
        side: "SHORT",
        entry_ts: "2026-12-20T11:00:00Z",
        exit_ts: "2026-12-20T12:00:00Z",
        entry_price: "130.00",
        exit_price: "134.00",
        lots: 1,
        net_pnl_rub: "-410.00",
        commission_rub: "10.00",
        order_diff_id: "diff-2",
        journal_tags: [],
        discipline_score: 2,
        planned_sl: "132.00",
        planned_risk_rub: "200.00",
        mae: "4.50",
        mfe: "0.50",
        mae_r: "2.25",
        mfe_r: "0.25",
        realized_r: "-2.05",
        fees_to_gross_pct: "2.50",
        early_exit_high_mfe: false,
        stop_status: "VIOLATED",
        stop_violated: true,
        stop_reason: "Убыток превысил плановый SL",
      },
      {
        ticker: "LKOH",
        side: "LONG",
        entry_ts: "2026-12-20T13:00:00Z",
        exit_ts: "2026-12-20T13:30:00Z",
        entry_price: "7000.00",
        exit_price: "7010.00",
        lots: 1,
        net_pnl_rub: "90.00",
        commission_rub: "10.00",
        order_diff_id: null,
        journal_tags: [],
        discipline_score: null,
        planned_sl: null,
        planned_risk_rub: null,
        mae: null,
        mfe: null,
        mae_r: null,
        mfe_r: null,
        realized_r: null,
        fees_to_gross_pct: "10.00",
        early_exit_high_mfe: false,
        stop_status: "NO_STOP",
        stop_violated: false,
        stop_reason: "Плановый стоп не указан",
      },
    ];
    const coachRes: PostTradeCoachResponse = {
      provider: "deterministic",
      facts: {
        trades_count: 3,
        stop_violated_count: 1,
        findings: [{ code: "STOP_VIOLATED", severity: "HIGH", fact: "Нарушений стопа: 1 из 3" }],
      },
      coach_markdown: "## Разбор\n- Нарушений стопа: 1 из 3",
      trades,
    };
    apiMocks.fetchPostTradeTrades.mockResolvedValue({ items: trades });
    apiMocks.runPostTradeCoach.mockResolvedValue(coachRes);

    render(<PostTradePanel limit={25} />);

    const rows = await screen.findAllByTestId("post-trade-row");
    expect(rows).toHaveLength(3);
    const badges = screen.getAllByTestId("post-trade-stop-badge");
    expect(badges[0]).toHaveTextContent("Stop OK");
    expect(badges[1]).toHaveTextContent("Violated");
    expect(badges[2]).toHaveTextContent("Без стопа");
    expect(screen.getAllByTestId("post-trade-r")[0]).toHaveTextContent("1,97R");
    expect(screen.getAllByTestId("post-trade-mae")[0]).toHaveTextContent("1,20");
    expect(screen.getAllByTestId("post-trade-mfe")[0]).toHaveTextContent("7,50");

    fireEvent.click(screen.getByTestId("post-trade-coach-btn"));
    await waitFor(() => {
      expect(apiMocks.runPostTradeCoach).toHaveBeenCalledWith(25);
    });
    expect(await screen.findByTestId("post-trade-coach-provider")).toHaveTextContent("deterministic");
    expect(screen.getByTestId("post-trade-coach-result")).toHaveTextContent("Нарушений стопа: 1 из 3");
  });

  it("parses/builds tear-off params and gracefully falls back outside Tauri", async () => {
    expect(parseDetachParams("")).toBeNull();
    expect(parseDetachParams("?detach=unknown&ticker=SBER")).toBeNull();
    expect(parseDetachParams("?detach=chart&ticker=gazp&link=blue")).toEqual({
      kind: "chart",
      ticker: "GAZP",
      link: "blue",
    });
    expect(parseDetachParams("?detach=dom&ticker=bad ticker!&link=violet")).toEqual({
      kind: "dom",
      ticker: "SBER",
      link: "none",
    });
    expect(buildDetachQuery({ kind: "dom", ticker: "sber", link: "green" })).toBe(
      "?detach=dom&ticker=SBER&link=green",
    );

    const openSpy = vi.spyOn(window, "open").mockReturnValue({} as Window);
    expect(await openDetachedWindow({ kind: "chart", ticker: "SBER", link: "blue" })).toBe("browser");
    expect(openSpy).toHaveBeenCalledTimes(1);
    expect(openSpy.mock.calls[0]?.[0]).toContain("?detach=chart&ticker=SBER&link=blue");

    openSpy.mockReturnValue(null);
    expect(await openDetachedWindow({ kind: "dom", ticker: "GAZP", link: "amber" })).toBe("noop");
    openSpy.mockRestore();
  });

  it("syncs linked ticker across windows via storage event fallback when BroadcastChannel is absent", () => {
    const origBC = globalThis.BroadcastChannel;
    const origStorageDesc = Object.getOwnPropertyDescriptor(window, "localStorage");
    const store = new Map<string, string>();
    const mockStorage: Storage = {
      get length() {
        return store.size;
      },
      clear: () => store.clear(),
      getItem: (key) => store.get(key) ?? null,
      key: (idx) => Array.from(store.keys())[idx] ?? null,
      removeItem: (key) => {
        store.delete(key);
      },
      setItem: (key, value) => {
        store.set(key, String(value));
      },
    };
    // Simulate environment without BroadcastChannel (and Node 22+ without --localstorage-file).
    Object.defineProperty(globalThis, "BroadcastChannel", {
      value: undefined,
      configurable: true,
      writable: true,
    });
    Object.defineProperty(window, "localStorage", {
      value: mockStorage,
      configurable: true,
      writable: true,
    });
    try {
      const received: string[] = [];
      const unsubscribe = subscribeLinkedTicker("blue", (ticker) => received.push(ticker));

      window.dispatchEvent(
        new StorageEvent("storage", {
          key: "tradecursor_window_linking",
          newValue: JSON.stringify({ id: "other-1", sender: "other-win", group: "blue", ticker: "LKOH" }),
        }),
      );
      // Different color group should be ignored.
      window.dispatchEvent(
        new StorageEvent("storage", {
          key: "tradecursor_window_linking",
          newValue: JSON.stringify({ id: "other-2", sender: "other-win", group: "green", ticker: "VTBR" }),
        }),
      );
      expect(received).toEqual(["LKOH"]);

      publishLinkedTicker("blue", "ydex");
      const stored = JSON.parse(mockStorage.getItem("tradecursor_window_linking") ?? "{}");
      expect(stored.group).toBe("blue");
      expect(stored.ticker).toBe("YDEX");

      unsubscribe();
    } finally {
      Object.defineProperty(globalThis, "BroadcastChannel", {
        value: origBC,
        configurable: true,
        writable: true,
      });
      if (origStorageDesc) {
        Object.defineProperty(window, "localStorage", origStorageDesc);
      }
    }
  });
});
