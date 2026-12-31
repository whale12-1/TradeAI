import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, Bell, X } from "lucide-react";
import {
  ApiError,
  analyzeChartZone,
  applyModulePreset,
  applyModuleProfile,
  approveOrderDiff,
  buildMarketWsUrl,
  cancelActiveOrder,
  cancelAllActiveOrders,
  clearCopilotHistory,
  connectBroker,
  createAlert,
  createOrderDiff,
  createWorkspace,
  deleteWorkspace,
  exportDatasetJsonl,
  fetchActiveOrders,
  fetchAlertEvents,
  fetchAlerts,
  fetchAutopilotStatus,
  fetchBootstrap,
  fetchBotSignals,
  fetchBrokerStatus,
  fetchCandles,
  fetchConditionalOrders,
  fetchCopilotHistory,
  fetchFeedStatus,
  fetchHardware,
  fetchHealth,
  fetchIntradayOverlays,
  fetchIntradayScanner,
  fetchMarketTape,
  fetchMlRegimes,
  fetchModelHubStatus,
  fetchModulesStatus,
  fetchNewsChartMarkers,
  fetchOrderbook,
  fetchOrderDiffs,
  fetchPluginOverlays,
  fetchPortfolio,
  fetchRiskSettings,
  fetchRiskStatus,
  fetchSessionStatus,
  fetchTickers,
  fetchTrades,
  fetchWorkspaces,
  flattenPosition,
  refreshMarketData,
  rejectOrderDiff,
  resetAntiTiltCooldown,
  resetApiConnectionCache,
  resetPaperAccount,
  reversePosition,
  searchMarketInstruments,
  sendCopilotChat,
  setKillSwitch,
  switchBrokerMode,
  triggerReconciliation,
  toggleMarketSimulator,
  updateRiskSettings,
} from "./lib/api";
import { decimalCompare, formatPrice } from "./lib/format";
import {
  formatEventCombo,
  isEditableTarget as isEditableHotkeyTarget,
  loadHotkeyBindings,
  type HotkeyBindings,
} from "./lib/hotkeys";
import { playAlertChime } from "./lib/sound";
import {
  fetchNotificationInbox,
  fetchNotificationPreferences,
  markInboxRead,
  updateNotificationPreferences,
  type InboxCategory,
  type InboxPriority,
  type NotificationInboxItem,
  type NotificationInboxPreferences,
} from "./lib/notificationsInboxApi";
import { fetchHotkeys, fetchNotificationSettings, fetchNotifications, mergeNotifications, updateHotkeys } from "./lib/notificationApi";
import { playNotificationSound, shouldPlayNotificationSound } from "./lib/soundAlerts";
import { shouldShowNativeToast, showNativeToast } from "./lib/nativeToast";
import { cancelFilteredOrders } from "./lib/guardedExecutionApi";
import { useWorkspaceAiContext, type WorkspaceAiSelection } from "./lib/aiContext";
import { TopBar } from "./components/TopBar";
import { StatusBar } from "./components/StatusBar";
import { type AnyChartAnnotation } from "./components/CandleChart";
import { type SessionEvent } from "./components/BottomPanel";
import { NewsIntelligencePanel } from "./components/news/NewsIntelligencePanel";
import { TradeJournalView } from "./components/TradeJournalView";
import { ModularWorkspaceHost } from "./components/workspace/ModularWorkspaceHost";
import type { WorkspaceBridgeValue } from "./components/workspace/WorkspaceBridgeContext";
import type { ModularWorkspaceLayoutV1 } from "./lib/workspaceLayoutApi";
import type { CopilotPendingAttachment } from "./components/CopilotPanel";
import {
  MODULE_WINDOW_DEFAULTS,
  openDetachedModuleWindow,
  openDetachedWindow,
  type DetachKind,
} from "./lib/tearoff";
import { publishLinkedTicker, subscribeLinkedTicker } from "./lib/windowLinking";
import { downloadDiagnosticsBundle } from "./lib/diagnosticsApi";
import { fetchPlaybooks, runPlaybook } from "./lib/aiWorkspaceApi";
import { streamAiChat } from "./lib/aiStreamApi";
import type {
  AiPlaybookView,
  AiWidgetSpecV1,
  AttachedWidgetContext,
  ReasoningStepEvent,
  ResearchDocView,
  SecondaryWidgetContext,
} from "./types/aiWorkspace";

const PlaybooksManagerModal = lazy(() =>
  import("./components/ai/PlaybooksManagerModal").then((m) => ({
    default: m.PlaybooksManagerModal,
  })),
);
const TraderRulesModal = lazy(() =>
  import("./components/ai/TraderRulesModal").then((m) => ({
    default: m.TraderRulesModal,
  })),
);
const ResearchDocsModal = lazy(() =>
  import("./components/ai/ResearchDocsModal").then((m) => ({
    default: m.ResearchDocsModal,
  })),
);
const QuantInvestigatorModal = lazy(() =>
  import("./components/ai/QuantInvestigatorModal").then((m) => ({
    default: m.QuantInvestigatorModal,
  })),
);
import {
  isTimeframe,
  type
  ActiveOrder,
  AlertEventView,
  AlertView,
  AutopilotStatus,
  AttachmentMeta,
  BacktestTrade,
  BotLiveSignal,
  BrokerConnectionInfo,
  BrokerMode,
  BrokerStatus,
  BrokerTransactionView,
  Candle,
  ChartAnnotation,
  ChartContext,
  ChartSelection,
  ConditionalOrderView,
  CopilotMessageView,
  HardwareTelemetry,
  HealthResponse,
  IntradayOverlaysResponse,
  IntradayScannerRow,
  LinkGroup,
  MarketRegimeView,
  MicrostructureSnapshot,
  MlDiagnosticsStatus,
  ModelHubStatus,
  ModulesStatusResponse,
  NewsChartMarker,
  NewsShockEvent,
  Orderbook,
  OrderDiffView,
  OrderUpdateEvent,
  PluginOverlay,
  PortfolioSummary,
  ReconciliationStatus,
  ReplayFinishReport,
  ReplaySessionState,
  Quote,
  RiskLimits,
  RiskLimitsUpdatePayload,
  SessionGuardStatus,
  TapePrint,
  TerminalPresetId,
  Timeframe,
  TradeRecordView,
  UniverseCounts,
  UserChartLevel,
  UserWorkspace,
  WideInstrument,
  WorkspaceViewType,
  WsMessage,
  NotificationSettingsView,
  NotificationView,
  ZoneAnalysisResponse,
} from "./types/api";

const AutopilotView = lazy(() =>
  import("./components/AutopilotView").then((module) => ({ default: module.AutopilotView })),
);
const BondsScreenerView = lazy(() =>
  import("./components/BondsScreenerView").then((module) => ({ default: module.BondsScreenerView })),
);
const DailyBriefModal = lazy(() =>
  import("./components/ai/DailyBriefModal").then((module) => ({ default: module.DailyBriefModal })),
);
const ExtensionsHubModal = lazy(() =>
  import("./components/ExtensionsHubModal").then((module) => ({ default: module.ExtensionsHubModal })),
);
const MarketScreenerView = lazy(() =>
  import("./components/MarketScreenerView").then((module) => ({ default: module.MarketScreenerView })),
);
const OptionsView = lazy(() =>
  import("./components/options/OptionsView").then((module) => ({ default: module.OptionsView })),
);
const TradeJournalPanel = lazy(() =>
  import("./components/journal/TradeJournalPanel").then((module) => ({ default: module.TradeJournalPanel })),
);
const CommandPalette = lazy(() =>
  import("./components/CommandPalette").then((module) => ({ default: module.CommandPalette })),
);
const ConditionalOrdersModal = lazy(() =>
  import("./components/ConditionalOrdersModal").then((module) => ({ default: module.ConditionalOrdersModal })),
);
const CopilotPanel = lazy(() =>
  import("./components/CopilotPanel").then((module) => ({ default: module.CopilotPanel })),
);
const HotkeysModal = lazy(() =>
  import("./components/HotkeysModal").then((module) => ({ default: module.HotkeysModal })),
);
const ModelHubModal = lazy(() =>
  import("./components/ModelHubModal").then((module) => ({ default: module.ModelHubModal })),
);
const ConnectBrokerModal = lazy(() =>
  import("./components/ConnectBrokerModal").then((module) => ({ default: module.ConnectBrokerModal })),
);
const NewsShockBanner = lazy(() =>
  import("./components/NewsShockBanner").then((module) => ({ default: module.NewsShockBanner })),
);
const AccountMarginModal = lazy(() => import("./components/broker/AccountMarginModal").then((module) => ({ default: module.AccountMarginModal })));
const NotificationCenterDrawer = lazy(() =>
  import("./components/notifications/NotificationCenterDrawer").then((module) => ({
    default: module.NotificationCenterDrawer,
  })),
);
const MarketTransportIndicator = lazy(() =>
  import("./components/market/MarketTransportIndicator").then((module) => ({
    default: module.MarketTransportIndicator,
  })),
);
const BarReplayBar = lazy(() =>
  import("./components/BarReplayBar").then((module) => ({ default: module.BarReplayBar })),
);
const OrderReplaceModal = lazy(() =>
  import("./components/orders/OrderReplaceModal").then((module) => ({ default: module.OrderReplaceModal })),
);
const PositionActionModal = lazy(() => import("./components/orders/PositionActionModal").then((module) => ({ default: module.PositionActionModal })));
const StopActionModal = lazy(() => import("./components/orders/StopActionModal").then((module) => ({ default: module.StopActionModal })));
const FlattenAllModal = lazy(() => import("./components/orders/FlattenAllModal").then((module) => ({ default: module.FlattenAllModal })));
const PortfolioCalendarModal = lazy(() => import("./components/calendar/PortfolioCalendarModal").then((m) => ({ default: m.PortfolioCalendarModal })));
const PreferencesModal = lazy(() => import("./components/settings/PreferencesModal").then((m) => ({ default: m.PreferencesModal })));

function WorkspaceLoadingFallback() {
  return (
    <div className="flex-1 min-h-0 grid place-items-center bg-[var(--color-bg)] text-xs text-[var(--text-muted)]">
      <span className="rounded-md border border-[var(--border-subtle)] bg-[var(--surface-1)] px-3 py-2">
        Загрузка рабочего пространства…
      </span>
    </div>
  );
}

const DEFAULT_TICKER = "SBER";

const DEFAULT_WORKSPACES: UserWorkspace[] = [
  {
    id: "ws_trading",
    name: "Торговый",
    description: "Классический терминал: график, стакан, заявки",
    view_type: "trading",
    layout: {},
    is_default: true,
    sort_order: 0,
    created_at: "",
    updated_at: "",
  },
  {
    id: "ws_quik_table",
    name: "Таблица торгов",
    description: "Скринер MOEX/FORTS в стиле QUIK",
    view_type: "quik_table",
    layout: {},
    is_default: true,
    sort_order: 1,
    created_at: "",
    updated_at: "",
  },
  {
    id: "ws_bonds",
    name: "Облигации",
    description: "Скринер ОФЗ и ВДО с расчётом YTM и НКД",
    view_type: "bonds",
    layout: {},
    is_default: true,
    sort_order: 2,
    created_at: "",
    updated_at: "",
  },
  {
    id: "ws_analytics",
    name: "Анализ и ML",
    description: "График с расширенной панелью X-Ray, ML и новостей",
    view_type: "analytics",
    layout: {},
    is_default: true,
    sort_order: 3,
    created_at: "",
    updated_at: "",
  },
  {
    id: "ws_autopilot",
    name: "Автопилот",
    description: "Фоновый рантайм ботов (PAPER / SANDBOX AUTO)",
    view_type: "autopilot",
    layout: {},
    is_default: true,
    sort_order: 4,
    created_at: "",
    updated_at: "",
  },
  {
    id: "ws_options",
    name: "Опционы",
    description: "Доска опционов FORTS (ROPD), IV Smile, Black-76 и конструктор",
    view_type: "options",
    layout: {},
    is_default: true,
    sort_order: 5,
    created_at: "",
    updated_at: "",
  },
];

const WORKSPACE_VIEW_MODULE_MAP: Record<string, string | null> = {
  trading: null,
  quik_table: "market_table",
  market_table: "market_table",
  bonds: "bonds_yield",
  analytics: "ml_xray",
  autopilot: null,
  options: null,
};

function isWorkspaceModuleEnabled(
  workspace: UserWorkspace,
  enabledModules: string[] | null,
): boolean {
  if (!workspace.is_default || enabledModules === null) {
    return true;
  }
  const required = WORKSPACE_VIEW_MODULE_MAP[workspace.view_type] ?? null;
  return required === null || enabledModules.includes(required);
}

type ExtensionsTab = "profiles" | "modules" | "storage" | "sdk" | "proxy" | "diagnostics";

