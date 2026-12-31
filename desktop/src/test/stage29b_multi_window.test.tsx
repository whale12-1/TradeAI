import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  __resetRedockForTests,
  buildDetachedModuleQuery,
  DETACHABLE_WIDGET_TYPES,
  openDetachedModuleWindow,
  parseDetachedModuleParams,
  subscribeRedockModule,
} from "../lib/tearoff";
import { __resetWindowLinkingForTests, publishLinkedTicker } from "../lib/windowLinking";
import { ALL_WIDGET_TYPES, type WidgetType } from "../lib/workspaceLayoutApi";
import { DetachedWindow } from "../components/DetachedWindow";
import { WidgetTabHeader } from "../components/workspace/WidgetTabHeader";
import {
  WorkspaceBridgeProvider,
  type WorkspaceBridgeValue,
} from "../components/workspace/WorkspaceBridgeContext";

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return {
    ...actual,
    buildMarketWsUrl: vi.fn().mockResolvedValue("ws://127.0.0.1:0/ws/market"),
    fetchTickers: vi.fn().mockResolvedValue([]),
    fetchPortfolio: vi.fn().mockResolvedValue({
      broker_mode: "paper",
      account_id: "paper-1",
      account_name: "Paper",
      cash_rub: "1000000.00",
      positions_value_rub: "0.00",
      total_equity_rub: "1000000.00",
      daily_pnl_rub: "0.00",
      daily_pnl_pct: "0.00",
      unrealized_pnl_rub: "0.00",
      commission_rate_pct: "0.05",
      trading_halted: false,
      positions: [],
      updated_at: "2026-12-26T12:00:00Z",
    }),
    fetchActiveOrders: vi.fn().mockResolvedValue([]),
    fetchTrades: vi.fn().mockResolvedValue([]),
    fetchCandles: vi.fn().mockResolvedValue([]),
    fetchOrderbook: vi.fn().mockResolvedValue({
      ticker: "SBER",
      bids: [],
      asks: [],
      spread_abs: null,
      spread_pct: null,
      source: "paper_sim",
      updated_at: "2026-12-26T12:00:00Z",
    }),
    fetchMarketTape: vi.fn().mockResolvedValue([]),
    fetchCopilotHistory: vi.fn().mockResolvedValue([]),
    fetchQuikScreener: vi.fn().mockResolvedValue({
      items: [],
      total_count: 0,
      universe_counts: { stocks: 0, futures: 0, bonds: 0 },
    }),
    fetchBonds: vi.fn().mockResolvedValue({ bonds: [] }),
    fetchBondsGCurve: vi.fn().mockResolvedValue({ curve: [], bonds: [] }),
    fetchAutopilotStatus: vi.fn().mockResolvedValue({
      autopilot_paused: false,
      kill_switch_active: false,
      uptime_sec: 10,
      cycles_count: 1,
      active_bots_count: 0,
      last_cycle_at: null,
      bots: [],
      recent_events: [],
      pending_exit_retries: [],
    }),
    fetchBasisRadar: vi.fn().mockResolvedValue({ snapshots: [] }),
    fetchOptionsIvRadar: vi.fn().mockResolvedValue({ snapshots: [] }),
  };
});

vi.mock("../lib/aiWorkspaceApi", async () => {
  const actual = await vi.importActual<typeof import("../lib/aiWorkspaceApi")>(
    "../lib/aiWorkspaceApi",
  );
  return {
    ...actual,
    fetchPlaybooks: vi.fn().mockResolvedValue([]),
    listAiWidgets: vi.fn().mockResolvedValue([]),
    fetchAiWidget: vi.fn().mockResolvedValue(null),
  };
});

vi.mock("../lib/executionApi", async () => {
  const actual = await vi.importActual<typeof import("../lib/executionApi")>("../lib/executionApi");
  return {
    ...actual,
    fetchMaxLots: vi.fn().mockResolvedValue(null),
  };
});

vi.mock("../lib/marketExchangeApi", async () => {
  const actual = await vi.importActual<typeof import("../lib/marketExchangeApi")>(
    "../lib/marketExchangeApi",
  );
  return {
    ...actual,
    fetchExchangeSpec: vi.fn().mockResolvedValue(null),
  };
});

vi.mock("lightweight-charts", () => ({
  ColorType: { Solid: "solid" },
  CrosshairMode: { Normal: 0 },
  LineStyle: { Dashed: 2, Dotted: 1, Solid: 0 },
  createChart: () => ({
    addCandlestickSeries: () => ({
      setData: vi.fn(),
      setMarkers: vi.fn(),
      createPriceLine: () => ({ applyOptions: vi.fn() }),
      removePriceLine: vi.fn(),
      priceToCoordinate: () => null,
      coordinateToPrice: () => null,
    }),
    addHistogramSeries: () => ({ setData: vi.fn() }),
    addLineSeries: () => ({ setData: vi.fn(), applyOptions: vi.fn() }),
    priceScale: () => ({ applyOptions: vi.fn() }),
    timeScale: () => ({
      applyOptions: vi.fn(),
      fitContent: vi.fn(),
      setVisibleLogicalRange: vi.fn(),
      subscribeVisibleTimeRangeChange: vi.fn(),
      unsubscribeVisibleTimeRangeChange: vi.fn(),
      subscribeVisibleLogicalRangeChange: vi.fn(),
      unsubscribeVisibleLogicalRangeChange: vi.fn(),
      timeToCoordinate: () => null,
      coordinateToTime: () => null,
    }),
    subscribeCrosshairMove: vi.fn(),
    subscribeClick: vi.fn(),
    applyOptions: vi.fn(),
    removeSeries: vi.fn(),
    remove: vi.fn(),
  }),
}));

