import { useCallback, useEffect, useMemo, useRef, useState, type FunctionComponent } from "react";
import { DockviewReact, type DockviewApi, type DockviewReadyEvent, type IDockviewPanelProps, type SerializedDockview } from "dockview";
import { LayoutGrid, Plus, RotateCcw } from "lucide-react";
import {
  DEFAULT_WIDGET_CATALOG,
  isModularWorkspaceLayout,
  MAX_WORKSPACE_WIDGETS,
  resetWorkspaceLayout,
  saveWorkspaceLayout,
  type ModularWorkspaceLayoutV1,
  type WidgetCatalogItem,
  type WidgetInstanceConfig,
  type WidgetType,
} from "../../lib/workspaceLayoutApi";
import { createAiWidget } from "../../lib/aiWorkspaceApi";
import { openDetachedModuleWindow, subscribeRedockModule, type DetachedModuleParams } from "../../lib/tearoff";
import type { AiWidgetSpecV1, SecondaryWidgetContext } from "../../types/aiWorkspace";
import type { UserWorkspace } from "../../types/api";
import { Button } from "../ui";
import {
  applyLayoutPreset,
  buildSingleViewLayout,
  LAYOUT_PRESETS,
  presetIdForViewType,
  type LayoutPresetId,
} from "./layoutPresets";
import { WidgetCatalogDrawer } from "./WidgetCatalogDrawer";
import { DOCKVIEW_COMPONENTS } from "./WidgetRegistry";
import { WidgetTabHeader } from "./WidgetTabHeader";
import {
  WorkspaceBridgeProvider,
  type DockableWidgetPanelParams,
  type WorkspaceBridgeValue,
} from "./WorkspaceBridgeContext";

const TAB_COMPONENTS = { tc_tab: WidgetTabHeader };

// Dockview also emits layout changes for focus and for a container resize.
// Neither should overwrite the saved layout when shell controls reflow.
function layoutShape(layout: SerializedDockview) {
  const withoutSize = (key: string, value: unknown) => key === "size" ? undefined : value;
  return JSON.stringify({
    ...layout,
    activeGroup: undefined,
    grid: { ...layout.grid, width: undefined, height: undefined },
  }, withoutSize);
}

export interface ModularWorkspaceHostProps {
  workspace: UserWorkspace;
  initialWorkspaceLoaded?: boolean;
  bridgeBase: Omit<
    WorkspaceBridgeValue,
    | "getWidgetConfig"
    | "updateWidgetConfig"
    | "closeWidget"
    | "onFocusOrOpenWidget"
    | "onPinAiWidget"
  >;
  onWorkspaceLayoutSaved?: (workspaceId: string, layoutVersion: number, layout: ModularWorkspaceLayoutV1 | null) => void;
  onJournalEvent?: (level: "info" | "warn" | "ok", text: string) => void;
  onSecondaryWidgetsChange?: (widgets: SecondaryWidgetContext[]) => void;
}

