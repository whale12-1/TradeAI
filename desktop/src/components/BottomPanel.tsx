import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { ArrowLeftRight, ChevronDown, ChevronUp, Download, Plus, ScrollText, Shield, XCircle } from "lucide-react";
import { AccountXrayTab } from "./AccountXrayTab";
import { AlertsPanel } from "./AlertsPanel";
import { BacktestLabTab } from "./BacktestLabTab";
import { BotsTournamentTab } from "./BotsTournamentTab";
import { MlDiagnosticsTab } from "./MlDiagnosticsTab";
import { NewsRadarTab } from "./NewsRadarTab";
import { OrderTicketPanel } from "./OrderTicketPanel";
import { TradeJournalView } from "./TradeJournalView";
import {
  cancelAllConditionalOrders,
  cancelConditionalOrder,
  downloadAuditExport,
  fetchConditionalOrders,
  fetchNews,
  fetchRiskAudit,
  moveActiveOrderPrice,
  moveConditionalOrderPrice,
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
import type {
  ActiveOrder,
  AlertEventView,
  AlertView,
  BacktestTrade,
  BotLiveSignal,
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
  | "bots";
type JournalSubTab = "trades" | "diffs" | "risk_audit" | "events";
type OrdersSubTab = "regular" | "conditional";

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
  enabledModules?: string[] | null;
  onOpenConditionalOrderModal?: (ticker?: string) => void;
  conditionalOrdersRefreshKey?: number;
  onOrderbookPriceClick?: (side: "BID" | "ASK", price: string, lots?: number) => void;
  domLinkGroup?: LinkGroup;
  onChangeDomLinkGroup?: (group: LinkGroup) => void;
  onRefreshOrders?: () => Promise<void> | void;
  onFlattenPosition?: (ticker: string) => Promise<void> | void;
  onReversePosition?: (ticker: string) => Promise<void> | void;
  onOrderDiffCreated?: (diff: OrderDiffView) => void;
  brokerError?: string | null;
  liveBotSignals?: BotLiveSignal[];
  onAcceptBotSignal?: (signal: BotLiveSignal) => void;
  alerts?: AlertView[];
  alertEvents?: AlertEventView[];
  lastPrice?: string | null;
  alertSoundEnabled?: boolean;
  onToggleAlertSound?: () => void;
  onRefreshAlerts?: () => Promise<void> | void;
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
    return "border-emerald-500/40 bg-emerald-500/12 text-emerald-300";
  }
  if (status === "DRAFT") {
    return "border-sky-500/40 bg-sky-500/12 text-sky-300";
  }
  if (status === "TRIGGERED") {
    return "border-amber-500/40 bg-amber-500/12 text-amber-300";
  }
  if (status === "FILLED") {
    return "border-teal-500/40 bg-teal-500/12 text-teal-300";
  }
  if (status === "REJECTED") {
    return "border-rose-500/40 bg-rose-500/12 text-rose-300";
  }
  return "border-slate-400/20 bg-[#090c10] text-[#8b9bb0]";
}

function isConditionalCancellable(status: ConditionalOrderStatus): boolean {
  return status === "DRAFT" || status === "ACTIVE" || status === "TRIGGERED";
}

