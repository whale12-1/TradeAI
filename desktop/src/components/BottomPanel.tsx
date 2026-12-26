import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { ArrowLeftRight, ChevronDown, ChevronUp, Download, Plus, ScrollText, Settings, Shield, XCircle } from "lucide-react";
import { Button, IconButton } from "./ui";
import { AccountXrayTab } from "./AccountXrayTab";
import { AlertsPanel } from "./AlertsPanel";
import { DomProPanel } from "./dom/DomProPanel";
const BacktestLabTab = lazy(() => import("./BacktestLabTab").then((module) => ({ default: module.BacktestLabTab })));
const TransactionPocketPanel = lazy(() => import("./pocket/TransactionPocketPanel").then((module) => ({ default: module.TransactionPocketPanel })));
const TransactionsLedgerPanel = lazy(() => import("./execution/TransactionsLedgerPanel").then((module) => ({ default: module.TransactionsLedgerPanel })));
import { BotsTournamentTab } from "./BotsTournamentTab";
import { MlDiagnosticsTab } from "./MlDiagnosticsTab";
import { NewsIntelligencePanel } from "./news/NewsIntelligencePanel";
import { OrderTicketPanel } from "./OrderTicketPanel";
import { OrderDiffCard } from "./OrderDiffCard";
import { TradeJournalView } from "./TradeJournalView";
import {
  cancelAllConditionalOrders,
  cancelConditionalOrder,
  downloadAuditExport,
  fetchConditionalOrders,
  fetchNews,
  fetchRiskAudit,
} from "../lib/api";
import {
  decimalCompare,
  decimalSign,
  formatPercent,
  formatPrice,
  formatRub,
  formatSignedRub,
  formatTimeShort,
  formatVolume,
  toChartNumber,
} from "../lib/format";
import { cancelOtoOrder, fetchOtoOrders } from "../lib/otoApi";
import type {
  ActiveOrder,
  AlertEventView,
  AlertView,
  BacktestTrade,
  BotLiveSignal,
  BrokerTransactionView,
  ChartAnnotation,
  ConditionalOrderStatus,
  ConditionalOrderView,
  HardwareTelemetry,
  LinkGroup,
  MarketRegimeView,
  MarketStats,
  MicrostructureSnapshot,
  MlDiagnosticsStatus,
  OrderDiffStatus,
  OrderDiffView,
  Orderbook,
  OrderbookLevel,
  OrderbookWall,
  OtoOrderStatus,
  OtoOrderView,
  RiskAuditEventView,
  RiskCheckSeverity,
  RiskLimits,
  RiskLimitsUpdatePayload,
  TapePrint,
  TradeRecordView,
} from "../types/api";

type BottomTab =
  | "orderbook"
  | "orders"
  | "alerts"
  | "ml"
  | "backtest"
  | "xray"
  | "news"
  | "journal"
  | "bots"
  | "pocket"
  | "transactions";
type JournalSubTab = "trades" | "diffs" | "risk_audit" | "events";
type OrdersSubTab = "regular" | "conditional" | "oto";

export interface SessionEvent {
  id: number;
  ts: string;
  level: "info" | "warn" | "ok";
  text: string;
}

export interface BottomPanelProps {
  ticker: string;
  orderbook: Orderbook | null;
  microstructure?: MicrostructureSnapshot | null;
  tape?: TapePrint[];
  activeOrders?: ActiveOrder[];
  onCancelOrder?: (orderId: string) => Promise<void> | void;
  onCancelAllOrders?: () => Promise<void> | void;
  onJournalEvent?: (level: "info" | "warn" | "ok", text: string) => void;
  height?: number;
  hardware: HardwareTelemetry | null;
  mlStatus: MlDiagnosticsStatus | null;
  marketStats: MarketStats | undefined;
  events: SessionEvent[];
  trades?: TradeRecordView[];
  orderDiffs?: OrderDiffView[];
  riskLimits?: RiskLimits | null;
  onSaveRiskLimits?: (payload: RiskLimitsUpdatePayload) => Promise<void>;
  onSelectOrderDiff?: (diff: OrderDiffView) => void;
  onApproveOrderDiff?: (diffId: string) => Promise<void>;
  onRejectOrderDiff?: (diffId: string) => Promise<void>;
  tradingHalted?: boolean;
  regimes?: Record<string, MarketRegimeView>;
  onShowNoiseBound?: (annotations: ChartAnnotation[]) => void;
  onShowBacktestTrades?: (trades: BacktestTrade[] | null, ticker: string) => void;
  showingBacktestTrades?: boolean;
  selectionStartDate?: string | null;
  selectionEndDate?: string | null;
  feedStatus?: string | null;
  simulatorEnabled?: boolean;
  onToggleSimulator?: (enabled: boolean) => Promise<void> | void;
  onNewsUpdated?: () => void;
  onAskCopilot?: (prompt: string) => void;
  onSelectTicker?: (ticker: string) => void;
  /** Stage 22-2B — screener ticker dropped onto DOM Pro switches the instrument only. */
  onDropTicker?: (ticker: string) => void;
  enabledModules?: string[] | null;
  onOpenConditionalOrderModal?: (ticker?: string) => void;
  conditionalOrdersRefreshKey?: number;
  onOrderbookPriceClick?: (side: "BID" | "ASK", price: string, lots?: number) => void;
  domLinkGroup?: LinkGroup;
  onChangeDomLinkGroup?: (group: LinkGroup) => void;
  onFlattenPosition?: (ticker: string) => Promise<void> | void;
  onReversePosition?: (ticker: string) => Promise<void> | void;
  onOrderDiffCreated?: (diff: OrderDiffView) => void;
  brokerError?: string | null;
  brokerMode?: import("../types/api").BrokerMode;
  activePosition?: import("../types/api").Position | null;
  liveBotSignals?: BotLiveSignal[];
  liveTransactionEvents?: BrokerTransactionView[];
  onAcceptBotSignal?: (signal: BotLiveSignal) => void;
  alerts?: AlertView[];
  alertEvents?: AlertEventView[];
  lastPrice?: string | null;
  alertSoundEnabled?: boolean;
  onToggleAlertSound?: () => void;
  onRefreshAlerts?: () => Promise<void> | void;
  onReplaceOrder?: (order: ActiveOrder, initialPrice?: string) => void;
  onReplaceStop?: (stop: ConditionalOrderView, initialPrice?: string) => void;
  onForceExecuteStop?: (stop: ConditionalOrderView) => void;
  onCancelFiltered?: (filter: { ticker?: string; side?: "BUY" | "SELL"; includeStops: boolean }) => Promise<void> | void;
  onOpenCalendar?: () => void;
  onPositionAction?: (position: import("../types/api").Position) => void;
  pocketRefreshKey?: number;
  onStagePocket?: (item: import("../types/api").PocketItemInput) => Promise<void> | void;
  onPocketExecuted?: () => void;
  /** Fill parent Dockview pane height instead of using fixed bottom-dock pixel height. */
  fillContainer?: boolean;
}

function calcMaxTotal(bids: OrderbookLevel[], asks: OrderbookLevel[]): number {
  let max = 0;
  for (const level of [...bids, ...asks]) {
    const val = toChartNumber(level.total_rub) ?? 0;
    if (val > max) {
      max = val;
    }
  }
  return max;
}

function barWidthPct(level: OrderbookLevel, maxTotal: number): string {
  if (maxTotal <= 0) {
    return "0%";
  }
  const val = toChartNumber(level.total_rub) ?? 0;
  const pct = Math.min(100, Math.max(0, (val / maxTotal) * 100));
  return `${pct.toFixed(1)}%`;
}

function sourceBadgeLabel(
  source: string | undefined,
  feedStatus?: string | null,
  simulatorEnabled?: boolean,
): { label: string; cls: string } {
  if (simulatorEnabled || feedStatus === "simulator" || source === "simulator") {
    return {
      label: "Симулятор",
      cls: "text-[#F59E0B] bg-[var(--color-warn-tint)]",
    };
  }
  if (
    feedStatus === "market_closed" ||
    source === "market_closed" ||
    source === "moex_replay"
  ) {
    return {
      label: "Биржа закрыта · пауза",
      cls: "text-[var(--text-secondary)] bg-white/[0.05]",
    };
  }
  if (feedStatus === "broker_degraded") {
    return {
      label: "Брокер недоступен",
      cls: "text-[#EF4444] bg-[var(--color-down-tint)]",
    };
  }
  if (!source) {
    return { label: "—", cls: "text-[var(--text-muted)] bg-white/[0.03]" };
  }
  if (source === "moex_live" || source === "tinvest_live") {
    return { label: source, cls: "text-[#22C55E] bg-[var(--color-up-tint)]" };
  }
  if (source === "tinvest_sandbox") {
    return { label: source, cls: "text-[#F59E0B] bg-[var(--color-warn-tint)]" };
  }
  return { label: source, cls: "text-[var(--text-secondary)] bg-white/[0.05]" };
}

/** Compact venue label for DOM badges: server-side (broker) vs local terminal stop. */
function venueInfo(venue: string | undefined): { short: string; full: string } {
  return venue === "BROKER_SERVER"
    ? { short: "Серв", full: "Серверная (брокер) — BROKER_SERVER: переживёт выключение ПК" }
    : { short: "Лок", full: "Локальная (терминал) — LOCAL_TERMINAL: не сработает при выключении ПК" };
}

function conditionalStatusClass(status: ConditionalOrderStatus): string {
  if (status === "ACTIVE") {
    return "border-emerald-500/25 bg-[#22C55E]/[0.12] text-emerald-400";
  }
  if (status === "DRAFT") {
    return "border-blue-500/25 bg-[#3B82F6]/[0.12] text-blue-400";
  }
  if (status === "TRIGGERED") {
    return "border-amber-500/25 bg-[#F59E0B]/[0.12] text-amber-400";
  }
  if (status === "FILLED") {
    return "border-white/[0.1] bg-white/[0.06] text-[#FAFAFA]";
  }
  if (status === "REJECTED") {
    return "border-red-500/25 bg-[#EF4444]/[0.12] text-red-400";
  }
  return "border-white/[0.07] bg-white/[0.04] text-[#A1A1AA]";
}

function isConditionalCancellable(status: ConditionalOrderStatus): boolean {
  return status === "DRAFT" || status === "ACTIVE" || status === "TRIGGERED";
}

function diffStatusClass(status: OrderDiffStatus): string {
  if (status === "APPROVED_EXECUTED") {
    return "border-emerald-500/25 bg-[#22C55E]/[0.12] text-emerald-400";
  }
  if (status === "REJECTED" || status === "EXPIRED") {
    return "border-white/[0.07] bg-white/[0.04] text-[#71717A]";
  }
  return "border-blue-500/25 bg-[#3B82F6]/[0.12] text-blue-400";
}

function verdictClass(verdict: RiskCheckSeverity): string {
  if (verdict === "OK") {
    return "border-emerald-500/40 bg-emerald-500/10 text-emerald-300";
  }
  if (verdict === "WARN") {
    return "border-amber-500/40 bg-amber-500/10 text-amber-300";
  }
  return "border-red-500/40 bg-red-500/15 text-red-300";
}

function toRuDecimalInput(raw: string | null | undefined): string {
  if (!raw) {
    return "";
  }
  return raw.replace(".", ",");
}

function normalizeDecimalField(raw: string): string | null {
  const cleaned = raw.trim().replace(/\s+/g, "").replace(",", ".");
  if (!/^\d+(?:\.\d+)?$/.test(cleaned)) {
    return null;
  }
  return cleaned;
}

function normalizeIntegerField(raw: string): number | null {
  const cleaned = raw.trim().replace(/\s+/g, "");
  if (!/^\d+$/.test(cleaned)) {
    return null;
  }
  const num = Number(cleaned);
  return Number.isSafeInteger(num) ? num : null;
}

function formatDecimalRu(value: string | number | null | undefined, decimals = 1): string {
  const formatted = formatPercent(value, false, decimals);
  return formatted === "—" ? "—" : formatted.replace(/%$/, "");
}

function formatSignedDecimalRu(value: string | number | null | undefined, decimals = 2): string {
  const formatted = formatPercent(value, true, decimals);
  return formatted === "—" ? "—" : formatted.replace(/%$/, "");
}

function findMatchingWall(
  walls: OrderbookWall[],
  side: "BID" | "ASK",
  price: string,
): OrderbookWall | undefined {
  if (walls.length === 0) {
    return undefined;
  }
  const priceNum = toChartNumber(price);
  return walls.find((w) => {
    if (w.side !== side) {
      return false;
    }
    if (w.price === price) {
      return true;
    }
    const wallNum = toChartNumber(w.price);
    return priceNum !== undefined && wallNum !== undefined && wallNum === priceNum;
  });
}

function imbalanceBarWidths(ratio: string | null | undefined): {
  bidPct: string;
  askPct: string;
} {
  const num = toChartNumber(ratio);
  if (num === undefined) {
    return { bidPct: "50%", askPct: "50%" };
  }
  const clamped = Math.max(-1, Math.min(1, num));
  const bid = ((clamped + 1) / 2) * 100;
  return {
    bidPct: `${bid.toFixed(1)}%`,
    askPct: `${(100 - bid).toFixed(1)}%`,
  };
}

