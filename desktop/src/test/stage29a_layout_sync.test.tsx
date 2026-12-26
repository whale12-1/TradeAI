import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TopBar } from "../components/TopBar";
import { StatusBar } from "../components/StatusBar";
import { DOCKVIEW_COMPONENTS } from "../components/workspace/WidgetRegistry";
import {
  WorkspaceBridgeProvider,
  type DockableWidgetPanelParams,
  type WorkspaceBridgeValue,
} from "../components/workspace/WorkspaceBridgeContext";
import { __resetWindowLinkingForTests, publishLinkedTicker } from "../lib/windowLinking";
import { resetApiConnectionCache } from "../lib/api";
import type { WidgetInstanceConfig } from "../lib/workspaceLayoutApi";
import type { Orderbook, PortfolioSummary, TapePrint, UserWorkspace } from "../types/api";

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return {
    ...actual,
    fetchOrderbook: vi.fn().mockResolvedValue({
      ticker: "SBER",
      bids: [{ price: "276.70", quantity: 10, total_rub: "2767.00" }],
      asks: [{ price: "276.75", quantity: 8, total_rub: "2214.00" }],
      spread_abs: "0.05",
      spread_pct: "0.018",
      source: "paper_sim",
      updated_at: "2026-12-26T12:00:00Z",
    }),
    fetchMarketTape: vi.fn().mockResolvedValue([]),
    fetchConditionalOrders: vi.fn().mockResolvedValue({ orders: [] }),
    fetchRiskAudit: vi.fn().mockResolvedValue({ items: [] }),
  };
});

vi.mock("../lib/otoApi", () => ({
  fetchOtoOrders: vi.fn().mockResolvedValue([]),
  cancelOtoOrder: vi.fn().mockResolvedValue({}),
  previewOtoOrder: vi.fn().mockResolvedValue({}),
  createOtoOrder: vi.fn().mockResolvedValue({}),
}));

function makePortfolio(): PortfolioSummary {
  return {
    broker_mode: "paper",
    account_id: "paper-1",
    account_name: "Paper",
    cash_rub: "1000000.00",
    positions_value_rub: "0.00",
    total_equity_rub: "1000000.00",
    daily_pnl_rub: "1250.00",
    daily_pnl_pct: "0.13",
    unrealized_pnl_rub: "0.00",
    commission_rate_pct: "0.05",
    trading_halted: false,
    positions: [],
    updated_at: "2026-12-26T12:00:00Z",
  };
}

function makeBridge(
  overrides: Partial<WorkspaceBridgeValue>,
  configs: Record<string, WidgetInstanceConfig>,
): WorkspaceBridgeValue {
  return {
    activeTicker: "SBER",
    activeTimeframe: "1d",
    brokerMode: "paper",
    tradingHalted: false,
    quotes: [],
    candles: [],
    candlesLoading: false,
    candlesError: null,
    orderbook: null,
    microstructure: null,
    tape: [],
    portfolio: makePortfolio(),
    activeOrders: [],
    conditionalOrders: [],
    hardware: null,
    mlStatus: null,
    events: [],
    trades: [],
    orderDiffs: [],
    riskLimits: null,
    regimes: {},
    alerts: [],
    alertEvents: [],
    botSignals: [],
    enabledModules: null,
    overlays: null,
    showVwap: false,
    showOrb: false,
    showNewsMarkers: true,
    newsMarkers: [],
    pluginOverlays: [],
    showPluginOverlays: false,
    replayMode: false,
    showReplayButton: false,
    activeOrderDiff: null,
    userLevels: [],
    chartSelection: null,
    aiAnnotations: [],
    zoneAnalysis: null,
    zoneLevelsBusy: false,
    backtestTrades: null,
    showingBacktestTrades: false,
    scannerRows: [],
    scannerLoading: false,
    scannerFilter: "all",
    resetBusy: false,
    brokerError: null,
    conditionalOrdersRefreshKey: 0,
    pocketRefreshKey: 0,
    alertSoundEnabled: false,
    copilotOpen: false,
    copilotAllowed: true,
    renderCopilot: () => null,
    renderAutopilot: () => null,
    renderOptions: () => null,
    renderBonds: () => null,
    renderScreener: () => null,
    renderJournal: () => null,
    renderNews: () => null,
    onSelectTicker: vi.fn(),
    onChangeTimeframe: vi.fn(),
    onToggleVwap: vi.fn(),
    onToggleOrb: vi.fn(),
    onResetPaper: vi.fn(),
    onScannerFilterChange: vi.fn(),
    onRefreshScanner: vi.fn(),
    getWidgetConfig: (id) => configs[id],
    updateWidgetConfig: vi.fn((id, patch) => {
      if (configs[id]) {
        configs[id] = { ...configs[id], ...patch };
      }
    }),
    closeWidget: vi.fn(),
    ...overrides,
  };
}

