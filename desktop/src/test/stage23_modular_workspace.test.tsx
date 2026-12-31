import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ALL_WIDGET_TYPES,
  DEFAULT_WIDGET_CATALOG,
  MAX_WORKSPACE_WIDGETS,
  type ModularWorkspaceLayoutV1,
} from "../lib/workspaceLayoutApi";
import {
  __resetWindowLinkingForTests,
  publishLinkedTicker,
  subscribeLinkedTicker,
} from "../lib/windowLinking";
import { applyLayoutPreset, LAYOUT_PRESETS } from "../components/workspace/layoutPresets";
import { DOCKVIEW_COMPONENTS } from "../components/workspace/WidgetRegistry";
import { WidgetCatalogDrawer } from "../components/workspace/WidgetCatalogDrawer";
import { ModularWorkspaceHost } from "../components/workspace/ModularWorkspaceHost";
import type { WorkspaceBridgeValue } from "../components/workspace/WorkspaceBridgeContext";
import type { UserWorkspace } from "../types/api";

const saveWorkspaceLayoutMock = vi.fn().mockResolvedValue({});
const resetWorkspaceLayoutMock = vi.fn().mockResolvedValue({});
const fetchWidgetCatalogMock = vi.fn().mockResolvedValue({
  widgets: DEFAULT_WIDGET_CATALOG,
  max_widgets: MAX_WORKSPACE_WIDGETS,
});

vi.mock("../lib/workspaceLayoutApi", async () => {
  const actual = await vi.importActual<typeof import("../lib/workspaceLayoutApi")>(
    "../lib/workspaceLayoutApi",
  );
  return {
    ...actual,
    saveWorkspaceLayout: (...args: unknown[]) => saveWorkspaceLayoutMock(...args),
    resetWorkspaceLayout: (...args: unknown[]) => resetWorkspaceLayoutMock(...args),
    fetchWidgetCatalog: (...args: unknown[]) => fetchWidgetCatalogMock(...args),
  };
});

// Capture Dockview API mocks cleanly in JSDOM.
const panelsStore = new Map<string, { id: string; component: string; params: unknown }>();
const layoutListeners: Array<() => void> = [];
const removeListeners: Array<(panel: { id: string }) => void> = [];
let throwOnFromJSON = false;
let lastFromJsonArg: unknown = null;

function makeMockApi() {
  return {
    get panels() {
      return [...panelsStore.values()];
    },
    get activePanel() {
      return [...panelsStore.values()][0];
    },
    clear: vi.fn(() => {
      panelsStore.clear();
    }),
    addPanel: vi.fn((opts: { id: string; component: string; params?: unknown }) => {
      panelsStore.set(opts.id, { id: opts.id, component: opts.component, params: opts.params });
      layoutListeners.forEach((fn) => fn());
    }),
    getPanel: vi.fn((id: string) => panelsStore.get(id)),
    removePanel: vi.fn((panel: { id: string }) => {
      panelsStore.delete(panel.id);
      removeListeners.forEach((fn) => fn(panel));
      layoutListeners.forEach((fn) => fn());
    }),
    toJSON: vi.fn(() => ({
      grid: {
        root: { type: "branch", data: [...panelsStore.keys()] },
        width: 1280,
        height: 720,
        orientation: "HORIZONTAL",
      },
      panels: Object.fromEntries([...panelsStore.entries()].map(([k, v]) => [k, v])),
    })),
    fromJSON: vi.fn((payload: unknown) => {
      lastFromJsonArg = payload;
      if (throwOnFromJSON) {
        throw new Error("corrupted layout JSON");
      }
      panelsStore.clear();
      const panels = (payload as { panels?: Record<string, { id: string; component: string; params?: unknown }> }).panels ?? {};
      for (const [id, p] of Object.entries(panels)) {
        panelsStore.set(id, { id, component: p.component, params: p.params });
      }
    }),
    onDidLayoutChange: vi.fn((fn: () => void) => {
      layoutListeners.push(fn);
      return { dispose: () => undefined };
    }),
    onDidRemovePanel: vi.fn((fn: (panel: { id: string }) => void) => {
      removeListeners.push(fn);
      return { dispose: () => undefined };
    }),
    hasMaximizedGroup: vi.fn(() => false),
    exitMaximizedGroup: vi.fn(),
  };
}