export function App() {
  const [activeTicker, setActiveTicker] = useState(DEFAULT_TICKER);
  const handleSelectTickerSynced = useCallback((nextTicker: string) => {
    const symbol = nextTicker.trim().toUpperCase();
    if (!symbol) return;
    setActiveTicker(symbol);
    publishLinkedTicker("blue", symbol);
  }, []);
  const [timeframe, setTimeframe] = useState<Timeframe>("1d");
  const [quotes, setQuotes] = useState<Quote[]>([]);
  const [candles, setCandles] = useState<Candle[]>([]);
  const [candlesLoading, setCandlesLoading] = useState(false);
  const [candlesError, setCandlesError] = useState<string | null>(null);
  const [orderbook, setOrderbook] = useState<Orderbook | null>(null);
  const [portfolio, setPortfolio] = useState<PortfolioSummary | null>(null);
  const [brokerStatus, setBrokerStatus] = useState<BrokerStatus | null>(null);
  const [reconciliationStatus, setReconciliationStatus] = useState<ReconciliationStatus | null>(
    null,
  );
  const [reconcileBusy, setReconcileBusy] = useState(false);
  const [newsShocks, setNewsShocks] = useState<NewsShockEvent[]>([]);
  const [hardware, setHardware] = useState<HardwareTelemetry | null>(null);
  const [mlStatus, setMlStatus] = useState<MlDiagnosticsStatus | null>(null);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [tradingHalted, setTradingHalted] = useState(false);
  const [killSwitchBusy, setKillSwitchBusy] = useState(false);
  const [resetBusy, setResetBusy] = useState(false);
  const [backendError, setBackendError] = useState<string | null>(null);
  const [authMismatchError, setAuthMismatchError] = useState<string | null>(null);
  const [wsReconnectNonce, setWsReconnectNonce] = useState(0);
  const [bootstrapNonce, setBootstrapNonce] = useState(0);

  useEffect(() => {
    const onAuthMismatch = (ev: Event) => {
      const detail = (ev as CustomEvent<{ message?: string }>).detail?.message;
      setAuthMismatchError(
        detail ||
          "Несовпадение X-Session-Token: возможно, на порту 8765 остался предыдущий процесс FastAPI.",
      );
    };
    window.addEventListener("tradecursor:auth-mismatch", onAuthMismatch);
    return () => window.removeEventListener("tradecursor:auth-mismatch", onAuthMismatch);
  }, []);

  const handleReconnectBackend = useCallback(() => {
    resetApiConnectionCache();
    setAuthMismatchError(null);
    setBackendError(null);
    setBootstrapNonce((n) => n + 1);
    setWsReconnectNonce((n) => n + 1);
  }, []);
  const [wsConnected, setWsConnected] = useState(false);
  const [leftSidebarOpen, setLeftSidebarOpen] = useState(true);
  const [copilotOpen, setCopilotOpen] = useState(true);
  const [modalOpen, setModalOpen] = useState(false);
  const [accountMarginOpen, setAccountMarginOpen] = useState(false);
  const [replaceOrder, setReplaceOrder] = useState<ActiveOrder | null>(null);
  const [replaceInitialPrice, setReplaceInitialPrice] = useState<string | undefined>();
  const [positionAction, setPositionAction] = useState<import("./types/api").Position | null>(null);
  const [stopAction, setStopAction] = useState<{ stop: ConditionalOrderView; price?: string; action?: "replace" | "force" } | null>(null);
  const [flattenAllOpen, setFlattenAllOpen] = useState(false);
  const [calendarOpen, setCalendarOpen] = useState(false);
  const [marginStatus, setMarginStatus] = useState<"CAUTION" | "MARGIN_CALL" | null>(null);
  const [modelHubOpen, setModelHubOpen] = useState(false);
  const [events, setEvents] = useState<SessionEvent[]>([]);

  // Stage 2 state
  const [riskLimits, setRiskLimits] = useState<RiskLimits | null>(null);
  const [orderDiffs, setOrderDiffs] = useState<OrderDiffView[]>([]);
  const [trades, setTrades] = useState<TradeRecordView[]>([]);
  const [activeOrderDiff, setActiveOrderDiff] = useState<OrderDiffView | null>(null);
  // Stage 13A state — Alerts & Conditional chart overlay
  const [alerts, setAlerts] = useState<AlertView[]>([]);

  const [unifiedJournalOpen, setUnifiedJournalOpen] = useState(false);
  const [alertEvents, setAlertEvents] = useState<AlertEventView[]>([]);
  const [alertToasts, setAlertToasts] = useState<AlertEventView[]>([]);
  const [alertSoundEnabled, setAlertSoundEnabled] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem("tradecursor_alert_sound") !== "off";
    } catch {
      return true;
    }
  });
  const alertSoundEnabledRef = useRef(alertSoundEnabled);
  alertSoundEnabledRef.current = alertSoundEnabled;
  const refreshAlertsDataRef = useRef<() => Promise<void>>(async () => undefined);
  const [conditionalOrdersOverlay, setConditionalOrdersOverlay] = useState<ConditionalOrderView[]>(
    [],
  );
  // Stage 13B state — Health Telemetry, Color Linking, Hotkeys
  const [wsPingMs, setWsPingMs] = useState<number | null>(null);
  const [quoteAgeSec, setQuoteAgeSec] = useState<number | null>(null);
  const [isFeedStale, setIsFeedStale] = useState<boolean>(false);
  const [clockDriftMs, setClockDriftMs] = useState<number | null>(null);
  const [chartLinkGroup, setChartLinkGroup] = useState<LinkGroup>("blue");
  const [domLinkGroup, setDomLinkGroup] = useState<LinkGroup>("blue");
  const [hotkeysModalOpen, setHotkeysModalOpen] = useState(false);
  const [hotkeyBindings, setHotkeyBindings] = useState<HotkeyBindings>(() =>
    loadHotkeyBindings(),
  );
  const [notifDrawerOpen, setNotifDrawerOpen] = useState(false);
  const [inboxItems, setInboxItems] = useState<NotificationInboxItem[]>([]);
  const [inboxUnreadCount, setInboxUnreadCount] = useState(0);
  const [inboxUnreadByCategory, setInboxUnreadByCategory] = useState<Record<InboxCategory, number>>({
    execution: 0,
    bots: 0,
    alerts: 0,
    news: 0,
    system: 0,
  });
  const [inboxCategory, setInboxCategory] = useState<InboxCategory | "all">("all");
  const [inboxOnlyMyTickers, setInboxOnlyMyTickers] = useState(false);
  const [inboxPrefs, setInboxPrefs] = useState<NotificationInboxPreferences | null>(null);
  const [inboxLoading, setInboxLoading] = useState(false);
  const [inboxError, setInboxError] = useState<string | null>(null);
  const inboxIdsRef = useRef(new Set<string>());
  const inboxPrefsRef = useRef<NotificationInboxPreferences | null>(null);
  inboxPrefsRef.current = inboxPrefs;
  const [, setNotifications] = useState<NotificationView[]>([]);
  const [notificationSettings, setNotificationSettings] = useState<NotificationSettingsView | null>(null);
  const [preferencesOpen, setPreferencesOpen] = useState(false);
  const [preferencesTab, setPreferencesTab] = useState<"notifications" | "hotkeys" | "config">("notifications");
  const notificationIdsRef = useRef(new Set<string>());
  const [copilotMessages, setCopilotMessages] = useState<CopilotMessageView[]>([]);
  const [copilotLoading, setCopilotLoading] = useState(false);
  const [diffBusyId, setDiffBusyId] = useState<string | null>(null);
  const [modelHubStatus, setModelHubStatus] = useState<ModelHubStatus | null>(null);
  const [pendingAttachment, setPendingAttachment] =
    useState<CopilotPendingAttachment | null>(null);

  // Stage 3 state — Bidirectional Chart-Copilot, Regimes & Backtest Overlay
  const [regimesMap, setRegimesMap] = useState<Record<string, MarketRegimeView>>({});
  const [userLevelsByTicker, setUserLevelsByTicker] = useState<Record<string, UserChartLevel[]>>(
    {},
  );
  const [chartSelection, setChartSelection] = useState<ChartSelection | null>(null);
  const [aiAnnotationsState, setAiAnnotationsState] = useState<{
    ticker: string;
    items: AnyChartAnnotation[];
  } | null>(null);
  const [backtestOverlay, setBacktestOverlay] = useState<{
    ticker: string;
    trades: BacktestTrade[];
  } | null>(null);

  // Stage 4 state — Tape, Active LIMIT Orders & MOEX Refresh
  const [tape, setTape] = useState<TapePrint[]>([]);
  const [activeOrders, setActiveOrders] = useState<ActiveOrder[]>([]);
  const [refreshingMarket, setRefreshingMarket] = useState(false);
  const [lastBarTs, setLastBarTs] = useState<string | null>(null);

  // Stage 5 state — Intraday Overlays, Scanner, Microstructure, Session Guard & Command Palette
  const [overlays, setOverlays] = useState<IntradayOverlaysResponse | null>(null);
  const [showVwap, setShowVwap] = useState(true);
  const [showOrb, setShowOrb] = useState(true);
  const [scannerRows, setScannerRows] = useState<IntradayScannerRow[]>([]);
  const [scannerLoading, setScannerLoading] = useState(false);
  const [scannerFilter, setScannerFilter] = useState<"all" | "stock" | "futures">("all");
  const [sessionStatus, setSessionStatus] = useState<SessionGuardStatus | null>(null);
  const [microstructure, setMicrostructure] = useState<MicrostructureSnapshot | null>(null);
  const [paletteOpen, setPaletteOpen] = useState(false);

  // Stage 6 state — Honest closed-market feed status, simulator toggle & Cursor Zone AI
  const [feedStatus, setFeedStatus] = useState<string | null>(null);
  const [simulatorEnabled, setSimulatorEnabled] = useState(false);
  const [sessionIsOpen, setSessionIsOpen] = useState<boolean | undefined>(undefined);
  const [brokerError, setBrokerError] = useState<string | null>(null);
  const [botSignals, setBotSignals] = useState<BotLiveSignal[]>([]);
  const [liveTransactionEvents, setLiveTransactionEvents] = useState<BrokerTransactionView[]>([]);
  const [zoneLevelsBusy, setZoneLevelsBusy] = useState(false);

  // Stage 7 state — News Radar chart markers & zone related news
  const [newsMarkers, setNewsMarkers] = useState<NewsChartMarker[]>([]);
  const [newsVersion, setNewsVersion] = useState(0);
  const [zoneAnalysisState, setZoneAnalysisState] = useState<{
    ticker: string;
    data: ZoneAnalysisResponse;
  } | null>(null);

  // Stage 8 state — Modular Architecture, Profiles, Workspaces, Conditional Orders & Python SDK
  const [modulesStatus, setModulesStatus] = useState<ModulesStatusResponse | null>(null);
  const [workspaces, setWorkspaces] = useState<UserWorkspace[]>(DEFAULT_WORKSPACES);
  const [activeWorkspaceId, setActiveWorkspaceId] = useState("ws_trading");
  const [autopilotFallbackOpen, setAutopilotFallbackOpen] = useState(false);
  const [autopilotStatus, setAutopilotStatus] = useState<AutopilotStatus | null>(null);
  const [workspaceAiSelection, setWorkspaceAiSelection] = useState<WorkspaceAiSelection | null>(null);
  const [dailyBriefOpen, setDailyBriefOpen] = useState(false);
  const [extensionsModalOpen, setExtensionsModalOpen] = useState(false);
  const [extensionsInitialTab, setExtensionsInitialTab] = useState<ExtensionsTab>("modules");
  const [conditionalModalOpen, setConditionalModalOpen] = useState(false);
  const [conditionalModalTicker, setConditionalModalTicker] = useState(DEFAULT_TICKER);
  const [conditionalOrdersRefreshKey, setConditionalOrdersRefreshKey] = useState(0);
  const [pluginOverlays, setPluginOverlays] = useState<PluginOverlay[]>([]);
  const [showPluginOverlays, setShowPluginOverlays] = useState(true);
  const [pluginOverlaysVersion, setPluginOverlaysVersion] = useState(0);

  const workspaceAiContext = useWorkspaceAiContext(
    unifiedJournalOpen
      ? "journal"
      : autopilotFallbackOpen
        ? "autopilot"
        : (workspaces.find((workspace) => workspace.id === activeWorkspaceId)?.view_type ?? "trading"),
    activeTicker,
    undefined,
    workspaceAiSelection,
  );

  // Stage 15A state — Bar Replay Simulator & Modular Preset Switcher
  const [replayOpen, setReplayOpen] = useState(false);
  const [replaySession, setReplaySession] = useState<ReplaySessionState | null>(null);
  const [replayReport, setReplayReport] = useState<ReplayFinishReport | null>(null);
  const [presetBusy, setPresetBusy] = useState(false);

  // Stage 9 state — Universe counts & wide-market active quote fallback
  const [universeCounts, setUniverseCounts] = useState<UniverseCounts | null>(null);
  const [selectedWideQuote, setSelectedWideQuote] = useState<Quote | null>(null);

  const wsRef = useRef<WebSocket | null>(null);
  const activeTickerRef = useRef(activeTicker);
  const timeframeRef = useRef(timeframe);
  const scannerFilterRef = useRef(scannerFilter);
  const paletteOpenRef = useRef(paletteOpen);
  const modalOpenRef = useRef(modalOpen);
  const modelHubOpenRef = useRef(modelHubOpen);
  const extensionsModalOpenRef = useRef(extensionsModalOpen);
  const conditionalModalOpenRef = useRef(conditionalModalOpen);
  const copilotInputRef = useRef<HTMLTextAreaElement | null>(null);
  const eventIdRef = useRef(1);
  const notificationSettingsRef = useRef<NotificationSettingsView | null>(null);

  activeTickerRef.current = activeTicker;
  timeframeRef.current = timeframe;
  scannerFilterRef.current = scannerFilter;
  paletteOpenRef.current = paletteOpen;
  modalOpenRef.current = modalOpen;
  modelHubOpenRef.current = modelHubOpen;
  extensionsModalOpenRef.current = extensionsModalOpen;
  conditionalModalOpenRef.current = conditionalModalOpen;
  notificationSettingsRef.current = notificationSettings;

  const [attachedAiWidgets, setAttachedAiWidgets] = useState<AttachedWidgetContext[]>([]);
  const [secondaryAiWidgets, setSecondaryAiWidgets] = useState<SecondaryWidgetContext[]>([]);
  const [globalDataEnabled, setGlobalDataEnabled] = useState(false);
  const [streamingSteps, setStreamingSteps] = useState<ReasoningStepEvent[]>([]);
  const [streamingText, setStreamingText] = useState("");
  const [streamingActiveSkill, setStreamingActiveSkill] = useState<string | null>(null);
  const streamAbortRef = useRef<AbortController | null>(null);
  const [traderRulesOpen, setTraderRulesOpen] = useState(false);
  const [researchDocsOpen, setResearchDocsOpen] = useState(false);
  const [attachedDocs, setAttachedDocs] = useState<ResearchDocView[]>([]);
  const [playbooksOpen, setPlaybooksOpen] = useState(false);
  const [playbooksList, setPlaybooksList] = useState<AiPlaybookView[]>([]);
  const [quantInvestigatorOpen, setQuantInvestigatorOpen] = useState(false);

  useEffect(() => {
    return () => {
      streamAbortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    const openQuant = () => setQuantInvestigatorOpen(true);
    window.addEventListener("tradecursor:open-quant-investigator", openQuant);
    return () => window.removeEventListener("tradecursor:open-quant-investigator", openQuant);
  }, []);

  const handleToggleAttachWidgetToAi = useCallback((ctx: AttachedWidgetContext) => {
    setAttachedAiWidgets((prev) => {
      const exists = prev.some((w) => w.instance_id === ctx.instance_id);
      if (exists) {
        return prev.filter((w) => w.instance_id !== ctx.instance_id);
      }
      return [...prev.slice(-5), ctx];
    });
    setCopilotOpen(true);
  }, []);

  const handleRunPlaybook = useCallback(
    async (slug: string) => {
      setCopilotLoading(true);
      setCopilotOpen(true);
      try {
        const res = await runPlaybook(slug, {
          active_ticker: activeTicker,
          timeframe,
          attached_widgets: attachedAiWidgets,
        });
        const nowIso = res.as_of_utc || new Date().toISOString();
        setCopilotMessages((prev) => [
          ...prev,
          {
            id: `pb-user-${Date.now().toString(36)}`,
            role: "user",
            content: `/${res.slug}`,
            mentions: [],
            tool_trace: [],
            order_diff: null,
            attachment_meta: null,
            provider: null,
            created_at: nowIso,
          },
          {
            id: `pb-asst-${Date.now().toString(36)}`,
            role: "assistant",
            content: res.markdown,
            mentions: [],
            tool_trace: [],
            order_diff: null,
            attachment_meta: null,
            artifacts: res.artifacts,
            citations: res.citations,
            pinnable_widget: res.pinnable_widget ?? null,
            provider: res.provider,
            created_at: nowIso,
          },
        ]);
      } finally {
        setCopilotLoading(false);
      }
    },
    [activeTicker, attachedAiWidgets, timeframe],
  );

  useEffect(() => {
    if (!copilotOpen && !playbooksOpen) return;
    const c = new AbortController();
    void fetchPlaybooks(c.signal)
      .then((list) => {
        if (!c.signal.aborted) setPlaybooksList(list);
      })
      .catch(() => undefined);
    return () => c.abort();
  }, [copilotOpen, playbooksOpen]);

  const pushEvent = useCallback((level: SessionEvent["level"], text: string) => {
    const id = eventIdRef.current++;
    setEvents((prev) => [{ id, ts: new Date().toISOString(), level, text }, ...prev].slice(0, 60));
  }, []);

  const refreshPortfolioAndBroker = useCallback(async () => {
    const [pRes, bRes, rRes] = await Promise.allSettled([
      fetchPortfolio(),
      fetchBrokerStatus(),
      fetchRiskStatus(),
    ]);
    if (pRes.status === "fulfilled") {
      setPortfolio(pRes.value);
    }
    if (bRes.status === "fulfilled") {
      setBrokerStatus(bRes.value);
      if (bRes.value.reconciliation_status) {
        setReconciliationStatus(bRes.value.reconciliation_status);
      }
    }
    if (rRes.status === "fulfilled") {
      setTradingHalted(rRes.value.trading_halted);
    }
  }, []);

  const refreshSessionStatus = useCallback(async () => {
    try {
      const next = await fetchSessionStatus();
      setSessionStatus(next);
    } catch {
      // Keep last known session status silently.
    }
  }, []);

  const scannerSeqRef = useRef(0);
  const refreshScanner = useCallback(async (filter?: "all" | "stock" | "futures") => {
    const activeFilter = filter ?? scannerFilterRef.current;
    const seq = ++scannerSeqRef.current;
    setScannerLoading(true);
    try {
      const rows = await fetchIntradayScanner(activeFilter);
      if (seq === scannerSeqRef.current && activeFilter === scannerFilterRef.current) {
        setScannerRows(rows);
      }
    } catch {
      // Keep previous rows or empty state silently.
    } finally {
      if (seq === scannerSeqRef.current) {
        setScannerLoading(false);
      }
    }
  }, []);

  const refreshTradingData = useCallback(async () => {
    const [pRes, diffsRes, tradesRes, rLimRes, ordersRes, sessRes] = await Promise.allSettled([
      fetchPortfolio(),
      fetchOrderDiffs({ limit: 50 }),
      fetchTrades(100),
      fetchRiskSettings(),
      fetchActiveOrders(),
      fetchSessionStatus(),
    ]);
    if (pRes.status === "fulfilled") {
      setPortfolio(pRes.value);
    }
    if (diffsRes.status === "fulfilled") {
      setOrderDiffs(diffsRes.value);
      setActiveOrderDiff((prev) => {
        if (!prev) return prev;
        return diffsRes.value.find((d) => d.id === prev.id) ?? prev;
      });
    }
    if (tradesRes.status === "fulfilled") {
      setTrades(tradesRes.value);
    }
    if (rLimRes.status === "fulfilled") {
      setRiskLimits(rLimRes.value);
      setTradingHalted(rLimRes.value.trading_halted);
    }
    if (ordersRes.status === "fulfilled") {
      setActiveOrders(ordersRes.value);
    }
    if (sessRes.status === "fulfilled") {
      setSessionStatus(sessRes.value);
    }
  }, []);

  // Initial REST bootstrap (single /api/v1/bootstrap request with legacy fan-out fallback)
  useEffect(() => {
    let cancelled = false;
    async function bootstrapLegacy() {
      const [
        hRes,
        hwRes,
        bRes,
        pRes,
        tRes,
        rRes,
        rlRes,
        diffsRes,
        tradesRes,
        histRes,
        mhRes,
        regRes,
        ordersRes,
        sessRes,
        feedRes,
        modRes,
        wsRes,
      ] = await Promise.allSettled([
        fetchHealth(),
        fetchHardware(),
        fetchBrokerStatus(),
        fetchPortfolio(),
        fetchTickers(),
        fetchRiskStatus(),
        fetchRiskSettings(),
        fetchOrderDiffs({ limit: 50 }),
        fetchTrades(100),
        fetchCopilotHistory(100),
        fetchModelHubStatus(),
        fetchMlRegimes(),
        fetchActiveOrders(),
        fetchSessionStatus(),
        fetchFeedStatus(),
        fetchModulesStatus(),
        fetchWorkspaces(),
      ]);

      if (cancelled) {
        return;
      }

      if (hRes.status === "fulfilled") {
        setHealth(hRes.value);
        setTradingHalted(hRes.value.trading_halted);
        setBackendError(null);
        const stats = hRes.value.market_stats;
        const latest =
          stats?.latest_ts ?? stats?.latest_ts_1h ?? stats?.latest_ts_1d ?? null;
        if (typeof latest === "string" && latest) {
          setLastBarTs(latest);
        }
      } else {
        setBackendError("Локальный сервис FastAPI недоступен. Проверьте порт 8765.");
      }

      if (hwRes.status === "fulfilled") {
        setHardware(hwRes.value.hardware);
        setMlStatus(hwRes.value.ml);
      }
      if (bRes.status === "fulfilled") {
        setBrokerStatus(bRes.value);
      if (bRes.value.reconciliation_status) {
        setReconciliationStatus(bRes.value.reconciliation_status);
      }
      }
      if (pRes.status === "fulfilled") {
        setPortfolio(pRes.value);
      }
      if (tRes.status === "fulfilled") {
        setQuotes(tRes.value);
      }
      if (rRes.status === "fulfilled") {
        setTradingHalted(rRes.value.trading_halted);
      }
      if (rlRes.status === "fulfilled") {
        setRiskLimits(rlRes.value);
      }
      if (diffsRes.status === "fulfilled") {
        setOrderDiffs(diffsRes.value);
      }
      if (tradesRes.status === "fulfilled") {
        setTrades(tradesRes.value);
      }
      if (histRes.status === "fulfilled") {
        setCopilotMessages(histRes.value);
      }
      if (mhRes.status === "fulfilled") {
        setModelHubStatus(mhRes.value);
      }
      if (regRes.status === "fulfilled") {
        const nextMap: Record<string, MarketRegimeView> = {};
        for (const item of regRes.value) {
          nextMap[item.ticker] = item;
        }
        setRegimesMap(nextMap);
      }
      if (ordersRes.status === "fulfilled") {
        setActiveOrders(ordersRes.value);
      }
      if (sessRes.status === "fulfilled") {
        setSessionStatus(sessRes.value);
        setSessionIsOpen(sessRes.value.is_open);
      }
      if (feedRes.status === "fulfilled") {
        setFeedStatus(feedRes.value.feed_status);
        setSimulatorEnabled(feedRes.value.simulator_enabled);
        setSessionIsOpen(feedRes.value.is_open);
      }
      if (modRes.status === "fulfilled" && modRes.value) {
        setModulesStatus(modRes.value);
      }
      if (
        wsRes.status === "fulfilled" &&
        Array.isArray(wsRes.value?.workspaces) &&
        wsRes.value.workspaces.length > 0
      ) {
        setWorkspaces(wsRes.value.workspaces);
      }
      pushEvent("ok", "Терминал инициализирован");
    }

    async function bootstrap() {
      try {
        const data = await fetchBootstrap();
        if (cancelled) {
          return;
        }

        if (data.health) {
          setHealth(data.health);
          setTradingHalted(data.health.trading_halted);
          setBackendError(null);
          const stats = data.health.market_stats;
          const latest =
            stats?.latest_ts ?? stats?.latest_ts_1h ?? stats?.latest_ts_1d ?? null;
          if (typeof latest === "string" && latest) {
            setLastBarTs(latest);
          }
        }
        if (data.hardware) {
          setHardware(data.hardware.hardware);
          setMlStatus(data.hardware.ml_status);
        }
        if (data.broker_status) {
          setBrokerStatus(data.broker_status);
        }
        if (data.portfolio) {
          setPortfolio(data.portfolio);
        }
        if (data.tickers_summary?.watchlist) {
          setQuotes(data.tickers_summary.watchlist);
        }
        if (data.tickers_summary?.universe_counts) {
          setUniverseCounts(data.tickers_summary.universe_counts);
        }
        if (data.risk_status && typeof data.risk_status.trading_halted === "boolean") {
          setTradingHalted(data.risk_status.trading_halted);
        }
        if (data.risk_limits) {
          setRiskLimits(data.risk_limits);
        }
        if (Array.isArray(data.order_diffs)) {
          setOrderDiffs(data.order_diffs);
        }
        if (Array.isArray(data.trades)) {
          setTrades(data.trades);
        }
        if (Array.isArray(data.copilot_history)) {
          setCopilotMessages(data.copilot_history);
        }
        if (data.models_status) {
          setModelHubStatus(data.models_status);
        }
        if (Array.isArray(data.ml_regimes)) {
          const nextMap: Record<string, MarketRegimeView> = {};
          for (const item of data.ml_regimes) {
            nextMap[item.ticker] = item;
          }
          setRegimesMap(nextMap);
        }
        if (Array.isArray(data.active_orders)) {
          setActiveOrders(data.active_orders);
        }
        if (data.session_status) {
          setSessionStatus(data.session_status);
          setSessionIsOpen(data.session_status.is_open);
        }
        if (data.feed_status) {
          setFeedStatus(data.feed_status.feed_status);
          setSimulatorEnabled(data.feed_status.simulator_enabled);
          setSessionIsOpen(data.feed_status.is_open);
        }
        if (data.modules_status) {
          setModulesStatus(data.modules_status);
        }
        if (
          Array.isArray(data.workspaces?.workspaces) &&
          data.workspaces.workspaces.length > 0
        ) {
          setWorkspaces(data.workspaces.workspaces);
        }
        pushEvent("ok", "Терминал инициализирован");
      } catch {
        if (!cancelled) {
          await bootstrapLegacy();
        }
      }
    }

    void bootstrap();
    return () => {
      cancelled = true;
    };
  }, [pushEvent, bootstrapNonce]);

  // Refresh intraday scanner on filter change and every 60s (paused while tab is hidden)
  useEffect(() => {
    void refreshScanner(scannerFilter);
    const timer = window.setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      void refreshScanner(scannerFilter);
    }, 60_000);
    return () => window.clearInterval(timer);
  }, [scannerFilter, refreshScanner]);

  // Refresh session guard status every 30s (paused while tab is hidden)
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      void refreshSessionStatus();
    }, 30_000);
    return () => window.clearInterval(timer);
  }, [refreshSessionStatus]);

  // Clear stale microstructure when ticker changes
  useEffect(() => {
    setMicrostructure(null);
  }, [activeTicker]);

  // Load news chart markers when ticker changes or news feed refreshes
  useEffect(() => {
    let cancelled = false;
    fetchNewsChartMarkers(activeTicker)
      .then((res) => {
        if (!cancelled) {
          setNewsMarkers(Array.isArray(res.markers) ? res.markers : []);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setNewsMarkers([]);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [activeTicker, newsVersion]);

  // Load intraday overlays (VWAP/±1σ/ORH/ORL/RVOL) on 1m/5m/15m, clear on 1h/1d
  useEffect(() => {
    const isIntraday = timeframe === "1m" || timeframe === "5m" || timeframe === "15m";
    if (!isIntraday) {
      setOverlays(null);
      return;
    }
    let cancelled = false;
    fetchIntradayOverlays(activeTicker, timeframe)
      .then((res) => {
        if (!cancelled) {
          setOverlays(res);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setOverlays(null);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [activeTicker, timeframe]);

  // Load candles, fallback orderbook & live tape when ticker/timeframe changes
  useEffect(() => {
    const controller = new AbortController();
    let cancelled = false;
    setCandlesLoading(true);
    setCandlesError(null);
    // Clear foreign-ticker orderbook/tape immediately so mismatched prices never flash.
    const targetUpper = activeTicker.toUpperCase();
    setOrderbook((prev) => (prev && prev.ticker.toUpperCase() === targetUpper ? prev : null));
    setTape([]);

    Promise.allSettled([
      fetchCandles(activeTicker, timeframe, 500, controller.signal),
      fetchOrderbook(activeTicker, 10, controller.signal),
      fetchMarketTape(activeTicker, 30, controller.signal),
    ]).then(([cRes, obRes, tapeRes]) => {
      if (cancelled || controller.signal.aborted) {
        return;
      }
      if (cRes.status === "fulfilled") {
        setCandles(cRes.value);
      } else {
        setCandles([]);
        setCandlesError(
          cRes.reason instanceof Error ? cRes.reason.message : "Не удалось загрузить свечи",
        );
      }
      if (obRes.status === "fulfilled" && obRes.value.ticker.toUpperCase() === targetUpper) {
        setOrderbook(obRes.value);
      }
      if (tapeRes.status === "fulfilled") {
        setTape(tapeRes.value);
      }
      setCandlesLoading(false);
    });

    // Notify live WebSocket subscription
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ action: "subscribe", ticker: activeTicker }));
    }

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [activeTicker, timeframe]);

  // WebSocket /ws/market with clean auto-reconnect (bounded exponential backoff)
  useEffect(() => {
    let disposed = false;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let pingTimer: ReturnType<typeof setInterval> | null = null;
    let reconnectAttempt = 0;

    const clearPing = () => {
      if (pingTimer) {
        clearInterval(pingTimer);
        pingTimer = null;
      }
    };

    const connect = async () => {
      if (disposed) {
        return;
      }
      const url = await buildMarketWsUrl(activeTickerRef.current);
      if (disposed) {
        return;
      }
      const ws = new WebSocket(url);
      wsRef.current = ws;

      ws.onopen = () => {
        if (disposed) {
          ws.close();
          return;
        }
        reconnectAttempt = 0;
        setWsConnected(true);
        setBackendError(null);
        ws.send(JSON.stringify({ action: "subscribe", ticker: activeTickerRef.current }));
        const sendPing = () => {
          if (ws.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ action: "ping", client_ts_ms: Date.now() }));
          }
        };
        sendPing();
        clearPing();
        pingTimer = setInterval(sendPing, 10_000);
        pushEvent("ok", `WebSocket подключён (${activeTickerRef.current})`);
      };

      ws.onmessage = (event) => {
        if (disposed) {
          return;
        }
        try {
          const msg = JSON.parse(String(event.data)) as WsMessage;
          if (msg.type === "error") {
            return;
          }
          if (msg.type === "pong") {
            if (typeof msg.client_ts_ms === "number") {
              const rtt = Math.max(0, Date.now() - msg.client_ts_ms);
              setWsPingMs(rtt);
              if (typeof msg.server_ts_ms === "number") {
                const midpoint = msg.client_ts_ms + rtt / 2;
                setClockDriftMs(Math.round(msg.server_ts_ms - midpoint));
              }
            }
            return;
          }
          if (msg.type === "notification_event") {
            const inb = msg.data;
            if (inb && inb.notif_id && !inboxIdsRef.current.has(inb.notif_id)) {
              inboxIdsRef.current.add(inb.notif_id);
              if (inboxIdsRef.current.size > 500) {
                const first = inboxIdsRef.current.values().next().value;
                if (first) inboxIdsRef.current.delete(first);
              }
              setInboxItems((prev) => [inb, ...prev.filter((x) => x.notif_id !== inb.notif_id)].slice(0, 200));
              if (!inb.is_read) {
                setInboxUnreadCount((c) => c + 1);
                setInboxUnreadByCategory((prev) => ({
                  ...prev,
                  [inb.category]: (prev[inb.category] ?? 0) + 1,
                }));
              }
              const dndOn = Boolean(inboxPrefsRef.current?.dnd_enabled);
              const settings = notificationSettingsRef.current;
              if (!dndOn && !inb.suppress_toast) {
                if (settings && shouldPlayNotificationSound(settings)) {
                  const sev = inb.priority === "P0" ? "CRITICAL" : inb.priority === "P1" ? "WARN" : "INFO";
                  playNotificationSound(sev);
                }
                if (settings && shouldShowNativeToast(settings, true)) {
                  void showNativeToast(inb.title, inb.body);
                }
              }
            }
            return;
          }
          if (msg.type === "notification") {
            const item = msg.notification;
            if (!notificationIdsRef.current.has(item.id)) {
              notificationIdsRef.current.add(item.id);
              setNotifications((prev) => mergeNotifications(prev, [item]));
              const settings = notificationSettingsRef.current;
              if (settings && shouldPlayNotificationSound(settings)) playNotificationSound(item.severity);
              if (settings && shouldShowNativeToast(settings, true)) void showNativeToast(item.title, item.message);
            }
            return;
          }
          if (msg.type === "transaction_event") {
            const tx = msg.data;
            if (tx && tx.tx_id) {
              setLiveTransactionEvents((prev) => {
                const idx = prev.findIndex((row) => row.tx_id === tx.tx_id);
                if (idx >= 0) {
                  const next = [...prev];
                  next[idx] = tx;
                  return next;
                }
                return [tx, ...prev].slice(0, 200);
              });
              window.dispatchEvent(new CustomEvent("tradecursor:transaction-event", { detail: tx }));
            }
            return;
          }
          if (typeof msg.quote_age_sec === "number") {
            setQuoteAgeSec(msg.quote_age_sec);
          }
          if (typeof msg.is_stale === "boolean") {
            setIsFeedStale(msg.is_stale);
          }
          if (msg.quotes && Array.isArray(msg.quotes)) {
            setQuotes(msg.quotes);
          }
          if (
            msg.orderbook &&
            (!msg.ticker || msg.ticker.toUpperCase() === activeTickerRef.current.toUpperCase()) &&
            msg.orderbook.ticker.toUpperCase() === activeTickerRef.current.toUpperCase()
          ) {
            setOrderbook(msg.orderbook);
          }
          if (
            msg.tape &&
            Array.isArray(msg.tape) &&
            msg.ticker &&
            msg.ticker.toUpperCase() === activeTickerRef.current.toUpperCase()
          ) {
            setTape(msg.tape);
          }
          if (
            msg.microstructure &&
            (!msg.ticker || msg.ticker.toUpperCase() === activeTickerRef.current.toUpperCase()) &&
            (!msg.microstructure.ticker ||
              msg.microstructure.ticker.toUpperCase() === activeTickerRef.current.toUpperCase())
          ) {
            setMicrostructure(msg.microstructure);
          }
          if (msg.portfolio_summary) {
            setPortfolio(msg.portfolio_summary);
            setBrokerError(null);
          } else if (typeof msg.broker_error === "string" && msg.broker_error.trim()) {
            setBrokerError(msg.broker_error);
          }
          if (typeof msg.trading_halted === "boolean") {
            setTradingHalted(msg.trading_halted);
          }
          if (typeof msg.feed_status === "string") {
            setFeedStatus(msg.feed_status);
          }
          if (typeof msg.simulator_enabled === "boolean") {
            setSimulatorEnabled(msg.simulator_enabled);
          }
          if (typeof msg.session_is_open === "boolean") {
            setSessionIsOpen(msg.session_is_open);
          }
          if (msg.reconciliation_status) {
            setReconciliationStatus(msg.reconciliation_status);
          }
          if (Array.isArray(msg.news_shock_events) && msg.news_shock_events.length > 0) {
            const incomingShocks = msg.news_shock_events;
            setNewsShocks((prev) => {
              const seen = new Set(prev.map((item) => item.id));
              const fresh = incomingShocks.filter((item) => !seen.has(item.id));
              return fresh.length > 0 ? [...fresh, ...prev].slice(0, 5) : prev;
            });
          }
          if (Array.isArray(msg.bot_signals) && msg.bot_signals.length > 0) {
            setBotSignals((prev) => {
              const seen = new Set(prev.map((item) => item.id));
              const fresh = msg.bot_signals!.filter((item) => !seen.has(item.id));
              return fresh.length > 0 ? [...fresh.reverse(), ...prev].slice(0, 50) : prev;
            });
          }
          if (Array.isArray(msg.alert_events) && msg.alert_events.length > 0) {
            const incoming = msg.alert_events;
            setAlertEvents((prev) => {
              const seen = new Set(prev.map((item) => item.id));
              const fresh = incoming.filter((item) => !seen.has(item.id));
              if (fresh.length > 0) {
                setAlertToasts((tPrev) => [...fresh, ...tPrev].slice(0, 4));
                for (const ev of fresh) {
                  pushEvent("warn", ev.message);
                }
                if (alertSoundEnabledRef.current) {
                  playAlertChime();
                }
                return [...fresh, ...prev].slice(0, 100);
              }
              return prev;
            });
            void refreshAlertsDataRef.current();
          }
          const updates: OrderUpdateEvent[] = [];
          if (msg.order_update) {
            updates.push(msg.order_update);
          }
          if (Array.isArray(msg.order_updates)) {
            updates.push(...msg.order_updates);
          }
          if (updates.length > 0) {
            for (const upd of updates) {
              const sideLabel = upd.side === "buy" ? "Покупка" : "Продажа";
              const level: SessionEvent["level"] =
                upd.event === "FILLED"
                  ? "ok"
                  : upd.event === "CANCELLED"
                    ? "warn"
                    : "info";
              const text =
                upd.event === "FILLED"
                  ? `LIMIT исполнена: ${sideLabel} ${upd.ticker} · ${upd.lots} лот. @ ${upd.price}`
                  : upd.event === "CANCELLED"
                    ? `LIMIT отменена: ${sideLabel} ${upd.ticker} · ${upd.lots} лот.`
                    : `LIMIT выставлена: ${sideLabel} ${upd.ticker} · ${upd.lots} лот. @ ${upd.price}`;
              pushEvent(level, upd.message ? `${text} (${upd.message})` : text);
            }
            void refreshTradingData();
          }
        } catch {
          // Ignore malformed frame safely.
        }
      };

      ws.onclose = () => {
        clearPing();
        if (wsRef.current === ws) {
          wsRef.current = null;
        }
        setWsConnected(false);
        if (!disposed) {
          const delayMs = Math.min(30_000, 1000 * 2 ** Math.min(reconnectAttempt, 5));
          reconnectAttempt += 1;
          reconnectTimer = setTimeout(() => {
            void connect();
          }, delayMs);
        }
      };

      ws.onerror = () => {
        setWsConnected(false);
      };
    };

    void connect();

    return () => {
      disposed = true;
      clearPing();
      if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      wsRef.current?.close();
      wsRef.current = null;
    };
  }, [pushEvent, refreshTradingData, wsReconnectNonce]);

  // Global Command Palette (Ctrl+P), Copilot (Ctrl+K), and trader hotkeys
  useEffect(() => {
    const isEditableTarget = (target: EventTarget | null): boolean => {
      if (!(target instanceof HTMLElement)) {
        return false;
      }
      const tag = target.tagName.toLowerCase();
      return (
        tag === "input" ||
        tag === "textarea" ||
        tag === "select" ||
        target.isContentEditable ||
        Boolean(target.closest("[contenteditable='true']"))
      );
    };

    const onKeyDown = (e: KeyboardEvent) => {
      const keyLower = e.key.toLowerCase();

      if ((e.ctrlKey || e.metaKey) && (keyLower === "p" || keyLower === "k")) {
        if (keyLower === "k" && isEditableTarget(e.target)) {
          return;
        }
        e.preventDefault();
        setPaletteOpen((prev) => !prev);
        return;
      }

      if (e.key === "Escape") {
        if (paletteOpenRef.current) {
          e.preventDefault();
          setPaletteOpen(false);
        }
        return;
      }

      if (
        e.ctrlKey ||
        e.metaKey ||
        e.altKey ||
        paletteOpenRef.current ||
        modalOpenRef.current ||
        modelHubOpenRef.current ||
        extensionsModalOpenRef.current ||
        conditionalModalOpenRef.current ||
        isEditableTarget(e.target)
      ) {
        return;
      }

      if (e.key === "1") {
        e.preventDefault();
        setTimeframe("1m");
      } else if (e.key === "2") {
        e.preventDefault();
        setTimeframe("5m");
      } else if (e.key === "3") {
        e.preventDefault();
        setTimeframe("15m");
      } else if (e.key === "4") {
        e.preventDefault();
        setTimeframe("1h");
      } else if (e.key === "5") {
        e.preventDefault();
        setTimeframe("1d");
      } else if (keyLower === "v" || keyLower === "м") {
        e.preventDefault();
        setShowVwap((prev) => !prev);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const handleToggleKillSwitch = useCallback(async () => {
    setKillSwitchBusy(true);
    const nextState = !tradingHalted;
    try {
      const res = await setKillSwitch(
        nextState,
        nextState ? "Активация оператором в терминале" : "Снятие стопа оператором",
      );
      setTradingHalted(res.trading_halted);
      pushEvent(
        res.trading_halted ? "warn" : "ok",
        res.trading_halted
          ? `Kill Switch активирован${res.notice ? ` · ${res.notice}` : ""}`
          : "Kill Switch снят — торговля разрешена",
      );
      await refreshPortfolioAndBroker();
    } catch (err) {
      pushEvent(
        "warn",
        err instanceof Error ? err.message : "Ошибка переключения Kill Switch",
      );
    } finally {
      setKillSwitchBusy(false);
    }
  }, [tradingHalted, pushEvent, refreshPortfolioAndBroker]);

  const handleResetPaper = useCallback(async () => {
    setResetBusy(true);
    try {
      const next = await resetPaperAccount();
      setPortfolio(next);
      pushEvent("ok", "Paper-счёт сброшен до 1 000 000 ₽");
    } catch (err) {
      pushEvent("warn", err instanceof Error ? err.message : "Ошибка сброса Paper-счёта");
    } finally {
      setResetBusy(false);
    }
  }, [pushEvent]);

  const loadInbox = useCallback(
    async (
      cat: InboxCategory | "all" = inboxCategory,
      onlyMine: boolean = inboxOnlyMyTickers,
      signal?: AbortSignal,
    ) => {
      setInboxLoading(true);
      try {
        const res = await fetchNotificationInbox(
          { category: cat, only_my_tickers: onlyMine, limit: 100 },
          signal,
        );
        if (signal?.aborted) return;
        for (const it of res.items) inboxIdsRef.current.add(it.notif_id);
        setInboxItems(res.items);
        setInboxUnreadCount(res.unread_count);
        setInboxUnreadByCategory(res.unread_by_category);
        setInboxError(null);
      } catch (err) {
        if (signal?.aborted) return;
        if (err instanceof DOMException && err.name === "AbortError") return;
        setInboxError(err instanceof Error ? err.message : "Не удалось загрузить уведомления");
      } finally {
        if (!signal?.aborted) setInboxLoading(false);
      }
    },
    [inboxCategory, inboxOnlyMyTickers],
  );

  useEffect(() => {
    const controller = new AbortController();
    void Promise.all([
      fetchNotifications({ limit: 100 }, controller.signal),
      fetchNotificationSettings(controller.signal),
      fetchHotkeys(controller.signal),
      fetchNotificationPreferences(controller.signal),
    ]).then(([history, settings, hotkeys, prefs]) => {
      if (controller.signal.aborted) return;
      for (const item of history) notificationIdsRef.current.add(item.id);
      setNotifications(history);
      setNotificationSettings(settings);
      setHotkeyBindings(hotkeys.bindings);
      setInboxPrefs(prefs);
    }).catch(() => undefined);
    void loadInbox("all", false, controller.signal);
    return () => controller.abort();
  }, [loadInbox]);

  useEffect(() => {
    if (!notifDrawerOpen) return;
    const controller = new AbortController();
    void loadInbox(inboxCategory, inboxOnlyMyTickers, controller.signal);
    return () => controller.abort();
  }, [notifDrawerOpen, inboxCategory, inboxOnlyMyTickers, loadInbox]);

  const handleMarkAllInboxRead = useCallback(() => {
    void markInboxRead({ mark_all: true })
      .then((res) => {
        setInboxUnreadCount(res.unread_count);
        setInboxUnreadByCategory(res.unread_by_category);
        setInboxItems((prev) => prev.map((it) => ({ ...it, is_read: true })));
      })
      .catch(() => undefined);
  }, []);

  const handleToggleInboxDnd = useCallback(() => {
    const next = !inboxPrefs?.dnd_enabled;
    void updateNotificationPreferences({ dnd_enabled: next })
      .then((updated) => setInboxPrefs(updated))
      .catch(() => undefined);
  }, [inboxPrefs?.dnd_enabled]);

  const handleUpdateInboxCatPref = useCallback(
    (
      category: InboxCategory,
      patch: { in_app?: boolean; toast?: boolean; telegram?: boolean; min_priority?: InboxPriority },
    ) => {
      void updateNotificationPreferences({ categories: { [category]: patch } })
        .then((updated) => setInboxPrefs(updated))
        .catch(() => undefined);
    },
    [],
  );

  const handleSelectInboxItem = useCallback(
    (item: NotificationInboxItem) => {
      if (!item.is_read) {
        void markInboxRead({ ids: [item.notif_id] })
          .then((res) => {
            setInboxUnreadCount(res.unread_count);
            setInboxUnreadByCategory(res.unread_by_category);
            setInboxItems((prev) =>
              prev.map((row) => (row.notif_id === item.notif_id ? { ...row, is_read: true } : row)),
            );
          })
          .catch(() => undefined);
      }
      const target = item.action_target || {};
      if (target.ticker) {
        handleSelectTickerSynced(target.ticker);
      }
      if (target.workspace_tab) {
        const ws = workspaces.find((w) => w.id === target.workspace_tab);
        if (ws) setActiveWorkspaceId(ws.id);
      }
      if (target.widget_type) {
        window.dispatchEvent(
          new CustomEvent("tradecursor:focus-widget", {
            detail: { widgetType: target.widget_type, ticker: target.ticker ?? activeTicker },
          }),
        );
      }
      setNotifDrawerOpen(false);
    },
    [activeTicker, handleSelectTickerSynced, workspaces],
  );

  const handleConnectBroker = useCallback(
    async (token: string, preferredMode: BrokerMode): Promise<BrokerConnectionInfo> => {
      const info = await connectBroker({ token, preferred_mode: preferredMode });
      await refreshPortfolioAndBroker();
      pushEvent(
        "ok",
        `Брокер подключён: ${info.mode} (${info.token_masked ?? "DPAPI"})`,
      );
      return info;
    },
    [pushEvent, refreshPortfolioAndBroker],
  );

  const handleSwitchMode = useCallback(
    async (mode: BrokerMode, options?: { confirm_phrase?: string }) => {
      const status = await switchBrokerMode(mode, options);
      setBrokerStatus(status);
      if (status.reconciliation_status) {
        setReconciliationStatus(status.reconciliation_status);
      }
      await refreshPortfolioAndBroker();
      pushEvent("info", `Режим брокера переключён: ${status.mode}`);
    },
    [pushEvent, refreshPortfolioAndBroker],
  );

  const handleReconcile = useCallback(async () => {
    setReconcileBusy(true);
    try {
      const report = await triggerReconciliation();
      setReconciliationStatus(report);
      if (report.status === "OK") {
        pushEvent("ok", "Сверка с брокером: расхождений не обнаружено");
      } else if (report.status === "DRIFT_DETECTED") {
        pushEvent(
          "warn",
          `Сверка с брокером: обнаружено расхождений (${report.discrepancies_count})`,
        );
      } else {
        pushEvent("warn", `Ошибка сверки: ${report.error_message ?? "неизвестная ошибка"}`);
      }
      await refreshPortfolioAndBroker();
    } catch (err) {
      pushEvent("warn", err instanceof Error ? err.message : "Не удалось выполнить сверку");
    } finally {
      setReconcileBusy(false);
    }
  }, [pushEvent, refreshPortfolioAndBroker]);

  const patchOrderDiffInState = useCallback((updated: OrderDiffView) => {
    setOrderDiffs((prev) => {
      const exists = prev.some((d) => d.id === updated.id);
      return exists ? prev.map((d) => (d.id === updated.id ? updated : d)) : [updated, ...prev];
    });
    setCopilotMessages((prev) =>
      prev.map((m) => (m.order_diff?.id === updated.id ? { ...m, order_diff: updated } : m)),
    );
    setActiveOrderDiff((prev) => (prev?.id === updated.id ? updated : prev));
  }, []);

  const handleShowDiffOnChart = useCallback(
    (diff: OrderDiffView) => {
      handleSelectTickerSynced(diff.ticker);
      setActiveOrderDiff(diff);
      pushEvent("info", `Уровни Order Diff показаны на графике ${diff.ticker}`);
    },
    [handleSelectTickerSynced, pushEvent],
  );

  const handleApproveOrderDiff = useCallback(
    async (diffId: string) => {
      setDiffBusyId(diffId);
      try {
        const executed = await approveOrderDiff(diffId);
        patchOrderDiffInState(executed);
        setActiveOrderDiff((prev) => (prev?.id === diffId ? null : prev));
        await refreshTradingData();
        const isLimitPlaced =
          executed.order_type === "LIMIT" && executed.execution?.status === "ACTIVE";
        pushEvent(
          isLimitPlaced ? "info" : "ok",
          isLimitPlaced
            ? `LIMIT заявка выставлена: ${executed.side === "buy" ? "Покупка" : "Продажа"} ${executed.ticker} · ${executed.lots} лот.`
            : `Заявка исполнена: ${executed.side === "buy" ? "Покупка" : "Продажа"} ${executed.ticker} · ${executed.lots} лот.`,
        );
      } catch (err) {
        if (err instanceof ApiError && err.data && typeof err.data === "object") {
          const maybeDiff = (err.data as { diff?: OrderDiffView }).diff;
          if (maybeDiff && typeof maybeDiff.id === "string") {
            patchOrderDiffInState(maybeDiff);
          }
        }
        pushEvent(
          "warn",
          err instanceof Error ? err.message : "Исполнение заявки заблокировано RiskEngine",
        );
        await refreshTradingData();
      } finally {
        setDiffBusyId(null);
      }
    },
    [patchOrderDiffInState, pushEvent, refreshTradingData],
  );

  const handleRejectOrderDiff = useCallback(
    async (diffId: string) => {
      setDiffBusyId(diffId);
      try {
        const rejected = await rejectOrderDiff(diffId, "Отклонено пользователем");
        patchOrderDiffInState(rejected);
        setActiveOrderDiff((prev) => (prev?.id === diffId ? null : prev));
        pushEvent("info", `Черновик Order Diff отклонён (${rejected.ticker})`);
      } catch (err) {
        pushEvent(
          "warn",
          err instanceof Error ? err.message : "Не удалось отклонить Order Diff",
        );
      } finally {
        setDiffBusyId(null);
      }
    },
    [patchOrderDiffInState, pushEvent],
  );

  const riskSaveAbortRef = useRef<AbortController | null>(null);
  const riskSaveSeqRef = useRef(0);
  const diagnosticsAbortRef = useRef<AbortController | null>(null);
  const pocketStageAbortRef = useRef<AbortController | null>(null);
  const cancelFilteredAbortRef = useRef<AbortController | null>(null);
  useEffect(
    () => () => {
      riskSaveAbortRef.current?.abort();
      diagnosticsAbortRef.current?.abort();
      pocketStageAbortRef.current?.abort();
      cancelFilteredAbortRef.current?.abort();
    },
    [],
  );

  const handleSaveRiskLimits = useCallback(
    async (payload: RiskLimitsUpdatePayload) => {
      riskSaveAbortRef.current?.abort();
      const controller = new AbortController();
      riskSaveAbortRef.current = controller;
      const seq = ++riskSaveSeqRef.current;
      const updated = await updateRiskSettings(payload, controller.signal);
      if (controller.signal.aborted || seq !== riskSaveSeqRef.current) return;
      setRiskLimits(updated);
      if (updated.antitilt_enabled !== undefined) {
        setSessionStatus((prev) =>
          prev ? { ...prev, antitilt_enabled: updated.antitilt_enabled } : prev,
        );
        void refreshSessionStatus();
      }
      pushEvent("ok", "Лимиты RiskEngine сохранены");
    },
    [pushEvent, refreshSessionStatus],
  );

  const handleCaptureChart = useCallback(
    (dataBase64: string, meta: AttachmentMeta) => {
      setCopilotOpen(true);
      setPendingAttachment({
        base64: dataBase64,
        mimeType: meta.mime_type || "image/png",
        meta,
      });
      requestAnimationFrame(() => copilotInputRef.current?.focus());
      pushEvent("info", `Снимок графика ${meta.ticker ?? activeTicker} прикреплён к Copilot`);
    },
    [activeTicker, pushEvent],
  );

  // Clear selection & zone analysis when ticker or timeframe changes
  useEffect(() => {
    setChartSelection(null);
    setZoneAnalysisState(null);
  }, [activeTicker, timeframe]);

  const activeUserLevels = useMemo(
    () => userLevelsByTicker[activeTicker] ?? [],
    [userLevelsByTicker, activeTicker],
  );

  const activeAiAnnotations = useMemo(
    () => (aiAnnotationsState?.ticker === activeTicker ? aiAnnotationsState.items : []),
    [aiAnnotationsState, activeTicker],
  );

  const activeBacktestTrades = useMemo(
    () => (backtestOverlay?.ticker === activeTicker ? backtestOverlay.trades : null),
    [backtestOverlay, activeTicker],
  );

  const chartContext = useMemo<ChartContext>(
    () => ({
      ticker: activeTicker,
      timeframe,
      selection: chartSelection,
      user_levels: activeUserLevels,
    }),
    [activeTicker, timeframe, chartSelection, activeUserLevels],
  );

  const handleChangeUserLevels = useCallback(
    (levels: UserChartLevel[]) => {
      setUserLevelsByTicker((prev) => ({ ...prev, [activeTicker]: levels }));
    },
    [activeTicker],
  );

  const handleShowAnnotations = useCallback(
    (annotations: ChartAnnotation[]) => {
      setAiAnnotationsState({ ticker: activeTicker, items: annotations });
      pushEvent("info", `На график ${activeTicker} добавлены слои ИИ (${annotations.length})`);
    },
    [activeTicker, pushEvent],
  );

  const handleShowBacktestTrades = useCallback(
    (tradesList: BacktestTrade[] | null, ticker: string) => {
      if (!tradesList || tradesList.length === 0) {
        setBacktestOverlay(null);
        return;
      }
      handleSelectTickerSynced(ticker);
      setBacktestOverlay({ ticker, trades: tradesList });
      pushEvent("info", `На график ${ticker} наложены сделки бэктеста (${tradesList.length})`);
    },
    [handleSelectTickerSynced, pushEvent],
  );

  const handleToggleSimulator = useCallback(
    async (enabled: boolean) => {
      try {
        const res = await toggleMarketSimulator(enabled);
        setFeedStatus(res.feed_status);
        setSimulatorEnabled(res.simulator_enabled);
        setSessionIsOpen(res.is_open);
        pushEvent(
          res.simulator_enabled ? "warn" : "info",
          res.simulator_enabled
            ? "Симулятор микро-тиков включён (тренировочный поток)"
            : "Симулятор выключен — котировки и стакан на паузе",
        );
      } catch (err) {
        pushEvent(
          "warn",
          err instanceof Error ? err.message : "Не удалось переключить симулятор",
        );
      }
    },
    [pushEvent],
  );

  const handleOrderbookPriceClick = useCallback(
    async (side: "BID" | "ASK", price: string, lots = 1) => {
      const safeLots = Math.max(1, Math.floor(lots));
      try {
        const created = await createOrderDiff({
          ticker: activeTicker,
          side: side === "BID" ? "buy" : "sell",
          order_type: "LIMIT",
          limit_price: price,
          lots: safeLots,
          source: "quik_execution_pro",
          reason: `Привод по стакану: ${side} ${safeLots} л. @ ${price}`,
        });
        setOrderDiffs((prev) => [created, ...prev.filter((d) => d.id !== created.id)]);
        setActiveOrderDiff(created);
        setCopilotOpen(true);
        pushEvent(
          "info",
          `Привод по стакану: черновик LIMIT ${created.ticker} · ${safeLots} л. по ${formatPrice(price)}`,
        );
      } catch (err) {
        pushEvent(
          "warn",
          err instanceof Error ? err.message : "Не удалось создать черновик LIMIT по стакану",
        );
      }
    },
    [activeTicker, pushEvent],
  );

  const handleSendCopilotMessage = useCallback(
    async (text: string, mentions: string[], selectionOverride?: ChartSelection) => {
      streamAbortRef.current?.abort();
      const controller = new AbortController();
      streamAbortRef.current = controller;
      setCopilotLoading(true);
      setStreamingSteps([]);
      setStreamingText("");
      setStreamingActiveSkill(null);
      try {
        const effectiveContext: ChartContext = selectionOverride
          ? {
              ...chartContext,
              selection: selectionOverride,
            }
          : chartContext;
        const payload = {
          message: text,
          active_ticker: activeTicker,
          timeframe,
          mentions,
          screenshot_base64: pendingAttachment?.base64 ?? null,
          attachment_meta: pendingAttachment?.meta ?? null,
          chart_context: effectiveContext,
          workspace_context: {
            workspace: workspaceAiContext.workspace,
            active_ticker: workspaceAiContext.activeTicker,
            summary_line: workspaceAiContext.summaryLine,
            selection: workspaceAiContext.selection ?? null,
          },
          attached_widgets: attachedAiWidgets,
          primary_widgets: attachedAiWidgets,
          secondary_widgets: secondaryAiWidgets,
          document_ids: attachedDocs.map((d) => d.doc_id),
          global_data_enabled: globalDataEnabled,
        };
        const done = await streamAiChat(
          payload,
          {
            onReasoningStep: (step) => {
              if (controller.signal.aborted) return;
              setStreamingSteps((prev) => [...prev, step]);
              if (step.details && typeof step.details.skill === "string") {
                setStreamingActiveSkill(step.details.skill);
              }
            },
            onMessageChunk: (delta) => {
              if (controller.signal.aborted) return;
              setStreamingText((prev) => prev + delta);
            },
          },
          controller.signal,
        );
        if (controller.signal.aborted) return;
        if (done.status === "error") throw new Error(done.error || "Copilot stream failed");
        const response =
          done.user_message && done.assistant_message
            ? { user_message: done.user_message, assistant_message: done.assistant_message }
            : await sendCopilotChat(payload);
        setPendingAttachment(null);
        setCopilotMessages((prev) => [
          ...prev,
          response.user_message,
          response.assistant_message,
        ]);
        const returnedAnnotations = response.assistant_message.chart_annotations;
        if (returnedAnnotations && returnedAnnotations.length > 0) {
          setAiAnnotationsState({ ticker: activeTicker, items: returnedAnnotations });
        }
        const createdDiff = response.assistant_message.order_diff;
        if (createdDiff) {
          setOrderDiffs((prev) => [
            createdDiff,
            ...prev.filter((d) => d.id !== createdDiff.id),
          ]);
          setActiveOrderDiff(createdDiff);
          if (createdDiff.ticker !== activeTicker) {
            setActiveTicker(createdDiff.ticker);
          }
          pushEvent(
            "info",
            `Copilot подготовил DRAFT Order Diff: ${createdDiff.ticker} (${createdDiff.verdict})`,
          );
        }
      } finally {
        if (!controller.signal.aborted) {
          setCopilotLoading(false);
          setStreamingSteps([]);
          setStreamingText("");
          setStreamingActiveSkill(null);
        }
      }
    },
    [
      activeTicker,
      attachedAiWidgets,
      attachedDocs,
      chartContext,
      globalDataEnabled,
      pendingAttachment,
      pushEvent,
      secondaryAiWidgets,
      timeframe,
      workspaceAiContext,
    ],
  );

  const handleAnalyzeSelection = useCallback(
    (selection: ChartSelection) => {
      setChartSelection(selection);
      setCopilotOpen(true);
      void handleSendCopilotMessage(
        "Что происходит в выделенной зоне @selection?",
        [`@${activeTicker}`, `@${timeframe.toUpperCase()}`, "@selection"],
        selection,
      );
    },
    [activeTicker, handleSendCopilotMessage, timeframe],
  );

  const handleAnalyzeZoneLevels = useCallback(
    async (sel: ChartSelection) => {
      setZoneLevelsBusy(true);
      try {
        const res = await analyzeChartZone(activeTicker, {
          timeframe,
          from_ts: sel.from,
          to_ts: sel.to,
        });
        if (res.chart_annotations && res.chart_annotations.length > 0) {
          setAiAnnotationsState({ ticker: activeTicker, items: res.chart_annotations });
        }
        setZoneAnalysisState({ ticker: activeTicker, data: res });
        if (res.change_pct !== null && res.change_pct !== undefined) {
          setChartSelection((prev) =>
            prev && prev.from === sel.from && prev.to === sel.to
              ? { ...prev, change_pct: res.change_pct }
              : prev,
          );
        }
        pushEvent(
          "ok",
          `Зона ${activeTicker}: POC ${formatPrice(res.volume_poc_price)} · ${res.pattern_label_ru}`,
        );
      } catch (err) {
        pushEvent(
          "warn",
          err instanceof Error ? err.message : "Не удалось рассчитать уровни и POC зоны",
        );
      } finally {
        setZoneLevelsBusy(false);
      }
    },
    [activeTicker, pushEvent, timeframe],
  );

  const handleAskCopilotNewsPrompt = useCallback(
    (promptText: string) => {
      setCopilotOpen(true);
      const foundMentions = promptText.match(/(?:^|\s)(@[a-zA-Z0-9._-]+)/g);
      const mentions = new Set<string>([`@${activeTicker}`, "@news"]);
      if (foundMentions) {
        for (const raw of foundMentions) {
          mentions.add(raw.trim());
        }
      }
      void handleSendCopilotMessage(promptText, Array.from(mentions));
    },
    [activeTicker, handleSendCopilotMessage],
  );

  const handleAskCopilotNewsFromChart = useCallback(
    (news: {
      id: string;
      title: string;
      primary_source: string;
      ts: string;
    }) => {
      const promptText = `Разбери новость по @${activeTicker} @news: «${news.title}» (${news.primary_source}, ${news.ts}). Объясни факты, возможный эффект на волатильность и риски без ИИР.`;
      setCopilotOpen(true);
      void handleSendCopilotMessage(promptText, [`@${activeTicker}`, "@news"]);
    },
    [activeTicker, handleSendCopilotMessage],
  );

  const handleNewsUpdated = useCallback(() => {
    setNewsVersion((v) => v + 1);
  }, []);

  const handleClearCopilotHistory = useCallback(async () => {
    await clearCopilotHistory();
    setCopilotMessages([]);
    pushEvent("info", "История диалога Copilot очищена");
  }, [pushEvent]);

  const handleRefreshMarket = useCallback(async () => {
    setRefreshingMarket(true);
    try {
      const res = await refreshMarketData();
      if (res.last_bar_ts) {
        setLastBarTs(res.last_bar_ts);
      }
      const [cRes, tRes, scRes] = await Promise.allSettled([
        fetchCandles(activeTickerRef.current, timeframeRef.current, 500),
        fetchTickers(),
        fetchIntradayScanner(scannerFilterRef.current),
      ]);
      if (cRes.status === "fulfilled") {
        setCandles(cRes.value);
      }
      if (tRes.status === "fulfilled") {
        setQuotes(tRes.value);
      }
      if (scRes.status === "fulfilled") {
        setScannerRows(scRes.value);
      }
      const tfNow = timeframeRef.current;
      if (tfNow === "1m" || tfNow === "5m" || tfNow === "15m") {
        fetchIntradayOverlays(activeTickerRef.current, tfNow)
          .then(setOverlays)
          .catch(() => {});
      }
      const errCount = Object.keys(res.errors ?? {}).length;
      pushEvent(
        errCount > 0 ? "warn" : "ok",
        `MOEX обновлён: ${res.updated_tickers.length} тик., +${res.new_bars_1d} (1D) / +${res.new_bars_1h} (1H)${
          res.new_bars_1m ? ` / +${res.new_bars_1m} (1m)` : ""
        }${errCount > 0 ? `, ошибок: ${errCount}` : ""}`,
      );
    } catch (err) {
      pushEvent(
        "warn",
        err instanceof Error ? err.message : "Не удалось обновить свечи MOEX",
      );
    } finally {
      setRefreshingMarket(false);
    }
  }, [pushEvent]);

  const handleCancelOrder = useCallback(
    async (orderId: string) => {
      try {
        const cancelled = await cancelActiveOrder(orderId);
        await refreshTradingData();
        pushEvent("warn", `Заявка отменена: ${cancelled.ticker} · ${cancelled.lots} лот.`);
      } catch (err) {
        pushEvent(
          "warn",
          err instanceof Error ? err.message : "Не удалось отменить заявку",
        );
      }
    },
    [pushEvent, refreshTradingData],
  );

  const handleCancelAllOrders = useCallback(async () => {
    try {
      const res = await cancelAllActiveOrders();
      await refreshTradingData();
      setConditionalOrdersRefreshKey((k) => k + 1);
      pushEvent("warn", `Отменено активных и условных заявок: ${res.cancelled_count}`);
    } catch (err) {
      pushEvent(
        "warn",
        err instanceof Error ? err.message : "Не удалось отменить все заявки",
      );
    }
  }, [pushEvent, refreshTradingData]);

  const handleFlattenPosition = useCallback(
    async (ticker: string) => {
      try {
        const res = await flattenPosition(ticker);
        await refreshTradingData();
        setActiveOrderDiff(res);
        pushEvent("ok", `Flatten ${ticker}: позиция закрыта (${res.lots} лот.)`);
      } catch (err) {
        pushEvent(
          "warn",
          err instanceof Error ? err.message : `Не удалось закрыть позицию ${ticker}`,
        );
      }
    },
    [pushEvent, refreshTradingData],
  );

  const handleReversePosition = useCallback(
    async (ticker: string) => {
      try {
        const res = await reversePosition(ticker);
        await refreshTradingData();
        setActiveOrderDiff(res);
        pushEvent("ok", `Reverse ${ticker}: позиция развёрнута (${res.lots} лот.)`);
      } catch (err) {
        pushEvent(
          "warn",
          err instanceof Error ? err.message : `Не удалось развернуть позицию ${ticker}`,
        );
      }
    },
    [pushEvent, refreshTradingData],
  );

  const handleAcceptBotSignal = useCallback(
    async (signal: BotLiveSignal) => {
      try {
        const draft = await createOrderDiff({
          ticker: signal.ticker,
          side: signal.direction === "LONG" ? "buy" : "sell",
          order_type: "LIMIT",
          limit_price: signal.entry_price,
          entry_price: signal.entry_price,
          stop_loss: signal.stop_loss,
          take_profit: signal.take_profit,
          risk_pct: "1.00",
          source: `bot_signal:${signal.bot_id}`,
          reason: `${signal.strategy_id}: ${signal.reason}`,
        });
        setOrderDiffs((prev) => [draft, ...prev.filter((d) => d.id !== draft.id)]);
        handleSelectTickerSynced(signal.ticker);
        setActiveOrderDiff(draft);
        setCopilotOpen(true);
        pushEvent(
          "info",
          `DRAFT OrderDiff из сигнала ${signal.strategy_id} (${signal.direction} ${signal.ticker} @ ${signal.entry_price})`,
        );
      } catch (err) {
        pushEvent(
          "warn",
          err instanceof Error ? err.message : "Не удалось создать OrderDiff из сигнала бота",
        );
      }
    },
    [handleSelectTickerSynced, pushEvent],
  );

  useEffect(() => {
    let cancelled = false;
    fetchBotSignals({ limit: 30 })
      .then((res) => {
        if (!cancelled && Array.isArray(res.signals)) {
          setBotSignals(res.signals);
        }
      })
      .catch(() => {
        // Optional live scanner snapshot; ignore if bots module disabled.
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const handleManualDiffCreated = useCallback(
    (draft: OrderDiffView) => {
      setOrderDiffs((prev) => [draft, ...prev.filter((d) => d.id !== draft.id)]);
      setActiveOrderDiff(draft);
      pushEvent(
        "info",
        `Черновик заявки создан: ${draft.side.toUpperCase()} ${draft.ticker} · ${draft.lots} лот.`,
      );
    },
    [pushEvent],
  );

  const handleResetCooldown = useCallback(
    async (reason: string) => {
      const res = await resetAntiTiltCooldown(reason);
      setSessionStatus(res.session_status);
      pushEvent("warn", res.audit_message || "Анти-тильт охлаждение сброшено оператором");
    },
    [pushEvent],
  );

  const handleExportLora = useCallback(async () => {
    try {
      const res = await exportDatasetJsonl();
      pushEvent(
        "ok",
        `LoRA датасет экспортирован: ${res.filename} (${res.sample_count} примеров)`,
      );
    } catch (err) {
      pushEvent(
        "warn",
        err instanceof Error ? err.message : "Не удалось экспортировать LoRA датасет",
      );
    }
  }, [pushEvent]);

  // Stage 8 derived module flags
  const enabledModules = useMemo<string[] | null>(
    () => (modulesStatus ? modulesStatus.modules.filter((m) => m.enabled).map((m) => m.id) : null),
    [modulesStatus],
  );
  const pythonSdkEnabled = enabledModules === null || enabledModules.includes("python_sdk");
  const copilotAllowed = modulesStatus?.copilot_enabled ?? true;
  const barReplayAllowed = modulesStatus?.bar_replay_enabled ?? true;
  const activeModulesCount = useMemo(
    () => (modulesStatus ? modulesStatus.modules.filter((m) => m.enabled).length : undefined),
    [modulesStatus],
  );
  const totalModulesCount = modulesStatus?.modules.length;

  const activeWorkspace = useMemo(
    () =>
      workspaces.find((ws) => ws.id === activeWorkspaceId) ??
      workspaces.find((ws) => ws.view_type === "trading") ??
      DEFAULT_WORKSPACES[0]!,
    [workspaces, activeWorkspaceId],
  );

  // Ensure built-in Autopilot & Options workspace tabs are always available even for older DBs.
  useEffect(() => {
    setWorkspaces((prev) => {
      let next = prev;
      if (!next.some((ws) => ws.view_type === "autopilot" || ws.id === "ws_autopilot")) {
        next = [...next, DEFAULT_WORKSPACES.find((w) => w.id === "ws_autopilot")!];
      }
      if (!next.some((ws) => ws.view_type === "options" || ws.id === "ws_options")) {
        next = [...next, DEFAULT_WORKSPACES.find((w) => w.id === "ws_options")!];
      }
      return next;
    });
  }, []);

  // Poll Autopilot summary softly for the StatusBar indicator (paused while hidden).
  useEffect(() => {
    let cancelled = false;
    let activeController: AbortController | null = null;
    const poll = () => {
      if (typeof document !== "undefined" && document.hidden) return;
      activeController?.abort();
      const controller = new AbortController();
      activeController = controller;
      fetchAutopilotStatus(controller.signal)
        .then((next) => {
          if (!cancelled && !controller.signal.aborted) setAutopilotStatus(next);
        })
        .catch(() => undefined);
    };
    poll();
    const timer = window.setInterval(poll, 15000);
    return () => {
      cancelled = true;
      activeController?.abort();
      window.clearInterval(timer);
    };
  }, []);

  const handleOpenAutopilot = useCallback(() => {
    const existing = workspaces.find((ws) => ws.view_type === "autopilot" || ws.id === "ws_autopilot");
    if (existing) {
      setAutopilotFallbackOpen(false);
      setActiveWorkspaceId(existing.id);
    } else {
      setAutopilotFallbackOpen(true);
    }
  }, [workspaces]);

  const handleSelectWorkspace = useCallback((workspaceId: string) => {
    setAutopilotFallbackOpen(false);
    setActiveWorkspaceId(workspaceId);
  }, []);

  // Gracefully fall back to ws_trading if active workspace's required module gets disabled
  useEffect(() => {
    if (!isWorkspaceModuleEnabled(activeWorkspace, enabledModules)) {
      const fallback = workspaces.find((ws) => ws.id === "ws_trading") ?? workspaces[0];
      if (fallback && fallback.id !== activeWorkspaceId) {
        setActiveWorkspaceId(fallback.id);
      }
    }
  }, [activeWorkspace, activeWorkspaceId, enabledModules, workspaces]);

  // Fetch Python SDK chart overlays when enabled or after plugins change
  useEffect(() => {
    if (!pythonSdkEnabled) {
      setPluginOverlays([]);
      return;
    }
    let cancelled = false;
    fetchPluginOverlays(activeTicker)
      .then((res) => {
        if (!cancelled) {
          setPluginOverlays(Array.isArray(res?.overlays) ? res.overlays : []);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setPluginOverlays([]);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [activeTicker, pythonSdkEnabled, pluginOverlaysVersion]);

  const handleOpenExtensionsHub = useCallback((tab: ExtensionsTab = "modules") => {
    setExtensionsInitialTab(tab);
    setExtensionsModalOpen(true);
  }, []);

  // Stage 22-2B — authenticated sanitized diagnostics ZIP download (no secrets inside).
  const handleDownloadDiagnostics = useCallback(async () => {
    diagnosticsAbortRef.current?.abort();
    const controller = new AbortController();
    diagnosticsAbortRef.current = controller;
    try {
      const filename = await downloadDiagnosticsBundle(controller.signal);
      if (!controller.signal.aborted) {
        pushEvent("ok", `Диагностический архив сохранён: ${filename}`);
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        pushEvent(
          "warn",
          err instanceof Error ? err.message : "Не удалось собрать диагностический архив",
        );
      }
    }
  }, [pushEvent]);

  const handleApplyProfile = useCallback(
    async (profileId: string) => {
      try {
        const next = await applyModuleProfile(profileId);
        setModulesStatus(next);
        setPluginOverlaysVersion((v) => v + 1);
        const profile = next.profiles.find((p) => p.id === profileId);
        pushEvent("ok", `Применён профиль: ${profile?.name_ru ?? profileId}`);
      } catch (err) {
        pushEvent(
          "warn",
          err instanceof Error ? err.message : "Не удалось применить профиль",
        );
      }
    },
    [pushEvent],
  );

  const handleApplyPreset = useCallback(
    async (presetId: TerminalPresetId) => {
      setPresetBusy(true);
      try {
        const next = await applyModulePreset(presetId);
        setModulesStatus(next);
        setPluginOverlaysVersion((v) => v + 1);
        if (next.copilot_enabled === false) {
          setCopilotOpen(false);
        } else {
          setCopilotOpen(true);
        }
        if (next.bar_replay_enabled === false) {
          setReplayOpen(false);
          setReplaySession(null);
          setReplayReport(null);
        }
        const preset = next.presets?.find((p) => p.id === presetId);
        pushEvent("ok", `Режим терминала: ${preset?.name_ru ?? presetId}`);
      } catch (err) {
        pushEvent(
          "warn",
          err instanceof Error ? err.message : "Не удалось переключить режим терминала",
        );
      } finally {
        setPresetBusy(false);
      }
    },
    [pushEvent],
  );

  const handleCreateWorkspace = useCallback(
    async (payload: { name: string; view_type: WorkspaceViewType }) => {
      const created = await createWorkspace(payload);
      setWorkspaces((prev) => [...prev, created]);
      setActiveWorkspaceId(created.id);
      pushEvent("ok", `Создан рабочий стол «${created.name}»`);
    },
    [pushEvent],
  );

  const handleDeleteWorkspace = useCallback(
    async (workspaceId: string) => {
      try {
        const res = await deleteWorkspace(workspaceId);
        const nextList =
          Array.isArray(res.workspaces) && res.workspaces.length > 0
            ? res.workspaces
            : workspaces.filter((ws) => ws.id !== workspaceId);
        setWorkspaces(nextList);
        if (activeWorkspaceId === workspaceId) {
          setActiveWorkspaceId(nextList[0]?.id ?? "ws_trading");
        }
        pushEvent("info", "Пользовательский рабочий стол удалён");
      } catch (err) {
        pushEvent(
          "warn",
          err instanceof Error ? err.message : "Не удалось удалить рабочий стол",
        );
      }
    },
    [activeWorkspaceId, pushEvent, workspaces],
  );

  const handleOpenConditionalOrder = useCallback(
    (ticker?: string) => {
      setConditionalModalTicker(ticker || activeTicker);
      setConditionalModalOpen(true);
    },
    [activeTicker],
  );

  const handleAskCopilotScreenerPrompt = useCallback(
    (promptText: string) => {
      setCopilotOpen(true);
      window.dispatchEvent(
        new CustomEvent("tradecursor:focus-widget", { detail: { widgetType: "copilot" } }),
      );
      const foundMentions = promptText.match(/(?:^|\s)(@[a-zA-Z0-9._-]+)/g);
      const mentions = new Set<string>([`@${activeTicker}`]);
      if (foundMentions) {
        for (const raw of foundMentions) {
          mentions.add(raw.trim());
        }
      }
      void handleSendCopilotMessage(promptText, Array.from(mentions));
    },
    [activeTicker, handleSendCopilotMessage],
  );

  const wideInstrumentToQuote = useCallback((hit: WideInstrument): Quote => {
    return {
      ticker: hit.ticker,
      name: hit.name || hit.short_name || hit.ticker,
      sector:
        hit.asset_class === "futures"
          ? "FORTS"
          : hit.asset_class === "bond"
            ? "Облигации"
            : "MOEX",
      lot_size: hit.lot_size,
      last_price: hit.last_price,
      prev_close: hit.prev_close,
      change_abs: null,
      change_pct: hit.change_pct,
      volume: hit.turnover_rub,
      updated_at: hit.updated_at,
      is_index: hit.asset_class === "index",
      asset_class:
        hit.asset_class === "futures" ||
        hit.asset_class === "index" ||
        hit.asset_class === "stock"
          ? hit.asset_class
          : "stock",
      board: hit.board,
    };
  }, []);

  const handleSelectWideInstrument = useCallback(
    (inst: WideInstrument) => {
      setSelectedWideQuote(wideInstrumentToQuote(inst));
      handleSelectTickerSynced(inst.ticker);
      if (
        activeWorkspace.view_type === "quik_table" ||
        activeWorkspace.view_type === "market_table" ||
        activeWorkspace.view_type === "bonds"
      ) {
        const tradingWs =
          workspaces.find((ws) => ws.view_type === "trading") ?? workspaces[0];
        if (tradingWs) {
          setActiveWorkspaceId(tradingWs.id);
        }
      }
    },
    [activeWorkspace.view_type, handleSelectTickerSynced, wideInstrumentToQuote, workspaces],
  );

  // Lazily resolve quote metadata for wide-market tickers outside the 25-ticker watchlist
  useEffect(() => {
    const inWatchlist = quotes.some((q) => q.ticker === activeTicker);
    if (inWatchlist || selectedWideQuote?.ticker === activeTicker) {
      return;
    }
    let cancelled = false;
    searchMarketInstruments(activeTicker, "all", 5)
      .then((res) => {
        if (cancelled) return;
        const hit = res.items.find(
          (item) => item.ticker.toUpperCase() === activeTicker.toUpperCase(),
        );
        if (hit) {
          setSelectedWideQuote(wideInstrumentToQuote(hit));
        }
        if (res.universe_counts) {
          setUniverseCounts(res.universe_counts);
        }
      })
      .catch(() => {
        // Keep null quote gracefully on offline fallback.
      });
    return () => {
      cancelled = true;
    };
  }, [activeTicker, quotes, selectedWideQuote?.ticker, wideInstrumentToQuote]);

  const activeQuote = useMemo(
    () =>
      quotes.find((q) => q.ticker === activeTicker) ??
      (selectedWideQuote?.ticker === activeTicker ? selectedWideQuote : null),
    [quotes, activeTicker, selectedWideQuote],
  );

  const conditionalReferencePrice = useMemo(
    () => quotes.find((q) => q.ticker === conditionalModalTicker)?.last_price ?? null,
    [quotes, conditionalModalTicker],
  );

  const activeBrokerMode: BrokerMode =
    brokerStatus?.mode ?? portfolio?.broker_mode ?? health?.broker_mode ?? "paper";

  const refreshAlertsData = useCallback(async () => {
    try {
      const [rules, evs] = await Promise.all([
        fetchAlerts(),
        fetchAlertEvents({ limit: 50 }),
      ]);
      setAlerts(rules);
      setAlertEvents(evs);
    } catch {
      // Ignore transient alerts load errors
    }
  }, []);
  refreshAlertsDataRef.current = refreshAlertsData;

  useEffect(() => {
    void refreshAlertsData();
  }, [refreshAlertsData]);

  useEffect(() => {
    let cancelled = false;
    void fetchConditionalOrders({ status: "ACTIVE" })
      .then((res) => {
        if (!cancelled) {
          setConditionalOrdersOverlay(res.orders ?? []);
        }
      })
      .catch(() => {
        // Keep previous overlay on transient error
      });
    return () => {
      cancelled = true;
    };
  }, [conditionalOrdersRefreshKey, activeTicker]);

  const handleToggleAlertSound = useCallback(() => {
    setAlertSoundEnabled((prev) => {
      const next = !prev;
      try {
        window.localStorage.setItem("tradecursor_alert_sound", next ? "on" : "off");
      } catch {
        // Ignore storage errors
      }
      return next;
    });
  }, []);

  const handleQuickAlert = useCallback(
    async (ticker: string, price: string) => {
      const cmp = activeQuote?.last_price ? decimalCompare(price, activeQuote.last_price) : 1;
      const ruleType = cmp === -1 ? "price_below" : "price_above";
      try {
        await createAlert({
          ticker,
          rule_type: ruleType,
          threshold: price,
          mode: "one_shot",
          note: "С графика",
        });
        pushEvent("ok", `Алерт ${ticker} ${ruleType === "price_below" ? "≤" : "≥"} ${price}`);
        await refreshAlertsData();
      } catch (err) {
        pushEvent("warn", err instanceof Error ? err.message : "Не удалось создать алерт");
      }
    },
    [activeQuote?.last_price, pushEvent, refreshAlertsData],
  );

  const handleDetachWindow = useCallback(
    (kind: DetachKind) => {
      const link = kind === "chart" ? chartLinkGroup : domLinkGroup;
      void openDetachedWindow({ kind, ticker: activeTicker, link }).then((res) => {
        if (res === "noop") {
          pushEvent("warn", "Не удалось открыть отдельное окно (всплывающие окна заблокированы).");
        }
      });
    },
    [activeTicker, chartLinkGroup, domLinkGroup, pushEvent],
  );

  // Follow ticker changes made in detached tear-off windows of the same color group.
  useEffect(() => {
    const unsubs = [chartLinkGroup, domLinkGroup]
      .filter((g, i, arr) => g !== "none" && arr.indexOf(g) === i)
      .map((g) =>
        subscribeLinkedTicker(g, (next) => {
          setActiveTicker(next);
        }),
      );
    return () => unsubs.forEach((fn) => fn());
  }, [chartLinkGroup, domLinkGroup]);

  // Restore legacy UserWorkspace.layout when switching workspaces (skip Stage 23 modular layouts)
  const lastRestoredWsRef = useRef<string | null>(null);
  useEffect(() => {
    const ws = workspaces.find((item) => item.id === activeWorkspaceId);
    if (!ws || lastRestoredWsRef.current === ws.id) {
      return;
    }
    lastRestoredWsRef.current = ws.id;
    if (ws.layout_version === 1) {
      return;
    }
    let saved: Record<string, unknown> = (ws.layout ?? {}) as Record<string, unknown>;
    if (!saved || Object.keys(saved).length === 0) {
      try {
        const raw = window.localStorage.getItem(`tradecursor_ws_layout_${ws.id}`);
        if (raw) {
          saved = JSON.parse(raw) as Record<string, unknown>;
        }
      } catch {
        saved = {};
      }
    }
    if (isTimeframe(saved.timeframe)) {
      setTimeframe(saved.timeframe);
    }
    if (typeof saved.chartLinkGroup === "string") {
      setChartLinkGroup(saved.chartLinkGroup as LinkGroup);
    }
    if (typeof saved.domLinkGroup === "string") {
      setDomLinkGroup(saved.domLinkGroup as LinkGroup);
    }
  }, [activeWorkspaceId, workspaces]);

  // Customizable hotkeys with strict editable-target guard & confirm on emergency actions
  useEffect(() => {
    const onHotkeyDown = (e: KeyboardEvent) => {
      if (isEditableHotkeyTarget(e.target)) {
        return;
      }
      const combo = formatEventCombo(e);
      if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === "n") {
        e.preventDefault();
        setNotifDrawerOpen((prev) => !prev);
        return;
      }
      if (e.altKey && !e.ctrlKey && !e.metaKey) {
        const keyLower = e.key.toLowerCase();
        if (keyLower >= "1" && keyLower <= "6") {
          const idx = Number.parseInt(keyLower, 10) - 1;
          const targetWs = workspaces[idx];
          if (targetWs) {
            e.preventDefault();
            setActiveWorkspaceId(targetWs.id);
          }
          return;
        }
        if (keyLower === "j") {
          e.preventDefault();
          setUnifiedJournalOpen((prev) => !prev);
          return;
        }
        if (keyLower === "a") {
          e.preventDefault();
          setNotifDrawerOpen((prev) => !prev);
          return;
        }
        if (keyLower === "i") {
          e.preventDefault();
          setCopilotOpen((prev) => !prev);
          return;
        }
        if (keyLower === "b") {
          e.preventDefault();
          setDailyBriefOpen(true);
          return;
        }
        if (keyLower === "c") {
          e.preventDefault();
          setCalendarOpen(true);
          return;
        }
      }
      if (e.shiftKey && e.key === "Escape") {
        e.preventDefault();
        if (activeBrokerMode === "tinvest_readonly") return;
        if (
          activeBrokerMode !== "tinvest_live" ||
          window.confirm(`Снять все заявки по ${activeTicker}?`)
        ) {
          void handleCancelAllOrders();
        }
        return;
      }
      if (e.key === "?" && !e.ctrlKey && !e.metaKey && !e.altKey) {
        e.preventDefault();
        setHotkeysModalOpen(true);
        return;
      }
      if (!combo) return;
      if (combo === hotkeyBindings.orderTicket) {
        e.preventDefault();
        setCopilotOpen(false);
        const btn = document.querySelector<HTMLButtonElement>('[data-testid="toggle-order-ticket-btn"]');
        btn?.click();
      } else if (combo === hotkeyBindings.tf1m) {
        e.preventDefault();
        setTimeframe("1m");
      } else if (combo === hotkeyBindings.tf5m) {
        e.preventDefault();
        setTimeframe("5m");
      } else if (combo === hotkeyBindings.tf15m) {
        e.preventDefault();
        setTimeframe("15m");
      } else if (combo === hotkeyBindings.tf1h) {
        e.preventDefault();
        setTimeframe("1h");
      } else if (combo === hotkeyBindings.tf1d) {
        e.preventDefault();
        setTimeframe("1d");
      } else if (combo === hotkeyBindings.focusPanel) {
        e.preventDefault();
        const el = document.querySelector<HTMLElement>('[data-testid="bottom-tab-orderbook"]');
        el?.focus();
      } else if (combo === hotkeyBindings.flatten) {
        e.preventDefault();
        if (activeBrokerMode === "tinvest_readonly") return;
        if (window.confirm(`Экстренно закрыть (Flatten) позицию по ${activeTicker}?`)) {
          void handleFlattenPosition(activeTicker);
        }
      } else if (combo === hotkeyBindings.cancelAll) {
        e.preventDefault();
        if (activeBrokerMode === "tinvest_readonly") return;
        if (window.confirm("Отменить ВСЕ активные лимитные и условные заявки?")) {
          void handleCancelAllOrders();
        }
      }
    };
    window.addEventListener("keydown", onHotkeyDown);
    return () => window.removeEventListener("keydown", onHotkeyDown);
  }, [
    hotkeyBindings,
    activeTicker,
    activeBrokerMode,
    workspaces,
    handleFlattenPosition,
    handleCancelAllOrders,
  ]);

  const handleWorkspaceLayoutSaved = useCallback(
    (workspaceId: string, layoutVersion: number, savedLayout: ModularWorkspaceLayoutV1 | null) => {
      setWorkspaces((prev) =>
        prev.map((ws) =>
          ws.id === workspaceId
            ? {
                ...ws,
                layout_version: layoutVersion,
                layout: savedLayout,
              }
            : ws,
        ),
      );
    },
    [],
  );

  const handleCancelFilteredFromBridge = useCallback(
    async (filter: { ticker?: string; side?: "BUY" | "SELL"; includeStops: boolean }) => {
      cancelFilteredAbortRef.current?.abort();
      const controller = new AbortController();
      cancelFilteredAbortRef.current = controller;
      try {
        const result = await cancelFilteredOrders(
          {
            ticker: filter.ticker,
            side: filter.side,
            include_stops: filter.includeStops,
            confirm: true,
            idempotency_key: crypto.randomUUID(),
            source: "manual",
          },
          controller.signal,
        );
        if (controller.signal.aborted) return;
        pushEvent(
          result.failed.length > 0 ? "warn" : "ok",
          `Снято заявок: ${result.cancelled_order_ids.length}, стопов: ${result.cancelled_stop_ids.length}, ошибок: ${result.failed.length}`,
        );
        await refreshTradingData();
        setConditionalOrdersRefreshKey((key) => key + 1);
      } catch (err) {
        if (!controller.signal.aborted) {
          pushEvent("warn", err instanceof Error ? err.message : "Ошибка фильтрационной отмены заявок");
        }
      }
    },
    [pushEvent, refreshTradingData],
  );

  const handleStagePocketFromBridge = useCallback(
    async (item: import("./types/api").PocketItemInput) => {
      pocketStageAbortRef.current?.abort();
      const controller = new AbortController();
      pocketStageAbortRef.current = controller;
      const { createPocketItem } = await import("./lib/pocketApi");
      await createPocketItem(item, controller.signal);
      if (controller.signal.aborted) return;
      setConditionalOrdersRefreshKey((key) => key + 1);
      pushEvent("ok", `${item.ticker} добавлен в Transaction Pocket`);
    },
    [pushEvent],
  );

  const workspaceBridgeBase: Omit<
    WorkspaceBridgeValue,
    "getWidgetConfig" | "updateWidgetConfig" | "closeWidget"
  > = {
    activeTicker: replaySession ? replaySession.ticker : activeTicker,
    activeTimeframe: replaySession ? replaySession.timeframe : timeframe,
    brokerMode: activeBrokerMode,
    tradingHalted,
    quotes,
    candles: replaySession ? replaySession.bars : candles,
    candlesLoading: replaySession ? false : candlesLoading,
    candlesError: replaySession ? null : candlesError,
    orderbook,
    microstructure,
    tape,
    portfolio: portfolio
      ? replaySession
        ? { ...portfolio, positions: replaySession.positions }
        : portfolio
      : null,
    activeOrders: replaySession ? replaySession.active_orders : activeOrders,
    conditionalOrders: replaySession ? [] : conditionalOrdersOverlay,
    hardware,
    mlStatus,
    marketStats: health?.market_stats,
    events,
    trades,
    orderDiffs,
    riskLimits,
    regimes: regimesMap,
    alerts,
    alertEvents,
    botSignals: replaySession ? [] : botSignals,
    liveTransactionEvents,
    enabledModules,
    overlays: replaySession ? null : overlays,
    showVwap,
    showOrb,
    showNewsMarkers: true,
    newsMarkers: replaySession ? [] : newsMarkers,
    pluginOverlays: replaySession ? [] : pluginOverlays,
    showPluginOverlays,
    replayMode: Boolean(replaySession) || replayOpen,
    showReplayButton: barReplayAllowed,
    activeOrderDiff: replaySession ? null : activeOrderDiff,
    userLevels: activeUserLevels,
    chartSelection,
    aiAnnotations: activeAiAnnotations,
    zoneAnalysis:
      zoneAnalysisState?.ticker === activeTicker && chartSelection
        ? zoneAnalysisState.data
        : null,
    zoneLevelsBusy,
    backtestTrades: activeBacktestTrades,
    showingBacktestTrades: Boolean(activeBacktestTrades && activeBacktestTrades.length > 0),
    scannerRows,
    scannerLoading,
    scannerFilter,
    resetBusy,
    universeCounts,
    brokerError,
    feedStatus,
    simulatorEnabled,
    conditionalOrdersRefreshKey,
    pocketRefreshKey: conditionalOrdersRefreshKey,
    alertSoundEnabled,
    copilotOpen,
    copilotAllowed,
    workspaceAiContext,
    renderBarReplay: () =>
      replayOpen ? (
        <Suspense fallback={null}>
          <BarReplayBar
            ticker={activeTicker}
            initialTimeframe={timeframe}
            session={replaySession}
            report={replayReport}
            onSessionChange={setReplaySession}
            onReportChange={setReplayReport}
            onClose={() => {
              setReplayOpen(false);
              setReplaySession(null);
              setReplayReport(null);
            }}
          />
        </Suspense>
      ) : null,
    renderCopilot: () => (
      <Suspense fallback={<WorkspaceLoadingFallback />}>
        <CopilotPanel
          open
          embedded
          activeTicker={activeTicker}
          timeframe={timeframe}
          onPopOut={() => {
            void openDetachedModuleWindow({
              widget: "copilot",
              ticker: activeTicker,
              tf: timeframe,
              link: "blue",
            });
          }}
          hardware={hardware}
          mlStatus={mlStatus}
          inputRef={copilotInputRef}
          onClose={() => {
            setCopilotOpen(false);
            window.dispatchEvent(new Event("tradecursor:toggle-copilot"));
          }}
          tickers={quotes}
          messages={copilotMessages}
          loading={copilotLoading}
          tradingHalted={tradingHalted}
          modelHubStatus={modelHubStatus}
          pendingAttachment={pendingAttachment}
          onClearAttachment={() => setPendingAttachment(null)}
          onAttachScreenshot={setPendingAttachment}
          onSendMessage={handleSendCopilotMessage}
          onClearHistory={handleClearCopilotHistory}
          onOpenModelHub={() => setModelHubOpen(true)}
          onShowDiffOnChart={handleShowDiffOnChart}
          onApproveDiff={handleApproveOrderDiff}
          onRejectDiff={handleRejectOrderDiff}
          diffBusyId={diffBusyId}
          chartContext={chartContext}
          onClearSelection={() => setChartSelection(null)}
          onShowAnnotations={handleShowAnnotations}
          activeToolsCount={modulesStatus?.active_copilot_tools_count}
          totalToolsCount={modulesStatus?.total_copilot_tools_count}
          workspaceAiContext={workspaceAiContext}
          brokerMode={activeBrokerMode}
          attachedWidgets={attachedAiWidgets}
          onDetachWidget={(instanceId) =>
            setAttachedAiWidgets((prev) => prev.filter((w) => w.instance_id !== instanceId))
          }
          onCitationClick={(citation) => {
            window.dispatchEvent(
              new CustomEvent("tradecursor:focus-widget", {
                detail: { widgetType: citation.widget_type, ticker: citation.ticker ?? null },
              }),
            );
          }}
          onPinWidget={(spec) => {
            window.dispatchEvent(
              new CustomEvent("tradecursor:pin-ai-widget", { detail: { spec } }),
            );
          }}
          playbooks={playbooksList}
          onRunPlaybook={(slug) =>
            playbooksList.some((pb) => pb.slug === slug && pb.is_builtin) ||
            ["утро", "разбор-дня", "скринер", "квант", "тактика", "альфа"].includes(slug)
              ? handleSendCopilotMessage(`/${slug}`, [])
              : handleRunPlaybook(slug)
          }
          onOpenPlaybooksManager={() => setPlaybooksOpen(true)}
          streamingSteps={streamingSteps}
          streamingText={streamingText}
          streamingActiveSkill={streamingActiveSkill}
          secondaryWidgets={secondaryAiWidgets}
          globalDataEnabled={globalDataEnabled}
          onToggleGlobalData={() => setGlobalDataEnabled((prev) => !prev)}
          onOpenTraderRules={() => setTraderRulesOpen(true)}
          attachedDocs={attachedDocs}
          onDetachDoc={(docId) =>
            setAttachedDocs((prev) => prev.filter((d) => d.doc_id !== docId))
          }
          onOpenResearchDocs={() => setResearchDocsOpen(true)}
          onArtifactApplied={(response, artifact) => {
            pushEvent("ok", response.detail);
            if (artifact.kind === "workspace_action") {
              const res = response.result;
              const action = typeof res.action === "string" ? res.action : "";
              if (
                (action === "open_widget" || action === "update_widget_ticker") &&
                typeof res.widget_type === "string"
              ) {
                window.dispatchEvent(
                  new CustomEvent("tradecursor:focus-widget", {
                    detail: {
                      widgetType: res.widget_type,
                      ticker: typeof res.ticker === "string" ? res.ticker : undefined,
                    },
                  }),
                );
              } else if (action === "pin_note_widget" && res.widget_spec) {
                window.dispatchEvent(
                  new CustomEvent("tradecursor:pin-ai-widget", {
                    detail: { spec: res.widget_spec as AiWidgetSpecV1 },
                  }),
                );
              }
            }
            if (artifact.kind === "screener_filter") {
              const expr = typeof artifact.payload.expr === "string" ? artifact.payload.expr : "";
              window.dispatchEvent(
                new CustomEvent("tradecursor:apply-screener-filter", { detail: { expr } }),
              );
            } else if (artifact.kind === "screener_format_rule") {
              window.dispatchEvent(
                new CustomEvent("tradecursor:apply-screener-filter", { detail: {} }),
              );
            } else if (artifact.kind === "pocket_draft_bundle") {
              setConditionalOrdersRefreshKey((prev) => prev + 1);
            } else if (artifact.kind === "alert_draft") {
              void refreshAlertsData();
            } else if (artifact.kind === "python_plugin_draft") {
              setPluginOverlaysVersion((prev) => prev + 1);
            } else if (artifact.kind === "chart_annotation_draft") {
              window.dispatchEvent(new Event("tradecursor:refresh-chart-annotations"));
            }
          }}
        />
      </Suspense>
    ),
    renderAutopilot: () => (
      <Suspense fallback={<WorkspaceLoadingFallback />}>
        <AutopilotView
          brokerMode={activeBrokerMode}
          killSwitchActive={tradingHalted}
          onStatusChange={setAutopilotStatus}
          onEvent={(kind, msg) => pushEvent(kind, msg)}
          onAiSelectionChange={setWorkspaceAiSelection}
        />
      </Suspense>
    ),
    renderOptions: () => (
      <Suspense fallback={<WorkspaceLoadingFallback />}>
        <OptionsView onAiSelectionChange={setWorkspaceAiSelection} />
      </Suspense>
    ),
    renderBonds: () => (
      <Suspense fallback={<WorkspaceLoadingFallback />}>
        <BondsScreenerView
          onAskCopilot={handleAskCopilotScreenerPrompt}
          onAiSelectionChange={setWorkspaceAiSelection}
        />
      </Suspense>
    ),
    renderScreener: () => (
      <Suspense fallback={<WorkspaceLoadingFallback />}>
        <MarketScreenerView
          activeTicker={activeTicker}
          onSelectTicker={handleSelectTickerSynced}
          onOpenConditionalOrder={(ticker) => handleOpenConditionalOrder(ticker)}
          onAskCopilot={handleAskCopilotScreenerPrompt}
        />
      </Suspense>
    ),
    renderJournal: () => (
      <div className="h-full w-full overflow-y-auto bg-[var(--bg-surface)]">
        <TradeJournalView trades={trades} onEvent={pushEvent} />
      </div>
    ),
    renderNews: () => (
      <div className="h-full w-full flex flex-col min-h-0 overflow-hidden bg-[var(--bg-surface)]">
        <NewsIntelligencePanel
          activeTicker={activeTicker}
          onSelectTicker={handleSelectTickerSynced}
          onAskCopilot={handleAskCopilotNewsPrompt}
          onNewsUpdated={handleNewsUpdated}
        />
      </div>
    ),
    onSelectTicker: handleSelectTickerSynced,
    onSelectInstrument: handleSelectWideInstrument,
    onChangeTimeframe: setTimeframe,
    onToggleVwap: () => setShowVwap((v) => !v),
    onToggleOrb: () => setShowOrb((v) => !v),
    onTogglePluginOverlays: () => setShowPluginOverlays((v) => !v),
    onToggleReplay: () => {
      setReplayOpen((prev) => {
        if (prev) {
          setReplaySession(null);
          setReplayReport(null);
        }
        return !prev;
      });
    },
    onResetPaper: () => void handleResetPaper(),
    onScannerFilterChange: setScannerFilter,
    onRefreshScanner: () => void refreshScanner(scannerFilter),
    onCaptureChart: handleCaptureChart,
    onChangeUserLevels: handleChangeUserLevels,
    onChangeSelection: (next) => {
      setChartSelection(next);
      if (!next) {
        setZoneAnalysisState(null);
      }
    },
    onAnalyzeSelection: handleAnalyzeSelection,
    onAnalyzeZoneLevels: handleAnalyzeZoneLevels,
    onClearAiAnnotations: () => setAiAnnotationsState(null),
    onQuickAlert: (tk, px) => void handleQuickAlert(tk, px),
    onAskCopilotNewsFromChart: handleAskCopilotNewsFromChart,
    onAskCopilot: handleAskCopilotNewsPrompt,
    onOrderDiffCreated: handleManualDiffCreated,
    onApproveOrderDiff: handleApproveOrderDiff,
    onRejectOrderDiff: handleRejectOrderDiff,
    onSaveRiskLimits: handleSaveRiskLimits,
    onCancelOrder: handleCancelOrder,
    onCancelAllOrders: handleCancelAllOrders,
    onReplaceOrder: replaySession
      ? undefined
      : (order, price) => {
          setReplaceInitialPrice(price);
          setReplaceOrder(order);
        },
    onReplaceStop: replaySession
      ? undefined
      : (stop, price) => setStopAction({ stop, price, action: "replace" }),
    onForceExecuteStop: (stop) => setStopAction({ stop, action: "force" }),
    onCancelFiltered: handleCancelFilteredFromBridge,
    onFlattenPosition: handleFlattenPosition,
    onReversePosition: handleReversePosition,
    onPositionAction: setPositionAction,
    onOpenCalendar: () => setCalendarOpen(true),
    onOpenConditionalOrderModal: handleOpenConditionalOrder,
    onOrderbookPriceClick: handleOrderbookPriceClick,
    onStagePocket: handleStagePocketFromBridge,
    onPocketExecuted: () => void refreshTradingData(),
    onAcceptBotSignal: (sig) => void handleAcceptBotSignal(sig),
    onToggleAlertSound: handleToggleAlertSound,
    onRefreshAlerts: refreshAlertsData,
    onToggleSimulator: handleToggleSimulator,
    onShowNoiseBound: handleShowAnnotations,
    onShowOrderDiffOnChart: handleShowDiffOnChart,
    onShowBacktestTrades: handleShowBacktestTrades,
    onClearBacktestTrades: () => setBacktestOverlay(null),
    onNewsUpdated: handleNewsUpdated,
    onJournalEvent: pushEvent,
    attachedAiWidgets,
    onToggleAttachWidgetToAi: handleToggleAttachWidgetToAi,
  };

  return (
    <div
      className="h-full max-h-screen w-full overflow-hidden flex flex-col flex-1 min-h-0 bg-[#09090B] text-[var(--text-primary)]"
      data-universe-stocks={universeCounts?.stocks ?? undefined}
    >
      <TopBar
        portfolio={portfolio}
        liveSummary={null}
        tradingHalted={tradingHalted}
        killSwitchBusy={killSwitchBusy}
        leftSidebarOpen={leftSidebarOpen}
        onToggleLeftSidebar={() => {
          setLeftSidebarOpen((v) => !v);
          window.dispatchEvent(new Event("tradecursor:toggle-left-sidebar"));
        }}
        copilotOpen={copilotOpen}
        onToggleKillSwitch={() => void handleToggleKillSwitch()}
        onOpenCopilot={() => {
          setCopilotOpen(true);
          requestAnimationFrame(() => copilotInputRef.current?.focus());
        }}
        onToggleCopilot={() => {
          setCopilotOpen((prev) => {
            if (!prev) {
              requestAnimationFrame(() => copilotInputRef.current?.focus());
            }
            return !prev;
          });
          window.dispatchEvent(new Event("tradecursor:toggle-copilot"));
        }}
        onDetachWindow={handleDetachWindow}
        sessionStatus={sessionStatus}
        onResetCooldown={handleResetCooldown}
        onOpenCommandPalette={() => setPaletteOpen(true)}
        onOpenAccountMargin={() => setAccountMarginOpen(true)}
        marginStatus={marginStatus}
        unreadNotificationsCount={inboxUnreadCount}
        hasP0Unread={inboxItems.some((it) => !it.is_read && it.priority === "P0")}
        onOpenNotifications={() => setNotifDrawerOpen((prev) => !prev)}
        onOpenSettings={() => {
          setPreferencesTab("notifications");
          setPreferencesOpen(true);
        }}
        onOpenExtensionsHub={() => handleOpenExtensionsHub("modules")}
        onOpenConfigTransfer={() => {
          setPreferencesTab("config");
          setPreferencesOpen(true);
        }}
        workspaces={workspaces}
        activeWorkspaceId={activeWorkspace.id}
        enabledModules={enabledModules}
        onSelectWorkspace={handleSelectWorkspace}
        onCreateWorkspace={handleCreateWorkspace}
        onDeleteWorkspace={handleDeleteWorkspace}
        activePresetId={modulesStatus?.active_preset ?? null}
        onApplyPreset={handleApplyPreset}
        presetBusy={presetBusy}
        copilotAllowed={copilotAllowed}
      />

      {authMismatchError && (
        <div
          data-testid="auth-mismatch-banner"
          className="shrink-0 h-8 px-3 bg-[var(--color-warn-tint)] border-b border-[var(--border-subtle)] flex items-center justify-between gap-2 text-[11px] text-[#FCD34D]"
        >
          <div className="flex items-center gap-2 min-w-0">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
            <span className="truncate">
              {authMismatchError} Запустите бэкенд с тем же токеном или нажмите «Переподключить».
            </span>
          </div>
          <button
            type="button"
            data-testid="btn-reconnect-backend"
            onClick={handleReconnectBackend}
            className="h-6 px-2.5 rounded bg-white/[0.10] hover:bg-white/[0.16] text-[10.5px] font-medium text-[var(--text-primary)] whitespace-nowrap shrink-0 cursor-pointer"
          >
            Переподключить
          </button>
        </div>
      )}

      {backendError && !authMismatchError && (
        <div className="shrink-0 h-7 px-3 bg-[var(--color-warn-tint)] border-b border-[var(--border-subtle)] flex items-center gap-2 text-[11px] text-[#FCD34D]">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
          <span className="truncate">{backendError}</span>
        </div>
      )}

      {tradingHalted && (
        <div
          className="shrink-0 h-7 px-3 bg-[var(--color-down-tint)] border-b border-[var(--border-subtle)] flex items-center gap-2 text-[11px] font-medium text-[#FCA5A5]"
          data-testid="halted-banner"
        >
          <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-[#EF4444]" strokeWidth={1.5} />
          <span>Режим экстренной остановки (Kill Switch) активен — размещение заявок заблокировано.</span>
        </div>
      )}

      {/* Stage 23 — Autonomous Modular Dockview Widget OS */}
      <main className="flex-1 min-h-0 flex flex-col overflow-hidden">
        {autopilotFallbackOpen ? (
          <Suspense fallback={<WorkspaceLoadingFallback />}>
            <AutopilotView
              brokerMode={activeBrokerMode}
              killSwitchActive={tradingHalted}
              onStatusChange={setAutopilotStatus}
              onEvent={(kind, msg) => pushEvent(kind, msg)}
              onAiSelectionChange={setWorkspaceAiSelection}
            />
          </Suspense>
        ) : (
          <ModularWorkspaceHost
            workspace={activeWorkspace}
            bridgeBase={workspaceBridgeBase}
            onWorkspaceLayoutSaved={handleWorkspaceLayoutSaved}
            onJournalEvent={pushEvent}
            onSecondaryWidgetsChange={setSecondaryAiWidgets}
          />
        )}
      </main>

      {newsShocks.length > 0 && (
        <Suspense fallback={null}>
          <NewsShockBanner
            events={newsShocks}
            onDismiss={(id) => setNewsShocks((prev) => prev.filter((item) => item.id !== id))}
          />
        </Suspense>
      )}

      <StatusBar
        brokerMode={activeBrokerMode}
        wsConnected={wsConnected}
        feedStatus={feedStatus}
        simulatorEnabled={simulatorEnabled}
        sessionIsOpen={sessionIsOpen ?? sessionStatus?.is_open}
        sessionStatus={sessionStatus}
        lastBarTs={lastBarTs}
        refreshingMarket={refreshingMarket}
        onRefreshMarket={() => void handleRefreshMarket()}
        reconciliationStatus={reconciliationStatus}
        reconcileBusy={reconcileBusy}
        onReconcile={handleReconcile}
        wsPingMs={wsPingMs}
        quoteAgeSec={quoteAgeSec}
        isFeedStale={isFeedStale}
        clockDriftMs={clockDriftMs}
        activeModulesCount={activeModulesCount}
        totalModulesCount={totalModulesCount}
        activeProfileId={modulesStatus?.active_profile ?? null}
        profiles={modulesStatus?.profiles ?? []}
        onOpenExtensionsHub={() => handleOpenExtensionsHub("modules")}
        onOpenHotkeysModal={() => setHotkeysModalOpen(true)}
        unreadNotifications={inboxUnreadCount}
        onOpenNotifications={() => setNotifDrawerOpen(true)}
        hardware={hardware}
        modelHubStatus={modelHubStatus}
        mlStatus={mlStatus}
        onOpenModelHub={() => setModelHubOpen(true)}
        onOpenConnectModal={() => setModalOpen(true)}
        autopilotActiveCount={autopilotStatus?.active_bots_count ?? 0}
        autopilotPaused={autopilotStatus?.autopilot_paused ?? false}
        onOpenAutopilot={handleOpenAutopilot}
        brokerConnected={
          activeBrokerMode === "paper"
            ? true
            : Boolean(
                brokerStatus?.connections?.find((c) => c.mode === activeBrokerMode)?.connected ??
                  brokerStatus?.tinvest?.connected,
              )
        }
        brokerAccountId={
          brokerStatus?.connections?.find((c) => c.mode === activeBrokerMode)?.account_id ??
          brokerStatus?.tinvest?.account_id ??
          null
        }
        brokerError={brokerError}
        transportSlot={
          <Suspense fallback={null}>
            <MarketTransportIndicator />
          </Suspense>
        }
      />

      {modalOpen && (
        <Suspense fallback={null}>
          <ConnectBrokerModal
            open
            brokerStatus={brokerStatus}
            onClose={() => setModalOpen(false)}
            onConnect={handleConnectBroker}
            onSwitchMode={handleSwitchMode}
          />
        </Suspense>
      )}

      {playbooksOpen && (
        <Suspense fallback={null}>
          <PlaybooksManagerModal
            open={playbooksOpen}
            onClose={() => setPlaybooksOpen(false)}
            onRunPlaybook={(slug) => void handleRunPlaybook(slug)}
            onPlaybooksChanged={setPlaybooksList}
          />
        </Suspense>
      )}

      {traderRulesOpen && (
        <Suspense fallback={null}>
          <TraderRulesModal
            open={traderRulesOpen}
            onClose={() => setTraderRulesOpen(false)}
            onSaved={(view) =>
              pushEvent("ok", `Правила трейдера сохранены (${view.rules_count} пунктов).`)
            }
          />
        </Suspense>
      )}

      {researchDocsOpen && (
        <Suspense fallback={null}>
          <ResearchDocsModal
            open={researchDocsOpen}
            attachedDocIds={attachedDocs.map((d) => d.doc_id)}
            onToggleAttachDoc={(doc) =>
              setAttachedDocs((prev) =>
                prev.some((d) => d.doc_id === doc.doc_id)
                  ? prev.filter((d) => d.doc_id !== doc.doc_id)
                  : [...prev.slice(-7), doc],
              )
            }
            onClose={() => setResearchDocsOpen(false)}
          />
        </Suspense>
      )}

      {quantInvestigatorOpen && (
        <Suspense fallback={null}>
          <QuantInvestigatorModal
            open={quantInvestigatorOpen}
            brokerMode={activeBrokerMode}
            tradingHalted={tradingHalted}
            onClose={() => setQuantInvestigatorOpen(false)}
            onPinWidget={(spec) => {
              window.dispatchEvent(
                new CustomEvent("tradecursor:pin-ai-widget", { detail: { spec } }),
              );
            }}
          />
        </Suspense>
      )}

      {modelHubOpen && (
        <Suspense fallback={null}>
        <ModelHubModal
          open={modelHubOpen}
          onClose={() => setModelHubOpen(false)}
          hardware={hardware}
          onStatusChange={setModelHubStatus}
        />
        </Suspense>
      )}

      {paletteOpen && (
        <Suspense fallback={null}>
        <CommandPalette
          open={paletteOpen}
          onClose={() => setPaletteOpen(false)}
          quotes={quotes}
          activeTicker={activeTicker}
          activeTimeframe={timeframe}
          showVwap={showVwap}
          showOrb={showOrb}
          tradingHalted={tradingHalted}
          brokerMode={activeBrokerMode}
          onSelectTicker={handleSelectTickerSynced}
          onSelectInstrument={handleSelectWideInstrument}
          universeCounts={universeCounts}
          onSelectTimeframe={setTimeframe}
          onToggleVwap={() => setShowVwap((v) => !v)}
          onToggleOrb={() => setShowOrb((v) => !v)}
          onRefreshMoex={() => void handleRefreshMarket()}
          onOpenModelHub={() => setModelHubOpen(true)}
          onCancelAllOrders={() => void handleCancelAllOrders()}
          onFlattenPosition={() => void handleFlattenPosition(activeTicker)}
          onReversePosition={() => void handleReversePosition(activeTicker)}
          onExportLora={() => void handleExportLora()}
          onToggleKillSwitch={() => void handleToggleKillSwitch()}
          onResetPaper={() => void handleResetPaper()}
          profiles={modulesStatus?.profiles ?? []}
          workspaces={workspaces}
          activeProfileId={modulesStatus?.active_profile ?? null}
          activeWorkspaceId={activeWorkspace.id}
          onApplyProfile={(profileId) => void handleApplyProfile(profileId)}
          onSelectWorkspace={setActiveWorkspaceId}
          onOpenExtensionsHub={handleOpenExtensionsHub}
          onOpenJournal={() => setUnifiedJournalOpen(true)}
          onCreateAlert={() => setNotifDrawerOpen(true)}
          onToggleCopilot={() => setCopilotOpen((prev) => !prev)}
          onOpenHotkeys={() => setHotkeysModalOpen(true)}
          onOpenPlaybooks={() => setPlaybooksOpen(true)}
          onOpenTraderRules={() => setTraderRulesOpen(true)}
          onOpenQuantInvestigator={() => setQuantInvestigatorOpen(true)}
          onOpenNotifications={() => setNotifDrawerOpen(true)}
          onOpenNotificationSettings={() => { setPreferencesTab("notifications"); setPreferencesOpen(true); }}
          onOpenDailyBrief={() => setDailyBriefOpen(true)}
          onOpenAccountMargin={() => setAccountMarginOpen(true)}
          onOpenCalendar={() => setCalendarOpen(true)}
          onOpenPocket={() => window.dispatchEvent(new Event("tradecursor:open-pocket"))}
          onDownloadDiagnostics={() => void handleDownloadDiagnostics()}
          onOpenWidgetCatalog={() => window.dispatchEvent(new Event("tradecursor:open-widget-catalog"))}
          onApplyLayoutPreset={(presetId) =>
            window.dispatchEvent(new CustomEvent("tradecursor:apply-layout-preset", { detail: { presetId } }))
          }
          onResetLayout={() => window.dispatchEvent(new Event("tradecursor:reset-layout"))}
          onPopOutModule={(widget) => {
            void openDetachedModuleWindow({
              widget,
              ticker: activeTicker,
              tf: timeframe,
              link: MODULE_WINDOW_DEFAULTS[widget].supportsLinkGroup ? "blue" : "none",
            }).then((res) => {
              if (res === "noop") {
                pushEvent(
                  "warn",
                  "Не удалось открыть отдельное окно (всплывающие окна заблокированы).",
                );
              }
            });
          }}
        />
        </Suspense>
      )}

      {accountMarginOpen && (
        <Suspense fallback={null}>
          <AccountMarginModal brokerMode={activeBrokerMode} onClose={() => setAccountMarginOpen(false)} onAccountChanged={async () => { await Promise.all([refreshPortfolioAndBroker(), refreshTradingData()]); }} onMarginChange={(value) => setMarginStatus(value?.margin_status === "CAUTION" || value?.margin_status === "MARGIN_CALL" ? value.margin_status : null)} onFlattenAll={() => { setAccountMarginOpen(false); setFlattenAllOpen(true); }} />
        </Suspense>
      )}
      {replaceOrder && (
        <Suspense fallback={null}>
          <OrderReplaceModal order={replaceOrder} brokerMode={activeBrokerMode} initialPrice={replaceInitialPrice} onClose={() => { setReplaceOrder(null); setReplaceInitialPrice(undefined); }} onReplaced={refreshTradingData} />
        </Suspense>
      )}
      {positionAction && <Suspense fallback={null}><PositionActionModal position={positionAction} brokerMode={activeBrokerMode} onClose={() => setPositionAction(null)} onCompleted={refreshTradingData} /></Suspense>}
      {stopAction && <Suspense fallback={null}><StopActionModal stop={stopAction.stop} brokerMode={activeBrokerMode} initialPrice={stopAction.price} initialAction={stopAction.action} onClose={() => setStopAction(null)} onCompleted={async () => { await refreshTradingData(); setConditionalOrdersRefreshKey((key) => key + 1); }} /></Suspense>}
      {flattenAllOpen && <Suspense fallback={null}><FlattenAllModal brokerMode={activeBrokerMode} onClose={() => setFlattenAllOpen(false)} onCompleted={async () => { await Promise.all([refreshPortfolioAndBroker(), refreshTradingData()]); setConditionalOrdersRefreshKey((key) => key + 1); }} /></Suspense>}
      {calendarOpen && <Suspense fallback={null}><PortfolioCalendarModal onClose={() => setCalendarOpen(false)} onSelectTicker={(ticker) => { handleSelectTickerSynced(ticker); setCalendarOpen(false); }} /></Suspense>}

      {dailyBriefOpen && (
        <Suspense fallback={null}>
          <DailyBriefModal open onClose={() => setDailyBriefOpen(false)} />
        </Suspense>
      )}

      {unifiedJournalOpen && (
        <Suspense fallback={null}>
          <TradeJournalPanel open onClose={() => setUnifiedJournalOpen(false)} onJournalEvent={pushEvent} />
        </Suspense>
      )}

      {extensionsModalOpen && (
        <Suspense fallback={null}>
          <ExtensionsHubModal
            open
            initialTab={extensionsInitialTab}
            modulesStatus={modulesStatus}
            activeTicker={activeTicker}
            onClose={() => setExtensionsModalOpen(false)}
            onModulesChanged={(next) => {
              setModulesStatus(next);
              setPluginOverlaysVersion((v) => v + 1);
            }}
            onPluginsChanged={() => setPluginOverlaysVersion((v) => v + 1)}
          />
        </Suspense>
      )}

      {conditionalModalOpen && (
        <Suspense fallback={null}>
        <ConditionalOrdersModal
          open={conditionalModalOpen}
          initialTicker={conditionalModalTicker}
          referencePrice={conditionalReferencePrice}
          tradingHalted={tradingHalted}
          brokerMode={activeBrokerMode}
          onClose={() => setConditionalModalOpen(false)}
          onChanged={() => setConditionalOrdersRefreshKey((k) => k + 1)}
        />
        </Suspense>
      )}

      {hotkeysModalOpen && (
        <Suspense fallback={null}>
        <HotkeysModal
          open={hotkeysModalOpen}
          bindings={hotkeyBindings}
          onSave={async (next) => {
            const saved = await updateHotkeys(next);
            setHotkeyBindings(saved.bindings);
            pushEvent("ok", "Горячие клавиши сохранены");
          }}
          onOpenEditor={() => { setHotkeysModalOpen(false); setPreferencesTab("hotkeys"); setPreferencesOpen(true); }}
          onClose={() => setHotkeysModalOpen(false)}
        />
        </Suspense>
      )}

      {preferencesOpen && (
        <Suspense fallback={null}>
          <PreferencesModal
            initialTab={preferencesTab}
            hotkeys={hotkeyBindings}
            onHotkeysChanged={setHotkeyBindings}
            onSettingsChanged={setNotificationSettings}
            onRefreshImported={async () => {
              const [mods, spaces, hotkeys] = await Promise.all([fetchModulesStatus(), fetchWorkspaces(), fetchHotkeys()]);
              setModulesStatus(mods); setWorkspaces(spaces.workspaces); setHotkeyBindings(hotkeys.bindings);
            }}
            onClose={() => setPreferencesOpen(false)}
          />
        </Suspense>
      )}

      {notifDrawerOpen && (
        <Suspense fallback={null}>
          <NotificationCenterDrawer
            open={notifDrawerOpen}
            items={inboxItems}
            unreadCount={inboxUnreadCount}
            unreadByCategory={inboxUnreadByCategory}
            preferences={inboxPrefs}
            loading={inboxLoading}
            error={inboxError}
            categoryFilter={inboxCategory}
            onlyMyTickers={inboxOnlyMyTickers}
            onChangeCategory={setInboxCategory}
            onToggleOnlyMyTickers={() => setInboxOnlyMyTickers((v) => !v)}
            onClose={() => setNotifDrawerOpen(false)}
            onMarkAllRead={handleMarkAllInboxRead}
            onSelectItem={handleSelectInboxItem}
            onToggleDnd={handleToggleInboxDnd}
            onUpdateCategoryPref={handleUpdateInboxCatPref}
          />
        </Suspense>
      )}

      {alertToasts.length > 0 && (
        <div
          data-testid="alert-toasts"
          className="fixed top-14 right-4 z-[80] flex flex-col gap-1.5 max-w-[340px]"
        >
          {alertToasts.map((toast) => (
            <div
              key={toast.id}
              data-testid={`alert-toast-${toast.id}`}
              className="rounded-lg border border-amber-500/35 bg-[#18181B]/95 backdrop-blur-md px-3 py-2 shadow-2xl shadow-black/70 flex items-start gap-2 text-[11px] text-[#FAFAFA]"
            >
              <Bell className="h-3.5 w-3.5 text-amber-400 shrink-0 mt-0.5" />
              <div className="flex-1 min-w-0 leading-snug">{toast.message}</div>
              <button
                type="button"
                aria-label="Закрыть уведомление"
                onClick={() =>
                  setAlertToasts((prev) => prev.filter((item) => item.id !== toast.id))
                }
                className="h-4 w-4 rounded hover:bg-white/[0.1] flex items-center justify-center text-[#A1A1AA] shrink-0 cursor-pointer"
              >
                <X className="h-3 w-3" />
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export default App;