export function ModularWorkspaceHost({
  workspace,
  initialWorkspaceLoaded = true,
  bridgeBase,
  onWorkspaceLayoutSaved,
  onJournalEvent,
  onSecondaryWidgetsChange,
}: ModularWorkspaceHostProps) {
  const apiRef = useRef<DockviewApi | null>(null);
  const transfers = useRef(new Map<string, {
    workspaceId: string;
    config: WidgetInstanceConfig;
    groupId: string;
  }>());
  const widgetsRef = useRef<Record<string, WidgetInstanceConfig>>({});
  const [widgetMap, setWidgetMap] = useState<Record<string, WidgetInstanceConfig>>({});
  const [catalogOpen, setCatalogOpen] = useState(false);
  const [presetMenuOpen, setPresetMenuOpen] = useState(false);
  const [activePresetLabel, setActivePresetLabel] = useState("Раскладка");
  const presetMenuRef = useRef<HTMLDivElement | null>(null);
  const saveTimerRef = useRef<number | null>(null);
  const saveAbortRef = useRef<AbortController | null>(null);
  const localDirtyRef = useRef(false);
  const hydratedWsIdRef = useRef<string | null>(null);
  const hydratedHadModularRef = useRef(false);
  const suppressSaveRef = useRef(false);
  const observedGrid = useRef<SerializedDockview | null>(null);

  const workspaceRef = useRef(workspace);
  workspaceRef.current = workspace;
  const activeTickerRef = useRef(bridgeBase.activeTicker);
  activeTickerRef.current = bridgeBase.activeTicker;

  const syncWidgetState = useCallback((next: Record<string, WidgetInstanceConfig>) => {
    widgetsRef.current = next;
    setWidgetMap(next);
    if (onSecondaryWidgetsChange) {
      const secondary: SecondaryWidgetContext[] = Object.values(next)
        .filter((w) => w.widget_type !== "copilot" && w.params?.ai_visible !== false)
        .map((w) => ({
          instance_id: w.instance_id,
          widget_type: w.widget_type,
          title: w.title || w.widget_type,
          ticker: w.ticker ?? null,
          ai_visible: true,
        }));
      onSecondaryWidgetsChange(secondary);
    }
  }, [onSecondaryWidgetsChange]);

  const schedulePersist = useCallback(() => {
    if (suppressSaveRef.current) return;
    localDirtyRef.current = true;
    const api = apiRef.current;
    if (!api || workspace.id.startsWith("local_")) return;
    if (saveTimerRef.current !== null) {
      window.clearTimeout(saveTimerRef.current);
    }
    saveTimerRef.current = window.setTimeout(() => {
      saveTimerRef.current = null;
      const currentApi = apiRef.current;
      if (!currentApi || workspaceRef.current.id !== workspace.id) return;
      saveAbortRef.current?.abort();
      const controller = new AbortController();
      saveAbortRef.current = controller;
      let serializedGrid: Record<string, unknown>;
      try {
        serializedGrid = currentApi.toJSON() as unknown as Record<string, unknown>;
      } catch {
        return;
      }
      const payload: ModularWorkspaceLayoutV1 = {
        schema_version: 1,
        widgets: widgetsRef.current,
        grid: serializedGrid,
      };
      void saveWorkspaceLayout(workspace.id, payload, controller.signal)
        .then(() => {
          if (!controller.signal.aborted) {
            onWorkspaceLayoutSaved?.(workspace.id, 1, payload);
          }
        })
        .catch(() => {
          // Keep workspace responsive if backend save fails transiently.
        });
    }, 800);
  }, [onWorkspaceLayoutSaved, workspace.id]);

  // Dockview registers listeners once, but the host is reused across tabs.
  const persistRef = useRef(schedulePersist);
  persistRef.current = schedulePersist;

  const hydrateWorkspace = useCallback(
    (api: DockviewApi, target: UserWorkspace) => {
      suppressSaveRef.current = true;
      try {
        if (target.layout_version === 1 && isModularWorkspaceLayout(target.layout)) {
          try {
            api.fromJSON(target.layout.grid as unknown as SerializedDockview);
            syncWidgetState({ ...target.layout.widgets });
            return;
          } catch {
            // Fall back cleanly to preset when stored grid is corrupted.
          }
        }
        let nextWidgets: Record<string, WidgetInstanceConfig>;
        if (target.view_type === "quik_table" || target.view_type === "market_table") {
          nextWidgets = buildSingleViewLayout(api, "screener", "Скринер (QUIK)");
        } else if (target.view_type === "autopilot") {
          nextWidgets = buildSingleViewLayout(api, "autopilot", "Автопилот");
        } else if (target.view_type === "options") {
          nextWidgets = buildSingleViewLayout(api, "options", "Опционы (ROPD)");
        } else {
          const preset = presetIdForViewType(target.view_type);
          nextWidgets = applyLayoutPreset(api, preset, {
            activeTicker: bridgeBase.activeTicker,
            includeCopilot: bridgeBase.copilotOpen && bridgeBase.copilotAllowed,
            includeLeftSidebar: true,
          });
        }
        syncWidgetState(nextWidgets);
      } finally {
        observedGrid.current = api.toJSON();
        window.setTimeout(() => {
          suppressSaveRef.current = false;
        }, 0);
      }
    },
    [bridgeBase.activeTicker, bridgeBase.copilotAllowed, bridgeBase.copilotOpen, syncWidgetState],
  );

  const onReady = useCallback(
    (event: DockviewReadyEvent) => {
      apiRef.current = event.api;
      const currentWs = workspaceRef.current;
      hydratedWsIdRef.current = currentWs.id;
      hydratedHadModularRef.current =
        currentWs.layout_version === 1 && isModularWorkspaceLayout(currentWs.layout);
      hydrateWorkspace(event.api, currentWs);
      event.api.onDidLayoutChange(() => {
        if (suppressSaveRef.current) return;
        const previous = observedGrid.current;
        const next = event.api.toJSON();
        observedGrid.current = next;
        if (previous && layoutShape(previous) === layoutShape(next)) {
          const resized = previous.grid.width !== next.grid.width || previous.grid.height !== next.grid.height;
          if (resized || JSON.stringify(previous.grid.root) === JSON.stringify(next.grid.root)) return;
        }
        persistRef.current();
      });
      event.api.onDidRemovePanel((panel) => {
        const next = { ...widgetsRef.current };
        if (panel.id in next) {
          delete next[panel.id];
          syncWidgetState(next);
        }
        persistRef.current();
      });
    },
    [hydrateWorkspace, syncWidgetState],
  );

  useEffect(() => {
    const api = apiRef.current;
    if (!api) return;
    const isModular = workspace.layout_version === 1 && isModularWorkspaceLayout(workspace.layout);
    const switchedWorkspace = hydratedWsIdRef.current !== workspace.id;
    const upgradedFromFallback =
      hydratedWsIdRef.current === workspace.id &&
      !hydratedHadModularRef.current &&
      isModular &&
      !localDirtyRef.current;
    if (!switchedWorkspace && !upgradedFromFallback) return;
    hydratedWsIdRef.current = workspace.id;
    hydratedHadModularRef.current = isModular;
    localDirtyRef.current = false;
    hydrateWorkspace(api, workspace);
  }, [hydrateWorkspace, workspace]);

  useEffect(
    () => () => {
      if (saveTimerRef.current !== null) window.clearTimeout(saveTimerRef.current);
      saveAbortRef.current?.abort();
    },
    [],
  );

  useEffect(() => {
    if (!presetMenuOpen) return;
    const onMouseDown = (event: MouseEvent) => {
      if (presetMenuRef.current && !presetMenuRef.current.contains(event.target as Node)) {
        setPresetMenuOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setPresetMenuOpen(false);
    };
    document.addEventListener("mousedown", onMouseDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onMouseDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [presetMenuOpen]);

  const handleApplyPreset = useCallback(
    (presetId: LayoutPresetId) => {
      const api = apiRef.current;
      if (!api) return;
      const meta = LAYOUT_PRESETS.find((p) => p.id === presetId);
      const next = applyLayoutPreset(api, presetId, {
        activeTicker: bridgeBase.activeTicker,
        includeCopilot: bridgeBase.copilotAllowed,
        includeLeftSidebar: true,
      });
      syncWidgetState(next);
      setActivePresetLabel(meta?.label ?? "Раскладка");
      setPresetMenuOpen(false);
      schedulePersist();
      onJournalEvent?.("ok", `Применена раскладка «${meta?.label ?? presetId}»`);
    },
    [bridgeBase.activeTicker, bridgeBase.copilotAllowed, onJournalEvent, schedulePersist, syncWidgetState],
  );

  const handleResetLayout = useCallback(async () => {
    setPresetMenuOpen(false);
    try {
      if (!workspace.id.startsWith("local_")) {
        await resetWorkspaceLayout(workspace.id);
      }
      hydratedHadModularRef.current = false;
      localDirtyRef.current = false;
      onWorkspaceLayoutSaved?.(workspace.id, 0, null);
    } catch {
      // Proceed to rebuild default preset locally even if API is offline.
    }
    const api = apiRef.current;
    if (!api) return;
    const next = applyLayoutPreset(api, presetIdForViewType(workspace.view_type), {
      activeTicker: bridgeBase.activeTicker,
      includeCopilot: bridgeBase.copilotOpen && bridgeBase.copilotAllowed,
      includeLeftSidebar: true,
    });
    syncWidgetState(next);
    setActivePresetLabel("Раскладка");
    onJournalEvent?.("ok", "Раскладка сброшена к умолчанию");
  }, [
    bridgeBase.activeTicker,
    bridgeBase.copilotAllowed,
    bridgeBase.copilotOpen,
    onJournalEvent,
    onWorkspaceLayoutSaved,
    syncWidgetState,
    workspace.id,
    workspace.view_type,
  ]);

  const handleAddWidget = useCallback(
    (item: WidgetCatalogItem, placement: "right" | "below" | "within") => {
      const api = apiRef.current;
      if (!api) return;
      if (Object.keys(widgetsRef.current).length >= MAX_WORKSPACE_WIDGETS) return;
      const id = `${item.widget_type}-${Math.random().toString(36).slice(2, 8)}`;
      const cfg: WidgetInstanceConfig = {
        instance_id: id,
        widget_type: item.widget_type,
        title: item.label,
        link_group: item.supports_link_group ? "blue" : "none",
        ticker: item.supports_ticker ? bridgeBase.activeTicker : null,
        params: {},
      };
      const params: DockableWidgetPanelParams = {
        instanceId: id,
        widgetType: item.widget_type,
        title: item.label,
        linkGroup: cfg.link_group,
        ticker: cfg.ticker ?? null,
        params: {},
      };
      const refPanel = api.activePanel?.id ?? api.panels[0]?.id;
      api.addPanel({
        id,
        component: item.widget_type,
        tabComponent: "tc_tab",
        title: item.label,
        params,
        ...(refPanel ? { position: { referencePanel: refPanel, direction: placement } } : {}),
      });
      syncWidgetState({ ...widgetsRef.current, [id]: cfg });
      schedulePersist();
      setCatalogOpen(false);
    },
    [bridgeBase.activeTicker, schedulePersist, syncWidgetState],
  );

  // Listen to CommandPalette / WorkspaceBar / TopBar global modular actions cleanly.
  useEffect(() => {
    const onOpenCatalog = () => setCatalogOpen(true);
    const onApplyPresetEvent = (event: Event) => {
      const id = (event as CustomEvent<{ presetId?: LayoutPresetId }>).detail?.presetId;
      if (id) handleApplyPreset(id);
    };
    const onResetEvent = () => void handleResetLayout();
    const toggleSingletonWidget = (
      widgetType: "watchlist" | "copilot",
      title: string,
      direction: "left" | "right",
      initialWidth: number,
    ) => {
      const api = apiRef.current;
      if (!api) return;
      const existing = Object.values(widgetsRef.current).find((w) => w.widget_type === widgetType);
      if (existing) {
        const panel = api.getPanel(existing.instance_id);
        if (panel) {
          api.removePanel(panel);
          return;
        }
      }
      if (Object.keys(widgetsRef.current).length >= MAX_WORKSPACE_WIDGETS) return;
      const id = `${widgetType}-main`;
      const cfg: WidgetInstanceConfig = {
        instance_id: id,
        widget_type: widgetType,
        title,
        link_group: "none",
        ticker: null,
        params: {},
      };
      const refPanel = api.activePanel?.id ?? api.panels[0]?.id;
      api.addPanel({
        id,
        component: widgetType,
        tabComponent: "tc_tab",
        title,
        initialWidth,
        params: {
          instanceId: id,
          widgetType,
          title,
          linkGroup: "none",
          ticker: null,
          params: {},
        },
        ...(refPanel ? { position: { referencePanel: refPanel, direction } } : {}),
      });
      syncWidgetState({ ...widgetsRef.current, [id]: cfg });
      schedulePersist();
    };
    const onToggleLeft = () => toggleSingletonWidget("watchlist", "Котировки", "left", 248);
    const onToggleCopilot = () => {
      if (!bridgeBase.copilotAllowed) return;
      toggleSingletonWidget("copilot", "AI Copilot", "right", 340);
    };
    window.addEventListener("tradecursor:open-widget-catalog", onOpenCatalog);
    window.addEventListener("tradecursor:apply-layout-preset", onApplyPresetEvent);
    window.addEventListener("tradecursor:reset-layout", onResetEvent);
    window.addEventListener("tradecursor:toggle-left-sidebar", onToggleLeft);
    window.addEventListener("tradecursor:toggle-copilot", onToggleCopilot);
    return () => {
      window.removeEventListener("tradecursor:open-widget-catalog", onOpenCatalog);
      window.removeEventListener("tradecursor:apply-layout-preset", onApplyPresetEvent);
      window.removeEventListener("tradecursor:reset-layout", onResetEvent);
      window.removeEventListener("tradecursor:toggle-left-sidebar", onToggleLeft);
      window.removeEventListener("tradecursor:toggle-copilot", onToggleCopilot);
    };
  }, [bridgeBase.copilotAllowed, handleApplyPreset, handleResetLayout, schedulePersist, syncWidgetState]);

  const getWidgetConfig = useCallback((instanceId: string) => widgetMap[instanceId], [widgetMap]);

  const updateWidgetConfig = useCallback(
    (
      instanceId: string,
      patch: Partial<Pick<WidgetInstanceConfig, "title" | "link_group" | "ticker" | "params">>,
    ) => {
      const prev = widgetsRef.current[instanceId];
      if (!prev) return;
      const updated: WidgetInstanceConfig = { ...prev, ...patch };
      syncWidgetState({ ...widgetsRef.current, [instanceId]: updated });
      schedulePersist();
    },
    [schedulePersist, syncWidgetState],
  );

  const closeWidget = useCallback(
    (instanceId: string) => {
      const api = apiRef.current;
      const panel = api?.getPanel(instanceId);
      if (panel) {
        api?.removePanel(panel);
      } else {
        const next = { ...widgetsRef.current };
        delete next[instanceId];
        syncWidgetState(next);
        schedulePersist();
      }
    },
    [schedulePersist, syncWidgetState],
  );

  const onFocusOrOpenWidget = useCallback(
    (widgetType: WidgetType, ticker?: string | null) => {
      const api = apiRef.current;
      if (ticker) {
        bridgeBase.onSelectTicker(ticker);
      }
      if (!api) return;
      const existing = Object.values(widgetsRef.current).find((w) => w.widget_type === widgetType);
      if (existing) {
        const panel = api.getPanel(existing.instance_id);
        if (panel) {
          panel.api.setActive();
          if (ticker && existing.ticker !== ticker) {
            const meta = DEFAULT_WIDGET_CATALOG.find((c) => c.widget_type === widgetType);
            if (meta?.supports_ticker) {
              updateWidgetConfig(existing.instance_id, { ticker });
            }
          }
          return;
        }
      }
      if (Object.keys(widgetsRef.current).length >= MAX_WORKSPACE_WIDGETS) {
        onJournalEvent?.("warn", `Достигнут лимит виджетов (${MAX_WORKSPACE_WIDGETS}).`);
        return;
      }
      const meta = DEFAULT_WIDGET_CATALOG.find((c) => c.widget_type === widgetType);
      const id = `${widgetType}-${Date.now().toString(36).slice(-5)}`;
      const title = meta?.label ?? widgetType;
      const cfg: WidgetInstanceConfig = {
        instance_id: id,
        widget_type: widgetType,
        title,
        link_group: meta?.supports_link_group ? "blue" : "none",
        ticker: meta?.supports_ticker ? (ticker ?? bridgeBase.activeTicker) : null,
        params: {},
      };
      const refPanel = api.activePanel?.id ?? api.panels[0]?.id;
      api.addPanel({
        id,
        component: widgetType,
        tabComponent: "tc_tab",
        title,
        params: {
          instanceId: id,
          widgetType,
          title,
          linkGroup: cfg.link_group,
          ticker: cfg.ticker,
          params: {},
        },
        ...(refPanel ? { position: { referencePanel: refPanel, direction: "right" } } : {}),
      });
      syncWidgetState({ ...widgetsRef.current, [id]: cfg });
      schedulePersist();
    },
    [bridgeBase, onJournalEvent, schedulePersist, syncWidgetState, updateWidgetConfig],
  );

  const onPinAiWidget = useCallback(
    async (spec: AiWidgetSpecV1) => {
      const api = apiRef.current;
      const saved = await createAiWidget(spec);
      if (!api) return;
      if (Object.keys(widgetsRef.current).length >= MAX_WORKSPACE_WIDGETS) {
        onJournalEvent?.("warn", `Достигнут лимит виджетов (${MAX_WORKSPACE_WIDGETS}).`);
        return;
      }
      const id = `aiw-${saved.widget_id.replace(/[^A-Za-z0-9._:-]/g, "").slice(0, 48)}`;
      const existing = api.getPanel(id);
      if (existing) {
        existing.api.setActive();
        return;
      }
      const cfg: WidgetInstanceConfig = {
        instance_id: id,
        widget_type: "ai_widget",
        title: saved.title,
        link_group: "none",
        ticker: null,
        params: { ai_widget_id: saved.widget_id },
      };
      const refPanel = api.activePanel?.id ?? api.panels[0]?.id;
      api.addPanel({
        id,
        component: "ai_widget",
        tabComponent: "tc_tab",
        title: saved.title,
        initialWidth: 340,
        initialHeight: 240,
        params: {
          instanceId: id,
          widgetType: "ai_widget",
          title: saved.title,
          linkGroup: "none",
          ticker: null,
          params: { ai_widget_id: saved.widget_id },
        },
        ...(refPanel ? { position: { referencePanel: refPanel, direction: "below" } } : {}),
      });
      const nextWidgets = { ...widgetsRef.current, [id]: cfg };
      syncWidgetState(nextWidgets);
      try {
        const layout: ModularWorkspaceLayoutV1 = {
          schema_version: 1,
          widgets: nextWidgets,
          grid: api.toJSON() as unknown as Record<string, unknown>,
        };
        await saveWorkspaceLayout(workspace.id, layout);
        onWorkspaceLayoutSaved?.(workspace.id, 1, layout);
      } catch {
        schedulePersist();
      }
      onJournalEvent?.("ok", `Виджет «${saved.title}» закреплён на рабочем столе.`);
    },
    [onJournalEvent, onWorkspaceLayoutSaved, schedulePersist, syncWidgetState, workspace.id],
  );

  useEffect(() => {
    const onFocusWidgetEvent = (ev: Event) => {
      const detail = (ev as CustomEvent<{ widgetType?: WidgetType; ticker?: string | null }>).detail;
      if (detail?.widgetType) {
        onFocusOrOpenWidget(detail.widgetType, detail.ticker);
      }
    };
    const onPinWidgetEvent = (ev: Event) => {
      const detail = (ev as CustomEvent<{ spec?: AiWidgetSpecV1 }>).detail;
      if (detail?.spec) {
        void onPinAiWidget(detail.spec);
      }
    };
    window.addEventListener("tradecursor:focus-widget", onFocusWidgetEvent);
    window.addEventListener("tradecursor:pin-ai-widget", onPinWidgetEvent);
    return () => {
      window.removeEventListener("tradecursor:focus-widget", onFocusWidgetEvent);
      window.removeEventListener("tradecursor:pin-ai-widget", onPinWidgetEvent);
    };
  }, [onFocusOrOpenWidget, onPinAiWidget]);

  // Listen for "Вернуть в главное окно" re-dock messages from detached module windows.
  const tearOffWidget = useCallback(async (params: DetachedModuleParams) => {
    const api = apiRef.current;
    const id = params.instance;
    const panel = id && api?.getPanel(id);
    const config = id && widgetsRef.current[id];
    if (!api || !panel || !config) return;
    const workspaceId = workspaceRef.current.id;
    const transfer = crypto.randomUUID();
    const result = await openDetachedModuleWindow({ ...params, transfer });
    if (result === "noop" || workspaceRef.current.id !== workspaceId || api.getPanel(panel.id) !== panel) return;
    transfers.current.set(transfer, { workspaceId, config, groupId: panel.group.id });
    api.removePanel(panel);
  }, []);

  useEffect(() => {
    return subscribeRedockModule((msg) => {
      if (msg.transfer) {
        const pending = transfers.current.get(msg.transfer);
        const api = apiRef.current;
        if (!api || !pending || pending.workspaceId !== workspaceRef.current.id) return;
        const { config, groupId } = pending;
        if (config.widget_type !== msg.widget || api.getPanel(config.instance_id)) return;
        const meta = DEFAULT_WIDGET_CATALOG.find((item) => item.widget_type === msg.widget);
        const restored = {
          ...config,
          ticker: meta?.supports_ticker ? msg.ticker : config.ticker,
          link_group: meta?.supports_link_group ? msg.link : config.link_group,
        };
        const group = api.getGroup(groupId) ?? api.activeGroup;
        api.addPanel({
          id: restored.instance_id,
          component: restored.widget_type,
          tabComponent: "tc_tab",
          title: restored.title ?? undefined,
          params: {
            instanceId: restored.instance_id, widgetType: restored.widget_type,
            title: restored.title, ticker: restored.ticker, linkGroup: restored.link_group,
            params: restored.params,
          },
          ...(group ? { position: { referenceGroup: group.id, direction: "within" } } : {}),
        });
        transfers.current.delete(msg.transfer);
        syncWidgetState({ ...widgetsRef.current, [restored.instance_id]: restored });
        schedulePersist();
        return;
      }
      onFocusOrOpenWidget(msg.widget, msg.ticker);
      onJournalEvent?.("info", `Модуль «${msg.widget}» возвращён в главное окно.`);
    });
  }, [onFocusOrOpenWidget, onJournalEvent, schedulePersist, syncWidgetState]);

  const bridgeValue = useMemo<WorkspaceBridgeValue>(
    () => ({
      ...bridgeBase,
      getWidgetConfig,
      updateWidgetConfig,
      closeWidget,
      tearOffWidget,
      onFocusOrOpenWidget,
      onPinAiWidget,
    }),
    [
      bridgeBase,
      closeWidget,
      getWidgetConfig,
      onFocusOrOpenWidget,
      onPinAiWidget,
      updateWidgetConfig,
      tearOffWidget,
    ],
  );

  return (
    <WorkspaceBridgeProvider value={bridgeValue}>
      <div className="flex-1 min-h-0 min-w-0 flex flex-col overflow-hidden bg-[var(--bg-canvas)]">
        {/* Ultra-slim 24px workspace utility strip inside <main> — zero standalone buttons added to TopBar */}
        <div
          data-testid="modular-workspace-toolbar"
          className="h-6 shrink-0 px-2 flex items-center justify-between gap-2 bg-[var(--bg-canvas)] border-b border-[var(--border-subtle)] text-[10.5px]"
        >
          <span className="text-[10px] text-[var(--text-muted)] truncate">
            {workspace.name}
          </span>
          <div className="flex items-center gap-1 shrink-0">
            <div ref={presetMenuRef} className="relative">
              <Button
                size="xs"
                variant="ghost"
                data-testid="layout-preset-btn"
                onClick={() => setPresetMenuOpen((v) => !v)}
                className="h-[18px] px-1.5 text-[10px]"
              >
                <LayoutGrid className="h-3 w-3" strokeWidth={1.5} />
                <span>{activePresetLabel}</span>
              </Button>
              {presetMenuOpen && (
                <div
                  data-testid="layout-preset-menu"
                  className="absolute right-0 top-full mt-1 z-[85] w-[240px] rounded-lg border border-[var(--border-strong)] bg-[var(--bg-elevated)] p-1 shadow-2xl"
                >
                  {LAYOUT_PRESETS.map((preset) => (
                    <button
                      key={preset.id}
                      type="button"
                      data-testid={`layout-preset-${preset.id}`}
                      onClick={() => handleApplyPreset(preset.id)}
                      className="w-full text-left rounded px-2 py-1.5 hover:bg-white/[0.06] cursor-pointer"
                    >
                      <div className="font-medium text-[var(--text-primary)]">{preset.label}</div>
                      <div className="text-[9.5px] text-[var(--text-muted)]">
                        {preset.description}
                      </div>
                    </button>
                  ))}
                  <div className="my-1 border-t border-[var(--border-subtle)]" />
                  <button
                    type="button"
                    data-testid="layout-reset-btn"
                    onClick={() => void handleResetLayout()}
                    className="w-full flex items-center gap-1.5 rounded px-2 py-1.5 text-[10.5px] text-[var(--text-secondary)] hover:bg-white/[0.06] hover:text-[var(--text-primary)] cursor-pointer"
                  >
                    <RotateCcw className="h-3 w-3" strokeWidth={1.5} />
                    <span>Сбросить раскладку</span>
                  </button>
                </div>
              )}
            </div>
            <Button
              size="xs"
              variant="ghost"
              data-testid="add-widget-btn"
              onClick={() => setCatalogOpen((v) => !v)}
              className="h-[18px] px-1.5 text-[10px]"
            >
              <Plus className="h-3 w-3" strokeWidth={1.5} />
              <span>Виджет</span>
            </Button>
          </div>
        </div>

        <div className="flex-1 min-h-0 min-w-0 relative overflow-hidden">
          {/* A provisional grid would be destroyed by fromJSON once bootstrap
              supplies the saved layout, including any open manual order form. */}
          {initialWorkspaceLoaded && <DockviewReact
            className="dockview-theme-obsidian h-full w-full"
            components={DOCKVIEW_COMPONENTS as unknown as Record<string, FunctionComponent<IDockviewPanelProps>>}
            tabComponents={TAB_COMPONENTS}
            onReady={onReady}
          />}
        </div>

        <WidgetCatalogDrawer
          open={catalogOpen}
          widgetCount={Object.keys(widgetMap).length}
          onAddWidget={handleAddWidget}
          onPopOutWidget={(item) => {
            void openDetachedModuleWindow({
              widget: item.widget_type,
              ticker: bridgeBase.activeTicker,
              tf: bridgeBase.activeTimeframe,
              link: item.supports_link_group ? "blue" : "none",
            });
            setCatalogOpen(false);
          }}
          onClose={() => setCatalogOpen(false)}
        />
      </div>
    </WorkspaceBridgeProvider>
  );
}