function diffStatusClass(status: OrderDiffStatus): string {
  if (status === "APPROVED_EXECUTED") {
    return "border-emerald-500/40 bg-emerald-500/10 text-emerald-300";
  }
  if (status === "REJECTED" || status === "EXPIRED") {
    return "border-[#2a384b] bg-[#090c10] text-[#8b9bb0]";
  }
  return "border-sky-500/40 bg-sky-500/10 text-sky-300";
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
  enabledModules = null,
  onOpenConditionalOrderModal,
  conditionalOrdersRefreshKey = 0,
  onOrderbookPriceClick,
  domLinkGroup = "blue",
  onChangeDomLinkGroup,
  onRefreshOrders,
  onFlattenPosition,
  onReversePosition,
  onOrderDiffCreated,
  brokerError = null,
  liveBotSignals = [],
  onAcceptBotSignal,
  alerts = [],
  alertEvents = [],
  lastPrice = null,
  alertSoundEnabled = false,
  onToggleAlertSound,
  onRefreshAlerts,
}: BottomPanelProps) {
  const [ticketOpen, setTicketOpen] = useState(false);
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
  const orderbookClickable = executionProEnabled && Boolean(onOrderbookPriceClick);

  const visibleTabs = useMemo(() => {
    const allTabs: [BottomTab, string, string][] = [
      ["orderbook", "Стакан и Лента", "bottom-tab-orderbook"],
      ["orders", "Заявки", "tab-orders"],
      ["alerts", "Алерты", "bottom-tab-alerts"],
      ["ml", "ML-диагностика", "bottom-tab-ml"],
      ["backtest", "Бэктест", "bottom-tab-backtest"],
      ["xray", "Рентген", "bottom-tab-xray"],
      ["news", "Новости", "bottom-tab-news"],
      ["journal", "Журнал и Лимиты", "bottom-tab-journal"],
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
  const [diffBusyId, setDiffBusyId] = useState<string | null>(null);
  const [diffError, setDiffError] = useState<string | null>(null);
  const [cancellingOrderId, setCancellingOrderId] = useState<string | null>(null);
  const [cancellingAllOrders, setCancellingAllOrders] = useState(false);

  useEffect(() => {
    if (!visibleTabs.some(([id]) => id === tab)) {
      setTab(visibleTabs[0]?.[0] ?? "orders");
    }
  }, [visibleTabs, tab]);

  const loadRiskAudit = useCallback(async () => {
    try {
      const res = await fetchRiskAudit({ limit: 150 });
      setRiskAuditItems(res.items ?? []);
    } catch {
      // Ignore transient audit load errors
    }
  }, []);

  useEffect(() => {
    if (tab === "journal" && journalSubTab === "risk_audit") {
      void loadRiskAudit();
    }
  }, [tab, journalSubTab, loadRiskAudit, orderDiffs.length]);

  const handleDropOrderOnPrice = async (targetPrice: string) => {
    if (!draggingOrder) return;
    const dragged = draggingOrder;
    setDraggingOrder(null);
    setDomDragError(null);
    try {
      if (dragged.kind === "limit") {
        await moveActiveOrderPrice(dragged.id, targetPrice);
        onJournalEvent?.("ok", `Заявка ${dragged.id} перенесена на ${formatPrice(targetPrice)}`);
        await onRefreshOrders?.();
      } else {
        await moveConditionalOrderPrice(dragged.id, targetPrice);
        onJournalEvent?.("ok", `Условный стоп ${dragged.id} перенесён на ${formatPrice(targetPrice)}`);
        const res = await fetchConditionalOrders();
        setConditionalOrders(res.orders ?? []);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Не удалось перенести заявку";
      setDomDragError(msg);
      onJournalEvent?.("warn", msg);
    }
  };

  const handleAuditExport = async (
    kind: "trades" | "orders" | "risk_audit",
    fmt: "csv" | "json",
  ) => {
    setExportBusy(true);
    setDiffError(null);
    try {
      const filename = await downloadAuditExport(kind, fmt);
      onJournalEvent?.("ok", `Экспортирован журнал: ${filename}`);
    } catch (err) {
      setDiffError(err instanceof Error ? err.message : "Ошибка экспорта журнала");
    } finally {
      setExportBusy(false);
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

  useEffect(() => {
    if (!newsEnabled) {
      setHighShockCount(0);
      return;
    }
    let cancelled = false;
    fetchNews({ shock_level: "HIGH", hours: 1, limit: 50 })
      .then((res) => {
        if (!cancelled) {
          setHighShockCount(res?.count ?? res?.items?.length ?? 0);
        }
      })
      .catch(() => {
        // Ignore badge fetch errors silently so panel stays responsive offline
      });
    return () => {
      cancelled = true;
    };
  }, [newsRefreshTick, newsEnabled]);

  const loadConditionalOrders = useCallback(async () => {
    if (!conditionalOrdersEnabled) {
      setConditionalOrders([]);
      return;
    }
    setConditionalLoading(true);
    setConditionalError(null);
    try {
      const res = await fetchConditionalOrders();
      setConditionalOrders(res?.orders ?? []);
    } catch {
      // Keep panel resilient offline or in partial mock test environments.
    } finally {
      setConditionalLoading(false);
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

  const activeConditionalCount = useMemo(
    () => conditionalOrders.filter((o) => isConditionalCancellable(o.status)).length,
    [conditionalOrders],
  );

  const handleCancelConditional = async (orderId: string) => {
    setCancellingCondId(orderId);
    setConditionalError(null);
    try {
      await cancelConditionalOrder(orderId);
      await loadConditionalOrders();
    } catch (err) {
      setConditionalError(err instanceof Error ? err.message : "Не удалось отменить заявку");
    } finally {
      setCancellingCondId(null);
    }
  };

  const handleCancelAllConditional = async () => {
    setCancellingAllCond(true);
    setConditionalError(null);
    try {
      await cancelAllConditionalOrders();
      await loadConditionalOrders();
    } catch (err) {
      setConditionalError(err instanceof Error ? err.message : "Не удалось отменить все заявки");
    } finally {
      setCancellingAllCond(false);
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
      setLimitsMessage({ kind: "ok", text: "Лимиты сохранены" });
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Ошибка сохранения";
      setLimitsMessage({ kind: "err", text: msg });
    } finally {
      setSavingLimits(false);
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
      setDiffError(err instanceof Error ? err.message : "Не удалось исполнить заявку");
    } finally {
      setDiffBusyId(null);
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

  const panelHeightClass =
    height !== undefined
      ? ""
      : `${expanded ? "h-[390px]" : "h-[232px]"} transition-[height] duration-150`;
  const panelStyle =
    height !== undefined ? { height: expanded ? Math.max(height, 390) : height } : undefined;

  return (
    <section
      style={panelStyle}
      className={`${panelHeightClass} shrink-0 bg-[var(--bg-surface)] flex flex-col min-h-0 overflow-hidden`}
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
              {formatPrice(orderbook?.spread_abs)} ₽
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
          {/* Unified Single Non-Overlapping DOM Control Bar */}
          <div className="h-8 shrink-0 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 flex items-center justify-between gap-3 text-[10.5px] overflow-x-auto no-scrollbar whitespace-nowrap">
            {/* Left: Microstructure Metrics */}
            <div data-testid="microstructure-strip" className="flex items-center gap-3 min-w-0 shrink-0">
              <span className="text-[var(--text-secondary)]">
                Спред:{" "}
                <span className="font-num font-medium text-[var(--text-primary)]">
                  {formatDecimalRu(microstructure?.spread_bps, 1)} б.п.
                </span>
              </span>

              <div className="flex items-center gap-1.5" title="Дисбаланс Bid/Ask в стакане">
                <span className="text-[var(--text-secondary)]">Дисбаланс:</span>
                <div className="w-[56px] h-[5px] rounded-full bg-white/[0.06] overflow-hidden flex shrink-0">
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

              <span className="hidden xl:inline text-[var(--text-secondary)]">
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
                data-testid="tape-cvd-badge"
                title="Кумулятивная дельта сессии (CVD): покупки минус продажи"
                className={`px-1.5 py-px rounded font-num text-[10px] font-medium ${
                  decimalSign(microstructure?.cvd_rub) === 1
                    ? "bg-[var(--color-up-tint)] text-[#22C55E]"
                    : decimalSign(microstructure?.cvd_rub) === -1
                      ? "bg-[var(--color-down-tint)] text-[#EF4444]"
                      : "bg-white/[0.04] text-[var(--text-secondary)]"
                }`}
              >
                CVD {microstructure?.cvd_lots ?? 0} л. · {formatSignedRub(microstructure?.cvd_rub ?? "0")}
              </span>

              <span
                className={`hidden min-[1440px]:inline text-[10px] font-num ${
                  walls.length > 0 ? "text-[#F59E0B]" : "text-[var(--text-muted)]"
                }`}
              >
                Плотности: {walls.length}
              </span>
            </div>

            {/* Right: Controls & Restrained Execution Actions */}
            <div data-testid="execution-pro-bar" className="flex items-center gap-1.5 shrink-0">
              <div
                className="inline-flex items-center gap-0.5 rounded-md bg-[var(--bg-elevated)] p-0.5"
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
                        ? "bg-white/[0.12] text-[var(--text-primary)] font-semibold"
                        : "text-[var(--text-muted)] hover:text-[var(--text-primary)]"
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
                  className="w-8 h-[18px] px-1 bg-transparent text-[10px] font-num text-[var(--text-primary)] text-right focus:outline-none"
                />
              </div>

              {onChangeDomLinkGroup && (
                <select
                  aria-label="Цветовая группа DOM"
                  data-testid="dom-link-group"
                  value={domLinkGroup}
                  onChange={(e) => onChangeDomLinkGroup(e.target.value as LinkGroup)}
                  className="h-[22px] px-1.5 rounded-md bg-[var(--bg-elevated)] border border-[var(--border-subtle)] text-[10px] text-[var(--text-secondary)]"
                >
                  <option value="none">Без</option>
                  <option value="blue">Синий</option>
                  <option value="green">Зелёный</option>
                  <option value="amber">Янтар.</option>
                </select>
              )}

              <select
                aria-label="Фильтр крупных принтов"
                data-testid="tape-size-filter"
                value={tapeMinNotional}
                onChange={(e) => setTapeMinNotional(e.target.value)}
                className="h-[22px] px-1.5 rounded-md bg-[var(--bg-elevated)] border border-[var(--border-subtle)] text-[10px] text-[var(--text-secondary)]"
              >
                <option value="">Лента: все</option>
                <option value="50000">≥ 50 тыс. ₽</option>
                <option value="250000">≥ 250 тыс. ₽</option>
                <option value="1000000">≥ 1 млн ₽</option>
              </select>

              {showObSimToggle && onToggleSimulator && (
                <button
                  type="button"
                  data-testid="orderbook-simulator-toggle"
                  aria-pressed={simulatorEnabled || feedStatus === "simulator"}
                  onClick={() => void onToggleSimulator(!(simulatorEnabled || feedStatus === "simulator"))}
                  className={`h-[22px] px-2 rounded-md border border-transparent text-[10px] font-medium cursor-pointer transition-colors ${
                    simulatorEnabled || feedStatus === "simulator"
                      ? "bg-[var(--color-warn-tint)] text-[#F59E0B]"
                      : "text-[var(--text-secondary)] hover:bg-white/[0.06] hover:text-[#F59E0B]"
                  }`}
                >
                  Симулятор
                </button>
              )}

              <span className="h-3.5 w-px bg-[var(--border-subtle)] mx-0.5 shrink-0" aria-hidden="true" />

              <button
                type="button"
                data-testid="toggle-order-ticket-btn"
                onClick={() => setTicketOpen((prev) => !prev)}
                className={`h-[22px] px-2 rounded-md border border-transparent font-medium cursor-pointer inline-flex items-center gap-1 transition-colors ${
                  ticketOpen
                    ? "bg-[#22C55E]/25 text-[#22C55E]"
                    : "bg-[var(--color-up-tint)] hover:bg-[#22C55E]/20 text-[#22C55E]"
                }`}
              >
                <Plus className="h-3 w-3 shrink-0" strokeWidth={1.5} />
                <span>{ticketOpen ? "Скрыть" : `Заявка`}</span>
              </button>

              {onFlattenPosition && (
                <button
                  type="button"
                  data-testid="btn-flatten-position"
                  disabled={tradingHalted || execBusy !== null}
                  onClick={() => {
                    setExecBusy("flatten");
                    Promise.resolve(onFlattenPosition(ticker)).finally(() => setExecBusy(null));
                  }}
                  title={`Flatten: экстренно закрыть всю позицию по ${ticker} по рынку`}
                  className="h-[22px] px-2 rounded-md border border-transparent hover:bg-white/[0.06] text-[var(--text-secondary)] hover:text-[#F59E0B] font-medium disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer inline-flex items-center gap-1 transition-colors"
                >
                  <span className="h-1.5 w-1.5 rounded-full bg-[#F59E0B]/70" aria-hidden="true" />
                  <span>{execBusy === "flatten" ? "Закрытие…" : "Flatten"}</span>
                </button>
              )}

              {onReversePosition && (
                <button
                  type="button"
                  data-testid="btn-reverse-position"
                  disabled={tradingHalted || execBusy !== null}
                  onClick={() => {
                    setExecBusy("reverse");
                    Promise.resolve(onReversePosition(ticker)).finally(() => setExecBusy(null));
                  }}
                  title={`Reverse: развернуть позицию по ${ticker} (2× в противоположную сторону)`}
                  className="h-[22px] px-2 rounded-md border border-transparent hover:bg-white/[0.06] text-[var(--text-secondary)] hover:text-[var(--text-primary)] font-medium disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer inline-flex items-center gap-1 transition-colors"
                >
                  <ArrowLeftRight className="h-3 w-3 shrink-0" strokeWidth={1.5} />
                  <span>{execBusy === "reverse" ? "Разворот…" : "Reverse"}</span>
                </button>
              )}

              {onCancelAllOrders && (
                <button
                  type="button"
                  data-testid="btn-exec-cancel-all"
                  disabled={cancellingAllOrders}
                  onClick={() => void handleCancelAll()}
                  title="Отменить все активные лимитные и условные заявки"
                  className="h-[22px] px-2 rounded-md border border-transparent hover:bg-white/[0.06] text-[var(--text-secondary)] hover:text-[#EF4444] font-medium disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer inline-flex items-center gap-1 transition-colors"
                >
                  <XCircle className="h-3 w-3 shrink-0 text-[#EF4444]/75" strokeWidth={1.5} />
                  <span>{cancellingAllOrders ? "Отмена…" : "Cancel All"}</span>
                </button>
              )}

              {brokerError && (
                <span
                  data-testid="broker-degraded-banner"
                  className="text-[10px] text-[#EF4444] truncate max-w-[200px]"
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
              onClose={() => setTicketOpen(false)}
              onDraftCreated={onOrderDiffCreated}
              onApproveDiff={onApproveOrderDiff}
              onRejectDiff={onRejectOrderDiff}
              onShowDiffOnChart={onSelectOrderDiff}
            />
          )}

          <div className="flex-1 min-h-0 grid grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)] divide-x divide-[var(--border-subtle)] overflow-hidden">
          {/* Left: Flat Bid/Ask Orderbook */}
          <div className="min-w-0 min-h-0 grid grid-cols-2 divide-x divide-[var(--border-subtle)] overflow-hidden" data-testid="orderbook-panel">
            {/* Bids */}
            <div className="flex flex-col min-h-0 overflow-hidden">
              <div className="h-[22px] shrink-0 grid grid-cols-[minmax(0,1.2fr)_38px_minmax(0,1fr)] gap-1.5 px-2 items-center text-[10px] uppercase tracking-wider text-[#64748b]">
                <span className="truncate">Сумма</span>
                <span className="text-right">Лоты</span>
                <span className="text-right text-emerald-400/80">Bid</span>
              </div>
              <div className="flex-1 min-h-0 overflow-y-auto">
                {bids.length === 0 ? (
                  <div className="p-3 text-[11px] text-[#5d6d82] text-center">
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
                            void handleDropOrderOnPrice(lvl.price);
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
                        <span className="relative text-[#8b9bb0] truncate flex items-center gap-1 min-w-0">
                          {lvlLimits.map((ord) => (
                            <span
                              key={ord.id}
                              draggable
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
                              draggable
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
                        <span className="relative text-right text-[#e6edf3]">{formatVolume(lvl.quantity)}</span>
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
              <div className="h-[22px] shrink-0 grid grid-cols-[minmax(0,1fr)_38px_minmax(0,1.2fr)] gap-1.5 px-2 items-center text-[10px] uppercase tracking-wider text-[#64748b]">
                <span className="text-red-400/80">Ask</span>
                <span className="text-right">Лоты</span>
                <span className="text-right truncate">Сумма</span>
              </div>
              <div className="flex-1 min-h-0 overflow-y-auto">
                {asks.length === 0 ? (
                  <div className="p-3 text-[11px] text-[#5d6d82] text-center">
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
                            void handleDropOrderOnPrice(lvl.price);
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
                        <span className="relative text-right text-[#e6edf3]">{formatVolume(lvl.quantity)}</span>
                        <span className="relative text-right text-[#8b9bb0] truncate flex items-center justify-end gap-1 min-w-0">
                          <span className="truncate">
                            {formatRub(wall ? wall.notional_rub : lvl.total_rub, 0)}
                          </span>
                          {lvlLimits.map((ord) => (
                            <span
                              key={ord.id}
                              draggable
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
                              draggable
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
            <div className="h-[22px] shrink-0 grid grid-cols-[64px_1fr_44px_40px_1fr] gap-1 px-2 items-center text-[10px] uppercase tracking-wider text-[#64748b]">
              <span>Время</span>
              <span className="text-right">Цена</span>
              <span className="text-right">Лоты</span>
              <span className="text-center">Стор.</span>
              <span className="text-right truncate">Сумма ₽</span>
            </div>
            <div className="flex-1 min-h-0 overflow-y-auto">
              {filteredTape.length === 0 ? (
                <div className="p-3 text-[11px] text-[#64748b] text-center">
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
                      className={`h-[20px] grid grid-cols-[64px_1fr_44px_40px_1fr] gap-1 px-2 rounded-lg items-center text-[11px] font-num tabular-nums hover:bg-white/[0.04] transition-colors ${
                        isLarge ? "bg-amber-500/10 ring-1 ring-inset ring-amber-400/25" : ""
                      }`}
                    >
                      <span className="text-[#5d6d82] truncate">{formatTimeShort(item.ts)}</span>
                      <span
                        className={`text-right font-medium truncate ${
                          isBuy ? "text-emerald-400" : "text-red-400"
                        }`}
                      >
                        {formatPrice(item.price)}
                      </span>
                      <span className="text-right text-[#e6edf3]">{formatVolume(item.lots)}</span>
                      <span
                        className={`text-center text-[9.5px] font-mono font-semibold ${
                          isBuy ? "text-emerald-400" : "text-red-400"
                        }`}
                      >
                        {item.side}
                      </span>
                      <span className="text-right text-[#8b9bb0] truncate">
                        {formatRub(item.notional_rub, 0)}
                      </span>
                    </div>
                  );
                })
              )}
            </div>
          </div>
          </div>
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
                      ? "bg-white/[0.09] text-[#f1f5f9]"
                      : "text-[#8b9bb0] hover:text-[#f1f5f9]"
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
                        : "text-[#8b9bb0] hover:text-[#f1f5f9]"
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
              </div>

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
                  className="h-[22px] px-2 rounded border border-teal-500/40 bg-teal-500/12 hover:bg-teal-500/20 text-[10.5px] font-medium text-teal-200 cursor-pointer flex items-center gap-1 transition-colors whitespace-nowrap"
                >
                  <Plus className="h-3 w-3 shrink-0" />
                  <span>Условная заявка</span>
                </button>
              )}

              {ordersSubTab === "regular" ? (
                <button
                  type="button"
                  onClick={() => void handleCancelAll()}
                  disabled={activeOrders.length === 0 || !onCancelAllOrders || cancellingAllOrders}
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
                  disabled={activeConditionalCount === 0 || cancellingAllCond}
                  data-testid="cancel-all-conditional-btn"
                  className="h-[22px] px-2 rounded border border-rose-500/40 bg-rose-500/12 hover:bg-rose-500/20 text-[10.5px] font-medium text-rose-300 disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer flex items-center gap-1 transition-colors whitespace-nowrap"
                >
                  <XCircle className="h-3 w-3 shrink-0" />
                  <span>{cancellingAllCond ? "Отмена…" : "Отменить все"}</span>
                </button>
              )}
            </div>
          </div>

          {ordersSubTab === "regular" ? (
            <div className="flex-1 min-h-0 overflow-y-auto">
              {activeOrders.length === 0 ? (
                <div className="px-3 py-6 text-center text-[11px] text-[#5d6d82]" data-testid="orders-empty-state">
                  Нет активных лимитных заявок
                </div>
              ) : (
                <table className="w-full text-[11px] border-collapse" data-testid="active-orders-table">
                  <thead className="sticky top-0 bg-[#0d1117]/95 backdrop-blur-sm z-10 border-b border-white/[0.06] text-[10px] uppercase tracking-wider text-[#64748b]">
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
                          <td className="py-1 px-2.5 font-sans font-semibold text-[#e6edf3]">
                            {order.ticker}
                          </td>
                          <td
                            className={`py-1 px-2 font-sans font-medium ${
                              isBuy ? "text-emerald-400" : "text-rose-400"
                            }`}
                          >
                            {isBuy ? "Покупка" : "Продажа"}
                          </td>
                          <td className="py-1 px-2 text-right text-sky-300 font-medium">
                            {formatPrice(order.limit_price)} ₽
                          </td>
                          <td
                            className="py-1 px-2 text-right text-[#e6edf3]"
                            title={`${order.quantity} шт.`}
                          >
                            {order.lots}
                          </td>
                          <td className="py-1 px-2 text-right text-[#8b9bb0]">
                            {isBuy
                              ? formatRub(order.reserved_cash_rub)
                              : `${formatVolume(order.reserved_shares)} шт.`}
                          </td>
                          <td className="py-1 px-2 text-center">
                            <span className="inline-block px-1.5 py-px rounded border border-sky-500/40 bg-sky-500/10 text-[9px] font-mono text-sky-300">
                              {order.status}
                            </span>
                          </td>
                          <td className="py-1 px-2.5 text-right">
                            <button
                              type="button"
                              disabled={!onCancelOrder || isBusy}
                              onClick={() => void handleCancelOneOrder(order.id)}
                              data-testid={`btn-cancel-order-${order.id}`}
                              className="h-[20px] px-2 rounded border border-[#2a384b] bg-[#090c10] hover:border-rose-500/45 hover:text-rose-300 text-[10px] font-sans text-[#8b9bb0] disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed transition-colors"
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
                <div className="px-3 py-6 text-center text-[11px] text-[#5d6d82]">
                  Загрузка условных заявок…
                </div>
              ) : conditionalOrders.length === 0 ? (
                <div
                  className="px-3 py-6 text-center text-[11px] text-[#5d6d82]"
                  data-testid="conditional-orders-empty"
                >
                  Условных заявок (STOP-LIMIT / OCO / TRAILING) пока нет
                </div>
              ) : (
                <table className="w-full text-[11px] border-collapse" data-testid="conditional-orders-table">
                  <thead className="sticky top-0 bg-[#0d1117]/95 backdrop-blur-sm z-10 border-b border-white/[0.06] text-[10px] uppercase tracking-wider text-[#64748b]">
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
                            <span className="font-mono text-[10px] text-[#e6edf3]">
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
                              <span className="ml-1 px-1 py-px rounded border border-teal-500/35 bg-teal-500/10 text-[9px] font-mono text-teal-300">
                                {ord.oco_leg_role}
                              </span>
                            )}
                          </td>
                          <td className="py-1 px-2 font-sans font-semibold text-[#e6edf3]">
                            {ord.ticker}
                          </td>
                          <td
                            className={`py-1 px-2 font-sans font-medium ${
                              isBuy ? "text-emerald-400" : "text-rose-400"
                            }`}
                          >
                            {isBuy ? "Покупка" : "Продажа"}
                          </td>
                          <td className="py-1 px-2 text-right text-[#e6edf3] font-medium whitespace-nowrap">
                            {formatPrice(ord.trigger_price)} ₽
                          </td>
                          <td className="py-1 px-2 text-right text-amber-300 whitespace-nowrap">
                            {ord.limit_price ? `${formatPrice(ord.limit_price)} ₽` : "—"}
                            <span className="ml-1 text-[9.5px] text-[#8b9bb0]">
                              ({formatPercent(ord.protective_spread_pct, false, 2)})
                            </span>
                          </td>
                          <td className="py-1 px-2 text-right text-[#8b9bb0] whitespace-nowrap">
                            {ord.peak_price ? (
                              <>
                                {formatPrice(ord.peak_price)} ₽
                                {ord.trail_offset_pct && (
                                  <span className="ml-1 text-[9.5px] text-[#5d6d82]">
                                    (−{formatPercent(ord.trail_offset_pct, false, 2)})
                                  </span>
                                )}
                              </>
                            ) : (
                              "—"
                            )}
                          </td>
                          <td className="py-1 px-2 text-right text-[#e6edf3]" title={`${ord.quantity} шт.`}>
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
                              <button
                                type="button"
                                disabled={isBusy}
                                onClick={() => void handleCancelConditional(ord.id)}
                                data-testid={`btn-cancel-conditional-${ord.id}`}
                                className="h-[20px] px-2 rounded border border-[#2a384b] bg-[#090c10] hover:border-rose-500/45 hover:text-rose-300 text-[10px] font-sans text-[#8b9bb0] disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed transition-colors"
                              >
                                {cancellingCondId === ord.id ? "…" : "Отменить"}
                              </button>
                            ) : (
                              <span className="text-[10px] text-[#5d6d82]">—</span>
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
        <BacktestLabTab
          ticker={ticker}
          marketStats={marketStats}
          onShowBacktestTrades={onShowBacktestTrades}
          showingBacktestTrades={showingBacktestTrades}
        />
      )}

      {tab === "xray" && (
        <AccountXrayTab
          expanded={expanded}
          onJournalEvent={onJournalEvent}
        />
      )}

      {tab === "news" && (
        <NewsRadarTab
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
                        ? "bg-white/[0.09] text-[#f1f5f9]"
                        : "text-[#8b9bb0] hover:text-[#f1f5f9]"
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
                    className="h-[20px] px-1.5 rounded border border-white/[0.1] bg-white/[0.03] hover:bg-white/[0.08] text-[9.5px] text-[#cbd5e1] inline-flex items-center gap-1 cursor-pointer disabled:opacity-45"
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
                    className="h-[20px] px-1.5 rounded border border-white/[0.1] bg-white/[0.03] hover:bg-white/[0.08] text-[9.5px] text-[#cbd5e1] inline-flex items-center gap-1 cursor-pointer disabled:opacity-45"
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
                  <div className="px-3 py-3 text-[11px] text-[#5d6d82]">Order Diff пока нет</div>
                ) : (
                  <table className="w-full text-[11px] border-collapse">
                    <thead className="sticky top-0 bg-[#10151d] z-10 border-b border-[#1e2937]/70 text-[10px] uppercase tracking-wider text-[#5d6d82]">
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
                    <tbody className="divide-y divide-[#1e2937]/40">
                      {orderDiffs.map((diff) => {
                        const isDraft = diff.status === "DRAFT";
                        const isBusy = diffBusyId === diff.id;
                        const approveDisabled =
                          !onApproveOrderDiff ||
                          isBusy ||
                          diff.verdict === "BLOCK" ||
                          tradingHalted;
                        return (
                          <tr
                            key={diff.id}
                            onClick={() => onSelectOrderDiff?.(diff)}
                            data-testid={`order-diff-row-${diff.id}`}
                            className={`hover:bg-[#141b24]/70 ${onSelectOrderDiff ? "cursor-pointer" : ""}`}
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
                            <td className="py-1 px-2 font-medium text-[#e6edf3]">{diff.ticker}</td>
                            <td
                              className={`py-1 px-2 whitespace-nowrap ${
                                diff.side === "buy" ? "text-emerald-400" : "text-rose-400"
                              }`}
                            >
                              {diff.side === "buy" ? "Покупка" : "Продажа"}
                            </td>
                            <td className="py-1 px-2 text-right font-num text-[#e6edf3]">
                              {diff.lots}
                            </td>
                            <td className="py-1 px-2 text-right font-num text-[#8b9bb0] whitespace-nowrap">
                              <span className="text-sky-300">{formatPrice(diff.entry_price)}</span>
                              {" / "}
                              <span className="text-rose-300">{formatPrice(diff.stop_loss)}</span>
                              {" / "}
                              <span className="text-emerald-300">
                                {formatPrice(diff.take_profit)}
                              </span>
                            </td>
                            <td className="py-1 px-2 text-right font-num text-[#e6edf3] whitespace-nowrap">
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
                                    className="h-[18px] px-1.5 rounded border border-[#2a384b] bg-[#090c10] text-[10px] text-[#8b9bb0] hover:text-[#e6edf3] disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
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
                                <span className="text-[10px] text-[#5d6d82]">—</span>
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
                  <div className="text-[#5d6d82] py-2">Журнал риск-событий пока пуст</div>
                ) : (
                  riskAuditItems.map((item) => (
                    <div
                      key={item.id}
                      data-testid={`risk-audit-row-${item.id}`}
                      className="flex items-baseline gap-2 border-b border-white/[0.03] py-1"
                    >
                      <span className="text-[#5d6d82] font-num shrink-0">
                        {formatTimeShort(item.created_at)}
                      </span>
                      <span
                        className={`px-1 py-px rounded border text-[9px] font-mono shrink-0 ${
                          item.event_type.includes("block")
                            ? "border-rose-500/40 bg-rose-500/15 text-rose-300"
                            : item.event_type.includes("warn")
                              ? "border-amber-500/40 bg-amber-500/15 text-amber-300"
                              : "border-slate-500/30 bg-slate-500/10 text-[#9db0c6]"
                        }`}
                      >
                        {item.event_type}
                      </span>
                      <span className="text-[#cbd5e1] break-words">{item.reason}</span>
                    </div>
                  ))
                )}
              </div>
            )}

            {journalSubTab === "events" && (
              <div className="flex-1 min-h-0 overflow-y-auto px-3 py-1.5 space-y-1 font-mono text-[11px]">
                <div className="flex items-center gap-1.5 text-[10px] text-[#5d6d82] pb-1 border-b border-[#1e2937]/40 mb-1">
                  <ScrollText className="h-3 w-3 text-teal-400" />
                  <span>События текущей сессии</span>
                </div>
                {events.length === 0 ? (
                  <div className="text-[#5d6d82] py-2">Пока нет событий</div>
                ) : (
                  events.map((ev) => (
                    <div key={ev.id} className="flex items-baseline gap-2">
                      <span className="text-[#5d6d82] font-num shrink-0">
                        {formatTimeShort(ev.ts)}
                      </span>
                      <span
                        className={
                          ev.level === "warn"
                            ? "text-amber-300"
                            : ev.level === "ok"
                              ? "text-emerald-300"
                              : "text-[#8b9bb0]"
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
            <div className="h-[32px] shrink-0 px-3 border-b border-white/[0.05] flex items-center gap-1.5 text-[11px] font-medium text-[#f1f5f9]">
              <Shield className="h-3.5 w-3.5 text-teal-400 shrink-0" />
              <span className="truncate">Лимиты RiskEngine</span>
              {tradingHalted && (
                <span className="ml-auto px-1 py-px rounded border border-red-500/40 bg-red-500/15 text-[9px] font-mono text-red-300">
                  HALT
                </span>
              )}
            </div>
            <form
              onSubmit={(e) => void handleSaveLimits(e)}
              className="flex-1 min-h-0 overflow-y-auto px-2.5 py-2 flex flex-col gap-1.5"
            >
              <label className="flex items-center justify-between gap-2 text-[10px] text-[#8b9bb0]">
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
                  className="w-[64px] h-[22px] px-1.5 rounded bg-[#090c10] border border-[#1e2937] focus:border-teal-500/60 focus:outline-none text-right font-num text-[11px] text-[#e6edf3]"
                />
              </label>

              <label className="flex items-center justify-between gap-2 text-[10px] text-[#8b9bb0]">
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
                  className="w-[64px] h-[22px] px-1.5 rounded bg-[#090c10] border border-[#1e2937] focus:border-teal-500/60 focus:outline-none text-right font-num text-[11px] text-[#e6edf3]"
                />
              </label>

              <label className="flex items-center justify-between gap-2 text-[10px] text-[#8b9bb0]">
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
                  className="w-[64px] h-[22px] px-1.5 rounded bg-[#090c10] border border-[#1e2937] focus:border-teal-500/60 focus:outline-none text-right font-num text-[11px] text-[#e6edf3]"
                />
              </label>

              <div className="border-t border-[#1e2937]/60 pt-1.5 mt-0.5 space-y-1.5">
                <label className="flex items-center justify-between gap-2 text-[10px] text-[#8b9bb0]">
                  <span className="truncate">Макс. сделок/день</span>
                  <input
                    type="text"
                    inputMode="numeric"
                    value={maxTradesInput}
                    onChange={(e) => {
                      setMaxTradesInput(e.target.value);
                      setLimitsMessage(null);
                    }}
                    placeholder="10"
                    data-testid="risk-limit-max-trades"
                    className="w-[64px] h-[22px] px-1.5 rounded bg-[#090c10] border border-[#1e2937] focus:border-teal-500/60 focus:outline-none text-right font-num text-[11px] text-[#e6edf3]"
                  />
                </label>

                <div className="flex items-center justify-between gap-1 text-[10px] text-[#8b9bb0]">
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
                      onChange={(e) => {
                        setCooldownLossesInput(e.target.value);
                        setLimitsMessage(null);
                      }}
                      placeholder="3"
                      data-testid="risk-limit-cooldown-losses"
                      className="w-[34px] h-[22px] px-1 rounded bg-[#090c10] border border-[#1e2937] focus:border-teal-500/60 focus:outline-none text-right font-num text-[11px] text-[#e6edf3]"
                    />
                    <span className="text-[#5d6d82]">/</span>
                    <input
                      type="text"
                      inputMode="numeric"
                      aria-label="Охлаждение: минут"
                      title="Охлаждение: минут"
                      value={cooldownMinutesInput}
                      onChange={(e) => {
                        setCooldownMinutesInput(e.target.value);
                        setLimitsMessage(null);
                      }}
                      placeholder="30"
                      data-testid="risk-limit-cooldown-minutes"
                      className="w-[40px] h-[22px] px-1 rounded bg-[#090c10] border border-[#1e2937] focus:border-teal-500/60 focus:outline-none text-right font-num text-[11px] text-[#e6edf3]"
                    />
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-1.5">
                  <label className="flex flex-col gap-0.5 text-[9.5px] text-[#8b9bb0]">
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
                      className="w-full h-[22px] px-1.5 rounded bg-[#090c10] border border-[#1e2937] focus:border-teal-500/60 focus:outline-none text-right font-num text-[11px] text-[#e6edf3]"
                    />
                  </label>

                  <label className="flex flex-col gap-0.5 text-[9.5px] text-[#8b9bb0]">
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
                      className="w-full h-[22px] px-1.5 rounded bg-[#090c10] border border-[#1e2937] focus:border-teal-500/60 focus:outline-none text-right font-num text-[11px] text-[#e6edf3]"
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
                    <span className="text-[#5d6d82]">Формат: 1,5</span>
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