let mockApi = makeMockApi();

vi.mock("dockview", () => ({
  DockviewReact: ({ onReady }: { onReady: (e: { api: unknown }) => void }) => {
    // Invoke synchronously once on mount via ref-like guard inside test.
    if (!dockviewReadyFired) {
      dockviewReadyFired = true;
      queueMicrotask(() => onReady({ api: mockApi }));
    }
    return <div data-testid="mock-dockview-root" />;
  },
}));

let dockviewReadyFired = false;

function makeBridgeBase(): Omit<
  WorkspaceBridgeValue,
  "getWidgetConfig" | "updateWidgetConfig" | "closeWidget"
> {
  return {
    activeTicker: "SBER",
    activeTimeframe: "1h",
    brokerMode: "paper",
    tradingHalted: false,
    quotes: [],
    candles: [],
    candlesLoading: false,
    candlesError: null,
    orderbook: null,
    microstructure: null,
    tape: [],
    portfolio: null,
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
  };
}

function makeWorkspace(overrides: Partial<UserWorkspace> = {}): UserWorkspace {
  return {
    id: "ws_trading",
    name: "Торговый",
    description: "Классический терминал",
    view_type: "trading",
    layout_version: 0,
    layout: null,
    is_default: true,
    sort_order: 0,
    created_at: "",
    updated_at: "",
    ...overrides,
  };
}