describe("Stage 29A — TopBar layout, StatusBar containment & ticker-sync guard", () => {
  afterEach(() => {
    __resetWindowLinkingForTests();
    resetApiConnectionCache();
  });

  it("renders TopBar without absolute-positioned colliding search/equity controls", () => {
    const workspaces: UserWorkspace[] = [
      {
        id: "ws_trading",
        name: "Торговый",
        description: "Торговый стол",
        view_type: "trading",
        layout: {},
        is_default: true,
        sort_order: 0,
        created_at: "",
        updated_at: "",
      },
    ];
    const { container } = render(
      <TopBar
        portfolio={makePortfolio()}
        liveSummary={null}
        tradingHalted={false}
        killSwitchBusy={false}
        copilotOpen
        onToggleKillSwitch={vi.fn()}
        onOpenCommandPalette={vi.fn()}
        workspaces={workspaces}
        activeWorkspaceId="ws_trading"
        onSelectWorkspace={vi.fn()}
        onCreateWorkspace={vi.fn()}
        onDeleteWorkspace={vi.fn()}
        showWindowControls
      />,
    );

    const header = container.querySelector("header");
    expect(header).not.toBeNull();
    expect(header?.className).toContain("h-10");
    // Stage 30C: overflow-hidden lives on the left workspace nav container so utility dropdown is never clipped.
    expect(header?.firstElementChild?.className).toContain("overflow-hidden");

    const searchBtn = screen.getByTestId("open-command-palette");
    const equityBtn = screen.getByTestId("topbar-account-margin");
    expect(searchBtn.className).toContain("shrink-0");
    expect(equityBtn.className).toContain("shrink-0");
    expect(searchBtn.className).not.toContain("absolute");
    expect(equityBtn.className).not.toContain("absolute");
    expect(equityBtn.getAttribute("title")).toContain("1 000 000,00");

    // Search and equity must live inside the same non-overlapping right cluster.
    expect(searchBtn.parentElement).toBe(equityBtn.parentElement);
    expect(searchBtn.compareDocumentPosition(equityBtn) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("enforces strict h-6 max-h-6 shrink-0 containment on StatusBar", () => {
    render(<StatusBar brokerMode="paper" wsConnected />);
    const status = screen.getByTestId("status-bar");
    expect(status.className).toContain("h-6");
    expect(status.className).toContain("max-h-6");
    expect(status.className).toContain("shrink-0");
  });

  it("blocks foreign-ticker orderbook and tape from rendering under a mismatched ticker label", () => {
    const foreignBook: Orderbook = {
      ticker: "T",
      bids: [{ price: "273.10", quantity: 100, total_rub: "27310.00" }],
      asks: [{ price: "273.14", quantity: 100, total_rub: "27314.00" }],
      spread_abs: "0.04",
      spread_pct: "0.015",
      source: "paper_sim",
      updated_at: "2026-12-26T12:00:00Z",
    };
    const foreignTape: TapePrint[] = [
      { ts: "2026-12-26T12:00:00Z", price: "273.12", lots: 5, side: "BUY", notional_rub: "1365.60" },
    ];
    const configs: Record<string, WidgetInstanceConfig> = {
      "ob-1": {
        instance_id: "ob-1",
        widget_type: "orderbook_tape",
        title: "Стакан",
        link_group: "blue",
        ticker: "SBER",
        params: {},
      },
    };
    const bridge = makeBridge(
      { activeTicker: "SBER", orderbook: foreignBook, tape: foreignTape },
      configs,
    );
    const OrderbookTapeWidgetPane = DOCKVIEW_COMPONENTS.orderbook_tape;
    const params: DockableWidgetPanelParams = {
      instanceId: "ob-1",
      widgetType: "orderbook_tape",
      title: "Стакан",
      linkGroup: "blue",
      ticker: "SBER",
      params: {},
    };

    render(
      <WorkspaceBridgeProvider value={bridge}>
        <OrderbookTapeWidgetPane
          params={params}
          api={{} as never}
          containerApi={{} as never}
        />
      </WorkspaceBridgeProvider>,
    );

    const pane = screen.getByTestId("orderbook-tape-widget-ob-1");
    expect(pane.textContent).toContain("SBER");
    expect(pane.textContent).not.toContain("273,10");
    expect(pane.textContent).not.toContain("273,14");
    expect(pane.textContent).not.toContain("273,12");
  });

  it("propagates blue-group linked ticker updates into OrdersStopsWidgetPane config", async () => {
    const configs: Record<string, WidgetInstanceConfig> = {
      "orders-1": {
        instance_id: "orders-1",
        widget_type: "orders_stops",
        title: "Заявки и стакан",
        link_group: "blue",
        ticker: "SBER",
        params: {},
      },
    };
    const updateWidgetConfig = vi.fn((id: string, patch: Partial<WidgetInstanceConfig>) => {
      if (configs[id]) configs[id] = { ...configs[id], ...patch };
    });
    const bridge = makeBridge(
      { activeTicker: "SBER", updateWidgetConfig, onCancelFiltered: vi.fn() },
      configs,
    );
    const OrdersStopsWidgetPane = DOCKVIEW_COMPONENTS.orders_stops;
    const params: DockableWidgetPanelParams = {
      instanceId: "orders-1",
      widgetType: "orders_stops",
      title: "Заявки и стакан",
      linkGroup: "blue",
      ticker: "SBER",
      params: {},
    };

    render(
      <WorkspaceBridgeProvider value={bridge}>
        <OrdersStopsWidgetPane
          params={params}
          api={{} as never}
          containerApi={{} as never}
        />
      </WorkspaceBridgeProvider>,
    );

    expect(screen.getByTestId("toggle-order-ticket-btn").textContent).toContain("Заявка SBER");
    expect(screen.getByTestId("cancel-filtered-ticker").textContent).toContain("Снять SBER + стопы");

    await act(async () => {
      publishLinkedTicker("blue", "T");
      await Promise.resolve();
    });

    expect(updateWidgetConfig).toHaveBeenCalledWith("orders-1", { ticker: "T" });
  });
});