export function BottomPanel({
  ticker,
  orderbook,
  microstructure = null,
  tape = [],
  activeOrders = [],
  onCancelOrder,
  onCancelAllOrders,
  onJournalEvent,
  height,
  fillContainer = false,
  hardware,
  mlStatus,
  marketStats,
  events,
  trades = [],
  orderDiffs = [],
  riskLimits = null,
  onSaveRiskLimits,
  onSelectOrderDiff,
  onApproveOrderDiff,
  onRejectOrderDiff,
  tradingHalted = false,
  regimes,
  onShowNoiseBound,
  onShowBacktestTrades,
  showingBacktestTrades = false,
  selectionStartDate = null,
  selectionEndDate = null,
  feedStatus = null,
  simulatorEnabled = false,
  onToggleSimulator,
  onNewsUpdated,
  onAskCopilot,
  onSelectTicker,
  onDropTicker,
  enabledModules = null,
  onOpenConditionalOrderModal,
  conditionalOrdersRefreshKey = 0,
  onOrderbookPriceClick,
  domLinkGroup = "blue",
  onChangeDomLinkGroup,
  onFlattenPosition,
  onReversePosition,
  onOrderDiffCreated,
  brokerError = null,
  brokerMode = "paper",
  activePosition = null,
  liveBotSignals = [],
  liveTransactionEvents = [],
  onAcceptBotSignal,
  alerts = [],
  alertEvents = [],
  lastPrice = null,
  alertSoundEnabled = false,
  onToggleAlertSound,
  onRefreshAlerts,
  onReplaceOrder,
  onReplaceStop,
  onForceExecuteStop,
  onCancelFiltered,
  onOpenCalendar,
  onPositionAction,
  pocketRefreshKey = 0,
  onStagePocket,
  onPocketExecuted,
}: BottomPanelProps) {
  const [ticketOpen, setTicketOpen] = useState(false);
  const [domProOpen, setDomProOpen] = useState(false);
  const [domSettingsOpen, setDomSettingsOpen] = useState(false);
  const [actionsOverflowOpen, setActionsOverflowOpen] = useState(false);
  const [isNarrowBar, setIsNarrowBar] = useState(false);
  const panelSectionRef = useRef<HTMLElement | null>(null);
  const actionsOverflowRef = useRef<HTMLDivElement | null>(null);
  const domSettingsRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = panelSectionRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const obs = new ResizeObserver((entries) => {
      const w = entries[0]?.contentRect.width ?? 0;
      if (w > 0) setIsNarrowBar(w <= 820);
    });
    obs.observe(el);
    return () => obs.disconnect();
  }, []);

  useEffect(() => {
    if (!actionsOverflowOpen) return;
    const onDown = (ev: MouseEvent) => {
      if (actionsOverflowRef.current && !actionsOverflowRef.current.contains(ev.target as Node)) {
        setActionsOverflowOpen(false);
      }
    };
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") setActionsOverflowOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [actionsOverflowOpen]);
  const [execBusy, setExecBusy] = useState<"flatten" | "reverse" | null>(null);
  // Stage 13B — DOM Pro lots, drag-and-drop, Time & Sales filter, Risk Audit
  const [domLots, setDomLots] = useState<number>(1);
  const [domCustomLots, setDomCustomLots] = useState<string>("1");
  const [domDragError, setDomDragError] = useState<string | null>(null);
  const [draggingOrder, setDraggingOrder] = useState<{
    kind: "limit" | "conditional";
    id: string;
  } | null>(null);
  const [tapeMinNotional, setTapeMinNotional] = useState<string>("");
  const [riskAuditItems, setRiskAuditItems] = useState<RiskAuditEventView[]>([]);
  const [exportBusy, setExportBusy] = useState(false);
  const allModulesEnabled = enabledModules === null || enabledModules === undefined;
  const intradayEnabled = allModulesEnabled || enabledModules.includes("intraday_micro");
  const mlXrayEnabled = allModulesEnabled || enabledModules.includes("ml_xray");
  const newsEnabled = allModulesEnabled || enabledModules.includes("news_blackbox");
  const conditionalOrdersEnabled =
    allModulesEnabled || enabledModules.includes("conditional_orders");
  const botRunnerEnabled = allModulesEnabled || enabledModules.includes("bot_runner");
  const executionProEnabled =
    allModulesEnabled || enabledModules.includes("execution_pro");
  const isReadOnly = brokerMode === "tinvest_readonly";
  const orderbookClickable = executionProEnabled && Boolean(onOrderbookPriceClick) && !isReadOnly;

  const visibleTabs = useMemo(() => {
    const allTabs: [BottomTab, string, string][] = [
      ["orderbook", "Стакан", "bottom-tab-orderbook"],
      ["orders", "Заявки", "tab-orders"],
      ["pocket", "Карман", "bottom-tab-pocket"],
      ["transactions", "Транзакции", "bottom-tab-transactions"],
      ["alerts", "Алерты", "bottom-tab-alerts"],
      ["ml", "ML", "bottom-tab-ml"],
      ["backtest", "Бэктест", "bottom-tab-backtest"],
      ["xray", "Рентген", "bottom-tab-xray"],
      ["news", "Новости", "bottom-tab-news"],
      ["journal", "Журнал", "bottom-tab-journal"],
      ["bots", "Боты", "bottom-tab-bots"],
    ];
    return allTabs.filter(([id]) => {
      if (id === "orderbook") return intradayEnabled;
      if (id === "ml" || id === "backtest" || id === "xray") return mlXrayEnabled;
      if (id === "news") return newsEnabled;
      if (id === "bots") return botRunnerEnabled;
      return true;
    });
  }, [intradayEnabled, mlXrayEnabled, newsEnabled, botRunnerEnabled]);

  const [tab, setTab] = useState<BottomTab>(() => visibleTabs[0]?.[0] ?? "orders");
  const [expanded, setExpanded] = useState(false);
  const [highShockCount, setHighShockCount] = useState(0);
  const [newsRefreshTick, setNewsRefreshTick] = useState(0);
  const [journalSubTab, setJournalSubTab] = useState<JournalSubTab>("trades");
  const [ordersSubTab, setOrdersSubTab] = useState<OrdersSubTab>("regular");
  const [conditionalOrders, setConditionalOrders] = useState<ConditionalOrderView[]>([]);
  const [conditionalLoading, setConditionalLoading] = useState(false);
  const [conditionalError, setConditionalError] = useState<string | null>(null);
  const [cancellingCondId, setCancellingCondId] = useState<string | null>(null);
  const [cancellingAllCond, setCancellingAllCond] = useState(false);
  const [otoOrders, setOtoOrders] = useState<OtoOrderView[]>([]);
  const [otoLoading, setOtoLoading] = useState(false);
  const [otoError, setOtoError] = useState<string | null>(null);
  const [cancellingOtoId, setCancellingOtoId] = useState<string | null>(null);
  const otoAbortRef = useRef<AbortController | null>(null);
  const [diffBusyId, setDiffBusyId] = useState<string | null>(null);
  const [diffError, setDiffError] = useState<string | null>(null);
  const [cancellingOrderId, setCancellingOrderId] = useState<string | null>(null);
  const [cancellingAllOrders, setCancellingAllOrders] = useState(false);

  useEffect(() => {
    if (!domSettingsOpen) {
      return;
    }
    const onPointerDown = (e: MouseEvent) => {
      if (domSettingsRef.current && !domSettingsRef.current.contains(e.target as Node)) {
        setDomSettingsOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setDomSettingsOpen(false);
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [domSettingsOpen]);

  useEffect(() => {
    if (!visibleTabs.some(([id]) => id === tab)) {
      setTab(visibleTabs[0]?.[0] ?? "orders");
    }
  }, [visibleTabs, tab]);

  useEffect(() => {
    const openPocket = () => setTab("pocket");
    window.addEventListener("tradecursor:open-pocket", openPocket);
    return () => window.removeEventListener("tradecursor:open-pocket", openPocket);
  }, []);

  const riskAuditAbortRef = useRef<AbortController | null>(null);
  const conditionalAbortRef = useRef<AbortController | null>(null);

  const loadRiskAudit = useCallback(async () => {
    riskAuditAbortRef.current?.abort();
    const controller = new AbortController();
    riskAuditAbortRef.current = controller;
    try {
      const res = await fetchRiskAudit({ limit: 150 }, controller.signal);
      if (!controller.signal.aborted && mountedRef.current) {
        setRiskAuditItems(res.items ?? []);
      }
    } catch {
      // Ignore transient audit load errors
    }
  }, []);

  useEffect(() => {
    if (tab === "journal" && journalSubTab === "risk_audit") {
      void loadRiskAudit();
    }
  }, [tab, journalSubTab, loadRiskAudit, orderDiffs.length]);

  const handleDropOrderOnPrice = (targetPrice: string) => {
    if (!draggingOrder) return;
    const dragged = draggingOrder;
    setDraggingOrder(null);
    setDomDragError(null);
    if (dragged.kind === "limit") {
      const order = activeOrders.find((item) => item.id === dragged.id);
      if (order) onReplaceOrder?.(order, targetPrice);
      return;
    }
    const stop = conditionalOrders.find((item) => item.id === dragged.id);
    if (stop) onReplaceStop?.(stop, targetPrice);
  };

  const handleAuditExport = async (
    kind: "trades" | "orders" | "risk_audit",
    fmt: "csv" | "json",
  ) => {
    setExportBusy(true);
    setDiffError(null);
    try {
      const filename = await downloadAuditExport(kind, fmt);
      if (mountedRef.current) onJournalEvent?.("ok", `Экспортирован журнал: ${filename}`);
    } catch (err) {
      if (mountedRef.current) {
        setDiffError(err instanceof Error ? err.message : "Ошибка экспорта журнала");
      }
    } finally {
      if (mountedRef.current) setExportBusy(false);
    }
  };

  const matchingActiveLimits = useMemo(
    () =>
      activeOrders.filter(
        (o) => o.ticker.toUpperCase() === ticker.toUpperCase() && o.status === "ACTIVE",
      ),
    [activeOrders, ticker],
  );
  const matchingActiveConds = useMemo(
    () =>
      conditionalOrders.filter(
        (c) => c.ticker.toUpperCase() === ticker.toUpperCase() && c.status === "ACTIVE",
      ),
    [conditionalOrders, ticker],
  );
  const filteredTape = useMemo(() => {
    if (!tapeMinNotional) return tape;
    return tape.filter((p) => {
      const cmp = decimalCompare(p.notional_rub, tapeMinNotional);
      return cmp !== null && cmp >= 0;
    });
  }, [tape, tapeMinNotional]);
  const latestDomDraft = useMemo(
    () =>
      orderDiffs.find(
        (diff) =>
          diff.status === "DRAFT" &&
          diff.source === "dom_pro" &&
          diff.ticker.toUpperCase() === ticker.toUpperCase(),
      ) ?? null,
    [orderDiffs, ticker],
  );

  useEffect(() => {
    if (!conditionalOrdersEnabled && ordersSubTab === "conditional") {
      setOrdersSubTab("regular");
    }
  }, [conditionalOrdersEnabled, ordersSubTab]);

  const [perTradeInput, setPerTradeInput] = useState(() =>
    toRuDecimalInput(riskLimits?.max_risk_per_trade_pct),
  );
  const [positionWeightInput, setPositionWeightInput] = useState(() =>
    toRuDecimalInput(riskLimits?.max_position_weight_pct ?? riskLimits?.max_position_pct),
  );
  const [dailyLossInput, setDailyLossInput] = useState(() =>
    toRuDecimalInput(riskLimits?.daily_loss_limit_pct),
  );
  const [maxTradesInput, setMaxTradesInput] = useState(() =>
    riskLimits?.max_trades_per_day !== undefined ? String(riskLimits.max_trades_per_day) : "",
  );
  const [cooldownLossesInput, setCooldownLossesInput] = useState(() =>
    riskLimits?.cooldown_losses_trigger !== undefined
      ? String(riskLimits.cooldown_losses_trigger)
      : "",
  );
  const [cooldownMinutesInput, setCooldownMinutesInput] = useState(() =>
    riskLimits?.cooldown_minutes !== undefined ? String(riskLimits.cooldown_minutes) : "",
  );
  const [stockCommissionInput, setStockCommissionInput] = useState(() =>
    toRuDecimalInput(riskLimits?.stock_commission_pct),
  );
  const [futuresCommissionInput, setFuturesCommissionInput] = useState(() =>
    toRuDecimalInput(riskLimits?.futures_commission_pct),
  );
  const [savingLimits, setSavingLimits] = useState(false);
  const [limitsMessage, setLimitsMessage] = useState<{ kind: "ok" | "err"; text: string } | null>(
    null,
  );
  /**
   * Stage 22-3B — master anti-tilt toggle (`PUT /api/v1/risk/settings`
   * `antitilt_enabled` + optional audited `antitilt_reason`).
   */
  const [antitiltEnabled, setAntitiltEnabled] = useState(riskLimits?.antitilt_enabled !== false);
  const [antitiltReasonInput, setAntitiltReasonInput] = useState("");
  const [antitiltBusy, setAntitiltBusy] = useState(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      riskAuditAbortRef.current?.abort();
      conditionalAbortRef.current?.abort();
      otoAbortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    if (!newsEnabled) {
      setHighShockCount(0);
      return;
    }
    const controller = new AbortController();
    fetchNews({ shock_level: "HIGH", hours: 1, limit: 50 }, controller.signal)
      .then((res) => {
        if (!controller.signal.aborted && mountedRef.current) {
          setHighShockCount(res?.count ?? res?.items?.length ?? 0);
        }
      })
      .catch(() => {
        // Ignore badge fetch errors silently so panel stays responsive offline
      });
    return () => {
      controller.abort();
    };
  }, [newsRefreshTick, newsEnabled]);

  const loadConditionalOrders = useCallback(async () => {
    conditionalAbortRef.current?.abort();
    if (!conditionalOrdersEnabled) {
      setConditionalOrders([]);
      return;
    }
    const controller = new AbortController();
    conditionalAbortRef.current = controller;
    setConditionalLoading(true);
    setConditionalError(null);
    try {
      const res = await fetchConditionalOrders(undefined, controller.signal);
      if (!controller.signal.aborted && mountedRef.current) {
        setConditionalOrders(res?.orders ?? []);
      }
    } catch {
      // Keep panel resilient offline or in partial mock test environments.
    } finally {
      if (!controller.signal.aborted && mountedRef.current) {
        setConditionalLoading(false);
      }
    }
  }, [conditionalOrdersEnabled]);

  useEffect(() => {
    void loadConditionalOrders();
  }, [loadConditionalOrders, conditionalOrdersRefreshKey]);

  useEffect(() => {
    if (tab === "orders" && ordersSubTab === "conditional" && conditionalOrdersEnabled) {
      void loadConditionalOrders();
    }
  }, [tab, ordersSubTab, conditionalOrdersEnabled, loadConditionalOrders]);

  const loadOtoOrders = useCallback(async () => {
    otoAbortRef.current?.abort();
    const controller = new AbortController();
    otoAbortRef.current = controller;
    setOtoLoading(true);
    setOtoError(null);
    try {
      const res = await fetchOtoOrders({ limit: 100 }, controller.signal);
      if (!controller.signal.aborted && mountedRef.current) {
        setOtoOrders(res?.orders ?? []);
      }
    } catch {
      // Keep panel resilient offline or in partial mock test environments.
    } finally {
      if (!controller.signal.aborted && mountedRef.current) {
        setOtoLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    if (tab === "orders" && ordersSubTab === "oto") {
      void loadOtoOrders();
    }
  }, [tab, ordersSubTab, activeOrders.length, loadOtoOrders]);

  useEffect(() => {
    const onOtoUpdated = () => {
      void loadOtoOrders();
    };
    window.addEventListener("tradecursor:oto-updated", onOtoUpdated);
    return () => window.removeEventListener("tradecursor:oto-updated", onOtoUpdated);
  }, [loadOtoOrders]);

  const activeOtoCount = useMemo(
    () => otoOrders.filter((o) => o.status === "ARMED_WAITING_FILL").length,
    [otoOrders],
  );

  const handleCancelOto = async (otoId: string) => {
    setCancellingOtoId(otoId);
    setOtoError(null);
    try {
      await cancelOtoOrder(otoId, true);
      if (mountedRef.current) await loadOtoOrders();
    } catch (err) {
      if (mountedRef.current) {
        setOtoError(err instanceof Error ? err.message : "Не удалось снять OTO-заявку");
      }
    } finally {
      if (mountedRef.current) setCancellingOtoId(null);
    }
  };

  const activeConditionalCount = useMemo(
    () => conditionalOrders.filter((o) => isConditionalCancellable(o.status)).length,
    [conditionalOrders],
  );

  const handleCancelConditional = async (orderId: string) => {
    setCancellingCondId(orderId);
    setConditionalError(null);
    try {
      await cancelConditionalOrder(orderId);
      if (mountedRef.current) await loadConditionalOrders();
    } catch (err) {
      if (mountedRef.current) {
        setConditionalError(err instanceof Error ? err.message : "Не удалось отменить заявку");
      }
    } finally {
      if (mountedRef.current) setCancellingCondId(null);
    }
  };

  const handleCancelAllConditional = async () => {
    setCancellingAllCond(true);
    setConditionalError(null);
    try {
      await cancelAllConditionalOrders();
      if (mountedRef.current) await loadConditionalOrders();
    } catch (err) {
      if (mountedRef.current) {
        setConditionalError(err instanceof Error ? err.message : "Не удалось отменить все заявки");
      }
    } finally {
      if (mountedRef.current) setCancellingAllCond(false);
    }
  };

  const handleNewsUpdated = useCallback(() => {
    setNewsRefreshTick((prev) => prev + 1);
    onNewsUpdated?.();
  }, [onNewsUpdated]);

  useEffect(() => {
    if (!riskLimits) {
      return;
    }
    if (riskLimits.antitilt_enabled !== undefined) {
      setAntitiltEnabled(riskLimits.antitilt_enabled);
    }
    setPerTradeInput(toRuDecimalInput(riskLimits.max_risk_per_trade_pct));
    setPositionWeightInput(
      toRuDecimalInput(riskLimits.max_position_weight_pct ?? riskLimits.max_position_pct),
    );
    setDailyLossInput(toRuDecimalInput(riskLimits.daily_loss_limit_pct));
    if (riskLimits.max_trades_per_day !== undefined) {
      setMaxTradesInput(String(riskLimits.max_trades_per_day));
    }
    if (riskLimits.cooldown_losses_trigger !== undefined) {
      setCooldownLossesInput(String(riskLimits.cooldown_losses_trigger));
    }
    if (riskLimits.cooldown_minutes !== undefined) {
      setCooldownMinutesInput(String(riskLimits.cooldown_minutes));
    }
    if (riskLimits.stock_commission_pct !== undefined) {
      setStockCommissionInput(toRuDecimalInput(riskLimits.stock_commission_pct));
    }
    if (riskLimits.futures_commission_pct !== undefined) {
      setFuturesCommissionInput(toRuDecimalInput(riskLimits.futures_commission_pct));
    }
  }, [riskLimits]);

  const bids = orderbook?.bids ?? [];
  const asks = orderbook?.asks ?? [];
  const walls = useMemo(() => microstructure?.walls ?? [], [microstructure]);
  const imbWidths = useMemo(
    () => imbalanceBarWidths(microstructure?.imbalance_ratio),
    [microstructure?.imbalance_ratio],
  );
  const maxTotal = useMemo(
    () => calcMaxTotal(orderbook?.bids ?? [], orderbook?.asks ?? []),
    [orderbook],
  );
  const badge = sourceBadgeLabel(orderbook?.source, feedStatus, simulatorEnabled);
  const showObSimToggle = Boolean(
    onToggleSimulator &&
      (feedStatus === "market_closed" ||
        simulatorEnabled ||
        feedStatus === "simulator" ||
        orderbook?.source === "market_closed" ||
        orderbook?.source === "moex_replay" ||
        orderbook?.source === "simulator"),
  );

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const handleToggleAntitilt = async () => {
    if (!onSaveRiskLimits || antitiltBusy) {
      return;
    }
    const next = !antitiltEnabled;
    const reason = antitiltReasonInput.trim().slice(0, 500);
    const payload: RiskLimitsUpdatePayload = { antitilt_enabled: next };
    if (reason) {
      payload.antitilt_reason = reason;
    }
    setAntitiltBusy(true);
    setLimitsMessage(null);
    try {
      await onSaveRiskLimits(payload);
      if (!mountedRef.current) return;
      setAntitiltEnabled(next);
      setAntitiltReasonInput("");
      setLimitsMessage({
        kind: "ok",
        text: next ? "Анти-тильт включён" : "Анти-тильт отключён",
      });
    } catch (err) {
      if (!mountedRef.current) return;
      setLimitsMessage({
        kind: "err",
        text: err instanceof Error ? err.message : "Не удалось переключить анти-тильт",
      });
    } finally {
      if (mountedRef.current) setAntitiltBusy(false);
    }
  };

  const handleSaveLimits = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (!onSaveRiskLimits) {
      return;
    }
    const perTrade = normalizeDecimalField(perTradeInput);
    const posWeight = normalizeDecimalField(positionWeightInput);
    const dailyLoss = normalizeDecimalField(dailyLossInput);

    if (perTrade === null || posWeight === null || dailyLoss === null) {
      setLimitsMessage({ kind: "err", text: "Введите неотрицательные числа" });
      return;
    }

    const payload: RiskLimitsUpdatePayload = {
      max_risk_per_trade_pct: perTrade,
      max_position_weight_pct: posWeight,
      daily_loss_limit_pct: dailyLoss,
    };

    if (maxTradesInput.trim() !== "") {
      const parsed = normalizeIntegerField(maxTradesInput);
      if (parsed === null) {
        setLimitsMessage({ kind: "err", text: "Макс. сделок: целое число" });
        return;
      }
      payload.max_trades_per_day = parsed;
    }
    if (cooldownLossesInput.trim() !== "") {
      const parsed = normalizeIntegerField(cooldownLossesInput);
      if (parsed === null) {
        setLimitsMessage({ kind: "err", text: "Стопы подряд: целое число" });
        return;
      }
      payload.cooldown_losses_trigger = parsed;
    }
    if (cooldownMinutesInput.trim() !== "") {
      const parsed = normalizeIntegerField(cooldownMinutesInput);
      if (parsed === null) {
        setLimitsMessage({ kind: "err", text: "Минуты охлаждения: целое число" });
        return;
      }
      payload.cooldown_minutes = parsed;
    }
    if (stockCommissionInput.trim() !== "") {
      const parsed = normalizeDecimalField(stockCommissionInput);
      if (parsed === null) {
        setLimitsMessage({ kind: "err", text: "Проверьте тариф акции %" });
        return;
      }
      payload.stock_commission_pct = parsed;
    }
    if (futuresCommissionInput.trim() !== "") {
      const parsed = normalizeDecimalField(futuresCommissionInput);
      if (parsed === null) {
        setLimitsMessage({ kind: "err", text: "Проверьте тариф FORTS %" });
        return;
      }
      payload.futures_commission_pct = parsed;
    }

    setSavingLimits(true);
    setLimitsMessage(null);
    try {
      await onSaveRiskLimits(payload);
      if (mountedRef.current) setLimitsMessage({ kind: "ok", text: "Лимиты сохранены" });
    } catch (err) {
      if (mountedRef.current) {
        const msg = err instanceof Error ? err.message : "Ошибка сохранения";
        setLimitsMessage({ kind: "err", text: msg });
      }
    } finally {
      if (mountedRef.current) setSavingLimits(false);
    }
  };

  const handleApproveDiff = async (diffId: string) => {
    if (!onApproveOrderDiff) {
      return;
    }
    setDiffBusyId(diffId);
    setDiffError(null);
    try {
      await onApproveOrderDiff(diffId);
    } catch (err) {
      if (mountedRef.current) {
        setDiffError(err instanceof Error ? err.message : "Не удалось исполнить заявку");
      }
    } finally {
      if (mountedRef.current) setDiffBusyId(null);
    }
  };

  const handleRejectDiff = async (diffId: string) => {
    if (!onRejectOrderDiff) {
      return;
    }
    setDiffBusyId(diffId);
    setDiffError(null);
    try {
      await onRejectOrderDiff(diffId);
    } catch (err) {
      setDiffError(err instanceof Error ? err.message : "Не удалось отклонить заявку");
    } finally {
      setDiffBusyId(null);
    }
  };

  const handleCancelOneOrder = async (orderId: string) => {
    if (!onCancelOrder) {
      return;
    }
    setCancellingOrderId(orderId);
    try {
      await onCancelOrder(orderId);
    } finally {
      setCancellingOrderId(null);
    }
  };

  const handleCancelAll = async () => {
    if (!onCancelAllOrders) {
      return;
    }
    setCancellingAllOrders(true);
    try {
      await onCancelAllOrders();
    } finally {
      setCancellingAllOrders(false);
    }
  };

  const panelHeightClass = fillContainer
    ? "flex-1 h-full min-h-0"
    : height !== undefined
      ? "shrink-0"
      : `${expanded ? "h-[390px]" : "h-[232px]"} shrink-0 transition-[height] duration-150`;
  const panelStyle =
    !fillContainer && height !== undefined
      ? { height: expanded ? Math.max(height, 390) : height }
      : undefined;

  return (
    <section
      ref={panelSectionRef}
      style={panelStyle}
      className={`${panelHeightClass} bg-[var(--bg-surface)] flex flex-col min-h-0 overflow-hidden`}
    >
      {/* Flat IDE Header Tabs (VS Code / Cursor / Antigravity style) */}
      <div className="h-9 shrink-0 border-b border-[var(--border-subtle)] px-2.5 flex items-center justify-between gap-2 overflow-hidden">
        <div className="flex items-center gap-0.5 h-full text-[11.5px] min-w-0 flex-1 overflow-x-auto no-scrollbar">
          {visibleTabs.map(([id, label, testId]) => {
            const active = tab === id;
            return (
              <button
                key={id}
                type="button"
                onClick={() => setTab(id)}
                data-testid={testId}
                title={label}
                className={`relative h-full px-2.5 font-medium transition-colors cursor-pointer whitespace-nowrap shrink-0 flex items-center gap-1.5 ${
                  active
                    ? "text-[var(--text-primary)]"
                    : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                }`}
              >
                {id === "orderbook" ? (
                  <span>
                    Стакан<span className="hidden 2xl:inline"> и Лента</span>
                  </span>
                ) : id === "journal" ? (
                  <span>
                    Журнал<span className="hidden 2xl:inline"> и Лимиты</span>
                  </span>
                ) : id === "ml" ? (
                  <span>
                    ML<span className="hidden 2xl:inline">-диагностика</span>
                  </span>
                ) : (
                  <span>{label}</span>
                )}
                {id === "orders" && activeOrders.length > 0 && (
                  <span
                    data-testid="orders-count-badge"
                    className="px-1.5 py-px rounded bg-white/[0.08] text-[9.5px] font-num font-semibold text-[var(--text-primary)] leading-tight"
                  >
                    {activeOrders.length}
                  </span>
                )}
                {id === "alerts" && alerts.filter((a) => a.status === "ACTIVE").length > 0 && (
                  <span
                    data-testid="alerts-count-badge"
                    className="px-1.5 py-px rounded bg-[var(--color-warn-tint)] text-[9.5px] font-num font-semibold text-[#F59E0B] leading-tight"
                  >
                    {alerts.filter((a) => a.status === "ACTIVE").length}
                  </span>
                )}
                {id === "news" && highShockCount > 0 && (
                  <span
                    data-testid="news-high-count-badge"
                    title="HIGH-шоковые новости за последний час"
                    className="px-1.5 py-px rounded bg-[var(--color-warn-tint)] text-[9.5px] font-num font-semibold text-[#F59E0B] leading-tight"
                  >
                    {highShockCount}
                  </span>
                )}
                {active && (
                  <span className="pointer-events-none absolute bottom-0 left-1.5 right-1.5 h-[2px] bg-[var(--color-accent)]" />
                )}
              </button>
            );
          })}
        </div>

        {/* Spread & source */}
        <div className="flex items-center gap-2 text-[10.5px] shrink-0">
          <span className="hidden min-[1360px]:inline text-[var(--text-muted)] whitespace-nowrap">
            <span className="hidden 2xl:inline">{ticker} · Спред: </span>
            <span className="font-num tabular-nums text-[var(--text-primary)]">
              {orderbook?.spread_abs != null ? `${formatPrice(orderbook.spread_abs)} ₽` : "—"}
            </span>{" "}
            <span className="hidden 2xl:inline font-num tabular-nums text-[var(--text-secondary)]">
              ({formatPercent(orderbook?.spread_pct, false, 4)})
            </span>
          </span>
          <span
            className={`px-1.5 py-0.5 rounded text-[10px] font-mono ${badge.cls}`}
            data-testid="orderbook-source-badge"
          >
            {badge.label}
          </span>
          <button
            type="button"
            onClick={() => setExpanded((prev) => !prev)}
            data-testid="bottom-panel-expand-btn"
            title={expanded ? "Свернуть панель" : "Развернуть панель"}
            aria-label={expanded ? "Свернуть панель" : "Развернуть панель"}
            className="h-6 w-6 rounded-md border border-transparent hover:bg-white/[0.06] flex items-center justify-center text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer transition-colors"
          >
            {expanded ? (
              <ChevronDown className="h-3.5 w-3.5" strokeWidth={1.5} />
            ) : (
              <ChevronUp className="h-3.5 w-3.5" strokeWidth={1.5} />
            )}
          </button>
        </div>
      </div>

      {/* Tab Body */}
      {tab === "orderbook" && (
        <div className="flex-1 min-h-0 flex flex-col overflow-hidden">
          {/* Unified Compact DOM Control Bar — execution actions always visible, secondary actions overflow cleanly */}
          <div className="h-8 shrink-0 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 flex items-center justify-between gap-2 text-[10.5px] whitespace-nowrap min-w-0">
            {/* Left: Key Microstructure Metrics (progressively hidden to prevent mid-word clipping) */}
            <div data-testid="microstructure-strip" className="flex items-center gap-2 min-w-0 overflow-hidden">
              <span className="hidden min-[1560px]:inline text-[var(--text-secondary)] shrink-0">
                Спред:{" "}
                <span className="font-num font-medium text-[var(--text-primary)]">
                  {formatDecimalRu(microstructure?.spread_bps, 1)} б.п.
                </span>
              </span>

              <div className="hidden min-[1440px]:flex items-center gap-1.5 shrink-0" title="Дисбаланс Bid/Ask в стакане">
                <div className="w-[40px] h-[5px] rounded-full bg-white/[0.06] overflow-hidden flex shrink-0">
                  <div
                    className="h-full bg-[#22C55E]/75 transition-[width] duration-150"
                    style={{ width: imbWidths.bidPct }}
                  />
                  <div
                    className="h-full bg-[#EF4444]/75 transition-[width] duration-150"
                    style={{ width: imbWidths.askPct }}
                  />
                </div>
                <span className="font-num font-medium text-[var(--text-primary)]">
                  {formatSignedDecimalRu(microstructure?.imbalance_ratio, 2)}
                </span>
              </div>

              <span
                data-testid="tape-cvd-badge"
                title="Кумулятивная дельта сессии (CVD): покупки минус продажи"
                className={`hidden min-[1680px]:inline-flex items-center px-1.5 py-px rounded font-num text-[10px] font-medium shrink-0 ${
                  decimalSign(microstructure?.cvd_rub) === 1
                    ? "bg-[var(--color-up-tint)] text-[#22C55E]"
                    : decimalSign(microstructure?.cvd_rub) === -1
                      ? "bg-[var(--color-down-tint)] text-[#EF4444]"
                      : "bg-white/[0.04] text-[var(--text-secondary)]"
                }`}
              >
                CVD {microstructure?.cvd_lots != null ? `${microstructure.cvd_lots} л.` : "—"} · {formatSignedRub(microstructure?.cvd_rub)}
              </span>

              <span className="hidden 2xl:inline text-[var(--text-secondary)] shrink-0">
                Покупки:{" "}
                <span className="font-num font-medium text-[#22C55E]">
                  {formatPercent(microstructure?.tape_buy_pressure_pct, false, 1)}
                </span>
                <span className="text-[var(--text-muted)] font-num ml-1">
                  · {formatDecimalRu(microstructure?.tape_prints_per_min, 1)}
                  <span className="sr-only"> принтов</span>/мин
                </span>
              </span>

              <span
                className={`hidden 2xl:inline text-[10px] font-num shrink-0 ${
                  walls.length > 0 ? "text-[#F59E0B]" : "text-[var(--text-muted)]"
                }`}
              >
                Плотности: {walls.length}
              </span>
            </div>

            {/* Right: Lots, Settings Popover & Always-Visible Quick Execution Actions */}
            <div data-testid="execution-pro-bar" className="flex items-center gap-1.5 shrink-0">
              <div
                className="inline-flex items-center gap-0.5 rounded-md bg-[var(--bg-elevated)] border border-white/[0.06] p-0.5"
                data-testid="dom-lots-selector"
              >
                {[1, 5, 10].map((preset) => (
                  <button
                    key={preset}
                    type="button"
                    data-testid={`dom-lots-${preset}`}
                    onClick={() => {
                      setDomLots(preset);
                      setDomCustomLots(String(preset));
                    }}
                    className={`h-[18px] px-1.5 rounded text-[10px] font-num cursor-pointer ${
                      domLots === preset
                        ? "bg-[#27272A] text-[#FAFAFA] font-semibold"
                        : "text-[#71717A] hover:text-[#FAFAFA]"
                    }`}
                  >
                    {preset}
                  </button>
                ))}
                <input
                  type="number"
                  min={1}
                  max={10000}
                  data-testid="dom-lots-custom"
                  value={domCustomLots}
                  onChange={(e) => {
                    setDomCustomLots(e.target.value);
                    const n = Number.parseInt(e.target.value, 10);
                    if (Number.isFinite(n) && n >= 1) {
                      setDomLots(n);
                    }
                  }}
                  title="Пользовательское кол-во лотов для клика по стакану"
                  className="w-8 h-[18px] px-1 bg-transparent text-[10px] font-num text-[#FAFAFA] text-right focus:outline-none"
                />
              </div>

              {/* Secondary DOM Settings Popover (link group, tape filter, simulator, densities) */}
              <div className="relative" ref={domSettingsRef}>
                <IconButton
                  size="xs"
                  active={domSettingsOpen}
                  data-testid="dom-settings-btn"
                  aria-expanded={domSettingsOpen}
                  aria-label="Настройки стакана"
                  title="Настройки стакана: группа, фильтр ленты, симулятор, плотности"
                  onClick={() => setDomSettingsOpen((prev) => !prev)}
                >
                  <Settings className="h-3.5 w-3.5" strokeWidth={1.5} />
                </IconButton>

                <div
                  data-testid="dom-settings-popover"
                  className={
                    domSettingsOpen
                      ? "absolute right-0 top-full mt-1.5 w-[236px] rounded-lg border border-white/[0.12] bg-[#18181B] shadow-2xl shadow-black/75 p-2.5 z-40 space-y-2.5 text-[11px]"
                      : "hidden"
                  }
                >
                  <div className="text-[10px] font-semibold uppercase tracking-wider text-[#71717A] pb-1 border-b border-white/[0.07]">
                    Настройки стакана и ленты
                  </div>

                  {onChangeDomLinkGroup && (
                    <label className="flex items-center justify-between gap-2 text-[#A1A1AA]">
                      <span>Цветовая группа</span>
                      <select
                        aria-label="Цветовая группа DOM"
                        data-testid="dom-link-group"
                        value={domLinkGroup}
                        onChange={(e) => onChangeDomLinkGroup(e.target.value as LinkGroup)}
                        className="h-6 px-1.5 rounded-md bg-[#111113] border border-white/[0.08] text-[10.5px] text-[#FAFAFA]"
                      >
                        <option value="none">Без</option>
                        <option value="blue">Синий</option>
                        <option value="green">Зелёный</option>
                        <option value="amber">Янтар.</option>
                      </select>
                    </label>
                  )}

                  <label className="flex items-center justify-between gap-2 text-[#A1A1AA]">
                    <span>Фильтр ленты</span>
                    <select
                      aria-label="Фильтр крупных принтов"
                      data-testid="tape-size-filter"
                      value={tapeMinNotional}
                      onChange={(e) => setTapeMinNotional(e.target.value)}
                      className="h-6 px-1.5 rounded-md bg-[#111113] border border-white/[0.08] text-[10.5px] text-[#FAFAFA]"
                    >
                      <option value="">Лента: все</option>
                      <option value="50000">≥ 50 тыс. ₽</option>
                      <option value="250000">≥ 250 тыс. ₽</option>
                      <option value="1000000">≥ 1 млн ₽</option>
                    </select>
                  </label>

                  <div className="flex items-center justify-between gap-2 text-[#A1A1AA]">
                    <span>Плотности в стакане</span>
                    <span
                      className={`font-num font-medium ${
                        walls.length > 0 ? "text-[#F59E0B]" : "text-[#71717A]"
                      }`}
                    >
                      {walls.length}
                    </span>
                  </div>

                  {showObSimToggle && onToggleSimulator && (
                    <Button
                      variant={simulatorEnabled || feedStatus === "simulator" ? "secondary" : "ghost"}
                      size="xs"
                      data-testid="orderbook-simulator-toggle"
                      aria-pressed={simulatorEnabled || feedStatus === "simulator"}
                      onClick={() =>
                        void onToggleSimulator(!(simulatorEnabled || feedStatus === "simulator"))
                      }
                      className={`w-full ${
                        simulatorEnabled || feedStatus === "simulator"
                          ? "text-[#F59E0B]"
                          : ""
                      }`}
                    >
                      {simulatorEnabled || feedStatus === "simulator"
                        ? "Симулятор: ВКЛ"
                        : "Включить симулятор"}
                    </Button>
                  )}
                </div>
              </div>

              <span className="h-3.5 w-px bg-[var(--border-subtle)] mx-0.5 shrink-0" aria-hidden="true" />

              <Button
                variant={domProOpen ? "secondary" : "ghost"}
                size="xs"
                data-testid="toggle-dom-pro-btn"
                onClick={() => {
                  const next = !domProOpen;
                  setDomProOpen(next);
                  // Stage 22-QA: DOM Pro needs vertical room for its bid/ask ladder.
                  if (next) {
                    setExpanded(true);
                  }
                }}
                title="Переключить QUIK DOM Pro (1R, Auto SL/TP, 1-Click Sandbox/Paper)"
                className="h-[22px] px-2 text-[10.5px]"
              >
                <span>{domProOpen ? "Классика" : "DOM Pro"}</span>
              </Button>

              <Button
                variant={ticketOpen ? "secondary" : "success"}
                size="xs"
                data-testid="toggle-order-ticket-btn"
                onClick={() => setTicketOpen((prev) => !prev)}
                className="h-[22px] px-2 text-[10.5px]"
              >
                <Plus className="h-3 w-3 shrink-0" strokeWidth={1.5} />
                <span>{ticketOpen ? "Скрыть" : `Заявка ${ticker}`}</span>
              </Button>

              {isNarrowBar ? (
                <div className="relative shrink-0" ref={actionsOverflowRef}>
                  <button
                    type="button"
                    data-testid="bottom-actions-overflow-btn"
                    aria-expanded={actionsOverflowOpen}
                    aria-haspopup="menu"
                    onClick={() => setActionsOverflowOpen((v) => !v)}
                    className="h-[22px] px-2 rounded text-[10.5px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-white/[0.06] cursor-pointer whitespace-nowrap"
                  >
                    Действия ▾
                  </button>
                  {actionsOverflowOpen && (
                    <div
                      role="menu"
                      data-testid="bottom-actions-overflow-menu"
                      className="absolute right-0 top-full mt-1 z-[85] w-[196px] rounded-lg border border-[var(--border-strong)] bg-[var(--bg-elevated)] p-1 shadow-2xl shadow-black/75 space-y-0.5 text-[11px]"
                    >
                      {onFlattenPosition && (
                        <button
                          type="button"
                          role="menuitem"
                          data-testid="btn-flatten-position"
                          disabled={tradingHalted || execBusy !== null || isReadOnly}
                          onClick={() => {
                            setActionsOverflowOpen(false);
                            setExecBusy("flatten");
                            Promise.resolve(onFlattenPosition(ticker)).finally(() => {
                              if (mountedRef.current) setExecBusy(null);
                            });
                          }}
                          className="w-full px-2 py-1.5 rounded text-left hover:bg-white/[0.06] disabled:opacity-45 text-[#F59E0B] cursor-pointer"
                        >
                          Flatten {ticker}
                        </button>
                      )}
                      {onReversePosition && (
                        <button
                          type="button"
                          role="menuitem"
                          data-testid="btn-reverse-position"
                          disabled={tradingHalted || execBusy !== null || isReadOnly}
                          onClick={() => {
                            setActionsOverflowOpen(false);
                            setExecBusy("reverse");
                            Promise.resolve(onReversePosition(ticker)).finally(() => {
                              if (mountedRef.current) setExecBusy(null);
                            });
                          }}
                          className="w-full px-2 py-1.5 rounded text-left hover:bg-white/[0.06] disabled:opacity-45 text-[var(--text-primary)] cursor-pointer"
                        >
                          Reverse {ticker}
                        </button>
                      )}
                      {onCancelAllOrders && (
                        <button
                          type="button"
                          role="menuitem"
                          data-testid="btn-exec-cancel-all"
                          disabled={cancellingAllOrders || isReadOnly}
                          onClick={() => {
                            setActionsOverflowOpen(false);
                            void handleCancelAll();
                          }}
                          className="w-full px-2 py-1.5 rounded text-left hover:bg-white/[0.06] disabled:opacity-45 text-[#FCA5A5] cursor-pointer"
                        >
                          Cancel All
                        </button>
                      )}
                      {onCancelFiltered && (
                        <button
                          type="button"
                          role="menuitem"
                          data-testid="cancel-filtered-ticker"
                          disabled={isReadOnly}
                          onClick={() => {
                            setActionsOverflowOpen(false);
                            void onCancelFiltered({ ticker, includeStops: true });
                          }}
                          className="w-full px-2 py-1.5 rounded text-left hover:bg-white/[0.06] disabled:opacity-45 text-[var(--text-primary)] cursor-pointer"
                        >
                          Снять {ticker} + стопы
                        </button>
                      )}
                      {activePosition && onPositionAction && (
                        <button
                          type="button"
                          role="menuitem"
                          data-testid="bottom-position-actions"
                          disabled={isReadOnly}
                          onClick={() => {
                            setActionsOverflowOpen(false);
                            onPositionAction(activePosition);
                          }}
                          className="w-full px-2 py-1.5 rounded text-left hover:bg-white/[0.06] disabled:opacity-45 text-[var(--text-primary)] cursor-pointer"
                        >
                          Close / Reverse / SL-TP
                        </button>
                      )}
                      {onOpenCalendar && (
                        <button
                          type="button"
                          role="menuitem"
                          data-testid="open-calendar-btn"
                          onClick={() => {
                            setActionsOverflowOpen(false);
                            onOpenCalendar();
                          }}
                          className="w-full px-2 py-1.5 rounded text-left hover:bg-white/[0.06] text-[var(--text-secondary)] cursor-pointer"
                        >
                          Календарь
                        </button>
                      )}
                    </div>
                  )}
                </div>
              ) : (
                <>
                  {onFlattenPosition && (
                    <Button
                      variant="ghost"
                      size="xs"
                      data-testid="btn-flatten-position"
                      disabled={tradingHalted || execBusy !== null || isReadOnly}
                      onClick={() => {
                        setExecBusy("flatten");
                        Promise.resolve(onFlattenPosition(ticker)).finally(() => {
                          if (mountedRef.current) setExecBusy(null);
                        });
                      }}
                      title={`Flatten: экстренно закрыть всю позицию по ${ticker} по рынку`}
                      className="h-[22px] px-2 text-[10.5px] hover:text-[#F59E0B]"
                    >
                      <span>{execBusy === "flatten" ? "Закрытие…" : "Flatten"}</span>
                    </Button>
                  )}

                  {onReversePosition && (
                    <Button
                      variant="ghost"
                      size="xs"
                      data-testid="btn-reverse-position"
                      disabled={tradingHalted || execBusy !== null || isReadOnly}
                      onClick={() => {
                        setExecBusy("reverse");
                        Promise.resolve(onReversePosition(ticker)).finally(() => {
                          if (mountedRef.current) setExecBusy(null);
                        });
                      }}
                      title={`Reverse: развернуть позицию по ${ticker} (2× в противоположную сторону)`}
                      className="h-[22px] px-2 text-[10.5px]"
                    >
                      <ArrowLeftRight className="h-3 w-3 shrink-0" strokeWidth={1.5} />
                      <span>{execBusy === "reverse" ? "Разворот…" : "Reverse"}</span>
                    </Button>
                  )}

                  {onCancelAllOrders && (
                    <Button
                      variant="danger"
                      size="xs"
                      data-testid="btn-exec-cancel-all"
                      disabled={cancellingAllOrders || isReadOnly}
                      onClick={() => void handleCancelAll()}
                      title="Отменить все активные лимитные и условные заявки"
                      className="h-[22px] px-2 text-[10.5px]"
                    >
                      <XCircle className="h-3 w-3 shrink-0" strokeWidth={1.5} />
                      <span>{cancellingAllOrders ? "Отмена…" : "Cancel All"}</span>
                    </Button>
                  )}
                  {onOpenCalendar && <Button size="xs" variant="ghost" data-testid="open-calendar-btn" onClick={onOpenCalendar}>Календарь</Button>}
                  {activePosition && onPositionAction && <Button size="xs" variant="secondary" data-testid="bottom-position-actions" disabled={isReadOnly} onClick={() => onPositionAction(activePosition)}>Close / Reverse / SL-TP</Button>}
                  {onCancelFiltered && <Button size="xs" variant="ghost" data-testid="cancel-filtered-ticker" disabled={isReadOnly} onClick={() => void onCancelFiltered({ ticker, includeStops: true })}>Снять {ticker} + стопы</Button>}
                </>
              )}

              {brokerError && (
                <span
                  data-testid="broker-degraded-banner"
                  className="text-[10px] text-[#EF4444] truncate max-w-[160px]"
                  title={brokerError}
                >
                  Ошибка: {brokerError}
                </span>
              )}
            </div>
          </div>

          {ticketOpen && onApproveOrderDiff && onRejectOrderDiff && (
            <OrderTicketPanel
              ticker={ticker}
              referencePrice={orderbook?.asks[0]?.price ?? orderbook?.bids[0]?.price ?? null}
              tradingHalted={tradingHalted}
              brokerMode={brokerMode}
              onClose={() => setTicketOpen(false)}
              onDraftCreated={onOrderDiffCreated}
              onApproveDiff={onApproveOrderDiff}
              onRejectDiff={onRejectOrderDiff}
              onShowDiffOnChart={onSelectOrderDiff}
              onStagePocket={onStagePocket}
            />
          )}

          {domProOpen ? (
            <div className="flex-1 min-h-0 flex overflow-hidden">
              <DomProPanel
                ticker={ticker}
                orderbook={orderbook}
                brokerMode={brokerMode}
                tradingHalted={tradingHalted}
                position={activePosition}
                activeOrders={activeOrders}
                conditionalOrders={conditionalOrders}
                onOrderDiffCreated={onOrderDiffCreated}
                onOrderbookPriceClick={onOrderbookPriceClick}
                onCancelOrder={onCancelOrder}
                onFlattenPosition={onFlattenPosition}
                onCancelAllOrders={onCancelAllOrders}
                onJournalEvent={onJournalEvent}
                onPositionAction={onPositionAction}
                onReplaceOrder={onReplaceOrder}
                onReplaceStop={onReplaceStop}
                onDropTicker={onDropTicker ?? onSelectTicker}
                onStagePocket={onStagePocket}
              />
              {latestDomDraft && onApproveOrderDiff && onRejectOrderDiff && (
                <aside
                  data-testid="dom-pro-order-preview"
                  className="w-[330px] shrink-0 border-l border-[var(--border-subtle)] bg-[var(--bg-surface)] overflow-y-auto p-2"
                >
                  <OrderDiffCard
                    diff={latestDomDraft}
                    tradingHalted={tradingHalted}
                    busy={diffBusyId === latestDomDraft.id}
                    onShowOnChart={onSelectOrderDiff}
                    onApprove={onApproveOrderDiff}
                    onReject={onRejectOrderDiff}
                  />
                </aside>
              )}
            </div>
          ) : (
          <div className="flex-1 min-h-0 grid grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)] divide-x divide-[var(--border-subtle)] overflow-hidden">
          {/* Left: Flat Bid/Ask Orderbook */}
          <div className="min-w-0 min-h-0 grid grid-cols-2 divide-x divide-[var(--border-subtle)] overflow-hidden" data-testid="orderbook-panel">
            {/* Bids */}
            <div className="flex flex-col min-h-0 overflow-hidden">
              <div className="h-[22px] shrink-0 grid grid-cols-[minmax(0,1.2fr)_38px_minmax(0,1fr)] gap-1.5 px-2 items-center text-[10px] uppercase tracking-wider text-[#71717A]">
                <span className="truncate">Сумма</span>
                <span className="text-right">Лоты</span>
                <span className="text-right text-emerald-400/80">Bid</span>
              </div>
              <div className="flex-1 min-h-0 overflow-y-auto">
                {bids.length === 0 ? (
                  <div className="p-3 text-[11px] text-[#71717A] text-center">
                    Ожидание стакана…
                  </div>
                ) : (
                  bids.map((lvl, idx) => {
                    const wall = findMatchingWall(walls, "BID", lvl.price);
                    const lvlLimits = matchingActiveLimits.filter(
                      (o) => decimalCompare(o.limit_price, lvl.price) === 0,
                    );
                    const lvlConds = matchingActiveConds.filter(
                      (c) => decimalCompare(c.trigger_price, lvl.price) === 0,
                    );
                    return (
                      <div
                        key={`b-${idx}-${lvl.price}`}
                        data-testid={orderbookClickable ? "orderbook-bid-row" : undefined}
                        title={
                          orderbookClickable
                            ? `Привод: черновик LIMIT BUY ${domLots} л. по ${formatPrice(lvl.price)}`
                            : undefined
                        }
                        onDragOver={(e) => {
                          if (draggingOrder) {
                            e.preventDefault();
                          }
                        }}
                        onDrop={(e) => {
                          if (draggingOrder) {
                            e.preventDefault();
                            handleDropOrderOnPrice(lvl.price);
                          }
                        }}
                        onClick={
                          orderbookClickable
                            ? () => onOrderbookPriceClick?.("BID", lvl.price, domLots)
                            : undefined
                        }
                        className={`relative h-[20px] grid grid-cols-[minmax(0,1.2fr)_38px_minmax(0,1fr)] gap-1.5 px-2 items-center text-[11px] font-num hover:bg-[var(--bg-hover)] ${
                          wall
                            ? "border-l-2 border-[#F59E0B]/70 bg-[var(--color-warn-tint)]"
                            : ""
                        } ${orderbookClickable ? "cursor-pointer" : ""}`}
                      >
                        <div
                          className="absolute inset-y-0 right-0 bg-[#22C55E]/[0.10] pointer-events-none"
                          style={{ width: barWidthPct(lvl, maxTotal) }}
                        />
                        <span className="relative text-[#A1A1AA] truncate flex items-center gap-1 min-w-0">
                          {lvlLimits.map((ord) => (
                            <span
                              key={ord.id}
                              draggable={!isReadOnly}
                              data-testid={`dom-own-limit-${ord.id}`}
                              onClick={(e) => e.stopPropagation()}
                              onDragStart={() => setDraggingOrder({ kind: "limit", id: ord.id })}
                              onDragEnd={() => setDraggingOrder(null)}
                              title={`Перетащите на другой уровень · LIMIT ${ord.side.toUpperCase()} ${ord.lots} л.`}
                              className="px-1 py-px rounded bg-[var(--color-accent-tint)] text-[8.5px] font-semibold text-[#93C5FD] cursor-grab shrink-0"
                            >
                              L {ord.lots}
                            </span>
                          ))}
                          {lvlConds.map((cord) => (
                            <span
                              key={cord.id}
                              draggable={!isReadOnly}
                              data-testid={`dom-own-cond-${cord.id}`}
                              onClick={(e) => e.stopPropagation()}
                              onDragStart={() =>
                                setDraggingOrder({ kind: "conditional", id: cord.id })
                              }
                              onDragEnd={() => setDraggingOrder(null)}
                              title={`Перетащите на другой уровень · ${cord.order_type} ${cord.lots} л. · ${venueInfo(cord.execution_venue).full}`}
                              className="px-1 py-px rounded bg-[var(--color-warn-tint)] text-[#FCD34D] cursor-grab shrink-0"
                            >
                              SL {cord.lots}
                              <span
                                data-testid={`dom-venue-badge-${cord.id}`}
                                className={`ml-1 px-0.5 rounded-sm text-[7.5px] font-bold ${
                                  cord.execution_venue === "BROKER_SERVER"
                                    ? "bg-emerald-500/30 text-emerald-200"
                                    : "bg-amber-700/40 text-amber-100"
                                }`}
                              >
                                {venueInfo(cord.execution_venue).short}
                              </span>
                            </span>
                          ))}
                          {wall ? (
                            <span
                              data-testid="orderbook-wall-badge"
                              title={`Плотность BID: ${formatRub(wall.notional_rub, 0)}`}
                              className="px-1 py-px rounded bg-[var(--color-warn-tint)] text-[9px] font-semibold text-[#F59E0B] leading-none shrink-0"
                            >
                              ×{formatDecimalRu(wall.multiple_of_median, 1)}
                            </span>
                          ) : null}
                          <span className="truncate">
                            {formatRub(wall ? wall.notional_rub : lvl.total_rub, 0)}
                          </span>
                        </span>
                        <span className="relative text-right text-[#FAFAFA]">{formatVolume(lvl.quantity)}</span>
                        <span className="relative text-right font-medium text-emerald-400 truncate">
                          {formatPrice(lvl.price)}
                        </span>
                      </div>
                    );
                  })
                )}
              </div>
            </div>

            {/* Asks */}
            <div className="flex flex-col min-h-0 overflow-hidden">
              <div className="h-[22px] shrink-0 grid grid-cols-[minmax(0,1fr)_38px_minmax(0,1.2fr)] gap-1.5 px-2 items-center text-[10px] uppercase tracking-wider text-[#71717A]">
                <span className="text-red-400/80">Ask</span>
                <span className="text-right">Лоты</span>
                <span className="text-right truncate">Сумма</span>
              </div>
              <div className="flex-1 min-h-0 overflow-y-auto">
                {asks.length === 0 ? (
                  <div className="p-3 text-[11px] text-[#71717A] text-center">
                    Ожидание стакана…
                  </div>
                ) : (
                  asks.map((lvl, idx) => {
                    const wall = findMatchingWall(walls, "ASK", lvl.price);
                    const lvlLimits = matchingActiveLimits.filter(
                      (o) => decimalCompare(o.limit_price, lvl.price) === 0,
                    );
                    const lvlConds = matchingActiveConds.filter(
                      (c) => decimalCompare(c.trigger_price, lvl.price) === 0,
                    );
                    return (
                      <div
                        key={`a-${idx}-${lvl.price}`}
                        data-testid={orderbookClickable ? "orderbook-ask-row" : undefined}
                        title={
                          orderbookClickable
                            ? `Привод: черновик LIMIT SELL ${domLots} л. по ${formatPrice(lvl.price)}`
                            : undefined
                        }
                        onDragOver={(e) => {
                          if (draggingOrder) {
                            e.preventDefault();
                          }
                        }}
                        onDrop={(e) => {
                          if (draggingOrder) {
                            e.preventDefault();
                            handleDropOrderOnPrice(lvl.price);
                          }
                        }}
                        onClick={
                          orderbookClickable
                            ? () => onOrderbookPriceClick?.("ASK", lvl.price, domLots)
                            : undefined
                        }
                        className={`relative h-[20px] grid grid-cols-[minmax(0,1fr)_38px_minmax(0,1.2fr)] gap-1.5 px-2 items-center text-[11px] font-num hover:bg-[var(--bg-hover)] ${
                          wall
                            ? "border-r-2 border-white/40 bg-white/[0.04]"
                            : ""
                        } ${orderbookClickable ? "cursor-pointer" : ""}`}
                      >
                        <div
                          className="absolute inset-y-0 left-0 bg-[#EF4444]/[0.10] pointer-events-none"
                          style={{ width: barWidthPct(lvl, maxTotal) }}
                        />
                        <span className="relative font-medium text-red-400 truncate">
                          {formatPrice(lvl.price)}
                        </span>
                        <span className="relative text-right text-[#FAFAFA]">{formatVolume(lvl.quantity)}</span>
                        <span className="relative text-right text-[#A1A1AA] truncate flex items-center justify-end gap-1 min-w-0">
                          <span className="truncate">
                            {formatRub(wall ? wall.notional_rub : lvl.total_rub, 0)}
                          </span>
                          {lvlLimits.map((ord) => (
                            <span
                              key={ord.id}
                              draggable={!isReadOnly}
                              data-testid={`dom-own-limit-${ord.id}`}
                              onClick={(e) => e.stopPropagation()}
                              onDragStart={() => setDraggingOrder({ kind: "limit", id: ord.id })}
                              onDragEnd={() => setDraggingOrder(null)}
                              title={`Перетащите на другой уровень · LIMIT ${ord.side.toUpperCase()} ${ord.lots} л.`}
                              className="px-1 py-px rounded bg-[var(--color-accent-tint)] text-[8.5px] font-semibold text-[#93C5FD] cursor-grab shrink-0"
                            >
                              L {ord.lots}
                            </span>
                          ))}
                          {lvlConds.map((cord) => (
                            <span
                              key={cord.id}
                              draggable={!isReadOnly}
                              data-testid={`dom-own-cond-${cord.id}`}
                              onClick={(e) => e.stopPropagation()}
                              onDragStart={() =>
                                setDraggingOrder({ kind: "conditional", id: cord.id })
                              }
                              onDragEnd={() => setDraggingOrder(null)}
                              title={`Перетащите на другой уровень · ${cord.order_type} ${cord.lots} л. · ${venueInfo(cord.execution_venue).full}`}
                              className="px-1 py-px rounded bg-[var(--color-warn-tint)] text-[#FCD34D] cursor-grab shrink-0"
                            >
                              SL {cord.lots}
                              <span
                                data-testid={`dom-venue-badge-${cord.id}`}
                                className={`ml-1 px-0.5 rounded-sm text-[7.5px] font-bold ${
                                  cord.execution_venue === "BROKER_SERVER"
                                    ? "bg-emerald-500/30 text-emerald-200"
                                    : "bg-amber-700/40 text-amber-100"
                                }`}
                              >
                                {venueInfo(cord.execution_venue).short}
                              </span>
                            </span>
                          ))}
                          {wall ? (
                            <span
                              data-testid="orderbook-wall-badge"
                              title={`Плотность ASK: ${formatRub(wall.notional_rub, 0)}`}
                              className="px-1 py-px rounded bg-white/[0.08] text-[9px] font-semibold text-[var(--text-primary)] leading-none shrink-0"
                            >
                              ×{formatDecimalRu(wall.multiple_of_median, 1)}
                            </span>
                          ) : null}
                        </span>
                      </div>
                    );
                  })
                )}
              </div>
            </div>
          </div>

          {/* Right: Live Tape (Лента сделок) */}
          <div className="flex flex-col min-w-0 min-h-0 overflow-hidden" data-testid="tape-panel">
            <div className="sticky top-0 z-10 bg-[var(--bg-surface)] h-[22px] shrink-0 grid grid-cols-[56px_minmax(0,1fr)_36px_36px_minmax(0,1fr)] gap-1 px-2 items-center text-[10px] uppercase tracking-wider text-[var(--text-muted)] border-b border-[var(--border-subtle)]">
              <span>Время</span>
              <span className="text-right">Цена</span>
              <span className="text-right">Лоты</span>
              <span className="text-center">Стор.</span>
              <span className="text-right truncate">Сумма ₽</span>
            </div>
            <div className="flex-1 min-h-0 overflow-y-auto">
              {filteredTape.length === 0 ? (
                <div className="p-3 text-[11px] text-[#71717A] text-center">
                  {tapeMinNotional ? "Нет крупных принтов по фильтру" : "Ожидание ленты сделок…"}
                </div>
              ) : (
                filteredTape.map((item, idx) => {
                  const isBuy = item.side === "BUY";
                  const isLarge =
                    tapeMinNotional !== "" &&
                    decimalCompare(item.notional_rub, tapeMinNotional) !== null &&
                    decimalCompare(item.notional_rub, tapeMinNotional)! >= 0;
                  return (
                    <div
                      key={`${item.ts}-${item.price}-${idx}`}
                      data-testid="tape-row"
                      data-large-print={isLarge ? "true" : undefined}
                      className={`h-[20px] grid grid-cols-[56px_minmax(0,1fr)_36px_36px_minmax(0,1fr)] gap-1 px-2 rounded-lg items-center text-[11px] font-num tabular-nums hover:bg-white/[0.04] transition-colors ${
                        isLarge ? "bg-amber-500/10 ring-1 ring-inset ring-amber-400/25" : ""
                      }`}
                    >
                      <span className="text-[#71717A] truncate">{formatTimeShort(item.ts)}</span>
                      <span
                        className={`text-right font-medium truncate ${
                          isBuy ? "text-emerald-400" : "text-red-400"
                        }`}
                      >
                        {formatPrice(item.price)}
                      </span>
                      <span className="text-right text-[#FAFAFA]">{formatVolume(item.lots)}</span>
                      <span
                        className={`text-center text-[9.5px] font-mono font-semibold ${
                          isBuy ? "text-emerald-400" : "text-red-400"
                        }`}
                      >
                        {item.side}
                      </span>
                      <span className="text-right text-[#A1A1AA] truncate">
                        {formatRub(item.notional_rub, 0)}
                      </span>
                    </div>
                  );
                })
              )}
            </div>
          </div>
          </div>
          )}
        </div>
      )}

      {tab === "orders" && (
        <div className="flex-1 min-h-0 flex flex-col overflow-hidden" data-testid="orders-panel">
          <div className="h-[36px] shrink-0 px-3 border-b border-white/[0.05] flex items-center justify-between gap-2 overflow-hidden">
            <div className="flex items-center gap-1 min-w-0">
              <div className="flex items-center gap-0.5 rounded-xl bg-white/[0.04] p-0.5">
                <button
                  type="button"
                  onClick={() => setOrdersSubTab("regular")}
                  data-testid="orders-subtab-regular"
                  className={`h-[22px] px-2.5 rounded-lg text-[10.5px] font-medium whitespace-nowrap cursor-pointer transition-all duration-200 ease-out flex items-center gap-1 ${
                    ordersSubTab === "regular"
                      ? "bg-white/[0.09] text-[#FAFAFA]"
                      : "text-[#A1A1AA] hover:text-[#FAFAFA]"
                  }`}
                >
                  <span>Обычные</span>
                  <span className="font-num tabular-nums text-[10px] opacity-80">
                    ({activeOrders.length})
                  </span>
                </button>

                {conditionalOrdersEnabled && (
                  <button
                    type="button"
                    onClick={() => setOrdersSubTab("conditional")}
                    data-testid="orders-subtab-conditional"
                    title="Условные (STOP-LIMIT / OCO / TRAILING)"
                    className={`h-[22px] px-2.5 rounded-lg text-[10.5px] font-medium whitespace-nowrap cursor-pointer transition-all duration-200 ease-out flex items-center gap-1 ${
                      ordersSubTab === "conditional"
                        ? "bg-amber-500/20 text-amber-200"
                        : "text-[#A1A1AA] hover:text-[#FAFAFA]"
                    }`}
                  >
                    <span>Условные</span>
                    <span className="hidden 2xl:inline opacity-80">
                      (STOP-LIMIT / OCO / TRAILING)
                    </span>
                    <span className="font-num tabular-nums text-[10px] opacity-80">
                      ({activeConditionalCount})
                    </span>
                  </button>
                )}

                <button
                  type="button"
                  onClick={() => setOrdersSubTab("oto")}
                  data-testid="orders-subtab-oto"
                  title="OTO (По исполнению → защита BROKER_SERVER)"
                  className={`h-[22px] px-2.5 rounded-lg text-[10.5px] font-medium whitespace-nowrap cursor-pointer transition-all duration-200 ease-out flex items-center gap-1 ${
                    ordersSubTab === "oto"
                      ? "bg-[var(--color-accent-tint)] text-[var(--color-accent)]"
                      : "text-[#A1A1AA] hover:text-[#FAFAFA]"
                  }`}
                >
                  <span>OTO</span>
                  <span className="font-num tabular-nums text-[10px] opacity-80">
                    ({activeOtoCount})
                  </span>
                </button>
              </div>

              {otoError && ordersSubTab === "oto" && (
                <span className="text-[10px] text-rose-300 truncate max-w-[200px]" title={otoError}>
                  {otoError}
                </span>
              )}

              {conditionalError && ordersSubTab === "conditional" && (
                <span className="text-[10px] text-rose-300 truncate max-w-[200px]" title={conditionalError}>
                  {conditionalError}
                </span>
              )}
            </div>

            <div className="flex items-center gap-1.5 shrink-0">
              {conditionalOrdersEnabled && onOpenConditionalOrderModal && (
                <button
                  type="button"
                  onClick={() => onOpenConditionalOrderModal(ticker)}
                  data-testid="open-conditional-order-btn"
                  className="h-[22px] px-2 rounded-md bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[10.5px] font-medium text-[#FAFAFA] cursor-pointer flex items-center gap-1 transition-colors whitespace-nowrap"
                >
                  <Plus className="h-3 w-3 shrink-0" />
                  <span>Условная заявка</span>
                </button>
              )}

              {ordersSubTab === "oto" ? (
            <div className="flex-1 min-h-0 overflow-y-auto">
              {otoLoading && otoOrders.length === 0 ? (
                <div className="px-3 py-6 text-center text-[11px] text-[var(--text-muted)]">
                  Загрузка OTO-заявок…
                </div>
              ) : otoOrders.length === 0 ? (
                <div
                  className="px-3 py-6 text-center text-[11px] text-[var(--text-muted)]"
                  data-testid="oto-orders-empty"
                >
                  Связанных OTO-заявок («По исполнению») пока нет
                </div>
              ) : (
                <table className="w-full text-[11px] border-collapse" data-testid="oto-orders-table">
                  <thead className="sticky top-0 bg-[var(--bg-surface)] z-10 border-b border-[var(--border-subtle)] text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
                    <tr>
                      <th className="py-1 px-2.5 text-left font-medium">Тикер</th>
                      <th className="py-1 px-2 text-left font-medium">Сторона</th>
                      <th className="py-1 px-2 text-right font-medium">Вход</th>
                      <th className="py-1 px-2 text-right font-medium">SL / TP</th>
                      <th className="py-1 px-2 text-right font-medium">Лоты</th>
                      <th className="py-1 px-2 text-left font-medium">Контур</th>
                      <th className="py-1 px-2 text-center font-medium">Статус</th>
                      <th className="py-1 px-2.5 text-right font-medium">Действие</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-white/[0.04] font-num tabular-nums">
                    {otoOrders.map((oto) => {
                      const statusCls: Record<OtoOrderStatus, string> = {
                        ARMED_WAITING_FILL: "bg-[var(--color-accent-tint)] text-[var(--color-accent)]",
                        TRIGGERED_PROTECTED: "bg-[var(--color-up-tint)] text-[var(--color-up)]",
                        PARTIAL_PROTECTED: "bg-[var(--color-warn-tint)] text-[var(--color-warn)]",
                        CANCELLED_ENTRY: "bg-white/[0.05] text-[var(--text-secondary)]",
                        DISARMED_KILL_SWITCH: "bg-[var(--color-down-tint)] text-[var(--color-down)]",
                        FAILED_PROTECTION: "bg-[var(--color-down-tint)] text-[var(--color-down)]",
                      };
                      const canCancel = oto.status === "ARMED_WAITING_FILL";
                      return (
                        <tr
                          key={oto.oto_id}
                          data-testid={`oto-order-row-${oto.oto_id}`}
                          className="hover:bg-white/[0.04]"
                        >
                          <td className="py-1 px-2.5 font-sans font-semibold text-[var(--text-primary)]">
                            {oto.ticker}
                          </td>
                          <td
                            className={`py-1 px-2 font-sans font-medium ${
                              oto.entry_side === "buy" ? "text-[var(--color-up)]" : "text-[var(--color-down)]"
                            }`}
                          >
                            {oto.entry_side === "buy" ? "Покупка" : "Продажа"}
                          </td>
                          <td className="py-1 px-2 text-right text-[var(--text-primary)]">
                            {formatPrice(oto.entry_price)} ₽
                          </td>
                          <td className="py-1 px-2 text-right text-[var(--text-secondary)] whitespace-nowrap">
                            {formatPrice(oto.sl_price)} / {formatPrice(oto.tp_price)}
                          </td>
                          <td className="py-1 px-2 text-right text-[var(--text-primary)]">
                            {oto.filled_lots}/{oto.entry_lots}
                          </td>
                          <td className="py-1 px-2 font-sans text-[10px] text-[var(--text-secondary)] whitespace-nowrap">
                            OrdersStream → BROKER_SERVER
                          </td>
                          <td className="py-1 px-2 text-center whitespace-nowrap">
                            <span
                              className={`inline-block px-1.5 py-px rounded text-[9px] font-mono ${statusCls[oto.status]}`}
                            >
                              {oto.status}
                            </span>
                          </td>
                          <td className="py-1 px-2.5 text-right whitespace-nowrap">
                            {canCancel ? (
                              <button
                                type="button"
                                disabled={isReadOnly || cancellingOtoId === oto.oto_id}
                                onClick={() => void handleCancelOto(oto.oto_id)}
                                data-testid={`btn-cancel-oto-${oto.oto_id}`}
                                className="h-[20px] px-2 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] hover:bg-red-500/15 hover:text-red-300 text-[10px] font-sans text-[var(--text-secondary)] disabled:opacity-40 cursor-pointer"
                              >
                                {cancellingOtoId === oto.oto_id ? "…" : "Снять"}
                              </button>
                            ) : (
                              <span className="text-[10px] text-[var(--text-muted)]">—</span>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </div>
          ) : ordersSubTab === "regular" ? (
                <button
                  type="button"
                  onClick={() => void handleCancelAll()}
                  disabled={activeOrders.length === 0 || !onCancelAllOrders || cancellingAllOrders || isReadOnly}
                  data-testid="btn-cancel-all-orders"
                  className="h-[22px] px-2 rounded border border-rose-500/40 bg-rose-500/12 hover:bg-rose-500/20 text-[10.5px] font-medium text-rose-300 disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer flex items-center gap-1 transition-colors whitespace-nowrap"
                >
                  <XCircle className="h-3 w-3 shrink-0" />
                  <span>{cancellingAllOrders ? "Отмена…" : "Отменить все"}</span>
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => void handleCancelAllConditional()}
                  disabled={activeConditionalCount === 0 || cancellingAllCond || isReadOnly}
                  data-testid="cancel-all-conditional-btn"
                  className="h-[22px] px-2 rounded border border-rose-500/40 bg-rose-500/12 hover:bg-rose-500/20 text-[10.5px] font-medium text-rose-300 disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer flex items-center gap-1 transition-colors whitespace-nowrap"
                >
                  <XCircle className="h-3 w-3 shrink-0" />
                  <span>{cancellingAllCond ? "Отмена…" : "Отменить все"}</span>
                </button>
              )}
            </div>
          </div>

          {ordersSubTab === "oto" ? (
            <div className="flex-1 min-h-0 overflow-y-auto">
              {otoLoading && otoOrders.length === 0 ? (
                <div className="px-3 py-6 text-center text-[11px] text-[var(--text-muted)]">
                  Загрузка OTO-заявок…
                </div>
              ) : otoOrders.length === 0 ? (
                <div
                  className="px-3 py-6 text-center text-[11px] text-[var(--text-muted)]"
                  data-testid="oto-orders-empty"
                >
                  Связанных OTO-заявок («По исполнению») пока нет
                </div>
              ) : (
                <table className="w-full text-[11px] border-collapse" data-testid="oto-orders-table">
                  <thead className="sticky top-0 bg-[var(--bg-surface)] z-10 border-b border-[var(--border-subtle)] text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
                    <tr>
                      <th className="py-1 px-2.5 text-left font-medium">Тикер</th>
                      <th className="py-1 px-2 text-left font-medium">Сторона</th>
                      <th className="py-1 px-2 text-right font-medium">Вход</th>
                      <th className="py-1 px-2 text-right font-medium">SL / TP</th>
                      <th className="py-1 px-2 text-right font-medium">Лоты</th>
                      <th className="py-1 px-2 text-left font-medium">Контур</th>
                      <th className="py-1 px-2 text-center font-medium">Статус</th>
                      <th className="py-1 px-2.5 text-right font-medium">Действие</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-white/[0.04] font-num tabular-nums">
                    {otoOrders.map((oto) => {
                      const statusCls: Record<OtoOrderStatus, string> = {
                        ARMED_WAITING_FILL: "bg-[var(--color-accent-tint)] text-[var(--color-accent)]",
                        TRIGGERED_PROTECTED: "bg-[var(--color-up-tint)] text-[var(--color-up)]",
                        PARTIAL_PROTECTED: "bg-[var(--color-warn-tint)] text-[var(--color-warn)]",
                        CANCELLED_ENTRY: "bg-white/[0.05] text-[var(--text-secondary)]",
                        DISARMED_KILL_SWITCH: "bg-[var(--color-down-tint)] text-[var(--color-down)]",
                        FAILED_PROTECTION: "bg-[var(--color-down-tint)] text-[var(--color-down)]",
                      };
                      const canCancel = oto.status === "ARMED_WAITING_FILL";
                      return (
                        <tr
                          key={oto.oto_id}
                          data-testid={`oto-order-row-${oto.oto_id}`}
                          className="hover:bg-white/[0.04]"
                        >
                          <td className="py-1 px-2.5 font-sans font-semibold text-[var(--text-primary)]">
                            {oto.ticker}
                          </td>
                          <td
                            className={`py-1 px-2 font-sans font-medium ${
                              oto.entry_side === "buy" ? "text-[var(--color-up)]" : "text-[var(--color-down)]"
                            }`}
                          >
                            {oto.entry_side === "buy" ? "Покупка" : "Продажа"}
                          </td>
                          <td className="py-1 px-2 text-right text-[var(--text-primary)]">
                            {formatPrice(oto.entry_price)} ₽
                          </td>
                          <td className="py-1 px-2 text-right text-[var(--text-secondary)] whitespace-nowrap">
                            {formatPrice(oto.sl_price)} / {formatPrice(oto.tp_price)}
                          </td>
                          <td className="py-1 px-2 text-right text-[var(--text-primary)]">
                            {oto.filled_lots}/{oto.entry_lots}
                          </td>
                          <td className="py-1 px-2 font-sans text-[10px] text-[var(--text-secondary)] whitespace-nowrap">
                            OrdersStream → BROKER_SERVER
                          </td>
                          <td className="py-1 px-2 text-center whitespace-nowrap">
                            <span
                              className={`inline-block px-1.5 py-px rounded text-[9px] font-mono ${statusCls[oto.status]}`}
                            >
                              {oto.status}
                            </span>
                          </td>
                          <td className="py-1 px-2.5 text-right whitespace-nowrap">
                            {canCancel ? (
                              <button
                                type="button"
                                disabled={isReadOnly || cancellingOtoId === oto.oto_id}
                                onClick={() => void handleCancelOto(oto.oto_id)}
                                data-testid={`btn-cancel-oto-${oto.oto_id}`}
                                className="h-[20px] px-2 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] hover:bg-red-500/15 hover:text-red-300 text-[10px] font-sans text-[var(--text-secondary)] disabled:opacity-40 cursor-pointer"
                              >
                                {cancellingOtoId === oto.oto_id ? "…" : "Снять"}
                              </button>
                            ) : (
                              <span className="text-[10px] text-[var(--text-muted)]">—</span>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </div>
          ) : ordersSubTab === "regular" ? (
            <div className="flex-1 min-h-0 overflow-y-auto">
              {activeOrders.length === 0 ? (
                <div className="px-3 py-6 text-center text-[11px] text-[#71717A]" data-testid="orders-empty-state">
                  Нет активных лимитных заявок
                </div>
              ) : (
                <table className="w-full text-[11px] border-collapse" data-testid="active-orders-table">
                  <thead className="sticky top-0 bg-[#111113] z-10 border-b border-white/[0.07] text-[10px] uppercase tracking-wider text-[#71717A]">
                    <tr>
                      <th className="py-1 px-2.5 text-left font-medium">Тикер</th>
                      <th className="py-1 px-2 text-left font-medium">Сторона</th>
                      <th className="py-1 px-2 text-right font-medium">Цена лимита</th>
                      <th className="py-1 px-2 text-right font-medium">Лоты</th>
                      <th className="py-1 px-2 text-right font-medium">Резерв</th>
                      <th className="py-1 px-2 text-center font-medium">Статус</th>
                      <th className="py-1 px-2.5 text-right font-medium">Действие</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-white/[0.04] font-num tabular-nums">
                    {activeOrders.map((order) => {
                      const isBuy = order.side === "buy";
                      const isBusy = cancellingOrderId === order.id || cancellingAllOrders;
                      return (
                        <tr key={order.id} className="hover:bg-white/[0.04] transition-colors" data-testid={`active-order-row-${order.id}`}>
                          <td className="py-1 px-2.5 font-sans font-semibold text-[#FAFAFA]">
                            {order.ticker}
                          </td>
                          <td
                            className={`py-1 px-2 font-sans font-medium ${
                              isBuy ? "text-emerald-400" : "text-rose-400"
                            }`}
                          >
                            {isBuy ? "Покупка" : "Продажа"}
                          </td>
                          <td className="py-1 px-2 text-right text-[#FAFAFA] font-medium">
                            {formatPrice(order.limit_price)} ₽
                          </td>
                          <td
                            className="py-1 px-2 text-right text-[#FAFAFA]"
                            title={`${order.quantity} шт.`}
                          >
                            {order.lots}
                          </td>
                          <td className="py-1 px-2 text-right text-[#A1A1AA]">
                            {isBuy
                              ? formatRub(order.reserved_cash_rub)
                              : `${formatVolume(order.reserved_shares)} шт.`}
                          </td>
                          <td className="py-1 px-2 text-center">
                            <span className="inline-block px-1.5 py-px rounded bg-[#3B82F6]/[0.12] text-[9px] font-mono text-blue-400">
                              {order.status}
                            </span>
                          </td>
                          <td className="py-1 px-2.5 text-right">
                            {onReplaceOrder && (
                              <button type="button" disabled={brokerMode === "tinvest_readonly" || isBusy} onClick={() => onReplaceOrder(order)} data-testid={`btn-replace-order-${order.id}`} title={brokerMode === "tinvest_readonly" ? "T-Invest Read-Only запрещает изменение заявок" : "Заменить цену и/или количество"} className="mr-1 h-[20px] rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-2 text-[10px] font-sans text-[var(--text-secondary)] hover:text-[var(--text-primary)] disabled:cursor-not-allowed disabled:opacity-40">Replace</button>
                            )}
                            <button
                              type="button"
                              disabled={!onCancelOrder || isBusy || isReadOnly}
                              onClick={() => void handleCancelOneOrder(order.id)}
                              data-testid={`btn-cancel-order-${order.id}`}
                              className="h-[20px] px-2 rounded-md border border-white/[0.08] bg-[#18181B] hover:bg-red-500/15 hover:text-red-300 text-[10px] font-sans text-[#A1A1AA] disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed transition-colors"
                            >
                              {cancellingOrderId === order.id ? "…" : "Отменить"}
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </div>
          ) : (
            <div className="flex-1 min-h-0 overflow-y-auto">
              {conditionalLoading && conditionalOrders.length === 0 ? (
                <div className="px-3 py-6 text-center text-[11px] text-[#71717A]">
                  Загрузка условных заявок…
                </div>
              ) : conditionalOrders.length === 0 ? (
                <div
                  className="px-3 py-6 text-center text-[11px] text-[#71717A]"
                  data-testid="conditional-orders-empty"
                >
                  Условных заявок (STOP-LIMIT / OCO / TRAILING) пока нет
                </div>
              ) : (
                <table className="w-full text-[11px] border-collapse" data-testid="conditional-orders-table">
                  <thead className="sticky top-0 bg-[#111113] z-10 border-b border-white/[0.07] text-[10px] uppercase tracking-wider text-[#71717A]">
                    <tr>
                      <th className="py-1 px-2.5 text-left font-medium">Тип</th>
                      <th className="py-1 px-2 text-left font-medium">Тикер</th>
                      <th className="py-1 px-2 text-left font-medium">Сторона</th>
                      <th className="py-1 px-2 text-right font-medium">Триггер</th>
                      <th className="py-1 px-2 text-right font-medium">Лимит / Защита</th>
                      <th className="py-1 px-2 text-right font-medium">Пик (Trail)</th>
                      <th className="py-1 px-2 text-right font-medium">Лоты</th>
                      <th className="py-1 px-2 text-center font-medium">Статус</th>
                      <th className="py-1 px-2.5 text-right font-medium">Действие</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-white/[0.04] font-num tabular-nums">
                    {conditionalOrders.map((ord) => {
                      const isBuy = ord.side === "buy";
                      const cancellable = isConditionalCancellable(ord.status);
                      const isBusy = cancellingCondId === ord.id || cancellingAllCond;
                      return (
                        <tr
                          key={ord.id}
                          data-testid={`conditional-order-row-${ord.id}`}
                          className="hover:bg-white/[0.04] transition-colors"
                        >
                          <td className="py-1 px-2.5 font-sans whitespace-nowrap">
                            <span className="font-mono text-[10px] text-[#FAFAFA]">
                              {ord.order_type}
                            </span>
                            <span
                              data-testid="conditional-row-venue-badge"
                              className={`ml-1 px-1 py-px rounded border text-[8.5px] font-medium ${
                                ord.execution_venue === "BROKER_SERVER"
                                  ? "border-emerald-500/40 bg-emerald-500/12 text-emerald-200"
                                  : "border-amber-500/35 bg-amber-500/10 text-amber-200"
                              }`}
                            >
                              {ord.execution_venue === "BROKER_SERVER"
                                ? "Серверная (брокер)"
                                : "Локальная (терминал)"}
                            </span>
                            {ord.oco_leg_role && (
                              <span className="ml-1 px-1 py-px rounded bg-white/[0.08] text-[9px] font-mono text-[#A1A1AA]">
                                {ord.oco_leg_role}
                              </span>
                            )}
                          </td>
                          <td className="py-1 px-2 font-sans font-semibold text-[#FAFAFA]">
                            {ord.ticker}{(ord.trigger_ticker ?? ord.ticker) !== ord.ticker && <span data-testid="conditional-trigger-badge" className="ml-1 rounded bg-[var(--bg-elevated)] px-1 text-[9px] text-[var(--color-warning)]">триггер {ord.trigger_ticker}</span>}
                          </td>
                          <td
                            className={`py-1 px-2 font-sans font-medium ${
                              isBuy ? "text-emerald-400" : "text-rose-400"
                            }`}
                          >
                            {isBuy ? "Покупка" : "Продажа"}
                          </td>
                          <td className="py-1 px-2 text-right text-[#FAFAFA] font-medium whitespace-nowrap">
                            {formatPrice(ord.trigger_price)} ₽
                          </td>
                          <td className="py-1 px-2 text-right text-amber-300 whitespace-nowrap">
                            {ord.limit_price ? `${formatPrice(ord.limit_price)} ₽` : "—"}
                            <span className="ml-1 text-[9.5px] text-[#A1A1AA]">
                              ({formatPercent(ord.protective_spread_pct, false, 2)})
                            </span>
                          </td>
                          <td className="py-1 px-2 text-right text-[#A1A1AA] whitespace-nowrap">
                            {ord.peak_price ? (
                              <>
                                {formatPrice(ord.peak_price)} ₽
                                {ord.trail_offset_pct && (
                                  <span className="ml-1 text-[9.5px] text-[#71717A]">
                                    (−{formatPercent(ord.trail_offset_pct, false, 2)})
                                  </span>
                                )}
                              </>
                            ) : (
                              "—"
                            )}
                          </td>
                          <td className="py-1 px-2 text-right text-[#FAFAFA]" title={`${ord.quantity} шт.`}>
                            {ord.lots}
                          </td>
                          <td className="py-1 px-2 text-center whitespace-nowrap">
                            <span
                              className={`inline-block px-1.5 py-px rounded border text-[9px] font-mono ${conditionalStatusClass(ord.status)}`}
                            >
                              {ord.status}
                            </span>
                          </td>
                          <td className="py-1 px-2.5 text-right whitespace-nowrap">
                            {cancellable ? (
                              <span className="inline-flex gap-1">
                              {ord.status === "ACTIVE" && ord.execution_venue === "BROKER_SERVER" && <button type="button" disabled={isReadOnly} data-testid={`btn-replace-stop-${ord.id}`} onClick={() => onReplaceStop?.(ord)} className="h-[20px] px-2 rounded-md border border-white/[0.08] text-[10px] disabled:opacity-40 disabled:cursor-not-allowed">Заменить</button>}
                              {ord.status === "ACTIVE" && <button type="button" disabled={isReadOnly} data-testid={`btn-force-stop-${ord.id}`} onClick={() => onForceExecuteStop?.(ord)} className="h-[20px] px-2 rounded-md border border-red-500/25 text-[10px] text-red-300 disabled:opacity-40 disabled:cursor-not-allowed">Исполнить</button>}
                              <button
                                type="button"
                                disabled={isBusy || isReadOnly}
                                onClick={() => void handleCancelConditional(ord.id)}
                                data-testid={`btn-cancel-conditional-${ord.id}`}
                                className="h-[20px] px-2 rounded-md border border-white/[0.08] bg-[#18181B] hover:bg-red-500/15 hover:text-red-300 text-[10px] font-sans text-[#A1A1AA] disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed transition-colors"
                              >
                                {cancellingCondId === ord.id ? "…" : "Отменить"}
                              </button>
                              </span>
                            ) : (
                              <span className="text-[10px] text-[#71717A]">—</span>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </div>
          )}
        </div>
      )}
      {tab === "pocket" && <Suspense fallback={null}><TransactionPocketPanel brokerMode={brokerMode} refreshKey={pocketRefreshKey} onChanged={onPocketExecuted} /></Suspense>}
      {tab === "transactions" && (
        <Suspense fallback={<div className="p-3 text-[11px] text-[var(--text-muted)]">Загрузка транзакций…</div>}>
          <TransactionsLedgerPanel liveEvents={liveTransactionEvents} fillContainer={fillContainer} />
        </Suspense>
      )}

      {tab === "ml" && (
        <MlDiagnosticsTab
          ticker={ticker}
          regimes={regimes}
          selectionStartDate={selectionStartDate}
          selectionEndDate={selectionEndDate}
          mlStatus={mlStatus}
          hardware={hardware}
          onShowNoiseBound={onShowNoiseBound}
        />
      )}

      {tab === "backtest" && (
        <Suspense fallback={<div className="p-3 text-[11px] text-[var(--text-muted)]">Загрузка бэктеста…</div>}><BacktestLabTab
          ticker={ticker}
          marketStats={marketStats}
          onShowBacktestTrades={onShowBacktestTrades}
          showingBacktestTrades={showingBacktestTrades}
        /></Suspense>
      )}

      {tab === "xray" && (
        <AccountXrayTab
          expanded={expanded}
          onJournalEvent={onJournalEvent}
        />
      )}

      {tab === "news" && (
        <NewsIntelligencePanel
          activeTicker={ticker}
          onSelectTicker={onSelectTicker}
          onAskCopilot={onAskCopilot}
          onNewsUpdated={handleNewsUpdated}
        />
      )}

      {tab === "alerts" && (
        <AlertsPanel
          activeTicker={ticker}
          lastPrice={lastPrice}
          alerts={alerts}
          events={alertEvents}
          soundEnabled={alertSoundEnabled}
          onToggleSound={() => onToggleAlertSound?.()}
          onRefresh={() => onRefreshAlerts?.()}
          onJournalEvent={onJournalEvent}
        />
      )}

      {tab === "bots" && (
        <BotsTournamentTab
          ticker={ticker}
          onJournalEvent={onJournalEvent}
          liveSignals={liveBotSignals}
          onAcceptBotSignal={onAcceptBotSignal}
        />
      )}

      {tab === "journal" && (
        <div className="flex-1 min-h-0 flex gap-2 p-2 overflow-hidden" data-testid="journal-panel">
          {/* Left main area: trades / order diffs / session events */}
          <div className="flex-1 min-w-0 flex flex-col min-h-0 rounded-xl bg-white/[0.02] overflow-hidden">
            <div className="h-[34px] shrink-0 px-2.5 border-b border-white/[0.05] flex items-center gap-1.5 overflow-x-auto">
              <div className="flex items-center gap-0.5 rounded-lg bg-white/[0.04] p-0.5">
                {(
                  [
                    ["trades", `Сделки (${trades.length})`],
                    ["diffs", `Order Diff (${orderDiffs.length})`],
                    ["risk_audit", `Риск-аудит (${riskAuditItems.length})`],
                    ["events", `Сессия (${events.length})`],
                  ] as [JournalSubTab, string][]
                ).map(([id, label]) => (
                  <button
                    key={id}
                    type="button"
                    onClick={() => setJournalSubTab(id)}
                    data-testid={`journal-subtab-${id}`}
                    className={`h-[20px] px-2 rounded-md text-[11px] font-medium transition-all duration-200 ease-out cursor-pointer whitespace-nowrap ${
                      journalSubTab === id
                        ? "bg-white/[0.09] text-[#FAFAFA]"
                        : "text-[#A1A1AA] hover:text-[#FAFAFA]"
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>
              {journalSubTab !== "events" && (
                <div className="ml-auto flex items-center gap-1 shrink-0">
                  <button
                    type="button"
                    disabled={exportBusy}
                    data-testid="audit-export-csv"
                    onClick={() =>
                      void handleAuditExport(
                        journalSubTab === "trades"
                          ? "trades"
                          : journalSubTab === "diffs"
                            ? "orders"
                            : "risk_audit",
                        "csv",
                      )
                    }
                    className="h-[20px] px-1.5 rounded border border-white/[0.1] bg-white/[0.03] hover:bg-white/[0.08] text-[9.5px] text-[#E4E4E7] inline-flex items-center gap-1 cursor-pointer disabled:opacity-45"
                  >
                    <Download className="h-2.5 w-2.5" />
                    <span>CSV</span>
                  </button>
                  <button
                    type="button"
                    disabled={exportBusy}
                    data-testid="audit-export-json"
                    onClick={() =>
                      void handleAuditExport(
                        journalSubTab === "trades"
                          ? "trades"
                          : journalSubTab === "diffs"
                            ? "orders"
                            : "risk_audit",
                        "json",
                      )
                    }
                    className="h-[20px] px-1.5 rounded border border-white/[0.1] bg-white/[0.03] hover:bg-white/[0.08] text-[9.5px] text-[#E4E4E7] inline-flex items-center gap-1 cursor-pointer disabled:opacity-45"
                  >
                    <Download className="h-2.5 w-2.5" />
                    <span>JSON</span>
                  </button>
                </div>
              )}
              {diffError && (
                <span className="text-[10px] text-red-300 truncate max-w-[220px]" title={diffError}>
                  {diffError}
                </span>
              )}
            </div>

            {domDragError && (
              <div className="px-3 py-1 bg-rose-500/12 border-b border-rose-500/30 text-[10px] text-rose-200">
                {domDragError}
              </div>
            )}

            {journalSubTab === "trades" && (
              <div className="flex-1 min-h-0 overflow-hidden flex flex-col">
                <TradeJournalView
                  trades={trades}
                  refreshToken={trades.length}
                  onEvent={onJournalEvent}
                />
              </div>
            )}

            {journalSubTab === "diffs" && (
              <div className="flex-1 min-h-0 overflow-y-auto">
                {orderDiffs.length === 0 ? (
                  <div className="px-3 py-3 text-[11px] text-[#71717A]">Order Diff пока нет</div>
                ) : (
                  <table className="w-full text-[11px] border-collapse">
                    <thead className="sticky top-0 bg-[#111113] z-10 border-b border-white/[0.07] text-[10px] uppercase tracking-wider text-[#71717A]">
                      <tr>
                        <th className="py-1 px-2 text-left font-medium">Статус</th>
                        <th className="py-1 px-2 text-left font-medium">Верд.</th>
                        <th className="py-1 px-2 text-left font-medium">Тикер</th>
                        <th className="py-1 px-2 text-left font-medium">Стор.</th>
                        <th className="py-1 px-2 text-right font-medium">Лоты</th>
                        <th className="py-1 px-2 text-right font-medium">Вход / SL / TP</th>
                        <th className="py-1 px-2 text-right font-medium">Риск</th>
                        <th className="py-1 px-2 text-right font-medium">Действия</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-white/[0.05]">
                      {orderDiffs.map((diff) => {
                        const isDraft = diff.status === "DRAFT";
                        const isBusy = diffBusyId === diff.id;
                        const approveDisabled =
                          !onApproveOrderDiff ||
                          isBusy ||
                          diff.verdict === "BLOCK" ||
                          tradingHalted ||
                          isReadOnly;
                        return (
                          <tr
                            key={diff.id}
                            onClick={() => onSelectOrderDiff?.(diff)}
                            data-testid={`order-diff-row-${diff.id}`}
                            className={`hover:bg-white/[0.03] ${onSelectOrderDiff ? "cursor-pointer" : ""}`}
                          >
                            <td className="py-1 px-2 whitespace-nowrap">
                              <span
                                className={`inline-block px-1 py-px rounded border text-[9px] font-mono ${diffStatusClass(diff.status)}`}
                              >
                                {diff.status}
                              </span>
                            </td>
                            <td className="py-1 px-2 whitespace-nowrap">
                              <span
                                className={`inline-block px-1 py-px rounded border text-[9px] font-mono ${verdictClass(diff.verdict)}`}
                              >
                                {diff.verdict}
                              </span>
                            </td>
                            <td className="py-1 px-2 font-medium text-[#FAFAFA]">{diff.ticker}</td>
                            <td
                              className={`py-1 px-2 whitespace-nowrap ${
                                diff.side === "buy" ? "text-emerald-400" : "text-rose-400"
                              }`}
                            >
                              {diff.side === "buy" ? "Покупка" : "Продажа"}
                            </td>
                            <td className="py-1 px-2 text-right font-num text-[#FAFAFA]">
                              {diff.lots}
                            </td>
                            <td className="py-1 px-2 text-right font-num text-[#A1A1AA] whitespace-nowrap">
                              <span className="text-[#FAFAFA]">{formatPrice(diff.entry_price)}</span>
                              {" / "}
                              <span className="text-rose-300">{formatPrice(diff.stop_loss)}</span>
                              {" / "}
                              <span className="text-emerald-300">
                                {formatPrice(diff.take_profit)}
                              </span>
                            </td>
                            <td className="py-1 px-2 text-right font-num text-[#FAFAFA] whitespace-nowrap">
                              {formatPercent(diff.risk_pct)}
                            </td>
                            <td
                              className="py-1 px-2 text-right whitespace-nowrap"
                              onClick={(e) => e.stopPropagation()}
                            >
                              {isDraft ? (
                                <div className="inline-flex items-center gap-1">
                                  <button
                                    type="button"
                                    disabled={!onRejectOrderDiff || isBusy}
                                    onClick={() => void handleRejectDiff(diff.id)}
                                    className="h-[18px] px-1.5 rounded border border-white/[0.08] bg-[#18181B] text-[10px] text-[#A1A1AA] hover:text-[#FAFAFA] disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
                                  >
                                    Откл.
                                  </button>
                                  <button
                                    type="button"
                                    disabled={approveDisabled}
                                    onClick={() => void handleApproveDiff(diff.id)}
                                    className="h-[18px] px-1.5 rounded border border-emerald-500/40 bg-emerald-500/15 text-[10px] text-emerald-300 hover:bg-emerald-500/25 disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
                                  >
                                    Исп.
                                  </button>
                                </div>
                              ) : (
                                <span className="text-[10px] text-[#71717A]">—</span>
                              )}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                )}
              </div>
            )}

            {journalSubTab === "risk_audit" && (
              <div
                className="flex-1 min-h-0 overflow-y-auto px-3 py-1.5 space-y-1 text-[10.5px]"
                data-testid="risk-audit-list"
              >
                {riskAuditItems.length === 0 ? (
                  <div className="text-[#71717A] py-2">Журнал риск-событий пока пуст</div>
                ) : (
                  riskAuditItems.map((item) => (
                    <div
                      key={item.id}
                      data-testid={`risk-audit-row-${item.id}`}
                      className="flex items-baseline gap-2 border-b border-white/[0.03] py-1"
                    >
                      <span className="text-[#71717A] font-num shrink-0">
                        {formatTimeShort(item.created_at)}
                      </span>
                      <span
                        className={`px-1 py-px rounded border text-[9px] font-mono shrink-0 ${
                          item.event_type.includes("block")
                            ? "border-rose-500/40 bg-rose-500/15 text-rose-300"
                            : item.event_type.includes("warn")
                              ? "border-amber-500/40 bg-amber-500/15 text-amber-300"
                              : "border-white/[0.07] bg-white/[0.04] text-[#A1A1AA]"
                        }`}
                      >
                        {item.event_type}
                      </span>
                      <span className="text-[#E4E4E7] break-words">{item.reason}</span>
                    </div>
                  ))
                )}
              </div>
            )}

            {journalSubTab === "events" && (
              <div className="flex-1 min-h-0 overflow-y-auto px-3 py-1.5 space-y-1 font-mono text-[11px]">
                <div className="flex items-center gap-1.5 text-[10px] text-[#71717A] pb-1 border-b border-white/[0.06] mb-1">
                  <ScrollText className="h-3 w-3 text-[#A1A1AA]" strokeWidth={1.5} />
                  <span>События текущей сессии</span>
                </div>
                {events.length === 0 ? (
                  <div className="text-[#71717A] py-2">Пока нет событий</div>
                ) : (
                  events.map((ev) => (
                    <div key={ev.id} className="flex items-baseline gap-2">
                      <span className="text-[#71717A] font-num shrink-0">
                        {formatTimeShort(ev.ts)}
                      </span>
                      <span
                        className={
                          ev.level === "warn"
                            ? "text-amber-300"
                            : ev.level === "ok"
                              ? "text-emerald-300"
                              : "text-[#A1A1AA]"
                        }
                      >
                        {ev.text}
                      </span>
                    </div>
                  ))
                )}
              </div>
            )}
          </div>

          {/* Right compact column: RiskEngine Limits */}
          <div className="w-[248px] shrink-0 flex flex-col min-h-0 rounded-xl bg-white/[0.025] overflow-hidden">
            <div className="h-[32px] shrink-0 px-3 border-b border-white/[0.05] flex items-center gap-1.5 text-[11px] font-medium text-[#FAFAFA]">
              <Shield className="h-3.5 w-3.5 text-[#A1A1AA] shrink-0" strokeWidth={1.5} />
              <span className="truncate">Лимиты RiskEngine</span>
              <span className="ml-auto inline-flex items-center gap-1 shrink-0">
                {!antitiltEnabled && (
                  <span
                    data-testid="antitilt-off-badge"
                    title="Мастер-переключатель анти-тильта отключён: дневной лимит сделок и кулдаун не применяются"
                    className="px-1 py-px rounded bg-white/[0.06] text-[9px] font-medium text-[#71717A] whitespace-nowrap"
                  >
                    Анти-тильт выкл.
                  </span>
                )}
                {tradingHalted && (
                  <span className="px-1 py-px rounded border border-red-500/40 bg-red-500/15 text-[9px] font-mono text-red-300">
                    HALT
                  </span>
                )}
              </span>
            </div>
            <form
              onSubmit={(e) => void handleSaveLimits(e)}
              className="flex-1 min-h-0 overflow-y-auto px-2.5 py-2 flex flex-col gap-1.5"
            >
              <label className="flex items-center justify-between gap-2 text-[10px] text-[#A1A1AA]">
                <span className="truncate">Макс. риск / сделка, %</span>
                <input
                  type="text"
                  inputMode="decimal"
                  value={perTradeInput}
                  onChange={(e) => {
                    setPerTradeInput(e.target.value);
                    setLimitsMessage(null);
                  }}
                  placeholder="1,0"
                  data-testid="risk-limit-per-trade"
                  className="w-[64px] h-[22px] px-1.5 rounded bg-[#09090B] border border-[#27272A] focus:border-white/[0.22] focus:outline-none text-right font-num text-[11px] text-[#FAFAFA]"
                />
              </label>

              <label className="flex items-center justify-between gap-2 text-[10px] text-[#A1A1AA]">
                <span className="truncate">Макс. вес позиции, %</span>
                <input
                  type="text"
                  inputMode="decimal"
                  value={positionWeightInput}
                  onChange={(e) => {
                    setPositionWeightInput(e.target.value);
                    setLimitsMessage(null);
                  }}
                  placeholder="25,0"
                  data-testid="risk-limit-position-weight"
                  className="w-[64px] h-[22px] px-1.5 rounded bg-[#09090B] border border-[#27272A] focus:border-white/[0.22] focus:outline-none text-right font-num text-[11px] text-[#FAFAFA]"
                />
              </label>

              <label className="flex items-center justify-between gap-2 text-[10px] text-[#A1A1AA]">
                <span className="truncate">Дневной лимит убытка, %</span>
                <input
                  type="text"
                  inputMode="decimal"
                  value={dailyLossInput}
                  onChange={(e) => {
                    setDailyLossInput(e.target.value);
                    setLimitsMessage(null);
                  }}
                  placeholder="3,0"
                  data-testid="risk-limit-daily-loss"
                  className="w-[64px] h-[22px] px-1.5 rounded bg-[#09090B] border border-[#27272A] focus:border-white/[0.22] focus:outline-none text-right font-num text-[11px] text-[#FAFAFA]"
                />
              </label>

              <div className="border-t border-white/[0.06] pt-1.5 mt-0.5 space-y-1.5">
                {/* Stage 22-3B — master anti-tilt toggle (audited PUT /api/v1/risk/settings) */}
                <div className="space-y-1" data-testid="antitilt-block">
                  <div className="flex items-start justify-between gap-1.5">
                    <span className="text-[10px] leading-tight text-[#A1A1AA]">
                      Анти-тильт (дневной лимит сделок и кулдаун)
                    </span>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={antitiltEnabled}
                      aria-label="Анти-тильт (дневной лимит сделок и кулдаун)"
                      data-testid="antitilt-toggle"
                      disabled={antitiltBusy || !onSaveRiskLimits}
                      title="Мастер-переключатель анти-тильта: дневной лимит сделок и кулдаун после серии убытков. Переключение пишется в журнал риск-событий."
                      onClick={() => void handleToggleAntitilt()}
                      className={`relative h-[18px] w-[32px] shrink-0 rounded-full transition-colors cursor-pointer disabled:opacity-45 disabled:cursor-not-allowed ${
                        antitiltEnabled ? "bg-[#22C55E]/25" : "bg-white/[0.08]"
                      }`}
                    >
                      <span
                        aria-hidden="true"
                        className={`absolute top-[2px] h-[14px] w-[14px] rounded-full bg-[#FAFAFA] transition-all ${
                          antitiltEnabled ? "left-[16px]" : "left-[2px]"
                        }`}
                      />
                    </button>
                  </div>
                  {!antitiltEnabled && (
                    <span
                      data-testid="antitilt-disabled-badge"
                      className="inline-block px-1 py-px rounded bg-white/[0.06] text-[9px] leading-none text-[#71717A]"
                    >
                      Отключено
                    </span>
                  )}
                  <input
                    type="text"
                    value={antitiltReasonInput}
                    onChange={(e) => {
                      setAntitiltReasonInput(e.target.value.slice(0, 500));
                      setLimitsMessage(null);
                    }}
                    placeholder="Причина изменения (необязательно)"
                    maxLength={500}
                    aria-label="Причина изменения анти-тильта"
                    data-testid="antitilt-reason-input"
                    className="w-full h-[22px] px-1.5 rounded bg-[#09090B] border border-[#27272A] focus:border-white/[0.22] focus:outline-none text-[10px] text-[#FAFAFA] placeholder:text-[#71717A]"
                  />
                  {!antitiltEnabled && (
                    <p
                      data-testid="antitilt-off-hint"
                      className="text-[9.5px] leading-tight text-[#71717A]"
                    >
                      Kill Switch и жёсткие лимиты (планки цены, дискретный аукцион, права счёта)
                      остаются активны.
                    </p>
                  )}
                </div>

                <label
                  data-testid="antitilt-max-trades-row"
                  data-antitilt-disabled={antitiltEnabled ? "false" : "true"}
                  className={`flex items-center justify-between gap-2 text-[10px] text-[#A1A1AA] ${
                    antitiltEnabled ? "" : "opacity-45"
                  }`}
                >
                  <span className="truncate">Макс. сделок/день</span>
                  <input
                    type="text"
                    inputMode="numeric"
                    value={maxTradesInput}
                    disabled={!antitiltEnabled}
                    onChange={(e) => {
                      setMaxTradesInput(e.target.value);
                      setLimitsMessage(null);
                    }}
                    placeholder="10"
                    data-testid="risk-limit-max-trades"
                    className="w-[64px] h-[22px] px-1.5 rounded bg-[#09090B] border border-[#27272A] focus:border-white/[0.22] focus:outline-none text-right font-num text-[11px] text-[#FAFAFA] disabled:cursor-not-allowed"
                  />
                </label>

                <div
                  data-testid="antitilt-cooldown-row"
                  data-antitilt-disabled={antitiltEnabled ? "false" : "true"}
                  className={`flex items-center justify-between gap-1 text-[10px] text-[#A1A1AA] ${
                    antitiltEnabled ? "" : "opacity-45"
                  }`}
                >
                  <span className="truncate" title="Охлаждение: стопов подряд / минут">
                    Охлаждение: стоп / мин
                  </span>
                  <div className="flex items-center gap-1 shrink-0">
                    <input
                      type="text"
                      inputMode="numeric"
                      aria-label="Охлаждение: стопов подряд"
                      title="Охлаждение: стопов подряд"
                      value={cooldownLossesInput}
                      disabled={!antitiltEnabled}
                      onChange={(e) => {
                        setCooldownLossesInput(e.target.value);
                        setLimitsMessage(null);
                      }}
                      placeholder="3"
                      data-testid="risk-limit-cooldown-losses"
                      className="w-[34px] h-[22px] px-1 rounded bg-[#09090B] border border-[#27272A] focus:border-white/[0.22] focus:outline-none text-right font-num text-[11px] text-[#FAFAFA] disabled:cursor-not-allowed"
                    />
                    <span className="text-[#71717A]">/</span>
                    <input
                      type="text"
                      inputMode="numeric"
                      aria-label="Охлаждение: минут"
                      title="Охлаждение: минут"
                      value={cooldownMinutesInput}
                      disabled={!antitiltEnabled}
                      onChange={(e) => {
                        setCooldownMinutesInput(e.target.value);
                        setLimitsMessage(null);
                      }}
                      placeholder="30"
                      data-testid="risk-limit-cooldown-minutes"
                      className="w-[40px] h-[22px] px-1 rounded bg-[#09090B] border border-[#27272A] focus:border-white/[0.22] focus:outline-none text-right font-num text-[11px] text-[#FAFAFA] disabled:cursor-not-allowed"
                    />
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-1.5">
                  <label className="flex flex-col gap-0.5 text-[9.5px] text-[#A1A1AA]">
                    <span className="truncate">Тариф акции %</span>
                    <input
                      type="text"
                      inputMode="decimal"
                      value={stockCommissionInput}
                      onChange={(e) => {
                        setStockCommissionInput(e.target.value);
                        setLimitsMessage(null);
                      }}
                      placeholder="0,05"
                      data-testid="risk-limit-stock-commission"
                      className="w-full h-[22px] px-1.5 rounded bg-[#09090B] border border-[#27272A] focus:border-white/[0.22] focus:outline-none text-right font-num text-[11px] text-[#FAFAFA]"
                    />
                  </label>

                  <label className="flex flex-col gap-0.5 text-[9.5px] text-[#A1A1AA]">
                    <span className="truncate">FORTS %</span>
                    <input
                      type="text"
                      inputMode="decimal"
                      value={futuresCommissionInput}
                      onChange={(e) => {
                        setFuturesCommissionInput(e.target.value);
                        setLimitsMessage(null);
                      }}
                      placeholder="0,01"
                      data-testid="risk-limit-futures-commission"
                      className="w-full h-[22px] px-1.5 rounded bg-[#09090B] border border-[#27272A] focus:border-white/[0.22] focus:outline-none text-right font-num text-[11px] text-[#FAFAFA]"
                    />
                  </label>
                </div>
              </div>

              <div className="mt-auto pt-1 flex items-center justify-between gap-2">
                <div className="min-w-0 text-[10px] truncate">
                  {limitsMessage ? (
                    <span
                      className={
                        limitsMessage.kind === "ok" ? "text-emerald-400" : "text-red-300"
                      }
                    >
                      {limitsMessage.text}
                    </span>
                  ) : (
                    <span className="text-[#71717A]">Формат: 1,5</span>
                  )}
                </div>
                <button
                  type="submit"
                  disabled={savingLimits || !onSaveRiskLimits}
                  data-testid="risk-limits-save-btn"
                  className="h-[24px] px-2.5 shrink-0 rounded bg-emerald-500/15 border border-emerald-500/40 text-emerald-300 text-[11px] font-medium hover:bg-emerald-500/25 disabled:opacity-45 cursor-pointer disabled:cursor-not-allowed transition-colors"
                >
                  {savingLimits ? "…" : "Сохранить"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </section>
  );
}