describe("Stage 23 — Autonomous Modular Dockview Workspace", () => {
  beforeEach(() => {
    panelsStore.clear();
    layoutListeners.length = 0;
    removeListeners.length = 0;
    throwOnFromJSON = false;
    lastFromJsonArg = null;
    dockviewReadyFired = false;
    mockApi = makeMockApi();
    saveWorkspaceLayoutMock.mockClear();
    resetWorkspaceLayoutMock.mockClear();
    fetchWidgetCatalogMock.mockClear();
    __resetWindowLinkingForTests();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("registers all 15 backend allowlisted widget types in DOCKVIEW_COMPONENTS and catalog", () => {
    expect(ALL_WIDGET_TYPES).toHaveLength(15);
    expect(DEFAULT_WIDGET_CATALOG).toHaveLength(15);
    for (const widgetType of ALL_WIDGET_TYPES) {
      expect(typeof DOCKVIEW_COMPONENTS[widgetType]).toBe("function");
      expect(DEFAULT_WIDGET_CATALOG.some((item) => item.widget_type === widgetType)).toBe(true);
    }
  });

  it("builds all 5 modular layout presets cleanly", () => {
    expect(LAYOUT_PRESETS.map((p) => p.id)).toEqual([
      "classic",
      "scalping",
      "quad_charts",
      "ai_research",
      "bonds",
    ]);

    const classic = applyLayoutPreset(mockApi as never, "classic", {
      activeTicker: "SBER",
      includeCopilot: true,
      includeLeftSidebar: true,
    });
    expect(Object.keys(classic)).toEqual(["chart-main", "watchlist-main", "orders-main", "copilot-main"]);

    const scalping = applyLayoutPreset(mockApi as never, "scalping", { activeTicker: "SBER" });
    expect(Object.values(scalping).filter((w) => w.widget_type === "chart")).toHaveLength(2);
    expect(Object.values(scalping).filter((w) => w.widget_type === "dom_pro")).toHaveLength(2);

    const quad = applyLayoutPreset(mockApi as never, "quad_charts", { activeTicker: "SBER" });
    expect(Object.values(quad).filter((w) => w.widget_type === "chart")).toHaveLength(4);
    const quadGroups = new Set(
      Object.values(quad)
        .filter((w) => w.widget_type === "chart")
        .map((w) => w.link_group),
    );
    expect(quadGroups).toEqual(new Set(["blue", "green", "amber", "red"]));

    const ai = applyLayoutPreset(mockApi as never, "ai_research", { activeTicker: "SBER" });
    expect(Object.values(ai).some((w) => w.widget_type === "ai_widget")).toBe(true);
    expect(Object.values(ai).some((w) => w.widget_type === "copilot")).toBe(true);

    const bonds = applyLayoutPreset(mockApi as never, "bonds", { activeTicker: "SBER" });
    expect(Object.values(bonds).some((w) => w.widget_type === "bonds")).toBe(true);
    expect(Object.values(bonds).some((w) => w.widget_type === "portfolio")).toBe(true);
  });

  it("enforces the 24-widget cap in WidgetCatalogDrawer", async () => {
    const onAdd = vi.fn();
    render(
      <WidgetCatalogDrawer
        open
        widgetCount={MAX_WORKSPACE_WIDGETS}
        onAddWidget={onAdd}
        onClose={vi.fn()}
      />,
    );
    await waitFor(() => expect(fetchWidgetCatalogMock).toHaveBeenCalled());
    expect(screen.getByTestId("widget-cap-warning")).toBeInTheDocument();
    expect(screen.getByTestId("widget-count-badge")).toHaveTextContent("24 / 24");
    const addBtn = screen.getByTestId("add-catalog-widget-chart");
    expect(addBtn).toBeDisabled();
    fireEvent.click(addBtn);
    expect(onAdd).not.toHaveBeenCalled();
  });

  it("synchronizes linked widgets via windowLinking without loops", () => {
    const receivedBlue: string[] = [];
    const receivedGreen: string[] = [];
    const unsubBlue = subscribeLinkedTicker("blue", (sym) => receivedBlue.push(sym));
    const unsubGreen = subscribeLinkedTicker("green", (sym) => receivedGreen.push(sym));

    publishLinkedTicker("blue", "GAZP");
    publishLinkedTicker("green", "LKOH");
    publishLinkedTicker("none", "YDEX");

    expect(receivedBlue).toEqual(["GAZP"]);
    expect(receivedGreen).toEqual(["LKOH"]);
    unsubBlue();
    unsubGreen();
  });

  it("hydrates legacy workspace, switches preset, persists debounced ModularWorkspaceLayoutV1, and resets layout", async () => {
    const onSaved = vi.fn();
    render(
      <ModularWorkspaceHost
        workspace={makeWorkspace({ layout_version: 0, layout: null })}
        bridgeBase={makeBridgeBase()}
        onWorkspaceLayoutSaved={onSaved}
      />,
    );

    await waitFor(() => expect(panelsStore.size).toBeGreaterThan(0));
    expect(panelsStore.has("chart-main")).toBe(true);

    // Switch to Scalping preset and verify debounced save payload
    fireEvent.click(screen.getByTestId("layout-preset-btn"));
    fireEvent.click(screen.getByTestId("layout-preset-scalping"));

    await waitFor(
      () => {
        expect(saveWorkspaceLayoutMock).toHaveBeenCalledTimes(1);
      },
      { timeout: 2000 },
    );

    const [wsId, payload] = saveWorkspaceLayoutMock.mock.calls[0] as [
      string,
      ModularWorkspaceLayoutV1,
    ];
    expect(wsId).toBe("ws_trading");
    expect(payload.schema_version).toBe(1);
    expect(Object.keys(payload.widgets)).toContain("dom-scalp-1");
    expect(Object.keys(payload.widgets)).toContain("dom-scalp-2");
    expect(payload.grid).toBeTruthy();

    // Add a widget from catalog drawer
    fireEvent.click(screen.getByTestId("add-widget-btn"));
    await waitFor(() => expect(screen.getByTestId("widget-catalog-drawer")).toBeInTheDocument());
    fireEvent.click(screen.getByTestId("add-catalog-widget-ai_widget"));
    expect([...panelsStore.values()].some((p) => p.component === "ai_widget")).toBe(true);

    // Reset layout calls backend POST .../reset-layout
    fireEvent.click(screen.getByTestId("layout-preset-btn"));
    fireEvent.click(screen.getByTestId("layout-reset-btn"));
    await waitFor(() => expect(resetWorkspaceLayoutMock).toHaveBeenCalledWith("ws_trading"));
    expect(panelsStore.has("chart-main")).toBe(true);
  });

  it("persists layout events under the current workspace after switching tabs", async () => {
    vi.useFakeTimers();
    try {
      const bridgeBase = makeBridgeBase();
      const { rerender } = render(<ModularWorkspaceHost workspace={makeWorkspace()} bridgeBase={bridgeBase} />);
      await act(async () => { await Promise.resolve(); });
      act(() => { vi.advanceTimersByTime(1); });
      act(() => { layoutListeners.forEach((fn) => fn()); });
      rerender(<ModularWorkspaceHost workspace={makeWorkspace({ id: "ws_autopilot", view_type: "autopilot" })} bridgeBase={bridgeBase} />);
      await act(async () => { vi.advanceTimersByTime(800); });
      expect(saveWorkspaceLayoutMock).not.toHaveBeenCalled();
      act(() => { mockApi.addPanel({ id: "new-chart", component: "chart" }); });
      await act(async () => { vi.advanceTimersByTime(800); });
      expect(saveWorkspaceLayoutMock).toHaveBeenCalledTimes(1);
      expect(saveWorkspaceLayoutMock).toHaveBeenCalledWith(
        "ws_autopilot",
        expect.objectContaining({ widgets: expect.objectContaining({ "autopilot-main": expect.anything() }) }),
        expect.any(AbortSignal),
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not persist container resize or group focus but still saves a structural edit", async () => {
    vi.useFakeTimers();
    try {
      render(<ModularWorkspaceHost workspace={makeWorkspace()} bridgeBase={makeBridgeBase()} />);
      await act(async () => { await Promise.resolve(); });
      act(() => { vi.advanceTimersByTime(1); });
      const baseline = mockApi.toJSON();
      mockApi.toJSON.mockReturnValueOnce({ ...baseline, activeGroup: "chart" } as typeof baseline);
      act(() => { layoutListeners.forEach((fn) => fn()); });
      mockApi.toJSON.mockReturnValueOnce({ ...baseline, grid: { ...baseline.grid, height: 750 } });
      act(() => { layoutListeners.forEach((fn) => fn()); });
      await act(async () => { vi.advanceTimersByTime(800); });
      expect(saveWorkspaceLayoutMock).not.toHaveBeenCalled();
      act(() => { mockApi.addPanel({ id: "new-chart", component: "chart" }); });
      await act(async () => { vi.advanceTimersByTime(800); });
      expect(saveWorkspaceLayoutMock).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not mount a provisional dock before the initial saved workspace arrives", async () => {
    const bridgeBase = makeBridgeBase();
    const workspace = makeWorkspace({ layout_version: 0 });
    const { rerender } = render(
      <ModularWorkspaceHost workspace={workspace} bridgeBase={bridgeBase} initialWorkspaceLoaded={false} />,
    );
    expect(screen.getByTestId("modular-workspace-toolbar")).toBeVisible();
    expect(screen.queryByTestId("mock-dockview-root")).toBeNull();
    expect(mockApi.addPanel).not.toHaveBeenCalled();

    const grid = mockApi.toJSON();
    rerender(<ModularWorkspaceHost workspace={{ ...workspace, layout_version: 1,
      layout: { schema_version: 1, widgets: {}, grid } }} bridgeBase={bridgeBase} initialWorkspaceLoaded />);

    await waitFor(() => expect(mockApi.fromJSON).toHaveBeenCalledWith(grid));
    expect(mockApi.fromJSON).toHaveBeenCalledTimes(1);
    expect(mockApi.addPanel).not.toHaveBeenCalled();
  });

  it("falls back gracefully to classic preset when stored modular layout grid is corrupted", async () => {
    throwOnFromJSON = true;
    const corrupted: ModularWorkspaceLayoutV1 = {
      schema_version: 1,
      widgets: {
        bad: {
          instance_id: "bad",
          widget_type: "chart",
          title: "Bad",
          link_group: "none",
          ticker: "SBER",
          params: {},
        },
      },
      grid: { broken: true },
    };

    render(
      <ModularWorkspaceHost
        workspace={makeWorkspace({ layout_version: 1, layout: corrupted })}
        bridgeBase={makeBridgeBase()}
      />,
    );

    await waitFor(() => {
      expect(lastFromJsonArg).toEqual({ broken: true });
      expect(panelsStore.has("chart-main")).toBe(true);
    });
    await act(async () => {
      await Promise.resolve();
    });
  });
});