class MockWebSocket {
  static OPEN = 1;
  readyState = 1;
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onmessage: ((ev: MessageEvent<string>) => void) | null = null;
  close() {
    this.readyState = 3;
  }
  send() {
    // noop
  }
}

describe("Stage 29B — Full 15-module multi-window pop-out", () => {
  const origWs = globalThis.WebSocket;
  const origClose = window.close;

  beforeEach(() => {
    (globalThis as unknown as { WebSocket: unknown }).WebSocket = MockWebSocket;
    window.close = vi.fn();
  });

  afterEach(() => {
    (globalThis as unknown as { WebSocket: unknown }).WebSocket = origWs;
    window.close = origClose;
    __resetWindowLinkingForTests();
    __resetRedockForTests();
  });

  it("round-trips all 15 WidgetTypes with zero secrets in generated URLs and keeps legacy ?detach= compat", async () => {
    expect([...DETACHABLE_WIDGET_TYPES].sort()).toEqual([...ALL_WIDGET_TYPES].sort());

    for (const widget of ALL_WIDGET_TYPES) {
      const qs = buildDetachedModuleQuery({
        widget,
        instance: `inst-${widget}`,
        ticker: "gazp",
        tf: "15m",
        link: "blue",
        ...(widget === "ai_widget" ? { aiWidgetId: "aw-1" } : {}),
      });
      expect(qs).toContain(`detached=1`);
      expect(qs).toContain(`widget=${widget}`);
      expect(qs.toLowerCase()).not.toContain("token");
      expect(qs.toLowerCase()).not.toContain("secret");

      const parsed = parseDetachedModuleParams(qs);
      expect(parsed).toEqual({
        widget,
        instance: `inst-${widget}`,
        ticker: "GAZP",
        tf: "15m",
        link: "blue",
        ...(widget === "ai_widget" ? { aiWidgetId: "aw-1" } : {}),
      });
    }

    // Legacy URLs still resolve cleanly.
    expect(parseDetachedModuleParams("?detach=chart&ticker=LKOH&link=amber")).toEqual({
      widget: "chart",
      ticker: "LKOH",
      link: "amber",
    });
    expect(parseDetachedModuleParams("?detach=dom&ticker=T&link=green")).toEqual({
      widget: "dom_pro",
      ticker: "T",
      link: "green",
    });
    expect(parseDetachedModuleParams("?detached=1&widget=evil_hack")).toBeNull();

    // Browser popup fallback opens validated URL with zero secrets.
    const openSpy = vi.spyOn(window, "open").mockReturnValue({} as Window);
    expect(
      await openDetachedModuleWindow({ widget: "copilot", ticker: "SBER", link: "blue" }),
    ).toBe("browser");
    expect(openSpy.mock.calls[0]?.[0]).toContain("?detached=1&widget=copilot&ticker=SBER&link=blue");
    expect(String(openSpy.mock.calls[0]?.[0]).toLowerCase()).not.toContain("token");
    openSpy.mockRestore();
  });

  it("mounts key detached modules cleanly with Obsidian chrome, live linking, and redock round-trip", async () => {
    const keyModules: WidgetType[] = [
      "copilot",
      "screener",
      "bonds",
      "chart",
      "dom_pro",
      "autopilot",
      "ai_widget",
    ];
    for (const widget of keyModules) {
      let unmount!: () => void;
      await act(async () => {
        const res = render(
          <DetachedWindow params={{ widget, ticker: "SBER", link: "blue" }} />,
        );
        unmount = res.unmount;
        await Promise.resolve();
      });
      expect(await screen.findByTestId(`detached-window-${widget}`)).toBeInTheDocument();
      expect(screen.getByTestId("detached-redock-btn")).toBeInTheDocument();
      unmount();
    }

    const redocked: Array<{ widget: WidgetType; ticker: string }> = [];
    const unsub = subscribeRedockModule((msg) => redocked.push(msg));
    await act(async () => {
      render(<DetachedWindow params={{ widget: "chart", ticker: "SBER", link: "blue", transfer: "test-transfer" }} />);
      await Promise.resolve();
    });

    await act(async () => {
      publishLinkedTicker("blue", "LKOH");
      await Promise.resolve();
    });
    expect(screen.getByTestId("detached-ticker-input")).toHaveValue("LKOH");

    fireEvent.click(screen.getByTestId("detached-redock-btn"));
    await waitFor(() => {
      expect(redocked).toEqual([{ widget: "chart", ticker: "LKOH", link: "blue", transfer: "test-transfer" }]);
    });
    expect(window.close).toHaveBeenCalledTimes(1);
    unsub();
  });

  it("renders WidgetTabHeader pop-out button for copilot, bonds, autopilot, and ai_widget", () => {
    const bridge = {
      activeTicker: "SBER",
      activeTimeframe: "1d",
      getWidgetConfig: () => undefined,
      updateWidgetConfig: vi.fn(),
      closeWidget: vi.fn(),
      attachedAiWidgets: [],
    } as unknown as WorkspaceBridgeValue;

    for (const widgetType of ["copilot", "bonds", "autopilot", "ai_widget"] as const) {
      const id = `tab-${widgetType}`;
      const { unmount } = render(
        <WorkspaceBridgeProvider value={bridge}>
          <WidgetTabHeader
            api={{ group: { api: { maximize: vi.fn() } } } as never}
            containerApi={{ hasMaximizedGroup: () => false, exitMaximizedGroup: vi.fn() } as never}
            tabLocation="header"
            params={{
              instanceId: id,
              widgetType,
              title: widgetType,
              linkGroup: "none",
              ticker: null,
              params: {},
            }}
          />
        </WorkspaceBridgeProvider>,
      );
      expect(screen.getByTestId(`widget-tearoff-${id}`)).toBeInTheDocument();
      unmount();
    }
  });
});
