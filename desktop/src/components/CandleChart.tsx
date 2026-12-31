import { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import {
  createChartAnnotation,
  deleteChartAnnotation,
  listChartAnnotations,
  patchChartAnnotation,
  type ChartAnnotationPatchPayload,
  type ChartAnnotationView,
} from "../lib/chartApi";
import {
  ChartDrawingOverlay,
  type DrawingAnchorPoint,
  type DrawingToolKind,
} from "./chart/ChartDrawingOverlay";
import type { ChartAnalyticsState } from "./chart/ChartToolsLayer";
import { Bell, Camera, ExternalLink, Layers, Loader2, Minus, Newspaper, Scissors, Shield, Sparkles, X } from "lucide-react";
import {
  ColorType,
  CrosshairMode,
  LineStyle,
  createChart,
  type CandlestickData,
  type HistogramData,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type LineData,
  type SeriesMarker,
  type UTCTimestamp,
} from "lightweight-charts";
import { createOrderDiff, previewRiskSize } from "../lib/api";
import { useTickerDropTarget } from "../lib/useTickerDropTarget";
import { TickerDropOverlay } from "./chart/TickerDropOverlay";

const ChartToolsLayer = lazy(() => import("./chart/ChartToolsLayer").then((m) => ({ default: m.ChartToolsLayer })));
import {
  decimalSign,
  formatCanvasPriceByStep,
  formatDateShort,
  formatPercent,
  formatPrice,
  formatSignedRub,
  formatVolume,
  toChartNumber,
} from "../lib/format";
import type {
  ActiveOrder,
  AttachmentMeta,
  BacktestTrade,
  BotLiveSignal,
  Candle,
  ChartAnnotation,
  ChartSelection,
  ConditionalOrderView,
  IntradayOverlaysResponse,
  MarketRegimeView,
  NewsChartMarker,
  NewsItemView,
  OrderDiffView,
  OrderSide,
  PluginOverlay,
  Position,
  Quote,
  RiskSizeResponse,
  Timeframe,
  UserChartLevel,
  ZoneAnalysisResponse,
  ZoneAnnotation,
} from "../types/api";

export type AnyChartAnnotation = ChartAnnotation | ZoneAnnotation;

type ZoomPreset = "1d" | "3d" | "1w" | "all";

const ZOOM_PRESETS: Array<{ id: ZoomPreset; label: string; title: string }> = [
  { id: "1d", label: "1Д", title: "Последний торговый день" },
  { id: "3d", label: "3Д", title: "Последние 3 торговых дня" },
  { id: "1w", label: "Нед", title: "Последняя неделя" },
  { id: "all", label: "Все", title: "Показать все загруженные свечи" },
];

interface CandleChartProps {
  ticker: string;
  quote: Quote | null;
  timeframe: Timeframe;
  candles: Candle[];
  loading: boolean;
  error: string | null;
  onChangeTimeframe: (tf: Timeframe) => void;
  activeOrderDiff?: OrderDiffView | null;
  onCaptureChart?: (dataBase64: string, meta: AttachmentMeta) => void;
  userLevels?: UserChartLevel[];
  selection?: ChartSelection | null;
  aiAnnotations?: AnyChartAnnotation[];
  backtestTrades?: BacktestTrade[] | null;
  onChangeUserLevels?: (levels: UserChartLevel[]) => void;
  onChangeSelection?: (selection: ChartSelection | null) => void;
  onAnalyzeSelection?: (selection: ChartSelection) => void;
  onAnalyzeZoneLevels?: (selection: ChartSelection) => Promise<void> | void;
  zoneLevelsBusy?: boolean;
  onClearAiAnnotations?: () => void;
  onClearBacktestTrades?: () => void;
  overlays?: IntradayOverlaysResponse | null;
  showVwap?: boolean;
  onToggleVwap?: () => void;
  showOrb?: boolean;
  onToggleOrb?: () => void;
  newsMarkers?: NewsChartMarker[];
  showNewsMarkers?: boolean;
  onToggleNewsMarkers?: () => void;
  zoneAnalysis?: ZoneAnalysisResponse | null;
  intradayEnabled?: boolean;
  pluginOverlays?: PluginOverlay[];
  botSignals?: BotLiveSignal[];
  onAcceptBotSignal?: (signal: BotLiveSignal) => void;
  priceStep?: string | null;
  regime?: MarketRegimeView | null;
  positions?: Position[];
  activeOrders?: ActiveOrder[];
  conditionalOrders?: ConditionalOrderView[];
  onRiskOrderCreated?: (diff: OrderDiffView) => void;
  onQuickAlert?: (ticker: string, price: string) => void;
  showPluginOverlays?: boolean;
  onTogglePluginOverlays?: () => void;
  replayMode?: boolean;
  showReplayButton?: boolean;
  onToggleReplay?: () => void;
  onAskCopilotNews?: (news: {
    id: string;
    title: string;
    primary_source: string;
    ts: string;
    category?: string;
    sentiment?: string;
    impact_score?: number;
    shock_level?: string;
    tickers?: string[];
  }) => void;
  onReplaceOrder?: (order: ActiveOrder, initialPrice?: string) => void;
  onReplaceStop?: (stop: ConditionalOrderView, initialPrice?: string) => void;
  brokerMode?: import("../types/api").BrokerMode;
  /** Stage 22-2B — screener ticker drop only switches the displayed instrument. */
  onDropTicker?: (ticker: string) => void;
}

const TIMEFRAMES: Timeframe[] = ["1m", "5m", "15m", "1h", "4h", "1d", "1w"];
const EMPTY_NEWS_MARKERS: NewsChartMarker[] = [];
const EMPTY_POSITIONED_MARKERS: PositionedNewsMarker[] = [];

function isIntradayTimeframe(tf: Timeframe): boolean {
  return tf === "1m" || tf === "5m" || tf === "15m";
}

function formatTfLabel(tf: Timeframe): string {
  return tf === "1h" || tf === "4h" || tf === "1d" ? tf.toUpperCase() : tf;
}

function formatRvol(raw: string | null | undefined): string {
  if (raw === null || raw === undefined || raw.trim() === "") {
    return "—";
  }
  const formatted = formatPrice(raw, 2);
  return formatted === "—" ? "—" : `${formatted}x`;
}

type DrawMode = "none" | "add_level" | "select_range";

function levelColor(kind: UserChartLevel["kind"]): string {
  if (kind === "support") return "#10b981";
  if (kind === "resistance") return "#f43f5e";
  return "#a78bfa";
}

interface NewsPopupData {
  id: string;
  ts: string;
  title: string;
  category: string;
  sentiment: string;
  impact_score: number;
  shock_level: string;
  repost_count: number;
  primary_source: string;
  tickers: string[];
  url: string;
  ret_5m_pct?: string | null;
  ret_15m_pct?: string | null;
}

interface PositionedNewsMarker {
  marker: NewsChartMarker;
  candleIdx: number;
  candleTime: UTCTimestamp;
}

const NEWS_CATEGORY_LABELS_RU: Record<string, string> = {
  DIVIDENDS: "Дивиденды",
  EARNINGS: "Отчётность",
  CBR_MACRO: "ЦБ / Макро",
  SANCTIONS_REG: "Санкции / Регуляторика",
  CORPORATE: "Корпоративное",
  MARKET: "Рынок",
};

const NEWS_SENTIMENT_LABELS_RU: Record<string, string> = {
  POSITIVE: "Позитив",
  NEGATIVE: "Негатив",
  NEUTRAL: "Нейтрал",
};

function newsMarkerColor(marker: Pick<NewsChartMarker, "shock_level" | "sentiment">): string {
  if (marker.shock_level === "HIGH") return "#b45309";
  if (marker.sentiment === "POSITIVE") return "rgba(34, 197, 94, 0.65)";
  if (marker.sentiment === "NEGATIVE") return "rgba(239, 68, 68, 0.65)";
  return "#71717a";
}

function newsMarkerClasses(marker: Pick<NewsChartMarker, "shock_level" | "sentiment">): string {
  const isHigh = marker.shock_level === "HIGH";
  if (isHigh) {
    return "bg-[#18181B]/95 text-amber-300 border-amber-500/40 hover:bg-[#222226]";
  }
  if (marker.sentiment === "POSITIVE") {
    return "bg-[#18181B]/90 text-emerald-400/90 border-white/[0.12] hover:bg-[#222226]";
  }
  if (marker.sentiment === "NEGATIVE") {
    return "bg-[#18181B]/90 text-red-400/90 border-white/[0.12] hover:bg-[#222226]";
  }
  return "bg-[#18181B]/90 text-[#A1A1AA] border-white/[0.12] hover:bg-[#222226]";
}

function formatMskDateTime(iso: string | null | undefined): string {
  if (!iso) {
    return "—";
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  return (
    new Intl.DateTimeFormat("ru-RU", {
      timeZone: "Europe/Moscow",
      day: "2-digit",
      month: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    }).format(date) + " МСК"
  );
}

function isSafeHttpUrl(url: string | null | undefined): boolean {
  if (!url) {
    return false;
  }
  return /^https?:\/\//i.test(url.trim());
}

function formatNewsCountRu(count: number): string {
  const abs = Math.abs(count);
  const mod10 = abs % 10;
  const mod100 = abs % 100;
  if (mod10 === 1 && mod100 !== 11) {
    return `${count} новость`;
  }
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) {
    return `${count} новости`;
  }
  return `${count} новостей`;
}

function newsItemToPopupData(item: NewsItemView): NewsPopupData {
  return {
    id: item.id,
    ts: item.ts_published_utc,
    title: item.title,
    category: item.category,
    sentiment: item.sentiment,
    impact_score: item.impact_score,
    shock_level: item.shock_level,
    repost_count: item.repost_count,
    primary_source: item.primary_source,
    tickers: item.tickers,
    url: item.url,
    ret_5m_pct: item.ret_5m_pct,
    ret_15m_pct: item.ret_15m_pct,
  };
}

function findClosestCandleIndexByUnix(indexed: IndexedCandle[], targetSec: number): number {
  if (indexed.length === 0 || !Number.isFinite(targetSec)) {
    return -1;
  }
  let bestIdx = 0;
  let bestDiff = Math.abs(indexed[0]!.time - targetSec);
  for (let i = 1; i < indexed.length; i++) {
    const diff = Math.abs(indexed[i]!.time - targetSec);
    if (diff < bestDiff) {
      bestDiff = diff;
      bestIdx = i;
    }
  }
  return bestIdx;
}

function findClosestCandleIndex(indexed: IndexedCandle[], targetDate: string): number {
  if (indexed.length === 0) {
    return -1;
  }
  const isFullTimestamp = targetDate.includes("T") || targetDate.includes(" ");
  if (isFullTimestamp) {
    const targetMs = Date.parse(targetDate);
    if (!Number.isNaN(targetMs)) {
      const targetSec = Math.floor(targetMs / 1000);
      let bestIdx = 0;
      let bestDiff = Math.abs(indexed[0]!.time - targetSec);
      for (let i = 1; i < indexed.length; i++) {
        const diff = Math.abs(indexed[i]!.time - targetSec);
        if (diff < bestDiff) {
          bestDiff = diff;
          bestIdx = i;
        }
      }
      return bestIdx;
    }
  }
  const datePart = targetDate.slice(0, 10);
  const exactIdx = indexed.findIndex((item) => item.candle.ts.slice(0, 10) === datePart);
  if (exactIdx !== -1) {
    return exactIdx;
  }
  const targetMs = Date.parse(targetDate);
  if (Number.isNaN(targetMs)) {
    return -1;
  }
  const targetSec = Math.floor(targetMs / 1000);
  let bestIdx = 0;
  let bestDiff = Math.abs(indexed[0]!.time - targetSec);
  for (let i = 1; i < indexed.length; i++) {
    const diff = Math.abs(indexed[i]!.time - targetSec);
    if (diff < bestDiff) {
      bestDiff = diff;
      bestIdx = i;
    }
  }
  return bestIdx;
}

function buildSelectionFromSlice(slice: IndexedCandle[], timeframe: Timeframe): ChartSelection {
  let maxHigh = slice[0]!.candle.high;
  let minLow = slice[0]!.candle.low;
  let maxHighNum = toChartNumber(maxHigh);
  let minLowNum = toChartNumber(minLow);
  for (const item of slice) {
    const hNum = toChartNumber(item.candle.high);
    if (hNum !== undefined && (maxHighNum === undefined || hNum > maxHighNum)) {
      maxHighNum = hNum;
      maxHigh = item.candle.high;
    }
    const lNum = toChartNumber(item.candle.low);
    if (lNum !== undefined && (minLowNum === undefined || lNum < minLowNum)) {
      minLowNum = lNum;
      minLow = item.candle.low;
    }
  }
  // Zero financial math in JS/TS: percentage delta is computed strictly in Python Decimal
  // by analyzeChartZone on the backend; local selection starts with change_pct = null.
  const firstTs = slice[0]!.candle.ts;
  const lastTs = slice[slice.length - 1]!.candle.ts;
  return {
    from: timeframe === "1d" ? firstTs.slice(0, 10) : firstTs,
    to: timeframe === "1d" ? lastTs.slice(0, 10) : lastTs,
    bars_count: slice.length,
    high: maxHigh,
    low: minLow,
    change_pct: null,
  };
}

function formatBarsLabelRu(count: number): string {
  const abs = Math.abs(count);
  const mod10 = abs % 10;
  const mod100 = abs % 100;
  if (mod10 === 1 && mod100 !== 11) {
    return `${count} свеча`;
  }
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) {
    return `${count} свечи`;
  }
  return `${count} свечей`;
}

function computePresetStartIndex(indexed: IndexedCandle[], preset: Exclude<ZoomPreset, "all">): number {
  if (indexed.length <= 1) {
    return 0;
  }
  const lastCandle = indexed[indexed.length - 1]!;
  if (preset === "1d") {
    const lastDay = lastCandle.candle.ts.slice(0, 10);
    for (let i = indexed.length - 1; i >= 0; i--) {
      if (indexed[i]!.candle.ts.slice(0, 10) !== lastDay) {
        return Math.min(indexed.length - 1, i + 1);
      }
    }
    return 0;
  }
  if (preset === "3d") {
    const days = new Set<string>();
    for (let i = indexed.length - 1; i >= 0; i--) {
      days.add(indexed[i]!.candle.ts.slice(0, 10));
      if (days.size > 3) {
        return Math.min(indexed.length - 1, i + 1);
      }
    }
    return 0;
  }
  // 1w: last 7 calendar days relative to latest bar
  const cutoffSec = lastCandle.time - 7 * 86400;
  const idx = indexed.findIndex((item) => item.time >= cutoffSec);
  return idx >= 0 ? idx : 0;
}

function toChartTimestamp(ts: string, timeframe: Timeframe): UTCTimestamp | null {
  if (timeframe === "1d") {
    const match = ts.match(/^(\d{4})-(\d{2})-(\d{2})/);
    if (match) {
      const y = Number(match[1]);
      const m = Number(match[2]);
      const d = Number(match[3]);
      return Math.floor(Date.UTC(y, m - 1, d) / 1000) as UTCTimestamp;
    }
  }
  const ms = Date.parse(ts);
  if (Number.isNaN(ms)) {
    return null;
  }
  return Math.floor(ms / 1000) as UTCTimestamp;
}

// Daily normalization can collapse multiple timestamps onto one chart slot.
function chartLinePoints<T extends { ts: string }>(points: readonly T[], timeframe: Timeframe, valueOf: (point: T) => number | undefined) {
  const slots = new Map<UTCTimestamp, number>();
  for (const point of points) {
    const time = toChartTimestamp(point.ts, timeframe);
    const value = valueOf(point);
    if (time !== null && value !== undefined) slots.set(time, value);
  }
  return [...slots].sort(([a], [b]) => a - b).map(([time, value]) => ({ time, value }));
}

interface IndexedCandle {
  time: UTCTimestamp;
  candle: Candle;
}

function regimeBadgeTone(regimeId: string): string {
  if (regimeId === "calm_trend_up") {
    return "bg-[var(--color-up-tint)] text-[#22C55E]";
  }
  if (regimeId === "calm_trend_down") {
    return "bg-[var(--color-down-tint)] text-[#EF4444]";
  }
  if (regimeId === "high_vol_stress") {
    return "bg-[var(--color-warn-tint)] text-[#F59E0B]";
  }
  return "bg-white/[0.05] text-[var(--text-secondary)]";
}

function snapCanvasPriceToStep(rawPrice: number, priceStep?: string | null): string {
  const safeRaw = Math.max(rawPrice, 0.0001);
  const stepNum = priceStep ? Number(priceStep) : Number.NaN;
  const snapped =
    Number.isFinite(stepNum) && stepNum > 0
      ? Math.round(safeRaw / stepNum) * stepNum
      : safeRaw;
  return formatCanvasPriceByStep(Math.max(snapped, 0.0001), priceStep);
}

function formatDragPrice(rawPrice: number, reference: string): string {
  const fraction = reference.includes(".") ? reference.split(".")[1]?.length ?? 0 : reference.includes(",") ? reference.split(",")[1]?.length ?? 0 : 0;
  return rawPrice.toFixed(Math.min(8, fraction));
}

type RiskDragKey = "entry" | "sl" | "tp";

export function CandleChart({
  ticker,
  quote,
  timeframe,
  candles,
  loading,
  error,
  onChangeTimeframe,
  activeOrderDiff = null,
  onCaptureChart,
  userLevels = [],
  selection = null,
  aiAnnotations = [],
  backtestTrades = null,
  onChangeUserLevels,
  onChangeSelection,
  onAnalyzeSelection,
  onAnalyzeZoneLevels,
  zoneLevelsBusy = false,
  onClearAiAnnotations,
  onClearBacktestTrades,
  overlays = null,
  showVwap,
  onToggleVwap,
  showOrb,
  onToggleOrb,
  newsMarkers = EMPTY_NEWS_MARKERS,
  showNewsMarkers,
  onToggleNewsMarkers,
  zoneAnalysis = null,
  intradayEnabled = true,
  pluginOverlays,
  botSignals,
  onAcceptBotSignal,
  priceStep = null,
  regime = null,
  positions,
  activeOrders,
  conditionalOrders,
  onRiskOrderCreated,
  onQuickAlert,
  showPluginOverlays = true,
  onTogglePluginOverlays,
  replayMode = false,
  showReplayButton = true,
  onToggleReplay,
  onAskCopilotNews,
  onReplaceOrder,
  onReplaceStop,
  brokerMode = "paper",
  onDropTicker,
}: CandleChartProps) {
  const tickerDrop = useTickerDropTarget(onDropTicker);
  const priceStepRef = useRef<string | null>(priceStep);
  useEffect(() => {
    priceStepRef.current = priceStep;
  }, [priceStep]);
  const containerRef = useRef<HTMLDivElement | null>(null);
  const rootSectionRef = useRef<HTMLElement | null>(null);
  const toolsOverflowRef = useRef<HTMLDivElement | null>(null);
  const [isNarrowPane, setIsNarrowPane] = useState(false);
  const [isTinyPane, setIsTinyPane] = useState(false);
  const [toolsOverflowOpen, setToolsOverflowOpen] = useState(false);
  const canvasWrapRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = rootSectionRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const obs = new ResizeObserver((entries) => {
      const w = entries[0]?.contentRect.width ?? 0;
      if (w > 0) {
        setIsNarrowPane(w <= 980);
        setIsTinyPane(w <= 620);
      }
    });
    obs.observe(el);
    return () => obs.disconnect();
  }, []);

  useEffect(() => {
    if (!toolsOverflowOpen) return;
    const onDown = (ev: MouseEvent) => {
      if (toolsOverflowRef.current && !toolsOverflowRef.current.contains(ev.target as Node)) {
        setToolsOverflowOpen(false);
      }
    };
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") setToolsOverflowOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [toolsOverflowOpen]);
  const chartRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const volumeSeriesRef = useRef<ISeriesApi<"Histogram"> | null>(null);
  const ema20SeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const ema50SeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const vwapSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const vwapUpperSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const vwapLowerSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const candleMapRef = useRef<Map<number, Candle>>(new Map());
  const priceLinesRef = useRef<IPriceLine[]>([]);
  const userLevelLinesRef = useRef<IPriceLine[]>([]);
  const aiAnnotationLinesRef = useRef<IPriceLine[]>([]);
  const orbLinesRef = useRef<IPriceLine[]>([]);
  const pluginLinesRef = useRef<IPriceLine[]>([]);
  const positionLinesRef = useRef<IPriceLine[]>([]);
  const activeOrdersLinesRef = useRef<IPriceLine[]>([]);
  const condOrdersLinesRef = useRef<IPriceLine[]>([]);
  const persistedAnnotationLinesRef = useRef<IPriceLine[]>([]);
  const serverIndicatorSeriesRef = useRef<Array<ISeriesApi<"Line"> | ISeriesApi<"Histogram">>>([]);
  const analyticsPriceLinesRef = useRef<IPriceLine[]>([]);
  const riskFirstLinesRef = useRef<IPriceLine[]>([]);

  // Stage 13A — Draggable Risk-First Entry / SL / TP overlay
  const [riskFirstOpen, setRiskFirstOpen] = useState(false);
  const [riskSide, setRiskSide] = useState<OrderSide>("buy");
  const [riskBudgetRub, setRiskBudgetRub] = useState("10000");
  const [riskPrices, setRiskPrices] = useState<{
    entry: string;
    sl: string;
    tp: string;
  } | null>(null);
  const [riskHandleCoords, setRiskHandleCoords] = useState<{
    entry: number | null;
    sl: number | null;
    tp: number | null;
  }>({ entry: null, sl: null, tp: null });
  const [riskPreview, setRiskPreview] = useState<RiskSizeResponse | null>(null);
  const [riskBusy, setRiskBusy] = useState(false);
  const [riskError, setRiskError] = useState<string | null>(null);
  const [riskCreatingDiff, setRiskCreatingDiff] = useState(false);
  const draggingRiskKeyRef = useRef<RiskDragKey | null>(null);
  const riskPricesRef = useRef(riskPrices);
  riskPricesRef.current = riskPrices;

  const [showEma20, setShowEma20] = useState(true);
  const [showEma50, setShowEma50] = useState(true);
  const [internalShowVwap, setInternalShowVwap] = useState(true);
  const [chartToolsOpen, setChartToolsOpen] = useState(false);
  const [persistedAnnotations, setPersistedAnnotations] = useState<ChartAnnotationView[]>([]);
  const [presetMissing] = useState<string[]>([]);
  const [chartAnalytics, setChartAnalytics] = useState<ChartAnalyticsState>({ indicators: null, vpvr: null, compare: null });
  const [lineDrag, setLineDrag] = useState<{ kind: "order" | "stop" | "annotation"; id: string; price: string; y: number } | null>(null);
  const lineDragRef = useRef(lineDrag);
  lineDragRef.current = lineDrag;
  const [rulerActive, setRulerActive] = useState(false);
  const [rulerPoints, setRulerPoints] = useState<Array<{ time: number; price: string }>>([]);
  const rulerResult = rulerPoints.length === 2 ? { start: rulerPoints[0]!, end: rulerPoints[1]! } : null;
  const [activeDrawingTool, setActiveDrawingTool] = useState<DrawingToolKind | null>(null);
  const [drawingPendingPoints, setDrawingPendingPoints] = useState<DrawingAnchorPoint[]>([]);
  const [drawingPreviewPoint, setDrawingPreviewPoint] = useState<{ x: number; y: number } | null>(null);
  const [selectedAnnotationId, setSelectedAnnotationId] = useState<string | null>(null);
  const [drawingSyncVersion, setDrawingSyncVersion] = useState(0);
  const [drawingError, setDrawingError] = useState<string | null>(null);
  const [internalShowOrb, setInternalShowOrb] = useState(true);
  const [internalShowNews, setInternalShowNews] = useState(true);
  const [layersOpen, setLayersOpen] = useState(false);
  const layersRef = useRef<HTMLDivElement | null>(null);
  const [activeNewsPopup, setActiveNewsPopup] = useState<NewsPopupData | null>(null);
  const [markerCoords, setMarkerCoords] = useState<
    Array<{ id: string; left: number; count: number; hasHigh: boolean }>
  >([]);
  const [hoveredCandle, setHoveredCandle] = useState<Candle | null>(null);
  const [drawMode, setDrawMode] = useState<DrawMode>("none");
  const [shiftHeld, setShiftHeld] = useState(false);
  const [pendingRangeAnchor, setPendingRangeAnchor] = useState<{
    time: UTCTimestamp;
    idx: number;
  } | null>(null);
  const [activeZoomPreset, setActiveZoomPreset] = useState<ZoomPreset>(() =>
    isIntradayTimeframe(timeframe) ? "1d" : "all",
  );
  const [overlayRect, setOverlayRect] = useState<{
    left: number;
    width: number;
    containerWidth: number;
  } | null>(null);
  const [dragRect, setDragRect] = useState<{ left: number; width: number } | null>(null);
  const autoZoomedKeyRef = useRef<string | null>(null);
  const pendingStartXRef = useRef<number>(0);
  const dragStateRef = useRef<{
    pointerId: number;
    startX: number;
    startY: number;
    startIdx: number;
    startTime: UTCTimestamp;
    currentX: number;
    currentIdx: number;
    currentTime: UTCTimestamp;
    isDragging: boolean;
  } | null>(null);

  const isIntraday = isIntradayTimeframe(timeframe);
  const effectiveShowVwap = showVwap ?? internalShowVwap;
  const effectiveShowOrb = showOrb ?? internalShowOrb;
  const effectiveShowNews = showNewsMarkers ?? internalShowNews;
  const handleToggleVwap = onToggleVwap ?? (() => setInternalShowVwap((v) => !v));
  const handleToggleOrb = onToggleOrb ?? (() => setInternalShowOrb((v) => !v));
  const handleToggleNews = onToggleNewsMarkers ?? (() => setInternalShowNews((v) => !v));

  const isDiffActive = Boolean(
    activeOrderDiff && activeOrderDiff.ticker === ticker && activeOrderDiff.status === "DRAFT",
  );
  const isDiffLimit = Boolean(isDiffActive && activeOrderDiff?.order_type === "LIMIT");

  const normalizedCandles = useMemo<IndexedCandle[]>(() => {
    const deduped = new Map<number, Candle>();
    for (const c of candles) {
      const t = toChartTimestamp(c.ts, timeframe);
      if (t !== null) {
        deduped.set(t, c);
      }
    }
    return Array.from(deduped.entries())
      .sort(([a], [b]) => a - b)
      .map(([time, candle]) => ({ time: time as UTCTimestamp, candle }));
  }, [candles, timeframe]);

  const positionedNewsMarkers = useMemo<PositionedNewsMarker[]>(() => {
    if (!effectiveShowNews || newsMarkers.length === 0 || normalizedCandles.length === 0) {
      return EMPTY_POSITIONED_MARKERS;
    }
    const firstBarSec = Number(normalizedCandles[0]!.time);
    const lastBarSec = Number(normalizedCandles[normalizedCandles.length - 1]!.time);
    const toleranceSec =
      timeframe === "1m"
        ? 300
        : timeframe === "5m"
          ? 900
          : timeframe === "15m"
            ? 1800
            : timeframe === "1h"
              ? 7200
              : 86400 * 2;
    const items: PositionedNewsMarker[] = [];
    for (const marker of newsMarkers) {
      const targetSec = Number.isFinite(marker.time_unix)
        ? marker.time_unix
        : Math.floor(Date.parse(marker.ts) / 1000);
      if (targetSec < firstBarSec - toleranceSec || targetSec > lastBarSec + toleranceSec) {
        continue;
      }
      const candleIdx = findClosestCandleIndexByUnix(normalizedCandles, targetSec);
      if (candleIdx >= 0) {
        items.push({
          marker,
          candleIdx,
          candleTime: normalizedCandles[candleIdx]!.time,
        });
      }
    }
    return items.sort(
      (a, b) => a.candleTime - b.candleTime || b.marker.impact_score - a.marker.impact_score,
    );
  }, [effectiveShowNews, newsMarkers, normalizedCandles, timeframe]);

  const positionedNewsMarkersRef = useRef<PositionedNewsMarker[]>(positionedNewsMarkers);
  positionedNewsMarkersRef.current = positionedNewsMarkers;

  const latestCandle =
    normalizedCandles.length > 0
      ? (normalizedCandles[normalizedCandles.length - 1]?.candle ?? null)
      : null;
  const activeCandle = hoveredCandle ?? latestCandle;

  // Refs for stable click/pointer handlers without re-creating chart
  const drawModeRef = useRef<DrawMode>(drawMode);
  drawModeRef.current = drawMode;
  const pendingRangeAnchorRef = useRef<{ time: UTCTimestamp; idx: number } | null>(
    pendingRangeAnchor,
  );
  pendingRangeAnchorRef.current = pendingRangeAnchor;
  const zoneCaptureActive = drawMode === "select_range" || shiftHeld;
  const lineDragActive = lineDrag !== null;
  const normalizedCandlesRef = useRef<IndexedCandle[]>(normalizedCandles);
  normalizedCandlesRef.current = normalizedCandles;
  const userLevelsRef = useRef<UserChartLevel[]>(userLevels);
  userLevelsRef.current = userLevels;
  const latestCandleRef = useRef<Candle | null>(latestCandle);
  latestCandleRef.current = latestCandle;
  const onChangeUserLevelsRef = useRef(onChangeUserLevels);
  onChangeUserLevelsRef.current = onChangeUserLevels;
  const onChangeSelectionRef = useRef(onChangeSelection);
  onChangeSelectionRef.current = onChangeSelection;
  const timeframeRef = useRef<Timeframe>(timeframe);
  timeframeRef.current = timeframe;
  const selectionRef = useRef<ChartSelection | null>(selection);
  selectionRef.current = selection;

  const startLineDrag = (kind: "order" | "stop" | "annotation", id: string, referencePrice: string, e: React.PointerEvent<HTMLButtonElement>) => {
    if (e.button !== 0 || e.shiftKey) return;
    e.preventDefault(); e.stopPropagation();
    try { e.currentTarget.setPointerCapture(e.pointerId); } catch { /* synthetic event */ }
    setLineDrag({ kind, id, price: referencePrice, y: e.clientY });
  };
  const moveLineDrag = (referencePrice: string, e: React.PointerEvent<HTMLButtonElement>) => {
    const active = lineDragRef.current; const series = candleSeriesRef.current; const wrap = canvasWrapRef.current;
    if (!active || !series || !wrap) return;
    const raw = series.coordinateToPrice(e.clientY - wrap.getBoundingClientRect().top);
    if (raw === null || !Number.isFinite(raw) || raw <= 0) return;
    setLineDrag({ ...active, price: formatDragPrice(Number(raw), referencePrice), y: e.clientY });
  };
  const finishLineDrag = async (e: React.PointerEvent<HTMLButtonElement>) => {
    const active = lineDragRef.current; if (!active) return;
    try { e.currentTarget.releasePointerCapture(e.pointerId); } catch { /* synthetic event */ }
    setLineDrag(null);
    if (active.kind === "order") { const order = activeOrders?.find((item) => item.id === active.id); if (order) onReplaceOrder?.(order, active.price); return; }
    if (active.kind === "stop") { const stop = conditionalOrders?.find((item) => item.id === active.id); if (stop) onReplaceStop?.(stop, active.price); return; }
    const item = persistedAnnotations.find((annotation) => annotation.id === active.id && !annotation.locked); if (!item) return;
    const targetTicker = ticker;
    annotationPatchAbortRef.current?.abort();
    const controller = new AbortController();
    annotationPatchAbortRef.current = controller;
    try {
      const updated = await patchChartAnnotation(item.id, { price: active.price }, controller.signal);
      if (!controller.signal.aborted && activeTickerRef.current === targetTicker) {
        setPersistedAnnotations((current) => current.map((annotation) => annotation.id === updated.id ? updated : annotation));
      }
    } catch { /* keep server value */ }
  };

  const computeOverlayRect = useRef<() => void>(() => {});
  computeOverlayRect.current = () => {
    const chart = chartRef.current;
    const el = containerRef.current;
    const indexed = normalizedCandlesRef.current;
    const containerWidth = el?.clientWidth || 640;

    // Recompute news marker pill X coordinates alongside selection overlay
    const pMarkers = positionedNewsMarkersRef.current;
    if (!chart || !el || pMarkers.length === 0 || indexed.length === 0) {
      setMarkerCoords((prev) => (prev.length === 0 ? prev : []));
    } else {
      const tsScale = chart.timeScale();
      const hasCoordFn =
        typeof tsScale.timeToCoordinate === "function" ||
        typeof tsScale.logicalToCoordinate === "function";
      if (!hasCoordFn) {
        setMarkerCoords((prev) => (prev.length === 0 ? prev : []));
      } else {
        const clusters: Array<{
          id: string;
          left: number;
          impact: number;
          count: number;
          hasHigh: boolean;
        }> = [];
        for (const item of pMarkers) {
          let x: number | null = null;
          if (typeof tsScale.timeToCoordinate === "function") {
            const c = tsScale.timeToCoordinate(item.candleTime);
            if (c !== null && Number.isFinite(c)) x = Number(c);
          }
          if (x === null && typeof tsScale.logicalToCoordinate === "function") {
            const c = tsScale.logicalToCoordinate(
              item.candleIdx as unknown as Parameters<typeof tsScale.logicalToCoordinate>[0],
            );
            if (c !== null && Number.isFinite(c)) x = Number(c);
          }
          if (x === null || x < 2 || x > containerWidth - 52) {
            continue;
          }
          const clamped = Math.max(14, Math.min(Math.max(14, containerWidth - 68), x));
          const existing = clusters.find((cl) => Math.abs(cl.left - clamped) < 22);
          if (existing) {
            existing.count += 1;
            if (item.marker.shock_level === "HIGH") {
              existing.hasHigh = true;
            }
            if (item.marker.impact_score > existing.impact) {
              existing.id = item.marker.id;
              existing.impact = item.marker.impact_score;
            }
          } else {
            clusters.push({
              id: item.marker.id,
              left: clamped,
              impact: item.marker.impact_score,
              count: 1,
              hasHigh: item.marker.shock_level === "HIGH",
            });
          }
        }
        const nextCoords = clusters.map(({ id, left, count, hasHigh }) => ({
          id,
          left,
          count,
          hasHigh,
        }));
        setMarkerCoords((prev) => {
          if (
            prev.length === nextCoords.length &&
            prev.every(
              (item, idx) =>
                item.id === nextCoords[idx]!.id &&
                item.left === nextCoords[idx]!.left &&
                item.count === nextCoords[idx]!.count &&
                item.hasHigh === nextCoords[idx]!.hasHigh,
            )
          ) {
            return prev;
          }
          return nextCoords;
        });
      }
    }

    const sel = selectionRef.current;
    if (!chart || !el || !sel || indexed.length === 0) {
      setOverlayRect((prev) => (prev === null ? prev : null));
      return;
    }
    const ts = chart.timeScale();
    if (
      typeof ts.timeToCoordinate !== "function" &&
      typeof ts.logicalToCoordinate !== "function"
    ) {
      setOverlayRect((prev) => (prev === null ? prev : null));
      return;
    }
    const fromIdx = findClosestCandleIndex(indexed, sel.from);
    const toIdx = findClosestCandleIndex(indexed, sel.to);
    if (fromIdx < 0 || toIdx < 0) {
      setOverlayRect((prev) => (prev === null ? prev : null));
      return;
    }
    const loIdx = Math.min(fromIdx, toIdx);
    const hiIdx = Math.max(fromIdx, toIdx);
    const coordForIdx = (idx: number): number | null => {
      const item = indexed[idx];
      if (!item) return null;
      if (typeof ts.timeToCoordinate === "function") {
        const c = ts.timeToCoordinate(item.time);
        if (c !== null && Number.isFinite(c)) return Number(c);
      }
      if (typeof ts.logicalToCoordinate === "function") {
        const c = ts.logicalToCoordinate(idx as unknown as Parameters<typeof ts.logicalToCoordinate>[0]);
        if (c !== null && Number.isFinite(c)) return Number(c);
      }
      return null;
    };
    const x1 = coordForIdx(loIdx);
    const x2 = coordForIdx(hiIdx);
    if (x1 === null || x2 === null) {
      setOverlayRect((prev) => (prev === null ? prev : null));
      return;
    }
    const rawLeft = Math.min(x1, x2) - 4;
    const rawRight = Math.max(x1, x2) + 4;
    const clampedLeft = Math.max(0, Math.min(containerWidth, rawLeft));
    const clampedRight = Math.max(0, Math.min(containerWidth, rawRight));
    if (clampedRight - clampedLeft <= 0) {
      setOverlayRect((prev) => (prev === null ? prev : null));
      return;
    }
    const nextOverlay = {
      left: clampedLeft,
      width: Math.max(6, clampedRight - clampedLeft),
      containerWidth,
    };
    setOverlayRect((prev) =>
      prev &&
      prev.left === nextOverlay.left &&
      prev.width === nextOverlay.width &&
      prev.containerWidth === nextOverlay.containerWidth
        ? prev
        : nextOverlay,
    );
  };

  // Reset range anchor, ruler, line drag & news popup when ticker or timeframe changes
  const activeTickerRef = useRef(ticker);
  activeTickerRef.current = ticker;
  const annotationPatchAbortRef = useRef<AbortController | null>(null);
  const riskDragCleanupRef = useRef<(() => void) | null>(null);
  useEffect(() => () => {
    annotationPatchAbortRef.current?.abort();
    riskDragCleanupRef.current?.();
  }, []);

  useEffect(() => {
    setPendingRangeAnchor(null);
    setDragRect(null);
    dragStateRef.current = null;
    setDrawMode((prev) => (prev === "select_range" ? "none" : prev));
    setRulerActive(false);
    setRulerPoints([]);
    setLineDrag(null);
    setActiveDrawingTool(null);
    setDrawingPendingPoints([]);
    setDrawingPreviewPoint(null);
    setSelectedAnnotationId(null);
    setDrawingError(null);
    annotationPatchAbortRef.current?.abort();
    setActiveZoomPreset(isIntradayTimeframe(timeframe) ? "1d" : "all");
  }, [ticker, timeframe]);

  // Load persisted chart drawings on mount and on ticker/timeframe switch.
  useEffect(() => {
    const controller = new AbortController();
    const targetTicker = ticker;
    void listChartAnnotations(ticker, timeframe, controller.signal)
      .then((items) => {
        if (!controller.signal.aborted && activeTickerRef.current === targetTicker) {
          setPersistedAnnotations(items);
        }
      })
      .catch(() => {
        // Keep chart usable when annotations endpoint is unavailable in offline/mocked modes.
      });
    return () => controller.abort();
  }, [ticker, timeframe]);

  // Delete selected drawing via Delete / Backspace outside editable fields.
  useEffect(() => {
    if (!selectedAnnotationId) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Delete" && event.key !== "Backspace") return;
      const target = event.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable)
      ) {
        return;
      }
      event.preventDefault();
      const id = selectedAnnotationId;
      setSelectedAnnotationId(null);
      void deleteChartAnnotation(id)
        .then(() => {
          setPersistedAnnotations((current) => current.filter((item) => item.id !== id));
        })
        .catch(() => undefined);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [selectedAnnotationId]);

  useEffect(() => {
    setActiveNewsPopup(null);
  }, [ticker]);

  // Track Shift key + Escape / window blur so zone selection never gets stuck
  useEffect(() => {
    const cancelPendingSelection = () => {
      dragStateRef.current = null;
      setDragRect(null);
      setPendingRangeAnchor(null);
    };

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Shift") {
        setShiftHeld(true);
      } else if (e.key === "Escape") {
        cancelPendingSelection();
        setActiveNewsPopup(null);
        setLayersOpen(false);
        setChartToolsOpen(false);
        setRiskFirstOpen(false);
        setLineDrag(null);
        setActiveDrawingTool(null);
        setDrawingPendingPoints([]);
        setDrawingPreviewPoint(null);
        setSelectedAnnotationId(null);
        setDrawingError(null);
        setDrawMode((prev) => (prev !== "none" ? "none" : prev));
        // Stage 22-QA: Escape must also disarm the chart ruler tool.
        setRulerActive(false);
        setRulerPoints([]);
      }
    };

    const handleKeyUp = (e: KeyboardEvent) => {
      if (e.key === "Shift") {
        setShiftHeld(false);
      }
    };

    const handleBlur = () => {
      setShiftHeld(false);
      cancelPendingSelection();
    };

    window.addEventListener("keydown", handleKeyDown);
    window.addEventListener("keyup", handleKeyUp);
    window.addEventListener("blur", handleBlur);
    return () => {
      window.removeEventListener("keydown", handleKeyDown);
      window.removeEventListener("keyup", handleKeyUp);
      window.removeEventListener("blur", handleBlur);
    };
  }, []);

  // Close layers popover on outside click
  useEffect(() => {
    if (!layersOpen) {
      return;
    }
    const handleOutside = (e: MouseEvent) => {
      if (layersRef.current && !layersRef.current.contains(e.target as Node)) {
        setLayersOpen(false);
      }
    };
    document.addEventListener("mousedown", handleOutside);
    return () => document.removeEventListener("mousedown", handleOutside);
  }, [layersOpen]);

  // Disable chart panning while selecting a zone or holding Shift
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart || typeof chart.applyOptions !== "function") {
      return;
    }
    chart.applyOptions({
      handleScroll: {
        pressedMouseMove: !zoneCaptureActive && !lineDragActive && activeDrawingTool === null,
      },
    });
  }, [zoneCaptureActive, lineDragActive, activeDrawingTool]);

  // Recompute translucent zone overlay & news marker coordinates when inputs change
  useEffect(() => {
    computeOverlayRect.current();
  }, [selection, normalizedCandles, positionedNewsMarkers]);

  // Create chart once
  useEffect(() => {
    const el = containerRef.current;
    if (!el) {
      return;
    }

    const chart = createChart(el, {
      width: el.clientWidth || 640,
      height: el.clientHeight || 360,
      layout: {
        background: { type: ColorType.Solid, color: "#09090B" },
        textColor: "#71717A",
        fontFamily: '"Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif',
        fontSize: 11,
      },
      grid: {
        vertLines: { color: "rgba(255, 255, 255, 0.04)" },
        horzLines: { color: "rgba(255, 255, 255, 0.04)" },
      },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: {
          color: "rgba(255, 255, 255, 0.22)",
          labelBackgroundColor: "#18181B",
        },
        horzLine: {
          color: "rgba(255, 255, 255, 0.22)",
          labelBackgroundColor: "#18181B",
        },
      },
      rightPriceScale: {
        borderColor: "rgba(255, 255, 255, 0.07)",
        scaleMargins: { top: 0.08, bottom: 0.24 },
      },
      timeScale: {
        borderColor: "rgba(255, 255, 255, 0.07)",
        timeVisible: true,
        secondsVisible: false,
      },
      localization: {
        locale: "ru-RU",
      },
    });

    const candleSeries = chart.addCandlestickSeries({
      upColor: "#22C55E",
      downColor: "#EF4444",
      borderVisible: false,
      wickUpColor: "#22C55E",
      wickDownColor: "#EF4444",
    });

    const volumeSeries = chart.addHistogramSeries({
      priceFormat: { type: "volume" },
      priceScaleId: "volume",
    });
    chart.priceScale("volume").applyOptions({
      scaleMargins: { top: 0.78, bottom: 0 },
    });

    const ema20Series = chart.addLineSeries({
      color: "rgba(161, 161, 170, 0.75)",
      lineWidth: 1,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });

    const ema50Series = chart.addLineSeries({
      color: "rgba(245, 158, 11, 0.7)",
      lineWidth: 1,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });

    const vwapSeries = chart.addLineSeries({
      color: "#3B82F6",
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });

    const vwapUpperSeries = chart.addLineSeries({
      color: "rgba(34, 211, 238, 0.55)",
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });

    const vwapLowerSeries = chart.addLineSeries({
      color: "rgba(34, 211, 238, 0.55)",
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });

    chart.subscribeCrosshairMove((param) => {
      if (!param.time || typeof param.time !== "number") {
        setHoveredCandle(null);
        return;
      }
      const hit = candleMapRef.current.get(param.time);
      setHoveredCandle(hit ?? null);
    });

    chart.subscribeClick((param) => {
      const mode = drawModeRef.current;
      if (mode === "none") {
        return;
      }
      if (mode === "add_level") {
        if (!param.point) {
          return;
        }
        const rawPrice = candleSeries.coordinateToPrice(param.point.y);
        if (rawPrice === null || !Number.isFinite(rawPrice) || rawPrice <= 0) {
          return;
        }
        const rounded = formatCanvasPriceByStep(rawPrice, priceStepRef.current);
        const lastClose = toChartNumber(latestCandleRef.current?.close);
        const kind: UserChartLevel["kind"] =
          lastClose !== undefined && rawPrice < lastClose ? "support" : "resistance";
        const newLevel: UserChartLevel = {
          id: `lvl-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
          price: rounded,
          label: kind === "support" ? "Поддержка" : "Сопротивление",
          kind,
        };
        onChangeUserLevelsRef.current?.([...userLevelsRef.current, newLevel]);
        setDrawMode("none");
        return;
      }
    });

    let disposed = false;
    const ts = chart.timeScale();
    const handleRangeSync = () => {
      if (disposed || !chartRef.current) {
        return;
      }
      try {
        const range = ts.getVisibleLogicalRange?.();
        if (range) {
          el.dataset.visibleFrom = String(range.from);
          el.dataset.visibleTo = String(range.to);
        } else {
          delete el.dataset.visibleFrom;
          delete el.dataset.visibleTo;
        }
        computeOverlayRect.current();
        setDrawingSyncVersion((v) => v + 1);
      } catch {
        // Ignore disposed chart notifications during unmount
      }
    };
    if (typeof ts.subscribeVisibleTimeRangeChange === "function") {
      ts.subscribeVisibleTimeRangeChange(handleRangeSync);
    }
    if (typeof ts.subscribeVisibleLogicalRangeChange === "function") {
      ts.subscribeVisibleLogicalRangeChange(handleRangeSync);
    }

    chartRef.current = chart;
    candleSeriesRef.current = candleSeries;
    volumeSeriesRef.current = volumeSeries;
    ema20SeriesRef.current = ema20Series;
    ema50SeriesRef.current = ema50Series;
    vwapSeriesRef.current = vwapSeries;
    vwapUpperSeriesRef.current = vwapUpperSeries;
    vwapLowerSeriesRef.current = vwapLowerSeries;

    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      observer = new ResizeObserver((entries) => {
        if (disposed || !chartRef.current) {
          return;
        }
        const entry = entries[0];
        if (!entry) {
          return;
        }
        const { width, height } = entry.contentRect;
        if (width > 0 && height > 0) {
          try {
            chart.applyOptions({ width: Math.floor(width), height: Math.floor(height) });
            computeOverlayRect.current();
          } catch {
            // Ignore disposed chart resize notifications
          }
        }
      });
      observer.observe(el);
    }

    return () => {
      disposed = true;
      try {
        if (typeof ts.unsubscribeVisibleTimeRangeChange === "function") {
          ts.unsubscribeVisibleTimeRangeChange(handleRangeSync);
        }
        if (typeof ts.unsubscribeVisibleLogicalRangeChange === "function") {
          ts.unsubscribeVisibleLogicalRangeChange(handleRangeSync);
        }
      } catch {
        // Ignore if already disposed
      }
      observer?.disconnect();
      priceLinesRef.current = [];
      userLevelLinesRef.current = [];
      aiAnnotationLinesRef.current = [];
      orbLinesRef.current = [];
      pluginLinesRef.current = [];
      chartRef.current = null;
      candleSeriesRef.current = null;
      volumeSeriesRef.current = null;
      ema20SeriesRef.current = null;
      ema50SeriesRef.current = null;
      vwapSeriesRef.current = null;
      vwapUpperSeriesRef.current = null;
      vwapLowerSeriesRef.current = null;
      requestAnimationFrame(() => {
        try {
          chart.remove();
        } catch {
          // Ignore duplicate disposal
        }
      });
    };
  }, []);

  // Update series data when candles / timeframe change
  useEffect(() => {
    const candleSeries = candleSeriesRef.current;
    const volumeSeries = volumeSeriesRef.current;
    const ema20Series = ema20SeriesRef.current;
    const ema50Series = ema50SeriesRef.current;
    const chart = chartRef.current;

    if (!candleSeries || !volumeSeries || !ema20Series || !ema50Series || !chart) {
      return;
    }

    const map = new Map<number, Candle>();
    const ohlcData: CandlestickData<UTCTimestamp>[] = [];
    const volData: HistogramData<UTCTimestamp>[] = [];
    const ema20Data: LineData<UTCTimestamp>[] = [];
    const ema50Data: LineData<UTCTimestamp>[] = [];

    for (const item of normalizedCandles) {
      const c = item.candle;
      const open = toChartNumber(c.open);
      const high = toChartNumber(c.high);
      const low = toChartNumber(c.low);
      const close = toChartNumber(c.close);
      const volume = toChartNumber(c.volume) ?? 0;

      if (open === undefined || high === undefined || low === undefined || close === undefined) {
        continue;
      }

      map.set(item.time, c);
      ohlcData.push({ time: item.time, open, high, low, close });

      const isUp = close >= open;
      volData.push({
        time: item.time,
        value: volume,
        color: isUp ? "rgba(34, 197, 94, 0.20)" : "rgba(239, 68, 68, 0.20)",
      });

      const e20 = toChartNumber(c.ema20);
      if (e20 !== undefined) {
        ema20Data.push({ time: item.time, value: e20 });
      }
      const e50 = toChartNumber(c.ema50);
      if (e50 !== undefined) {
        ema50Data.push({ time: item.time, value: e50 });
      }
    }

    candleMapRef.current = map;
    setHoveredCandle(null);

    chart.timeScale().applyOptions({
      timeVisible: timeframe !== "1d",
    });

    candleSeries.setData(ohlcData);
    volumeSeries.setData(volData);
    ema20Series.setData(ema20Data);
    ema50Series.setData(ema50Data);

    const applyPresetToChart = (preset: ZoomPreset) => {
      const ts = chart.timeScale();
      if (preset === "all" || typeof ts.setVisibleLogicalRange !== "function") {
        ts.fitContent();
        return;
      }
      const rawStartIdx = computePresetStartIndex(normalizedCandles, preset);
      // Guarantee a readable intraday window even early in a session or weekend.
      const minBars =
        preset === "1d"
          ? timeframe === "1m"
            ? 60
            : timeframe === "5m"
              ? 48
              : timeframe === "15m"
                ? 32
                : 24
          : 12;
      const startIdx = Math.min(rawStartIdx, Math.max(0, normalizedCandles.length - minBars));
      ts.setVisibleLogicalRange({
        from: Math.max(0, startIdx - 1),
        to: normalizedCandles.length + 1,
      });
    };

    const candlesMatchView =
      normalizedCandles.length > 0 &&
      normalizedCandles[0]?.candle.timeframe === timeframe &&
      normalizedCandles[0]?.candle.ticker.toUpperCase() === ticker.toUpperCase();
    if (ohlcData.length > 0 && candlesMatchView) {
      const viewKey = `${ticker}:${timeframe}`;
      if (autoZoomedKeyRef.current !== viewKey) {
        autoZoomedKeyRef.current = viewKey;
        if (isIntradayTimeframe(timeframe)) {
          applyPresetToChart("1d");
        } else {
          chart.timeScale().fitContent();
        }
      }
      computeOverlayRect.current();
    }
  }, [normalizedCandles, ticker, timeframe]);

  const handleApplyZoomPreset = (preset: ZoomPreset) => {
    setActiveZoomPreset(preset);
    const chart = chartRef.current;
    if (!chart || normalizedCandles.length === 0) {
      return;
    }
    const ts = chart.timeScale();
    if (preset === "all" || typeof ts.setVisibleLogicalRange !== "function") {
      ts.fitContent();
    } else {
      const rawStartIdx = computePresetStartIndex(normalizedCandles, preset);
      const minBars =
        preset === "1d"
          ? timeframe === "1m"
            ? 60
            : timeframe === "5m"
              ? 48
              : timeframe === "15m"
                ? 32
                : 24
          : 12;
      const startIdx = Math.min(rawStartIdx, Math.max(0, normalizedCandles.length - minBars));
      ts.setVisibleLogicalRange({
        from: Math.max(0, startIdx - 1),
        to: normalizedCandles.length + 1,
      });
    }
    computeOverlayRect.current();
  };

  // Pointer overlay handlers for reliable Shift+drag AND 2-click zone selection
  const resolveCandleAtClientX = (
    clientX: number,
  ): { x: number; idx: number; time: UTCTimestamp } | null => {
    const wrap = canvasWrapRef.current;
    const chart = chartRef.current;
    const indexed = normalizedCandlesRef.current;
    if (!wrap || !chart || indexed.length === 0 || !Number.isFinite(clientX)) {
      return null;
    }
    const rect = wrap.getBoundingClientRect();
    const width = rect.width || wrap.clientWidth || 640;
    const x = Math.max(0, Math.min(width, clientX - rect.left));
    if (!Number.isFinite(x)) {
      return null;
    }
    const ts = chart.timeScale();

    if (typeof ts.coordinateToTime === "function") {
      const rawTime = ts.coordinateToTime(x);
      if (typeof rawTime === "number" && Number.isFinite(rawTime)) {
        let bestIdx = 0;
        let bestDiff = Math.abs(indexed[0]!.time - rawTime);
        for (let i = 1; i < indexed.length; i++) {
          const diff = Math.abs(indexed[i]!.time - rawTime);
          if (diff < bestDiff) {
            bestDiff = diff;
            bestIdx = i;
          }
        }
        return { x, idx: bestIdx, time: indexed[bestIdx]!.time };
      }
    }

    let idx: number;
    if (typeof ts.coordinateToLogical === "function") {
      const logical = ts.coordinateToLogical(x);
      if (logical !== null && Number.isFinite(logical)) {
        idx = Math.round(Number(logical));
      } else {
        idx = Math.round((x / Math.max(1, width)) * (indexed.length - 1));
      }
    } else {
      idx = Math.round((x / Math.max(1, width)) * (indexed.length - 1));
    }
    const clampedIdx = Number.isFinite(idx)
      ? Math.max(0, Math.min(indexed.length - 1, idx))
      : 0;
    const entry = indexed[clampedIdx];
    if (!entry) {
      return null;
    }
    return { x, idx: clampedIdx, time: entry.time };
  };

  const resolveXForAnchor = (anchor: { time: UTCTimestamp; idx: number }, fallbackX: number): number => {
    const chart = chartRef.current;
    if (!chart) {
      return fallbackX;
    }
    const ts = chart.timeScale();
    if (typeof ts.timeToCoordinate === "function") {
      const c = ts.timeToCoordinate(anchor.time);
      if (c !== null && Number.isFinite(c)) {
        return Number(c);
      }
    }
    if (typeof ts.logicalToCoordinate === "function") {
      const c = ts.logicalToCoordinate(
        anchor.idx as unknown as Parameters<typeof ts.logicalToCoordinate>[0],
      );
      if (c !== null && Number.isFinite(c)) {
        return Number(c);
      }
    }
    return fallbackX;
  };

  const finalizeZoneSelection = (
    firstTime: UTCTimestamp,
    secondTime: UTCTimestamp,
    firstIdx: number,
    secondIdx: number,
  ) => {
    const indexed = normalizedCandlesRef.current;
    if (indexed.length === 0) {
      return;
    }
    const minTime = Math.min(firstTime, secondTime);
    const maxTime = Math.max(firstTime, secondTime);
    let slice = indexed.filter((item) => item.time >= minTime && item.time <= maxTime);
    if (slice.length === 0) {
      const lo = Math.max(0, Math.min(indexed.length - 1, Math.min(firstIdx, secondIdx)));
      const hi = Math.max(0, Math.min(indexed.length - 1, Math.max(firstIdx, secondIdx)));
      slice = indexed.slice(lo, hi + 1);
    }
    if (slice.length > 0) {
      onChangeSelectionRef.current?.(buildSelectionFromSlice(slice, timeframeRef.current));
    }
    dragStateRef.current = null;
    setDragRect(null);
    setPendingRangeAnchor(null);
    setDrawMode("none");
  };

  const handleOverlayPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0 || normalizedCandlesRef.current.length === 0) {
      return;
    }
    const pos = resolveCandleAtClientX(e.clientX);
    if (!pos) {
      return;
    }
    e.preventDefault();
    e.stopPropagation();
    if (typeof e.currentTarget.setPointerCapture === "function") {
      try {
        e.currentTarget.setPointerCapture(e.pointerId);
      } catch {
        // Ignore synthetic pointer ids in tests
      }
    }
    dragStateRef.current = {
      pointerId: e.pointerId,
      startX: pos.x,
      startY: e.clientY,
      startIdx: pos.idx,
      startTime: pos.time,
      currentX: pos.x,
      currentIdx: pos.idx,
      currentTime: pos.time,
      isDragging: false,
    };
  };

  const handleOverlayPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const pos = resolveCandleAtClientX(e.clientX);
    if (!pos) {
      return;
    }
    const state = dragStateRef.current;
    if (state && state.pointerId === e.pointerId) {
      const dx = pos.x - state.startX;
      state.currentX = pos.x;
      state.currentIdx = pos.idx;
      state.currentTime = pos.time;
      if (Math.abs(dx) >= 6) {
        state.isDragging = true;
        setDragRect({
          left: Math.min(state.startX, pos.x),
          width: Math.max(4, Math.abs(dx)),
        });
      }
      return;
    }
    const anchor = pendingRangeAnchorRef.current;
    if (anchor) {
      const anchorX = resolveXForAnchor(anchor, pendingStartXRef.current);
      setDragRect({
        left: Math.min(anchorX, pos.x),
        width: Math.max(4, Math.abs(pos.x - anchorX)),
      });
    }
  };

  const handleOverlayPointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    if (typeof e.currentTarget.releasePointerCapture === "function") {
      try {
        e.currentTarget.releasePointerCapture(e.pointerId);
      } catch {
        // Ignore if not captured
      }
    }
    const state = dragStateRef.current;
    if (!state || state.pointerId !== e.pointerId) {
      return;
    }
    dragStateRef.current = null;
    e.preventDefault();
    e.stopPropagation();

    const pos = resolveCandleAtClientX(e.clientX) ?? {
      x: state.currentX,
      idx: state.currentIdx,
      time: state.currentTime,
    };
    const dx = pos.x - state.startX;

    if (state.isDragging || Math.abs(dx) >= 6) {
      finalizeZoneSelection(state.startTime, pos.time, state.startIdx, pos.idx);
      if (!e.shiftKey) {
        setShiftHeld(false);
      }
      return;
    }

    // Short click (< 6px): 2-click selection flow
    const anchor = pendingRangeAnchorRef.current;
    if (!anchor) {
      pendingStartXRef.current = pos.x;
      setPendingRangeAnchor({ time: pos.time, idx: pos.idx });
      setDragRect({ left: pos.x, width: 4 });
      return;
    }

    finalizeZoneSelection(anchor.time, pos.time, anchor.idx, pos.idx);
    if (!e.shiftKey) {
      setShiftHeld(false);
    }
  };

  const handleOverlayPointerCancel = (e: React.PointerEvent<HTMLDivElement>) => {
    if (typeof e.currentTarget.releasePointerCapture === "function") {
      try {
        e.currentTarget.releasePointerCapture(e.pointerId);
      } catch {
        // Ignore if not captured
      }
    }
    dragStateRef.current = null;
    setDragRect(null);
    setPendingRangeAnchor(null);
  };

  // Toggle EMA visibility without rebuilding series
  useEffect(() => {
    ema20SeriesRef.current?.applyOptions({ visible: showEma20 });
  }, [showEma20]);

  useEffect(() => {
    ema50SeriesRef.current?.applyOptions({ visible: showEma50 });
  }, [showEma50]);

  // Update VWAP & ±1σ intraday channel series
  useEffect(() => {
    const vwapSeries = vwapSeriesRef.current;
    const upperSeries = vwapUpperSeriesRef.current;
    const lowerSeries = vwapLowerSeriesRef.current;
    if (!vwapSeries || !upperSeries || !lowerSeries) {
      return;
    }

    const visible = isIntraday && effectiveShowVwap;
    vwapSeries.applyOptions({ visible });
    upperSeries.applyOptions({ visible });
    lowerSeries.applyOptions({ visible });

    if (!isIntraday || !overlays?.points?.length || normalizedCandles.length === 0) {
      vwapSeries.setData([]);
      upperSeries.setData([]);
      lowerSeries.setData([]);
      return;
    }

    const minCandleTime = normalizedCandles[0]!.time;
    const maxCandleTime = normalizedCandles[normalizedCandles.length - 1]!.time;
    const vwapMap = new Map<number, number>();
    const upperMap = new Map<number, number>();
    const lowerMap = new Map<number, number>();

    for (const pt of overlays.points) {
      const t = toChartTimestamp(pt.ts, timeframe);
      if (t === null || t < minCandleTime || t > maxCandleTime) continue;
      const v = toChartNumber(pt.vwap);
      if (v !== undefined) vwapMap.set(t, v);
      const u = toChartNumber(pt.vwap_upper_1s);
      if (u !== undefined) upperMap.set(t, u);
      const l = toChartNumber(pt.vwap_lower_1s);
      if (l !== undefined) lowerMap.set(t, l);
    }

    const toSortedLine = (m: Map<number, number>): LineData<UTCTimestamp>[] =>
      Array.from(m.entries())
        .sort(([a], [b]) => a - b)
        .map(([time, value]) => ({ time: time as UTCTimestamp, value }));

    vwapSeries.setData(toSortedLine(vwapMap));
    upperSeries.setData(toSortedLine(upperMap));
    lowerSeries.setData(toSortedLine(lowerMap));
  }, [overlays, timeframe, isIntraday, effectiveShowVwap, normalizedCandles]);

  // Render ORH / ORL dashed horizontal price lines on intraday timeframes
  useEffect(() => {
    const candleSeries = candleSeriesRef.current;
    if (!candleSeries) {
      return;
    }

    const clearLines = () => {
      for (const line of orbLinesRef.current) {
        try {
          candleSeries.removePriceLine(line);
        } catch {
          // Ignore disposed series
        }
      }
      orbLinesRef.current = [];
    };

    clearLines();

    if (isIntraday && effectiveShowOrb && overlays) {
      const created: IPriceLine[] = [];
      const orhNum = toChartNumber(overlays.orh);
      if (orhNum !== undefined && overlays.orh) {
        created.push(
          candleSeries.createPriceLine({
            price: orhNum,
            color: "#10b981",
            lineWidth: 1,
            lineStyle: LineStyle.Dashed,
            axisLabelVisible: true,
            title: `ORH · ${formatPrice(overlays.orh, 2)}`,
          }),
        );
      }
      const orlNum = toChartNumber(overlays.orl);
      if (orlNum !== undefined && overlays.orl) {
        created.push(
          candleSeries.createPriceLine({
            price: orlNum,
            color: "#f43f5e",
            lineWidth: 1,
            lineStyle: LineStyle.Dashed,
            axisLabelVisible: true,
            title: `ORL · ${formatPrice(overlays.orl, 2)}`,
          }),
        );
      }
      orbLinesRef.current = created;
    }

    return clearLines;
  }, [overlays, isIntraday, effectiveShowOrb]);

  // Render Python SDK plugin overlays as horizontal price lines
  useEffect(() => {
    const candleSeries = candleSeriesRef.current;
    if (!candleSeries) {
      return;
    }
    const clearLines = () => {
      for (const line of pluginLinesRef.current) {
        try {
          candleSeries.removePriceLine(line);
        } catch {
          // Ignore disposed series
        }
      }
      pluginLinesRef.current = [];
    };
    clearLines();

    if (showPluginOverlays && pluginOverlays && pluginOverlays.length > 0) {
      const created: IPriceLine[] = [];
      for (const ov of pluginOverlays) {
        const priceNum = toChartNumber(ov.price);
        if (priceNum === undefined) {
          continue;
        }
        const style =
          ov.style === "solid"
            ? LineStyle.Solid
            : ov.style === "dotted"
              ? LineStyle.Dotted
              : LineStyle.Dashed;
        created.push(
          candleSeries.createPriceLine({
            price: priceNum,
            color: ov.color || "#3B82F6",
            lineWidth: 1,
            lineStyle: style,
            axisLabelVisible: true,
            title: ov.label,
          }),
        );
      }
      pluginLinesRef.current = created;
    }
    return clearLines;
  }, [pluginOverlays, showPluginOverlays]);

  // Render open position, active resting orders, and local conditional orders on active ticker
  useEffect(() => {
    const candleSeries = candleSeriesRef.current;
    if (!candleSeries) {
      return;
    }
    const clearGroup = (ref: React.MutableRefObject<IPriceLine[]>) => {
      for (const line of ref.current) {
        try {
          candleSeries.removePriceLine(line);
        } catch {
          // Ignore disposed series
        }
      }
      ref.current = [];
    };
    clearGroup(positionLinesRef);
    clearGroup(activeOrdersLinesRef);
    clearGroup(condOrdersLinesRef);

    const sym = ticker.toUpperCase();
    const posLines: IPriceLine[] = [];
    for (const pos of positions ?? []) {
      if (pos.ticker.toUpperCase() !== sym || pos.quantity === 0) {
        continue;
      }
      const avgNum = toChartNumber(pos.avg_price);
      if (avgNum === undefined) {
        continue;
      }
      const isLong = pos.quantity > 0;
      posLines.push(
        candleSeries.createPriceLine({
          price: avgNum,
          color: isLong ? "rgba(34, 197, 94, 0.42)" : "rgba(239, 68, 68, 0.42)",
          lineWidth: 1,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: `Позиция ${pos.quantity} шт. · P&L ${pos.unrealized_pnl === null || pos.unrealized_pnl === undefined ? "—" : formatSignedRub(pos.unrealized_pnl)}`,
        }),
      );
    }
    positionLinesRef.current = posLines;

    const orderLines: IPriceLine[] = [];
    for (const ord of activeOrders ?? []) {
      if (ord.ticker.toUpperCase() !== sym || ord.status !== "ACTIVE") {
        continue;
      }
      const pxNum = toChartNumber(ord.limit_price);
      if (pxNum === undefined) {
        continue;
      }
      orderLines.push(
        candleSeries.createPriceLine({
          price: pxNum,
          color: ord.side === "buy" ? "rgba(59, 130, 246, 0.72)" : "rgba(239, 68, 68, 0.72)",
          lineWidth: 1,
          lineStyle: LineStyle.Dotted,
          axisLabelVisible: true,
          title: `${ord.side === "buy" ? "BUY" : "SELL"} LIMIT ${ord.lots} л.`,
        }),
      );
    }
    activeOrdersLinesRef.current = orderLines;

    const condLines: IPriceLine[] = [];
    for (const cord of conditionalOrders ?? []) {
      if (cord.ticker.toUpperCase() !== sym || cord.status !== "ACTIVE") {
        continue;
      }
      const trigNum = toChartNumber(cord.trigger_price);
      if (trigNum === undefined) {
        continue;
      }
      const isServer = cord.execution_venue === "BROKER_SERVER";
      const venueTag = isServer ? "Серверная" : "Локальная";
      const label =
        cord.order_type === "OCO"
          ? cord.oco_leg_role === "TAKE_PROFIT"
            ? "OCO TP"
            : "OCO SL"
          : cord.order_type === "TRAILING_STOP"
            ? "TRAIL"
            : "STOP";
      condLines.push(
        candleSeries.createPriceLine({
          price: trigNum,
          color:
            cord.oco_leg_role === "TAKE_PROFIT"
              ? "#34d399"
              : isServer
                ? "#10b981"
                : "#f59e0b",
          lineWidth: 1,
          lineStyle: isServer ? LineStyle.Solid : LineStyle.Dashed,
          axisLabelVisible: true,
          title: `${label} (${venueTag}) ${cord.lots} л. · ${formatPrice(cord.trigger_price)}`,
        }),
      );
    }
    condOrdersLinesRef.current = condLines;

    return () => {
      clearGroup(positionLinesRef);
      clearGroup(activeOrdersLinesRef);
      clearGroup(condOrdersLinesRef);
    };
  }, [ticker, positions, activeOrders, conditionalOrders]);

  useEffect(() => {
    const series = candleSeriesRef.current;
    if (!series) return;
    for (const line of persistedAnnotationLinesRef.current) { try { series.removePriceLine(line); } catch { /* disposed */ } }
    persistedAnnotationLinesRef.current = [];
    const colors = { accent: "#A78BFA", positive: "#22C55E", negative: "#EF4444", warning: "#F59E0B", muted: "#71717A" } as const;
    const styles = { solid: LineStyle.Solid, dashed: LineStyle.Dashed, dotted: LineStyle.Dotted } as const;
    for (const item of persistedAnnotations) {
      if (item.type !== "horizontal_level" && item.type !== "price_zone") continue;
      const start = toChartNumber(item.price);
      if (start !== undefined) persistedAnnotationLinesRef.current.push(series.createPriceLine({ price: start, color: colors[item.color], lineWidth: 1, lineStyle: styles[item.style], axisLabelVisible: true, title: item.label || item.type }));
      const end = toChartNumber(item.price_end);
      if (end !== undefined) persistedAnnotationLinesRef.current.push(series.createPriceLine({ price: end, color: colors[item.color], lineWidth: 1, lineStyle: styles[item.style], axisLabelVisible: true, title: item.type === "price_zone" ? "Граница зоны" : item.type }));
    }
    return () => { for (const line of persistedAnnotationLinesRef.current) { try { series.removePriceLine(line); } catch { /* disposed */ } } persistedAnnotationLinesRef.current = []; };
  }, [persistedAnnotations, ticker, timeframe]);

  useEffect(() => {
    const chart = chartRef.current; const candleSeries = candleSeriesRef.current;
    if (!chart || !candleSeries) return;
    for (const series of serverIndicatorSeriesRef.current) { try { chart.removeSeries(series); } catch { /* disposed */ } }
    serverIndicatorSeriesRef.current = [];
    for (const line of analyticsPriceLinesRef.current) { try { candleSeries.removePriceLine(line); } catch { /* disposed */ } }
    analyticsPriceLinesRef.current = [];
    const colors = ["#A78BFA", "#F59E0B", "#3B82F6", "#22C55E", "#EF4444"];
    let colorIndex = 0;
    for (const item of chartAnalytics.indicators?.series ?? []) {
      if (item.pane !== "overlay") continue;
      const keys = item.kind === "BB" ? ["upper", "middle", "lower"] : ["value"];
      for (const key of keys) {
        const series = chart.addLineSeries({ color: colors[colorIndex++ % colors.length], lineWidth: 1, priceLineVisible: false, lastValueVisible: false });
        series.setData(chartLinePoints(item.points, timeframe, (point) => toChartNumber(point.values[key])));
        serverIndicatorSeriesRef.current.push(series);
      }
    }
    if (chartAnalytics.compare) {
      const series = chart.addLineSeries({ color: "#E879F9", lineWidth: 2, priceScaleId: "compare", priceLineVisible: false, lastValueVisible: true, title: chartAnalytics.compare.benchmark });
      series.setData(chartLinePoints(chartAnalytics.compare.points, timeframe, (point) => toChartNumber(point.value)));
      serverIndicatorSeriesRef.current.push(series);
    }
    const vpvr = chartAnalytics.vpvr;
    if (vpvr && !vpvr.data_issues.some((issue) => issue.code === "NO_VOLUME")) {
      const levels = [[vpvr.poc_price, "POC", "#F59E0B"], [vpvr.vah_price, "VAH", "#A78BFA"], [vpvr.val_price, "VAL", "#A78BFA"]] as const;
      for (const [raw, title, color] of levels) { const price = toChartNumber(raw); if (price !== undefined) analyticsPriceLinesRef.current.push(candleSeries.createPriceLine({ price, title, color, lineWidth: title === "POC" ? 2 : 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true })); }
    }
    return () => {
      for (const series of serverIndicatorSeriesRef.current) { try { chart.removeSeries(series); } catch { /* disposed */ } }
      serverIndicatorSeriesRef.current = [];
      for (const line of analyticsPriceLinesRef.current) { try { candleSeries.removePriceLine(line); } catch { /* disposed */ } }
      analyticsPriceLinesRef.current = [];
    };
  }, [chartAnalytics, timeframe]);

  // Reset Risk-First preview handles when ticker changes
  useEffect(() => {
    setRiskPrices(null);
    setRiskPreview(null);
    setRiskError(null);
    setRiskFirstOpen(false);
    setRiskHandleCoords({ entry: null, sl: null, tp: null });
  }, [ticker]);

  // Initialize Risk-First handles purely from canvas coordinates (zero JS financial math)
  const handleToggleRiskFirst = () => {
    if (riskFirstOpen) {
      setRiskFirstOpen(false);
      return;
    }
    setRiskFirstOpen(true);
    setRiskError(null);
    if (
      activeOrderDiff &&
      activeOrderDiff.ticker.toUpperCase() === ticker.toUpperCase() &&
      activeOrderDiff.status === "DRAFT" &&
      activeOrderDiff.stop_loss
    ) {
      setRiskSide(activeOrderDiff.side);
      setRiskPrices({
        entry: activeOrderDiff.limit_price ?? activeOrderDiff.entry_price,
        sl: activeOrderDiff.stop_loss,
        tp: activeOrderDiff.take_profit ?? "",
      });
      return;
    }
    const series = candleSeriesRef.current;
    const h = containerRef.current?.clientHeight || 320;
    const entryCoord = series?.coordinateToPrice(h * 0.48);
    const slCoord = series?.coordinateToPrice(h * 0.66);
    const tpCoord = series?.coordinateToPrice(h * 0.28);
    const fallbackPx = quote?.last_price ?? latestCandleRef.current?.close ?? "100";
    if (entryCoord != null && slCoord != null && tpCoord != null) {
      const ePx = Number(entryCoord);
      const sPx = Number(slCoord);
      const tPx = Number(tpCoord);
      setRiskSide(sPx < ePx ? "buy" : "sell");
      setRiskPrices({
        entry: snapCanvasPriceToStep(ePx, priceStepRef.current),
        sl: snapCanvasPriceToStep(sPx, priceStepRef.current),
        tp: snapCanvasPriceToStep(tPx, priceStepRef.current),
      });
    } else {
      setRiskPrices({
        entry: fallbackPx,
        sl: fallbackPx,
        tp: fallbackPx,
      });
    }
  };

  // Render Risk-First IPriceLines & sync screen Y coordinates for drag handles
  const syncRiskHandleCoords = () => {
    const series = candleSeriesRef.current;
    const prices = riskPricesRef.current;
    if (!series || !prices || typeof series.priceToCoordinate !== "function") {
      setRiskHandleCoords({ entry: null, sl: null, tp: null });
      return;
    }
    const eNum = toChartNumber(prices.entry);
    const sNum = toChartNumber(prices.sl);
    const tNum = toChartNumber(prices.tp);
    const toCoord = (n: number | undefined): number | null => {
      if (n === undefined) return null;
      const c = series.priceToCoordinate(n);
      return c !== null && Number.isFinite(c) ? Number(c) : null;
    };
    setRiskHandleCoords({
      entry: toCoord(eNum),
      sl: toCoord(sNum),
      tp: toCoord(tNum),
    });
  };

  useEffect(() => {
    const candleSeries = candleSeriesRef.current;
    if (!candleSeries) {
      return;
    }
    const clearLines = () => {
      for (const line of riskFirstLinesRef.current) {
        try {
          candleSeries.removePriceLine(line);
        } catch {
          // Ignore disposed series
        }
      }
      riskFirstLinesRef.current = [];
    };
    clearLines();
    if (!riskFirstOpen || !riskPrices) {
      setRiskHandleCoords({ entry: null, sl: null, tp: null });
      return clearLines;
    }
    const created: IPriceLine[] = [];
    const eNum = toChartNumber(riskPrices.entry);
    const sNum = toChartNumber(riskPrices.sl);
    const tNum = toChartNumber(riskPrices.tp);
    if (eNum !== undefined) {
      created.push(
        candleSeries.createPriceLine({
          price: eNum,
          color: "#3B82F6",
          lineWidth: 2,
          lineStyle: LineStyle.Solid,
          axisLabelVisible: true,
          title: `ENTRY · ${formatPrice(riskPrices.entry)}`,
        }),
      );
    }
    if (sNum !== undefined) {
      created.push(
        candleSeries.createPriceLine({
          price: sNum,
          color: "#f43f5e",
          lineWidth: 2,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: `SL · ${formatPrice(riskPrices.sl)}`,
        }),
      );
    }
    if (tNum !== undefined) {
      created.push(
        candleSeries.createPriceLine({
          price: tNum,
          color: "#10b981",
          lineWidth: 2,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: `TP · ${formatPrice(riskPrices.tp)}`,
        }),
      );
    }
    riskFirstLinesRef.current = created;
    syncRiskHandleCoords();
    return clearLines;
  }, [riskFirstOpen, riskPrices]);

  // Debounced backend stateless Risk-First sizing preview
  useEffect(() => {
    if (!riskFirstOpen || !riskPrices || !riskPrices.entry || !riskPrices.sl) {
      return;
    }
    const cleanBudget = riskBudgetRub.trim().replace(/\s+/g, "").replace(",", ".");
    if (!/^\d+(?:\.\d+)?$/.test(cleanBudget)) {
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      setRiskBusy(true);
      setRiskError(null);
      try {
        const res = await previewRiskSize(
          {
            ticker,
            side: riskSide,
            entry_price: riskPrices.entry,
            stop_loss: riskPrices.sl,
            take_profit: riskPrices.tp || null,
            risk_rub: cleanBudget,
          },
          controller.signal,
        );
        if (!controller.signal.aborted) {
          setRiskPreview(res);
        }
      } catch (err) {
        if (!controller.signal.aborted) {
          setRiskError(err instanceof Error ? err.message : "Ошибка расчёта риска");
        }
      } finally {
        if (!controller.signal.aborted) {
          setRiskBusy(false);
        }
      }
    }, 180);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [riskFirstOpen, riskPrices, riskSide, riskBudgetRub, ticker]);

  const handleRiskHandlePointerDown = (key: RiskDragKey, e: React.PointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    e.stopPropagation();
    riskDragCleanupRef.current?.();
    draggingRiskKeyRef.current = key;
    const handleMove = (ev: PointerEvent) => {
      const activeKey = draggingRiskKeyRef.current;
      const el = containerRef.current;
      const series = candleSeriesRef.current;
      if (!activeKey || !el || !series || typeof series.coordinateToPrice !== "function") {
        return;
      }
      const rect = el.getBoundingClientRect();
      const relY = Math.max(8, Math.min(rect.height - 8, ev.clientY - rect.top));
      const rawPrice = series.coordinateToPrice(relY);
      if (rawPrice === null || !Number.isFinite(Number(rawPrice))) {
        return;
      }
      const snapped = snapCanvasPriceToStep(Number(rawPrice), priceStepRef.current);
      setRiskPrices((prev) => (prev ? { ...prev, [activeKey]: snapped } : prev));
    };
    const cleanup = () => {
      draggingRiskKeyRef.current = null;
      window.removeEventListener("pointermove", handleMove);
      window.removeEventListener("pointerup", cleanup);
      window.removeEventListener("pointercancel", cleanup);
      if (riskDragCleanupRef.current === cleanup) {
        riskDragCleanupRef.current = null;
      }
    };
    riskDragCleanupRef.current = cleanup;
    window.addEventListener("pointermove", handleMove);
    window.addEventListener("pointerup", cleanup);
    window.addEventListener("pointercancel", cleanup);
  };

  const handleCreateRiskOrderDiff = async () => {
    if (!riskPrices || !riskPreview || riskPreview.lots <= 0 || brokerMode === "tinvest_readonly") {
      return;
    }
    const targetTicker = ticker;
    setRiskCreatingDiff(true);
    setRiskError(null);
    try {
      const diff = await createOrderDiff({
        ticker: targetTicker,
        side: riskSide,
        order_type: "LIMIT",
        limit_price: riskPrices.entry,
        entry_price: riskPrices.entry,
        stop_loss: riskPrices.sl,
        take_profit: riskPrices.tp || null,
        lots: riskPreview.lots,
        source: "chart_risk_first",
        reason: "Risk-First сделка с графика",
      });
      if (activeTickerRef.current !== targetTicker) return;
      onRiskOrderCreated?.(diff);
      setRiskFirstOpen(false);
    } catch (err) {
      if (activeTickerRef.current === targetTicker) {
        setRiskError(err instanceof Error ? err.message : "Не удалось создать DRAFT OrderDiff");
      }
    } finally {
      setRiskCreatingDiff(false);
    }
  };

  // Render Order Diff horizontal price lines (Entry / SL / TP) for active DRAFT on current ticker
  useEffect(() => {
    const candleSeries = candleSeriesRef.current;
    if (!candleSeries) {
      return;
    }

    const clearLines = () => {
      for (const line of priceLinesRef.current) {
        try {
          candleSeries.removePriceLine(line);
        } catch {
          // Ignore if chart/series was already disposed
        }
      }
      priceLinesRef.current = [];
    };

    clearLines();

    if (
      activeOrderDiff &&
      activeOrderDiff.ticker === ticker &&
      activeOrderDiff.status === "DRAFT"
    ) {
      const created: IPriceLine[] = [];

      const isLimit = activeOrderDiff.order_type === "LIMIT";
      const entryPriceStr = isLimit
        ? (activeOrderDiff.limit_price ?? activeOrderDiff.entry_price)
        : activeOrderDiff.entry_price;
      const entryNum = toChartNumber(entryPriceStr);
      if (entryNum !== undefined) {
        created.push(
          candleSeries.createPriceLine({
            price: entryNum,
            color: "#3B82F6",
            lineWidth: 1,
            lineStyle: isLimit ? LineStyle.Solid : LineStyle.Dashed,
            axisLabelVisible: true,
            title: `${isLimit ? "LIMIT" : "MARKET"} · ${formatPrice(entryPriceStr)}`,
          }),
        );
      }

      if (activeOrderDiff.stop_loss) {
        const slNum = toChartNumber(activeOrderDiff.stop_loss);
        if (slNum !== undefined) {
          const slDist = activeOrderDiff.stop_distance_pct
            ? ` (${formatPercent(activeOrderDiff.stop_distance_pct, true)})`
            : "";
          created.push(
            candleSeries.createPriceLine({
              price: slNum,
              color: "#f43f5e",
              lineWidth: 1,
              lineStyle: LineStyle.Dashed,
              axisLabelVisible: true,
              title: `SL · ${formatPrice(activeOrderDiff.stop_loss)}${slDist}`,
            }),
          );
        }
      }

      if (activeOrderDiff.take_profit) {
        const tpNum = toChartNumber(activeOrderDiff.take_profit);
        if (tpNum !== undefined) {
          const tpDist = activeOrderDiff.take_distance_pct
            ? ` (${formatPercent(activeOrderDiff.take_distance_pct, true)})`
            : "";
          created.push(
            candleSeries.createPriceLine({
              price: tpNum,
              color: "#10b981",
              lineWidth: 1,
              lineStyle: LineStyle.Dashed,
              axisLabelVisible: true,
              title: `TP · ${formatPrice(activeOrderDiff.take_profit)}${tpDist}`,
            }),
          );
        }
      }

      priceLinesRef.current = created;
    }

    return clearLines;
  }, [activeOrderDiff, ticker]);

  // Render user-drawn horizontal levels as crisp IPriceLines
  useEffect(() => {
    const candleSeries = candleSeriesRef.current;
    if (!candleSeries) {
      return;
    }
    const clearLines = () => {
      for (const line of userLevelLinesRef.current) {
        try {
          candleSeries.removePriceLine(line);
        } catch {
          // Ignore disposed series
        }
      }
      userLevelLinesRef.current = [];
    };
    clearLines();

    const created: IPriceLine[] = [];
    for (const lvl of userLevels) {
      const priceNum = toChartNumber(lvl.price);
      if (priceNum === undefined) {
        continue;
      }
      created.push(
        candleSeries.createPriceLine({
          price: priceNum,
          color: levelColor(lvl.kind),
          lineWidth: 1,
          lineStyle: LineStyle.Solid,
          axisLabelVisible: true,
          title: lvl.label ? `${lvl.label} · ${formatPrice(lvl.price)}` : formatPrice(lvl.price),
        }),
      );
    }
    userLevelLinesRef.current = created;
    return clearLines;
  }, [userLevels]);

  // Render AI annotations (including noise bounds) as labeled IPriceLines
  useEffect(() => {
    const candleSeries = candleSeriesRef.current;
    if (!candleSeries) {
      return;
    }
    const clearLines = () => {
      for (const line of aiAnnotationLinesRef.current) {
        try {
          candleSeries.removePriceLine(line);
        } catch {
          // Ignore disposed series
        }
      }
      aiAnnotationLinesRef.current = [];
    };
    clearLines();

    const created: IPriceLine[] = [];
    for (const ann of aiAnnotations) {
      const priceNum = toChartNumber(ann.price);
      if (priceNum === undefined) {
        continue;
      }
      const isPoc = ann.kind === "poc";
      const isSupport = ann.kind === "support";
      const isResistance = ann.kind === "resistance";
      const isNoiseBound = ann.kind === "noise_bound";
      const lineColor = isPoc
        ? ann.color || "#f59e0b"
        : isSupport
          ? ann.color || "#10b981"
          : isResistance
            ? ann.color || "#f43f5e"
            : isNoiseBound
              ? "#f59e0b"
              : ann.color || "#3B82F6";
      const formattedAnnPrice = formatPrice(ann.price);
      const annTitle = ann.label.includes(formattedAnnPrice)
        ? ann.label
        : `${ann.label} · ${formattedAnnPrice}`;
      created.push(
        candleSeries.createPriceLine({
          price: priceNum,
          color: lineColor,
          lineWidth: isPoc ? 2 : 1,
          lineStyle: isPoc
            ? LineStyle.Solid
            : isNoiseBound
              ? LineStyle.Dotted
              : LineStyle.Dashed,
          axisLabelVisible: true,
          title: annTitle,
        }),
      );
    }
    aiAnnotationLinesRef.current = created;
    return clearLines;
  }, [aiAnnotations]);

  // Render backtest trade markers & news event markers natively on candleSeries
  useEffect(() => {
    const candleSeries = candleSeriesRef.current;
    if (!candleSeries || typeof candleSeries.setMarkers !== "function") {
      return;
    }
    const markers: SeriesMarker<UTCTimestamp>[] = [];
    if (backtestTrades && backtestTrades.length > 0 && normalizedCandles.length > 0) {
      for (const trade of backtestTrades) {
        const entryIdx = findClosestCandleIndex(normalizedCandles, trade.entry_date);
        if (entryIdx >= 0) {
          markers.push({
            time: normalizedCandles[entryIdx]!.time,
            position: "belowBar",
            color: "#10b981",
            shape: "arrowUp",
            text: `Вход ${formatPrice(trade.entry_price, 2)}`,
          });
        }
        const exitIdx = findClosestCandleIndex(normalizedCandles, trade.exit_date);
        if (exitIdx >= 0) {
          markers.push({
            time: normalizedCandles[exitIdx]!.time,
            position: "aboveBar",
            color: "#f43f5e",
            shape: "arrowDown",
            text: `Выход ${formatPercent(trade.pnl_pct, true, 1)}`,
          });
        }
      }
    }
    if (effectiveShowNews && positionedNewsMarkers.length > 0) {
      // Group news markers by candleTime to prevent stacked yellow "!" clutter.
      const groupedNews = new Map<
        number,
        { time: UTCTimestamp; count: number; hasHigh: boolean; sample: NewsChartMarker }
      >();
      for (const item of positionedNewsMarkers) {
        const key = Number(item.candleTime);
        const existing = groupedNews.get(key);
        const isHigh = item.marker.shock_level === "HIGH";
        if (existing) {
          existing.count += 1;
          existing.hasHigh = existing.hasHigh || isHigh;
          if (isHigh) existing.sample = item.marker;
        } else {
          groupedNews.set(key, {
            time: item.candleTime,
            count: 1,
            hasHigh: isHigh,
            sample: item.marker,
          });
        }
      }
      for (const grp of groupedNews.values()) {
        markers.push({
          time: grp.time,
          position: "aboveBar",
          color: newsMarkerColor(grp.sample),
          shape: "circle",
          text: grp.count > 1 ? String(grp.count) : grp.hasHigh ? "!" : "",
        });
      }
    }
    const tickerBotSignals = (botSignals ?? []).filter(
      (sig) => sig.ticker.toUpperCase() === ticker.toUpperCase(),
    );
    if (tickerBotSignals.length > 0 && normalizedCandles.length > 0) {
      for (const sig of tickerBotSignals) {
        const sigIdx = findClosestCandleIndex(normalizedCandles, sig.bar_ts);
        if (sigIdx >= 0) {
          const isLong = sig.direction === "LONG";
          const mlTag = sig.ml_score ? ` ML:${formatPercent(sig.ml_score, false, 0)}` : "";
          markers.push({
            time: normalizedCandles[sigIdx]!.time,
            position: isLong ? "belowBar" : "aboveBar",
            color: isLong ? "#22c55e" : "#f97316",
            shape: isLong ? "arrowUp" : "arrowDown",
            text: `${isLong ? "L" : "S"} ${sig.strategy_id}${mlTag}`,
          });
        }
      }
    }
    markers.sort((a, b) => a.time - b.time);
    if (!chartRef.current) {
      return;
    }
    try {
      candleSeries.setMarkers(markers);
    } catch {
      // Ignore disposed series on unmount
    }
  }, [backtestTrades, botSignals, effectiveShowNews, normalizedCandles, positionedNewsMarkers, ticker]);

  const handleCaptureChart = () => {
    if (!onCaptureChart) {
      return;
    }

    let canvas: HTMLCanvasElement | null = null;
    try {
      canvas = chartRef.current?.takeScreenshot() ?? null;
    } catch {
      canvas = null;
    }
    if (!canvas && containerRef.current) {
      canvas = containerRef.current.querySelector("canvas");
    }
    if (!canvas) {
      return;
    }

    let dataUrl = "";
    try {
      dataUrl = canvas.toDataURL("image/png");
    } catch {
      return;
    }

    const prefix = "data:image/png;base64,";
    const base64 = dataUrl.startsWith(prefix) ? dataUrl.slice(prefix.length) : dataUrl;
    if (!base64) {
      return;
    }

    let visibleRange: string | null = null;
    if (normalizedCandles.length > 0) {
      const logicalRange = chartRef.current?.timeScale().getVisibleLogicalRange();
      const maxIdx = normalizedCandles.length - 1;
      const fromIdx = logicalRange
        ? Math.max(0, Math.min(maxIdx, Math.floor(logicalRange.from)))
        : 0;
      const toIdx = logicalRange
        ? Math.max(0, Math.min(maxIdx, Math.ceil(logicalRange.to)))
        : maxIdx;
      const firstCandle = normalizedCandles[Math.min(fromIdx, toIdx)]?.candle;
      const lastCandle = normalizedCandles[Math.max(fromIdx, toIdx)]?.candle;
      if (firstCandle && lastCandle) {
        visibleRange = `${formatDateShort(firstCandle.ts)} — ${formatDateShort(lastCandle.ts)}`;
      }
    }

    onCaptureChart(base64, {
      ticker,
      timeframe,
      visible_range: visibleRange,
      source: "chart",
      has_screenshot: true,
      mime_type: "image/png",
      width: canvas.width,
      height: canvas.height,
    });
  };

  const handleDownloadPng = () => {
    let canvas: HTMLCanvasElement | null = null;
    try { canvas = chartRef.current?.takeScreenshot() ?? null; } catch { canvas = null; }
    if (!canvas) canvas = containerRef.current?.querySelector("canvas") ?? null;
    if (!canvas) return;
    const link = document.createElement("a");
    link.download = `${ticker}_${timeframe}_chart.png`;
    link.href = canvas.toDataURL("image/png");
    link.click();
  };

  const quoteSign = decimalSign(quote?.change_pct);
  const quoteColor =
    quoteSign === 1
      ? "text-[#22C55E]"
      : quoteSign === -1
        ? "text-[#EF4444]"
        : "text-[var(--text-secondary)]";

  const activeLayersCount =
    (showEma20 ? 1 : 0) +
    (showEma50 ? 1 : 0) +
    (intradayEnabled && isIntraday && effectiveShowVwap ? 1 : 0) +
    (intradayEnabled && isIntraday && effectiveShowOrb ? 1 : 0) +
    (effectiveShowNews ? 1 : 0) +
    (pluginOverlays && pluginOverlays.length > 0 && showPluginOverlays ? 1 : 0);

  return (
    <section
      ref={rootSectionRef}
      className="flex-1 min-h-0 min-w-0 flex flex-col bg-[var(--bg-canvas)] overflow-hidden relative"
      {...tickerDrop.bindings}
    >
      <TickerDropOverlay visible={tickerDrop.dragging} ticker={tickerDrop.hoverTicker} />
      {/* Compact Single-Row Header Bar */}
      <div className="h-9 shrink-0 bg-[var(--bg-surface)] border-b border-[var(--border-subtle)] px-2.5 flex items-center gap-2 relative z-30">
        {/* Ticker & Quote */}
        <div className="flex items-center gap-2 shrink-0">
          <div className="flex items-baseline gap-1.5 shrink-0">
            <span className="text-[13px] font-semibold tracking-tight text-[var(--text-primary)] shrink-0" data-testid="chart-ticker">
              {ticker}
            </span>
            {quote?.name && (
              <span className="text-[11px] text-[var(--text-muted)] hidden 2xl:inline truncate max-w-[140px]">
                {quote.name}
              </span>
            )}
            <span className="text-[12.5px] font-num font-semibold text-[var(--text-primary)] shrink-0" data-testid="chart-price">
              {formatPrice(quote?.last_price ?? activeCandle?.close)}
            </span>
            <span className={`text-[11px] font-num font-medium shrink-0 ${quoteColor}`}>
              {formatPercent(quote?.change_pct, true)}
            </span>
          </div>

          {!isTinyPane && regime && regime.ticker.toUpperCase() === ticker.toUpperCase() && (
            <span
              data-testid="chart-regime-badge"
              data-regime={regime.regime}
              title={regime.strategy_hint_ru}
              className={`h-5 px-1.5 rounded text-[10px] font-medium inline-flex items-center gap-1 shrink-0 whitespace-nowrap ${regimeBadgeTone(regime.regime)}`}
            >
              <span>{regime.label_ru}</span>
            </span>
          )}

          {loading && (
            <span
              data-testid="chart-lazy-loading"
              className="h-5 px-1.5 rounded bg-white/[0.05] text-[10px] font-medium text-[var(--text-secondary)] inline-flex items-center gap-1 shrink-0 whitespace-nowrap"
            >
              <Loader2 className="h-3 w-3 animate-spin shrink-0" strokeWidth={1.5} />
              <span>Загрузка…</span>
            </span>
          )}
        </div>

        {/* Center/Right Controls */}
        <div className="ml-auto flex items-center gap-1 min-w-0">
          {/* Flat Timeframe Buttons (compact select on tiny quad panes <= 620px) */}
          {isTinyPane ? (
            <select
              aria-label="Таймфрейм"
              data-testid="tf-compact-select"
              value={timeframe}
              onChange={(e) => onChangeTimeframe(e.target.value as Timeframe)}
              className="h-6 px-1.5 rounded-md bg-[var(--bg-elevated)] border border-[var(--border-subtle)] text-[10.5px] font-num font-medium text-[var(--text-primary)] cursor-pointer shrink-0"
            >
              {TIMEFRAMES.map((tf) => (
                <option key={tf} value={tf}>
                  {formatTfLabel(tf)}
                </option>
              ))}
            </select>
          ) : (
            <div
              className="flex items-center gap-0.5 shrink-0 mr-1"
              role="group"
              aria-label="Таймфрейм"
            >
              {TIMEFRAMES.map((tf) => {
                const active = timeframe === tf;
                return (
                  <button
                    key={tf}
                    type="button"
                    onClick={() => onChangeTimeframe(tf)}
                    data-testid={`tf-${tf}`}
                    aria-pressed={active}
                    className={`h-6 px-1.5 rounded-md text-[11px] font-medium font-num transition-colors cursor-pointer whitespace-nowrap ${
                      active
                        ? "bg-[var(--bg-elevated)] text-[var(--text-primary)]"
                        : "text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-white/[0.06]"
                    }`}
                  >
                    {formatTfLabel(tf)}
                  </button>
                );
              })}
            </div>
          )}

          {isDiffActive && (
            <span
              data-testid="chart-diff-badge"
              className="h-5 px-1.5 rounded bg-[var(--color-accent-tint)] text-[#93C5FD] text-[10px] font-medium hidden min-[1360px]:inline-flex items-center gap-1 shrink-0 whitespace-nowrap"
              title={
                isDiffLimit
                  ? "На графике показан лимитный черновик Order Diff"
                  : "На графике показаны уровни черновика Order Diff"
              }
            >
              <span className="h-1.5 w-1.5 rounded-full bg-[var(--color-accent)]" />
              {isDiffLimit ? "LIMIT" : "MARKET"}
            </span>
          )}

          {/* Ghost Action Buttons (collapsed into «Инструменты ▾» in narrow panes <= 560px) */}
          {isNarrowPane ? (
            <div className="relative shrink-0" ref={toolsOverflowRef}>
              <button
                type="button"
                data-testid="chart-tools-overflow-btn"
                aria-expanded={toolsOverflowOpen}
                aria-haspopup="menu"
                onClick={() => setToolsOverflowOpen((v) => !v)}
                className="h-6 px-2 rounded-md border border-transparent text-[11px] font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-white/[0.06] inline-flex items-center gap-1 whitespace-nowrap cursor-pointer"
              >
                <span>{isTinyPane ? "⋯" : "Инструменты ▾"}</span>
              </button>
              {toolsOverflowOpen && (
                <div
                  role="menu"
                  data-testid="chart-tools-overflow-menu"
                  className="absolute right-0 top-full mt-1 z-[85] w-[180px] rounded-lg border border-[var(--border-strong)] bg-[var(--bg-elevated)] p-1 shadow-2xl shadow-black/75 space-y-0.5 text-[11px]"
                >
                  <button
                    type="button"
                    role="menuitem"
                    data-testid="chart-risk-first-btn"
                    onClick={() => {
                      handleToggleRiskFirst();
                      setToolsOverflowOpen(false);
                    }}
                    className="w-full px-2 py-1.5 rounded text-left hover:bg-white/[0.06] text-[var(--text-primary)] cursor-pointer flex items-center justify-between"
                  >
                    <span>Risk-First</span>
                    {riskFirstOpen && <span className="text-[var(--color-accent)]">●</span>}
                  </button>
                  {onToggleReplay && showReplayButton && (
                    <button
                      type="button"
                      role="menuitem"
                      data-testid="chart-replay-btn"
                      onClick={() => {
                        onToggleReplay();
                        setToolsOverflowOpen(false);
                      }}
                      className="w-full px-2 py-1.5 rounded text-left hover:bg-white/[0.06] text-[var(--text-primary)] cursor-pointer"
                    >
                      Replay
                    </button>
                  )}
                  <button
                    type="button"
                    role="menuitem"
                    data-testid="chart-select-range-btn"
                    onClick={() => {
                      setPendingRangeAnchor(null);
                      setDragRect(null);
                      dragStateRef.current = null;
                      setDrawMode((prev) => (prev === "select_range" ? "none" : "select_range"));
                      setToolsOverflowOpen(false);
                    }}
                    className="w-full px-2 py-1.5 rounded text-left hover:bg-white/[0.06] text-[var(--text-primary)] cursor-pointer"
                  >
                    Зона
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    data-testid="chart-ruler-btn"
                    aria-pressed={rulerActive}
                    onClick={() => {
                      setRulerActive((v) => !v);
                      setRulerPoints([]);
                      setToolsOverflowOpen(false);
                    }}
                    className="w-full px-2 py-1.5 rounded text-left hover:bg-white/[0.06] text-[var(--text-primary)] cursor-pointer"
                  >
                    Линейка
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    data-testid="chart-tools-btn"
                    aria-expanded={chartToolsOpen}
                    onClick={() => {
                      setChartToolsOpen((v) => !v);
                      setToolsOverflowOpen(false);
                    }}
                    className="w-full px-2 py-1.5 rounded text-left hover:bg-white/[0.06] text-[var(--text-primary)] cursor-pointer"
                  >
                    Рисовалка
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    data-testid="chart-export-png"
                    onClick={() => {
                      handleDownloadPng();
                      setToolsOverflowOpen(false);
                    }}
                    className="w-full px-2 py-1.5 rounded text-left hover:bg-white/[0.06] text-[var(--text-primary)] cursor-pointer"
                  >
                    PNG
                  </button>
                </div>
              )}
            </div>
          ) : (
            <>
              <button
                type="button"
                data-testid="chart-risk-first-btn"
                aria-pressed={riskFirstOpen}
                onClick={handleToggleRiskFirst}
                title="Перетаскиваемые линии Entry / SL / TP с расчётом лотов и риска"
                className={`h-6 px-2 rounded-md border border-transparent text-[11px] font-medium transition-colors cursor-pointer inline-flex items-center gap-1 whitespace-nowrap ${
                  riskFirstOpen
                    ? "bg-[var(--bg-elevated)] text-[var(--text-primary)]"
                    : "text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-white/[0.06]"
                }`}
              >
                <Shield className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
                <span className="hidden min-[1280px]:inline">Risk-First</span>
              </button>

              {onToggleReplay && showReplayButton && (
                <button
                  type="button"
                  data-testid="chart-replay-btn"
                  aria-pressed={replayMode}
                  onClick={onToggleReplay}
                  title="Изолированный тренажёр Bar Replay (без записи в боевой журнал)"
                  className={`h-6 px-2 rounded-md border border-transparent text-[11px] font-medium transition-colors cursor-pointer inline-flex items-center gap-1 whitespace-nowrap ${
                    replayMode
                      ? "bg-[var(--color-warn-tint)] text-[#F59E0B]"
                      : "text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-white/[0.06]"
                  }`}
                >
                  <span>Replay</span>
                </button>
              )}

              <button
                type="button"
                data-testid="chart-select-range-btn"
                aria-pressed={drawMode === "select_range"}
                onClick={() => {
                  setPendingRangeAnchor(null);
                  setDragRect(null);
                  dragStateRef.current = null;
                  setDrawMode((prev) => {
                    const next = prev === "select_range" ? "none" : "select_range";
                    if (next === "select_range") {
                      setRulerActive(false);
                      setRulerPoints([]);
                      setActiveDrawingTool(null);
                      setDrawingPendingPoints([]);
                      setDrawingPreviewPoint(null);
                    }
                    return next;
                  });
                }}
                title="Выделить зону: Shift + мышь или 2 клика по свечам"
                className={`h-6 px-2 rounded-md border border-transparent text-[11px] font-medium transition-colors cursor-pointer inline-flex items-center gap-1 whitespace-nowrap ${
                  drawMode === "select_range"
                    ? "bg-[var(--bg-elevated)] text-[var(--text-primary)]"
                    : "text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-white/[0.06]"
                }`}
              >
                <Scissors className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
                <span className="sr-only">Выделить зону</span>
                <span aria-hidden="true">Зона</span>
              </button>

              <button type="button" data-testid="chart-ruler-btn" aria-pressed={rulerActive} onClick={() => { setRulerActive((v) => { const next = !v; if (next) { setDrawMode("none"); setActiveDrawingTool(null); setDrawingPendingPoints([]); setDrawingPreviewPoint(null); } return next; }); setRulerPoints([]); }} className={`h-6 rounded-md px-2 text-[11px] whitespace-nowrap cursor-pointer ${rulerActive ? "bg-[var(--bg-elevated)] text-[var(--text-primary)]" : "text-[var(--text-secondary)] hover:bg-white/[0.06]"}`}>Линейка</button>
              <button type="button" data-testid="chart-tools-btn" aria-expanded={chartToolsOpen} onClick={() => setChartToolsOpen((v) => !v)} className="h-6 rounded-md px-2 text-[11px] text-[var(--text-secondary)] hover:bg-white/[0.06] whitespace-nowrap cursor-pointer">Рисовалка</button>
              <button type="button" data-testid="chart-export-png" onClick={handleDownloadPng} className="h-6 rounded-md px-2 text-[11px] text-[var(--text-secondary)] hover:bg-white/[0.06] whitespace-nowrap cursor-pointer">PNG</button>
            </>
          )}

          {/* Layers Popover */}
          <div className="relative shrink-0" ref={layersRef}>
            <button
              type="button"
              data-testid="chart-layers-btn"
              aria-expanded={layersOpen}
              aria-haspopup="menu"
              onClick={() => setLayersOpen((v) => !v)}
              title="Слои индикаторов, уровни и снимок графика"
              className={`h-6 px-2 rounded-md border border-transparent text-[11px] font-medium transition-colors cursor-pointer inline-flex items-center gap-1 whitespace-nowrap ${
                layersOpen
                  ? "bg-[var(--bg-elevated)] text-[var(--text-primary)]"
                  : "text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-white/[0.06]"
              }`}
            >
              <Layers className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
              <span>Слои</span>
              <span className="px-1 rounded bg-white/[0.06] text-[10px] font-num text-[var(--text-secondary)] leading-tight">
                {activeLayersCount}
              </span>
            </button>

            {layersOpen && (
              <div
                data-testid="chart-layers-popover"
                role="menu"
                aria-label="Слои графика"
                className="absolute right-0 top-[calc(100%+8px)] z-50 w-[236px] rounded-2xl tc-glass p-2 shadow-2xl shadow-black/75 space-y-1"
              >
                <div className="px-2 py-1 text-[9.5px] uppercase tracking-wider text-[#71717A] font-semibold">
                  Индикаторы и слои
                </div>

                <button
                  type="button"
                  role="menuitemcheckbox"
                  aria-checked={showEma20}
                  aria-pressed={showEma20}
                  data-testid="toggle-ema20"
                  onClick={() => setShowEma20((v) => !v)}
                  className="w-full h-8 px-2 rounded-xl hover:bg-white/[0.06] flex items-center justify-between text-[11px] cursor-pointer"
                >
                  <span className="flex items-center gap-2 text-[#FAFAFA]">
                    <span className="h-2 w-2 rounded-full bg-[#3B82F6]" />
                    EMA 20
                  </span>
                  <span
                    className={`h-4 w-7 rounded-full p-0.5 transition-colors ${
                      showEma20 ? "bg-[#3B82F6]/80" : "bg-white/[0.1]"
                    }`}
                  >
                    <span
                      className={`block h-3 w-3 rounded-full bg-white transition-transform ${
                        showEma20 ? "translate-x-3" : "translate-x-0"
                      }`}
                    />
                  </span>
                </button>

                <button
                  type="button"
                  role="menuitemcheckbox"
                  aria-checked={showEma50}
                  aria-pressed={showEma50}
                  data-testid="toggle-ema50"
                  onClick={() => setShowEma50((v) => !v)}
                  className="w-full h-8 px-2 rounded-xl hover:bg-white/[0.06] flex items-center justify-between text-[11px] cursor-pointer"
                >
                  <span className="flex items-center gap-2 text-[#FAFAFA]">
                    <span className="h-2 w-2 rounded-full bg-amber-400" />
                    EMA 50
                  </span>
                  <span
                    className={`h-4 w-7 rounded-full p-0.5 transition-colors ${
                      showEma50 ? "bg-amber-500/80" : "bg-white/[0.1]"
                    }`}
                  >
                    <span
                      className={`block h-3 w-3 rounded-full bg-white transition-transform ${
                        showEma50 ? "translate-x-3" : "translate-x-0"
                      }`}
                    />
                  </span>
                </button>

                {intradayEnabled && (
                  <>
                    <button
                      type="button"
                      onClick={handleToggleVwap}
                      disabled={!isIntraday}
                      aria-pressed={isIntraday && effectiveShowVwap}
                      data-testid="toggle-vwap"
                      title={
                        isIntraday
                          ? "Показать/скрыть VWAP и ±1σ (клавиша V)"
                          : "Доступно на 1m / 5m / 15m"
                      }
                      className="w-full h-8 px-2 rounded-xl hover:bg-white/[0.06] flex items-center justify-between text-[11px] cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed"
                    >
                      <span className="flex items-center gap-2 text-[#FAFAFA]">
                        <span className="h-2 w-2 rounded-full bg-[#A1A1AA]" />
                        VWAP
                      </span>
                      <span
                        className={`h-4 w-7 rounded-full p-0.5 transition-colors ${
                          isIntraday && effectiveShowVwap ? "bg-[#FAFAFA]/40" : "bg-white/[0.1]"
                        }`}
                      >
                        <span
                          className={`block h-3 w-3 rounded-full bg-white transition-transform ${
                            isIntraday && effectiveShowVwap ? "translate-x-3" : "translate-x-0"
                          }`}
                        />
                      </span>
                    </button>

                    <button
                      type="button"
                      onClick={handleToggleOrb}
                      disabled={!isIntraday}
                      aria-pressed={isIntraday && effectiveShowOrb}
                      data-testid="toggle-orb"
                      title={
                        isIntraday
                          ? "Показать/скрыть уровни Opening Range (ORH/ORL)"
                          : "Доступно на 1m / 5m / 15m"
                      }
                      className="w-full h-8 px-2 rounded-xl hover:bg-white/[0.06] flex items-center justify-between text-[11px] cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed"
                    >
                      <span className="flex items-center gap-2 text-[#FAFAFA]">
                        <span className="h-2 w-2 rounded-full bg-emerald-400" />
                        ORB
                      </span>
                      <span
                        className={`h-4 w-7 rounded-full p-0.5 transition-colors ${
                          isIntraday && effectiveShowOrb ? "bg-emerald-500/80" : "bg-white/[0.1]"
                        }`}
                      >
                        <span
                          className={`block h-3 w-3 rounded-full bg-white transition-transform ${
                            isIntraday && effectiveShowOrb ? "translate-x-3" : "translate-x-0"
                          }`}
                        />
                      </span>
                    </button>
                  </>
                )}

                <button
                  type="button"
                  onClick={handleToggleNews}
                  aria-pressed={effectiveShowNews}
                  data-testid="toggle-news-markers"
                  title="Показать/скрыть маркеры новостей на графике"
                  className="w-full h-8 px-2 rounded-xl hover:bg-white/[0.06] flex items-center justify-between text-[11px] cursor-pointer"
                >
                  <span className="flex items-center gap-2 text-[#FAFAFA]">
                    <Newspaper className="h-3.5 w-3.5 text-amber-400 shrink-0" />
                    <span>Новости</span>
                    {newsMarkers.length > 0 && (
                      <span
                        data-testid="news-markers-count"
                        className="px-1.5 py-0.2 rounded-full bg-amber-500/18 text-amber-200 text-[9.5px] font-num leading-tight"
                      >
                        {newsMarkers.length}
                      </span>
                    )}
                  </span>
                  <span
                    className={`h-4 w-7 rounded-full p-0.5 transition-colors ${
                      effectiveShowNews ? "bg-amber-500/80" : "bg-white/[0.1]"
                    }`}
                  >
                    <span
                      className={`block h-3 w-3 rounded-full bg-white transition-transform ${
                        effectiveShowNews ? "translate-x-3" : "translate-x-0"
                      }`}
                    />
                  </span>
                </button>

                {pluginOverlays && pluginOverlays.length > 0 && onTogglePluginOverlays && (
                  <button
                    type="button"
                    onClick={onTogglePluginOverlays}
                    aria-pressed={showPluginOverlays}
                    data-testid="toggle-plugin-overlays"
                    title="Показать/скрыть слои Python SDK плагинов"
                    className="w-full h-8 px-2 rounded-xl hover:bg-white/[0.06] flex items-center justify-between text-[11px] cursor-pointer"
                  >
                    <span className="flex items-center gap-2 text-[#FAFAFA]">
                      <span className="h-2 w-2 rounded-full bg-violet-400" />
                      <span>SDK ({pluginOverlays.length})</span>
                    </span>
                    <span
                      className={`h-4 w-7 rounded-full p-0.5 transition-colors ${
                        showPluginOverlays ? "bg-violet-500/80" : "bg-white/[0.1]"
                      }`}
                    >
                      <span
                        className={`block h-3 w-3 rounded-full bg-white transition-transform ${
                          showPluginOverlays ? "translate-x-3" : "translate-x-0"
                        }`}
                      />
                    </span>
                  </button>
                )}

                <div className="my-1 border-t border-white/[0.07]" />

                <button
                  type="button"
                  data-testid="chart-add-level-btn"
                  aria-pressed={drawMode === "add_level"}
                  onClick={() => {
                    setPendingRangeAnchor(null);
                    setDragRect(null);
                    dragStateRef.current = null;
                    setDrawMode((prev) => (prev === "add_level" ? "none" : "add_level"));
                    setLayersOpen(false);
                  }}
                  title="Кликните на график, чтобы добавить горизонтальный уровень"
                  className="w-full h-8 px-2 rounded-xl hover:bg-white/[0.06] flex items-center gap-2 text-[11px] text-[#FAFAFA] cursor-pointer"
                >
                  <Minus className="h-3.5 w-3.5 text-emerald-400 shrink-0" />
                  <span>+ Уровень</span>
                </button>

                <button
                  type="button"
                  onClick={() => {
                    handleCaptureChart();
                    setLayersOpen(false);
                  }}
                  disabled={!onCaptureChart}
                  data-testid="chart-capture-btn"
                  title="Отправить снимок графика в AI Copilot"
                  className="w-full h-8 px-2 rounded-xl hover:bg-white/[0.06] flex items-center gap-2 text-[11px] text-[#FAFAFA] cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed"
                >
                  <Camera className="h-3.5 w-3.5 text-[#A1A1AA] shrink-0" strokeWidth={1.5} />
                  <span>Снимок в Copilot</span>
                </button>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Compact User Levels, Overlays, Live Bot Signals & Draw Mode Hint Strip */}
      {(userLevels.length > 0 ||
        drawMode !== "none" ||
        aiAnnotations.length > 0 ||
        (botSignals && botSignals.some((s) => s.ticker.toUpperCase() === ticker.toUpperCase())) ||
        (backtestTrades && backtestTrades.length > 0)) && (
        <div
          className="h-7 shrink-0 border-b border-white/[0.04] bg-white/[0.015] px-3 flex items-center gap-1.5 overflow-x-auto no-scrollbar"
          data-testid="chart-levels-strip"
        >
          {drawMode === "add_level" && (
            <span className="text-[10px] text-emerald-300 shrink-0 whitespace-nowrap">
              Кликните на цену для установки уровня…
            </span>
          )}
          {drawMode === "select_range" && (
            <span className="text-[10px] text-[#A1A1AA] shrink-0 whitespace-nowrap">
              {pendingRangeAnchor === null
                ? "Протяните мышью или кликните первый бар участка…"
                : "Кликните второй бар участка…"}
            </span>
          )}
          {userLevels.map((lvl) => (
            <span
              key={lvl.id}
              className={`h-4 px-1.5 rounded border text-[9.5px] font-num inline-flex items-center gap-1 shrink-0 whitespace-nowrap ${
                lvl.kind === "support"
                  ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                  : lvl.kind === "resistance"
                    ? "border-rose-500/40 bg-rose-500/10 text-rose-300"
                    : "border-violet-500/40 bg-violet-500/10 text-violet-300"
              }`}
            >
              <span>{formatPrice(lvl.price)}</span>
              {onChangeUserLevels && (
                <button
                  type="button"
                  onClick={() => onChangeUserLevels(userLevels.filter((l) => l.id !== lvl.id))}
                  aria-label={`Удалить уровень ${formatPrice(lvl.price)}`}
                  className="hover:text-white cursor-pointer"
                >
                  <X className="h-2.5 w-2.5" />
                </button>
              )}
            </span>
          ))}
          {(botSignals ?? [])
            .filter((s) => s.ticker.toUpperCase() === ticker.toUpperCase())
            .slice(0, 3)
            .map((sig) => {
              const isLong = sig.direction === "LONG";
              return (
                <button
                  key={sig.id}
                  type="button"
                  data-testid={`chart-bot-signal-${sig.id}`}
                  onClick={() => onAcceptBotSignal?.(sig)}
                  title={`${sig.reason}\nEntry: ${sig.entry_price} · SL: ${sig.stop_loss} · TP: ${sig.take_profit}${sig.regime_label_ru ? `\nРежим: ${sig.regime_label_ru}` : ""}${sig.ml_score ? `\nML: ${sig.ml_score}` : ""}\nНажмите, чтобы открыть DRAFT OrderDiff`}
                  className={`h-4 px-1.5 rounded border text-[9.5px] font-medium inline-flex items-center gap-1 shrink-0 whitespace-nowrap cursor-pointer transition-colors ${
                    isLong
                      ? "border-emerald-500/45 bg-emerald-500/12 text-emerald-200 hover:bg-emerald-500/22"
                      : "border-orange-500/45 bg-orange-500/12 text-orange-200 hover:bg-orange-500/22"
                  }`}
                >
                  <span>
                    {isLong ? "LONG" : "SHORT"} {sig.strategy_id} @ {formatPrice(sig.entry_price)}
                  </span>
                  {sig.regime_label_ru && (
                    <span className="text-[8.5px] opacity-80">· {sig.regime_label_ru}</span>
                  )}
                  {onAcceptBotSignal && (
                    <span className="underline decoration-dotted">OrderDiff</span>
                  )}
                </button>
              );
            })}
          {(aiAnnotations.length > 0 || (backtestTrades && backtestTrades.length > 0)) && (
            <div className="ml-auto flex items-center gap-1.5 shrink-0">
              {aiAnnotations.length > 0 && onClearAiAnnotations && (
                <button
                  type="button"
                  onClick={onClearAiAnnotations}
                  data-testid="chart-clear-annotations-btn"
                  className="h-4 px-1.5 rounded border border-amber-500/40 bg-amber-500/10 hover:bg-amber-500/20 text-amber-300 text-[9.5px] font-medium inline-flex items-center gap-1 cursor-pointer whitespace-nowrap"
                >
                  <span>Слои ИИ ({aiAnnotations.length}) · Скрыть</span>
                </button>
              )}
              {backtestTrades && backtestTrades.length > 0 && onClearBacktestTrades && (
                <button
                  type="button"
                  onClick={onClearBacktestTrades}
                  data-testid="chart-clear-backtest-btn"
                  className="h-4 px-1.5 rounded border border-emerald-500/40 bg-emerald-500/10 hover:bg-emerald-500/20 text-emerald-300 text-[9.5px] font-medium inline-flex items-center gap-1 cursor-pointer whitespace-nowrap"
                >
                  <span>Сделки бэктеста ({backtestTrades.length}) · Скрыть</span>
                </button>
              )}
            </div>
          )}
        </div>
      )}

      {/* Canvas area */}
      <div
        ref={canvasWrapRef}
        onWheel={() => setDrawingSyncVersion((v) => v + 1)}
        onPointerMove={(e) => {
          if (e.buttons === 1 && !activeDrawingTool && !zoneCaptureActive && !lineDragActive) {
            setDrawingSyncVersion((v) => v + 1);
          }
        }}
        className={`flex-1 min-h-0 relative overflow-hidden ${drawMode !== "none" || shiftHeld || activeDrawingTool !== null ? "cursor-crosshair" : ""}`}
      >
        <div ref={containerRef} className="w-full h-full" data-testid="candle-chart-canvas" />

        {/* Restrained Obsidian position pill (replaces loud green chart brick) */}
        {(positions ?? [])
          .filter((p) => p.ticker.toUpperCase() === ticker.toUpperCase() && p.quantity !== 0)
          .slice(0, 1)
          .map((pos) => {
            const isLong = pos.quantity > 0;
            const pnlSign = decimalSign(pos.unrealized_pnl);
            const pnlColor =
              pnlSign === 1
                ? "text-emerald-400"
                : pnlSign === -1
                  ? "text-red-400"
                  : "text-[#A1A1AA]";
            return (
              <div
                key={`pos-pill-${pos.ticker}`}
                data-testid="chart-position-pill"
                className={`pointer-events-none absolute ${isTinyPane ? "top-11" : "top-7"} left-2.5 z-[12] px-2 py-0.5 rounded-md bg-[#111113]/85 backdrop-blur-sm border border-white/[0.08] border-l-2 ${
                  isLong ? "border-l-[#22C55E]" : "border-l-[#EF4444]"
                } flex items-center gap-2 text-[10px] font-num tabular-nums shadow-md shadow-black/40`}
              >
                <span className="text-[#FAFAFA] font-medium">
                  {isLong ? "ЛОНГ" : "ШОРТ"} {Math.abs(pos.lots)} л.
                </span>
                <span className="text-[#71717A]">ср. {formatPrice(pos.avg_price)}</span>
                {pos.unrealized_pnl && (
                  <span className={`font-medium ${pnlColor}`}>
                    {formatSignedRub(pos.unrealized_pnl)}
                  </span>
                )}
              </div>
            );
          })}

        {onReplaceOrder && !replayMode && (activeOrders ?? []).some((order) => order.ticker.toUpperCase() === ticker.toUpperCase() && order.status === "ACTIVE") && (
          <div className="absolute right-[76px] top-2 z-20 flex flex-col gap-1" data-testid="chart-order-line-controls">
            {(activeOrders ?? []).filter((order) => order.ticker.toUpperCase() === ticker.toUpperCase() && order.status === "ACTIVE" && order.order_type === "LIMIT").map((order) => (
              <button key={order.id} type="button" data-testid={`chart-replace-order-${order.id}`} onClick={() => onReplaceOrder(order)} className="h-5 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)]/95 px-2 text-[10px] font-num tabular-nums text-[var(--text-secondary)] hover:text-[var(--text-primary)]" title={`Replace ${order.ticker} ${order.side.toUpperCase()} LIMIT`}>
                Replace · {formatPrice(order.limit_price)}
              </button>
            ))}
          </div>
        )}

        {brokerMode !== "tinvest_readonly" && !replayMode && (activeOrders ?? []).filter((order) => order.ticker.toUpperCase() === ticker.toUpperCase() && order.status === "ACTIVE" && order.order_type === "LIMIT").map((order) => {
          const price = lineDrag?.kind === "order" && lineDrag.id === order.id ? lineDrag.price : order.limit_price;
          const coordinate = candleSeriesRef.current?.priceToCoordinate(toChartNumber(price) ?? 0);
          if (coordinate === null || coordinate === undefined) return null;
          return <button key={`drag-${order.id}`} type="button" data-testid={`order-drag-${order.id}`} aria-label={`Перетащить заявку ${order.id}`} style={{ top: Math.max(0, Number(coordinate) - 8) }} className="absolute left-1/2 z-20 h-4 w-24 -translate-x-1/2 cursor-ns-resize rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)]/90 text-[9px] font-num tabular-nums" onPointerDown={(e) => startLineDrag("order", order.id, order.limit_price, e)} onPointerMove={(e) => moveLineDrag(order.limit_price, e)} onPointerUp={(e) => void finishLineDrag(e)} onPointerCancel={() => setLineDrag(null)}>{price.replace(".", ",")}</button>;
        })}
        {brokerMode !== "tinvest_readonly" && !replayMode && (conditionalOrders ?? []).filter((stop) => stop.ticker.toUpperCase() === ticker.toUpperCase() && stop.status === "ACTIVE" && stop.execution_venue === "BROKER_SERVER").map((stop) => {
          const price = lineDrag?.kind === "stop" && lineDrag.id === stop.id ? lineDrag.price : stop.trigger_price;
          const coordinate = candleSeriesRef.current?.priceToCoordinate(toChartNumber(price) ?? 0);
          if (coordinate === null || coordinate === undefined) return null;
          return <button key={`stop-drag-${stop.id}`} type="button" data-testid={`stop-drag-${stop.id}`} aria-label={`Перетащить стоп ${stop.id}`} style={{ top: Math.max(0, Number(coordinate) - 8) }} className="absolute left-[62%] z-20 h-4 w-24 -translate-x-1/2 cursor-ns-resize rounded border border-amber-500/35 bg-[var(--bg-surface)]/90 text-[9px] font-num tabular-nums text-amber-200" onPointerDown={(e) => startLineDrag("stop", stop.id, stop.trigger_price, e)} onPointerMove={(e) => moveLineDrag(stop.trigger_price, e)} onPointerUp={(e) => void finishLineDrag(e)} onPointerCancel={() => setLineDrag(null)}>SL/TP {price.replace(".", ",")}</button>;
        })}
        {persistedAnnotations.filter((item) => item.type === "horizontal_level" && !item.locked).map((item) => {
          const price = lineDrag?.kind === "annotation" && lineDrag.id === item.id ? lineDrag.price : item.price;
          const coordinate = candleSeriesRef.current?.priceToCoordinate(toChartNumber(price) ?? 0);
          if (coordinate === null || coordinate === undefined) return null;
          return <button key={`annotation-drag-${item.id}`} type="button" data-testid={`annotation-drag-${item.id}`} data-annotation-id={item.id} data-annotation-anchors={JSON.stringify(item)} aria-label={`Перетащить уровень ${item.id}`} style={{ top: Math.max(0, Number(coordinate) - 7) }} className="absolute left-2 z-20 h-4 w-5 cursor-ns-resize rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)]/90 text-[9px]" onPointerDown={(e) => startLineDrag("annotation", item.id, item.price, e)} onPointerMove={(e) => moveLineDrag(item.price, e)} onPointerUp={(e) => void finishLineDrag(e)} onPointerCancel={() => setLineDrag(null)}>↕</button>;
        })}

        <ChartDrawingOverlay
          annotations={persistedAnnotations}
          chart={chartRef.current}
          series={candleSeriesRef.current}
          candles={normalizedCandles}
          containerWidth={canvasWrapRef.current?.clientWidth || containerRef.current?.clientWidth || 640}
          containerHeight={canvasWrapRef.current?.clientHeight || containerRef.current?.clientHeight || 360}
          syncVersion={drawingSyncVersion}
          interactive={!rulerActive && !zoneCaptureActive && !lineDragActive}
          activeTool={activeDrawingTool}
          pendingPoints={drawingPendingPoints}
          previewPoint={drawingPreviewPoint}
          selectedId={selectedAnnotationId}
          onSelect={setSelectedAnnotationId}
          onPatch={async (id: string, patch: ChartAnnotationPatchPayload) => {
            const targetTicker = ticker;
            annotationPatchAbortRef.current?.abort();
            const controller = new AbortController();
            annotationPatchAbortRef.current = controller;
            try {
              const updated = await patchChartAnnotation(id, patch, controller.signal);
              if (!controller.signal.aborted && activeTickerRef.current === targetTicker) {
                setPersistedAnnotations((current) =>
                  current.map((item) => (item.id === updated.id ? updated : item)),
                );
              }
            } catch (err) {
              if (!controller.signal.aborted) {
                setDrawingError(err instanceof Error ? err.message : "Не удалось обновить фигуру");
              }
            }
          }}
          onDelete={async (id: string) => {
            try {
              await deleteChartAnnotation(id);
              setPersistedAnnotations((current) => current.filter((item) => item.id !== id));
              setSelectedAnnotationId((curr) => (curr === id ? null : curr));
            } catch (err) {
              setDrawingError(err instanceof Error ? err.message : "Не удалось удалить фигуру");
            }
          }}
          resolveAnchorFromClient={(clientX, clientY) => {
            const wrap = canvasWrapRef.current;
            const series = candleSeriesRef.current;
            if (!wrap || !series) return null;
            const rect = wrap.getBoundingClientRect();
            const relX = Math.max(0, Math.min(rect.width, clientX - rect.left));
            const relY = Math.max(0, Math.min(rect.height, clientY - rect.top));
            const snappedCandle = resolveCandleAtClientX(clientX);
            const rawPrice =
              typeof series.coordinateToPrice === "function"
                ? series.coordinateToPrice(relY)
                : null;
            const fallbackPrice = toChartNumber(quote?.last_price ?? normalizedCandles[normalizedCandles.length - 1]?.candle.close);
            const effPrice =
              rawPrice !== null && Number.isFinite(Number(rawPrice)) && Number(rawPrice) > 0
                ? Number(rawPrice)
                : fallbackPrice;
            if (effPrice === undefined || effPrice <= 0) return null;
            const snappedPrice = snapCanvasPriceToStep(effPrice, priceStepRef.current);
            const tsSec = snappedCandle
              ? Number(snappedCandle.time)
              : normalizedCandles[normalizedCandles.length - 1]
                ? Number(normalizedCandles[normalizedCandles.length - 1]!.time)
                : Math.floor(Date.now() / 1000);
            return {
              x: relX,
              y: relY,
              tsIso: new Date(tsSec * 1000).toISOString(),
              price: snappedPrice,
            };
          }}
        />

        {activeDrawingTool && (
          <>
            <div
              data-testid="chart-drawing-status"
              className="pointer-events-none absolute top-2 left-1/2 z-30 -translate-x-1/2 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)]/95 px-2.5 py-1 text-[10.5px] text-[var(--text-primary)] shadow"
            >
              {activeDrawingTool === "horizontal_level" && "Уровень: кликните цену · Esc — отмена"}
              {activeDrawingTool === "trendline" && `Тренд (${drawingPendingPoints.length + 1}/2) · Esc — отмена`}
              {activeDrawingTool === "parallel_channel" && `Канал (${drawingPendingPoints.length + 1}/3) · Esc — отмена`}
              {activeDrawingTool === "rectangle" && `Прямоугольник (${drawingPendingPoints.length + 1}/2) · Esc — отмена`}
              {activeDrawingTool === "fib_retracement" && `Фибоначчи (${drawingPendingPoints.length + 1}/2) · Esc — отмена`}
            </div>
            <div
              data-testid="chart-drawing-capture"
              role="presentation"
              className="absolute inset-0 z-[18] cursor-crosshair bg-transparent"
              onPointerMove={(e) => {
                const wrap = canvasWrapRef.current;
                if (!wrap) return;
                const rect = wrap.getBoundingClientRect();
                setDrawingPreviewPoint({
                  x: Math.max(0, Math.min(rect.width, e.clientX - rect.left)),
                  y: Math.max(0, Math.min(rect.height, e.clientY - rect.top)),
                });
              }}
              onClick={async (e) => {
                e.stopPropagation();
                const wrap = canvasWrapRef.current;
                const series = candleSeriesRef.current;
                if (!wrap || !series) return;
                const rect = wrap.getBoundingClientRect();
                const relX = Math.max(0, Math.min(rect.width, e.clientX - rect.left));
                const relY = Math.max(0, Math.min(rect.height, e.clientY - rect.top));
                const snappedCandle = resolveCandleAtClientX(e.clientX);
                const rawPrice =
                  typeof series.coordinateToPrice === "function"
                    ? series.coordinateToPrice(relY)
                    : null;
                const fallbackPrice = toChartNumber(quote?.last_price ?? normalizedCandles[normalizedCandles.length - 1]?.candle.close);
                const effPrice =
                  rawPrice !== null && Number.isFinite(Number(rawPrice)) && Number(rawPrice) > 0
                    ? Number(rawPrice)
                    : fallbackPrice;
                if (effPrice === undefined || effPrice <= 0) return;
                const snappedPrice = snapCanvasPriceToStep(effPrice, priceStepRef.current);
                const tsSec = snappedCandle
                  ? Number(snappedCandle.time)
                  : normalizedCandles[normalizedCandles.length - 1]
                    ? Number(normalizedCandles[normalizedCandles.length - 1]!.time)
                    : Math.floor(Date.now() / 1000);
                const anchor: DrawingAnchorPoint = {
                  x: relX,
                  y: relY,
                  tsIso: new Date(tsSec * 1000).toISOString(),
                  price: snappedPrice,
                };
                const required =
                  activeDrawingTool === "horizontal_level"
                    ? 1
                    : activeDrawingTool === "parallel_channel"
                      ? 3
                      : 2;
                const nextPoints = [...drawingPendingPoints, anchor];
                if (nextPoints.length < required) {
                  setDrawingPendingPoints(nextPoints);
                  return;
                }
                const tool = activeDrawingTool;
                setActiveDrawingTool(null);
                setDrawingPendingPoints([]);
                setDrawingPreviewPoint(null);
                setDrawingError(null);
                try {
                  const p1 = nextPoints[0]!;
                  const p2 = nextPoints[1] ?? null;
                  const p3 = nextPoints[2] ?? null;
                  const created = await createChartAnnotation({
                    ticker,
                    timeframe,
                    type: tool,
                    price: p1.price,
                    price_end: tool === "horizontal_level" ? null : (p2?.price ?? null),
                    price_channel: tool === "parallel_channel" ? (p3?.price ?? null) : null,
                    ts_start: tool === "horizontal_level" ? null : p1.tsIso,
                    ts_end: tool === "horizontal_level" ? null : (p2?.tsIso ?? null),
                    ts_channel: tool === "parallel_channel" ? (p3?.tsIso ?? null) : null,
                    label: null,
                    style: "solid",
                    color: "accent",
                    locked: false,
                  });
                  setPersistedAnnotations((curr) => [...curr, created]);
                  setSelectedAnnotationId(created.id);
                } catch (err) {
                  setDrawingError(err instanceof Error ? err.message : "Не удалось сохранить фигуру");
                }
              }}
            />
          </>
        )}

        {drawingError && (
          <div
            data-testid="chart-drawing-error"
            className="absolute bottom-2 right-2 z-30 rounded border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-2 py-1 text-[10px] text-[var(--color-down)]"
          >
            {drawingError}
          </div>
        )}

        {(chartToolsOpen || chartAnalytics.indicators || chartAnalytics.vpvr || chartAnalytics.compare) && (
          <Suspense fallback={null}>
            <ChartToolsLayer
              ticker={ticker}
              timeframe={timeframe}
              controlsOpen={chartToolsOpen}
              annotations={persistedAnnotations}
              activeDrawingTool={activeDrawingTool}
              onSelectDrawingTool={(tool) => {
                setActiveDrawingTool(tool);
                setDrawingPendingPoints([]);
                setDrawingPreviewPoint(null);
                setDrawingError(null);
                if (tool !== null) {
                  setRulerActive(false);
                  setRulerPoints([]);
                  setDrawMode("none");
                  setChartToolsOpen(false);
                }
              }}
              onClose={() => setChartToolsOpen(false)}
              onAnnotations={setPersistedAnnotations}
              onAnalytics={setChartAnalytics}
            />
          </Suspense>
        )}
        {presetMissing.length > 0 && <div data-testid="preset-missing-series" className="absolute bottom-8 left-2 z-20 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 py-1 text-[10px] text-[var(--text-muted)]">Нет серверных данных: {presetMissing.join(", ")}</div>}
        {rulerActive && <button type="button" data-testid="chart-ruler-overlay" className="absolute inset-0 z-10 cursor-crosshair bg-transparent" onClick={() => { const indexed = normalizedCandles[rulerPoints.length === 0 ? 0 : normalizedCandles.length - 1]; if (!indexed) return; const next = [...rulerPoints, { time: Number(indexed.time) * 1000, price: indexed.candle.close }].slice(-2); setRulerPoints(next); }} aria-label="Поставить точку линейки" />}
        {rulerResult && <div data-testid="chart-ruler-result" className="absolute left-2 top-2 z-30 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 py-1 text-[10px] font-num tabular-nums">2 точки · {new Intl.DateTimeFormat("ru-RU").format(new Date(rulerResult.start.time))} — {new Intl.DateTimeFormat("ru-RU").format(new Date(rulerResult.end.time))} · {formatPrice(rulerResult.start.price)} → {formatPrice(rulerResult.end.price)}</div>}

        {/* Draggable Risk-First Entry / SL / TP handles */}
        {riskFirstOpen && riskPrices && (
          <>
            {(
              [
                ["entry", "ENTRY", riskPrices.entry, riskHandleCoords.entry, "border-blue-400/60 bg-[#18181B]/90 text-[#FAFAFA]"],
                ["sl", "SL", riskPrices.sl, riskHandleCoords.sl, "border-red-400/60 bg-[#18181B]/90 text-red-300"],
                ["tp", "TP", riskPrices.tp, riskHandleCoords.tp, "border-emerald-400/60 bg-[#18181B]/90 text-emerald-300"],
              ] as Array<[RiskDragKey, string, string, number | null, string]>
            ).map(([key, label, priceVal, coordY, cls], idx) => {
              if (!priceVal) return null;
              const topPx = coordY !== null ? coordY : 80 + idx * 52;
              return (
                <div
                  key={key}
                  data-testid={`risk-handle-${key}`}
                  data-price={priceVal}
                  style={{ top: `${Math.max(12, Math.round(topPx) - 10)}px` }}
                  onPointerDown={(e) => handleRiskHandlePointerDown(key, e)}
                  title="Потяните вверх/вниз для привязки к шагу цены"
                  className={`absolute left-3 z-30 h-5 px-2 rounded-full border text-[9.5px] font-num font-semibold flex items-center gap-1 cursor-ns-resize select-none shadow-md shadow-black/50 backdrop-blur-sm ${cls}`}
                >
                  <span>{label}</span>
                  <span>{formatPrice(priceVal)}</span>
                </div>
              );
            })}

            {/* Compact floating Risk-First sizing badge */}
            <div
              data-testid="risk-first-badge"
              className="absolute bottom-8 right-[76px] z-30 rounded-lg tc-glass border-white/[0.12] px-2.5 py-1.5 text-[10px] shadow-xl shadow-black/60 flex flex-wrap items-center gap-2 max-w-[calc(100%-96px)]"
            >
              <button
                type="button"
                data-testid="risk-side-toggle"
                onClick={() => setRiskSide((s) => (s === "buy" ? "sell" : "buy"))}
                className={`h-5 px-1.5 rounded font-semibold cursor-pointer ${
                  riskSide === "buy"
                    ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40"
                    : "bg-rose-500/20 text-rose-300 border border-rose-500/40"
                }`}
              >
                {riskSide === "buy" ? "ЛОНГ" : "ШОРТ"}
              </button>
              <label className="inline-flex items-center gap-1 text-[#A1A1AA]">
                <span>Риск ₽</span>
                <input
                  type="text"
                  inputMode="decimal"
                  data-testid="risk-budget-input"
                  value={riskBudgetRub}
                  onChange={(e) => setRiskBudgetRub(e.target.value)}
                  className="w-16 h-5 px-1 rounded bg-[#111113] border border-white/[0.1] font-num text-[#FAFAFA] text-right"
                />
              </label>
              {riskBusy ? (
                <Loader2 className="h-3 w-3 animate-spin text-[#A1A1AA]" />
              ) : riskPreview ? (
                <span className="font-num text-[#FAFAFA] inline-flex items-center gap-2">
                  <span>
                    <strong className="text-[#FAFAFA]">{riskPreview.lots}</strong> лот.
                  </span>
                  <span>
                    R:R{" "}
                    <strong className="text-emerald-400">
                      {riskPreview.rr_ratio ? formatPrice(riskPreview.rr_ratio, 2) : "—"}
                    </strong>
                  </span>
                  <span>
                    Heat{" "}
                    <strong
                      className={
                        riskPreview.verdict === "BLOCK"
                          ? "text-red-400"
                          : riskPreview.verdict === "WARN"
                            ? "text-amber-300"
                            : "text-[#A1A1AA]"
                      }
                    >
                      {formatPercent(riskPreview.portfolio_heat_pct, false, 2)}
                    </strong>
                  </span>
                </span>
              ) : null}
              {riskError && <span className="text-rose-300">{riskError}</span>}
              {riskPreview && riskPreview.warnings.length > 0 && (
                <span
                  data-testid="risk-first-warnings"
                  title={riskPreview.warnings.join("\n")}
                  className="px-1.5 py-px rounded bg-amber-500/15 border border-amber-500/35 text-amber-300 text-[9.5px]"
                >
                  {riskPreview.warnings.length} пред.
                </span>
              )}
              {onQuickAlert && riskPrices.entry && (
                <button
                  type="button"
                  data-testid="risk-quick-alert-btn"
                  onClick={() => onQuickAlert(ticker, riskPrices.entry)}
                  title="Создать ценовой алерт по цене входа"
                  className="h-5 px-1.5 rounded border border-white/[0.12] bg-white/[0.04] hover:bg-white/[0.08] text-[#E4E4E7] inline-flex items-center gap-1 cursor-pointer"
                >
                  <Bell className="h-2.5 w-2.5 text-amber-300" />
                </button>
              )}
              <button
                type="button"
                data-testid="risk-first-create-diff-btn"
                disabled={!riskPreview || riskPreview.lots <= 0 || riskCreatingDiff || brokerMode === "tinvest_readonly"}
                onClick={() => void handleCreateRiskOrderDiff()}
                className="h-5 px-2 rounded bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] font-semibold cursor-pointer disabled:opacity-45"
              >
                {riskCreatingDiff ? "…" : "В DRAFT"}
              </button>
              <button
                type="button"
                aria-label="Закрыть Risk-First"
                onClick={() => setRiskFirstOpen(false)}
                className="h-5 w-5 rounded hover:bg-white/[0.08] flex items-center justify-center text-[#A1A1AA] cursor-pointer"
              >
                <X className="h-3 w-3" />
              </button>
            </div>
          </>
        )}

        {/* Transparent pointer overlay capturing drag & 2-click without chart panning */}
        {zoneCaptureActive && (
          <div
            data-testid="zone-pointer-overlay"
            className="absolute inset-0 z-20 cursor-crosshair touch-none"
            onPointerDown={handleOverlayPointerDown}
            onPointerMove={handleOverlayPointerMove}
            onPointerUp={handleOverlayPointerUp}
            onPointerCancel={handleOverlayPointerCancel}
          />
        )}

        {/* Live Shift+drag / 2-click selection rectangle */}
        {dragRect && (
          <div
            data-testid="zone-drag-rect"
            className="absolute inset-y-0 z-[5] pointer-events-none bg-white/[0.06] border-x border-white/[0.22]"
            style={{ left: dragRect.left, width: dragRect.width }}
          />
        )}

        {/* Persisted translucent teal selection overlay */}
        {selection && overlayRect && !dragRect && (
          <div
            data-testid="zone-overlay-rect"
            className="absolute inset-y-0 z-[5] pointer-events-none bg-white/[0.04] border-x border-white/[0.16]"
            style={{ left: overlayRect.left, width: overlayRect.width }}
          />
        )}

        {/* Interactive positioned news marker pills along bottom axis edge */}
        {effectiveShowNews && positionedNewsMarkers.length > 0 && (
          <div
            className="pointer-events-none absolute inset-x-0 bottom-[28px] h-6 z-[15]"
            data-testid="news-markers-strip"
          >
            {positionedNewsMarkers.map(({ marker }) => {
              const coord = markerCoords.find((c) => c.id === marker.id);
              if (!coord) {
                return null;
              }
              const isSelected = activeNewsPopup?.id === marker.id;
              return (
                <button
                  key={marker.id}
                  type="button"
                  data-testid="news-marker-pill"
                  data-news-id={marker.id}
                  data-shock-level={marker.shock_level}
                  data-sentiment={marker.sentiment}
                  title={`${marker.title} (${marker.primary_source})`}
                  aria-label={`Новость: ${marker.title}`}
                  onClick={() =>
                    setActiveNewsPopup((prev) =>
                      prev?.id === marker.id
                        ? null
                        : {
                            id: marker.id,
                            ts: marker.ts,
                            title: marker.title,
                            category: marker.category,
                            sentiment: marker.sentiment,
                            impact_score: marker.impact_score,
                            shock_level: marker.shock_level,
                            repost_count: marker.repost_count,
                            primary_source: marker.primary_source,
                            tickers: marker.tickers,
                            url: marker.url,
                            ret_5m_pct: marker.ret_5m_pct,
                            ret_15m_pct: marker.ret_15m_pct,
                          },
                    )
                  }
                  style={{ left: `${coord.left}px` }}
                  className={`pointer-events-auto absolute top-0.5 -translate-x-1/2 h-5 min-w-[20px] px-1 rounded-full border text-[9px] font-medium flex items-center justify-center shadow-sm shadow-black/40 transition-colors cursor-pointer ${newsMarkerClasses(marker)} ${
                    isSelected ? "ring-1 ring-white/50 text-[#FAFAFA]" : ""
                  }`}
                >
                  {coord.hasHigh || marker.shock_level === "HIGH" ? "!" : "Н"}
                  {coord.count > 1 ? (
                    <span className="ml-0.5 text-[8px] font-num leading-none opacity-95">
                      {coord.count}
                    </span>
                  ) : marker.repost_count > 1 ? (
                    <span className="ml-0.5 text-[8px] font-num leading-none opacity-90">
                      {marker.repost_count}
                    </span>
                  ) : null}
                </button>
              );
            })}
          </div>
        )}

        {/* News marker click popover */}
        {activeNewsPopup && (
          <div
            data-testid="news-marker-popover"
            role="dialog"
            aria-label="Детали новости"
            className="absolute bottom-14 right-3 z-40 w-[min(340px,calc(100%-24px))] rounded-2xl tc-glass p-3 shadow-2xl shadow-black/70 space-y-2 text-[11px]"
          >
            <div className="flex items-start justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1 min-w-0">
                <span
                  className={`px-1.5 py-0.5 rounded border text-[9px] font-semibold font-mono ${
                    activeNewsPopup.shock_level === "HIGH"
                      ? "border-amber-500/30 bg-amber-500/12 text-amber-300"
                      : activeNewsPopup.shock_level === "MEDIUM"
                        ? "border-blue-500/30 bg-blue-500/12 text-blue-300"
                        : "border-white/[0.08] bg-white/[0.05] text-[#A1A1AA]"
                  }`}
                >
                  {activeNewsPopup.shock_level} · {activeNewsPopup.impact_score}/100
                </span>
                <span
                  className={`px-1.5 py-0.5 rounded border text-[9px] font-medium ${
                    activeNewsPopup.sentiment === "POSITIVE"
                      ? "border-emerald-500/30 bg-emerald-500/12 text-emerald-300"
                      : activeNewsPopup.sentiment === "NEGATIVE"
                        ? "border-red-500/30 bg-red-500/12 text-red-300"
                        : "border-white/[0.08] bg-white/[0.05] text-[#A1A1AA]"
                  }`}
                >
                  {NEWS_SENTIMENT_LABELS_RU[activeNewsPopup.sentiment] ?? activeNewsPopup.sentiment}
                </span>
                <span className="px-1.5 py-0.5 rounded border border-white/[0.08] bg-white/[0.05] text-[9px] text-[#A1A1AA]">
                  {NEWS_CATEGORY_LABELS_RU[activeNewsPopup.category] ?? activeNewsPopup.category}
                </span>
                {activeNewsPopup.repost_count > 1 && (
                  <span
                    data-testid="news-popover-repost-count"
                    className="px-1.5 py-0.5 rounded border border-violet-500/40 bg-violet-500/15 text-[9px] font-num font-semibold text-violet-200"
                  >
                    ×{activeNewsPopup.repost_count}
                  </span>
                )}
              </div>
              <button
                type="button"
                onClick={() => setActiveNewsPopup(null)}
                aria-label="Закрыть новость"
                className="h-5 w-5 shrink-0 rounded hover:bg-[#222226] flex items-center justify-center text-[#A1A1AA] hover:text-white cursor-pointer"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>

            <div className="text-[11.5px] font-medium text-[#FAFAFA] leading-snug break-words">
              {activeNewsPopup.title}
            </div>

            <div className="flex flex-wrap items-center justify-between gap-1.5 text-[10px] text-[#A1A1AA]">
              <span className="font-num">{formatMskDateTime(activeNewsPopup.ts)}</span>
              <span className="truncate max-w-[160px]" title={activeNewsPopup.primary_source}>
                {activeNewsPopup.primary_source}
              </span>
            </div>

            {(activeNewsPopup.ret_5m_pct != null || activeNewsPopup.ret_15m_pct != null) && (
              <div className="flex items-center gap-2 rounded border border-white/[0.08] bg-[#111113] px-2 py-1 text-[10px] font-num">
                <span className="text-[#71717A] font-sans">Реакция:</span>
                <span>
                  5м:{" "}
                  <span
                    className={
                      decimalSign(activeNewsPopup.ret_5m_pct) === 1
                        ? "text-emerald-300"
                        : decimalSign(activeNewsPopup.ret_5m_pct) === -1
                          ? "text-rose-300"
                          : "text-[#E4E4E7]"
                    }
                  >
                    {formatPercent(activeNewsPopup.ret_5m_pct, true, 2)}
                  </span>
                </span>
                <span>
                  15м:{" "}
                  <span
                    className={
                      decimalSign(activeNewsPopup.ret_15m_pct) === 1
                        ? "text-emerald-300"
                        : decimalSign(activeNewsPopup.ret_15m_pct) === -1
                          ? "text-rose-300"
                          : "text-[#E4E4E7]"
                    }
                  >
                    {formatPercent(activeNewsPopup.ret_15m_pct, true, 2)}
                  </span>
                </span>
              </div>
            )}

            <div className="flex items-center justify-between gap-1.5 pt-0.5">
              {onAskCopilotNews && (
                <button
                  type="button"
                  data-testid="news-popover-ask-copilot"
                  onClick={() => {
                    onAskCopilotNews({
                      id: activeNewsPopup.id,
                      title: activeNewsPopup.title,
                      primary_source: activeNewsPopup.primary_source,
                      ts: activeNewsPopup.ts,
                      category: activeNewsPopup.category,
                      sentiment: activeNewsPopup.sentiment,
                      impact_score: activeNewsPopup.impact_score,
                      shock_level: activeNewsPopup.shock_level,
                      tickers: activeNewsPopup.tickers,
                    });
                    setActiveNewsPopup(null);
                  }}
                  className="flex-1 h-6 px-2 rounded-md bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[10px] font-semibold inline-flex items-center justify-center gap-1 cursor-pointer transition-colors whitespace-nowrap"
                >
                  <Sparkles className="h-3 w-3 shrink-0" />
                  <span>Разобрать новость в Copilot</span>
                </button>
              )}
              {isSafeHttpUrl(activeNewsPopup.url) && (
                <a
                  href={activeNewsPopup.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  data-testid="news-popover-link"
                  title="Открыть источник"
                  className="h-6 px-2 rounded-md border border-white/[0.08] bg-[#18181B] hover:bg-[#222226] text-[#A1A1AA] hover:text-[#FAFAFA] text-[10px] inline-flex items-center gap-1 shrink-0 transition-colors"
                >
                  <ExternalLink className="h-3 w-3" />
                  <span>Источник</span>
                </a>
              )}
            </div>
          </div>
        )}

        {/* Floating mini-panel over selected zone (z-30 stays above pointer overlay) */}
        {selection && (
          <div
            data-testid="zone-floating-bar"
            style={
              overlayRect
                ? {
                    left: Math.max(
                      8,
                      Math.min(
                        Math.max(8, overlayRect.containerWidth - 420),
                        overlayRect.left + overlayRect.width / 2 - 200,
                      ),
                    ),
                    top: 34,
                  }
                : undefined
            }
            className={`absolute z-30 flex flex-wrap items-center gap-1.5 max-w-[calc(100%-16px)] rounded-lg tc-glass border-white/[0.14] px-2.5 py-1.5 shadow-xl shadow-black/55 ${
              overlayRect ? "" : "bottom-8 left-1/2 -translate-x-1/2"
            }`}
          >
            <span className="text-[10px] font-num text-[#E4E4E7] whitespace-nowrap px-0.5">
              {formatBarsLabelRu(selection.bars_count)}
              {selection.change_pct !== null && selection.change_pct !== undefined
                ? ` · ${formatPercent(selection.change_pct, true, 1)}`
                : ""}
            </span>
            {zoneAnalysis?.related_news && zoneAnalysis.related_news.length > 0 && (
              <button
                type="button"
                data-testid="zone-related-news-chip"
                onClick={() => {
                  const first = zoneAnalysis.related_news?.[0];
                  if (first) {
                    setActiveNewsPopup(newsItemToPopupData(first));
                  }
                }}
                title={zoneAnalysis.related_news[0]?.title}
                className="h-5 px-2 rounded bg-amber-500/15 hover:bg-amber-500/25 border border-amber-400/50 text-[10px] font-medium text-amber-200 inline-flex items-center gap-1 cursor-pointer whitespace-nowrap transition-colors"
              >
                <Newspaper className="h-2.5 w-2.5 shrink-0" />
                <span>{formatNewsCountRu(zoneAnalysis.related_news.length)}</span>
              </button>
            )}
            {onAnalyzeSelection && (
              <button
                type="button"
                data-testid="zone-ask-ai-btn"
                onClick={() => onAnalyzeSelection(selection)}
                className="h-5 px-2 rounded bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[10px] font-semibold text-[#09090B] inline-flex items-center gap-1 cursor-pointer whitespace-nowrap transition-colors"
              >
                <Sparkles className="h-2.5 w-2.5 shrink-0" />
                <span>Спросить ИИ: что происходит?</span>
              </button>
            )}
            {onAnalyzeZoneLevels && (
              <button
                type="button"
                data-testid="zone-poc-btn"
                disabled={zoneLevelsBusy}
                onClick={() => void onAnalyzeZoneLevels(selection)}
                className="h-5 px-2 rounded bg-amber-500/12 hover:bg-amber-500/22 border border-amber-500/40 text-[10px] font-medium text-amber-200 inline-flex items-center gap-1 cursor-pointer whitespace-nowrap transition-colors disabled:opacity-50"
              >
                {zoneLevelsBusy && <Loader2 className="h-2.5 w-2.5 animate-spin shrink-0" />}
                <span>Уровни и POC</span>
              </button>
            )}
            {onChangeSelection && (
              <button
                type="button"
                onClick={() => onChangeSelection(null)}
                aria-label="Снять выделение"
                className="h-5 w-5 rounded hover:bg-[#222226] flex items-center justify-center text-[#A1A1AA] hover:text-white cursor-pointer"
              >
                <X className="h-3 w-3" />
              </button>
            )}
          </div>
        )}

        {/* Muted Obsidian OHLCV + EMA readout */}
        <div
          className="absolute top-2 left-2.5 z-10 pointer-events-none flex flex-wrap items-center gap-x-2 gap-y-0.5 px-2 py-0.5 rounded bg-[#09090B]/70 text-[10px] font-num text-[var(--text-muted)] max-w-[calc(100%-86px)]"
          data-testid="ohlcv-readout"
        >
          {activeCandle ? (
            <>
              <span className="text-[var(--text-muted)]">{formatDateShort(activeCandle.ts)}</span>
              <span>
                O <span className="text-[var(--text-secondary)]">{formatPrice(activeCandle.open)}</span>
              </span>
              <span>
                H <span className="text-[#22C55E]">{formatPrice(activeCandle.high)}</span>
              </span>
              <span>
                L <span className="text-[#EF4444]">{formatPrice(activeCandle.low)}</span>
              </span>
              <span>
                C <span className="text-[var(--text-primary)]">{formatPrice(activeCandle.close)}</span>
              </span>
              <span>
                V <span className="text-[var(--text-secondary)]">{formatVolume(activeCandle.volume)}</span>
              </span>
              {showEma20 && activeCandle.ema20 && (
                <span className="text-[var(--text-secondary)]">
                  E20 {formatPrice(activeCandle.ema20, 2)}
                </span>
              )}
              {showEma50 && activeCandle.ema50 && (
                <span className="text-[#F59E0B]/80">
                  E50 {formatPrice(activeCandle.ema50, 2)}
                </span>
              )}
              {isIntraday && effectiveShowVwap && overlays?.vwap && (
                <span className="text-[var(--text-secondary)]">
                  VWAP {formatPrice(overlays.vwap, 2)}
                </span>
              )}
              {isIntraday && effectiveShowOrb && overlays?.orh && (
                <span className="text-[#22C55E]/80">
                  ORH {formatPrice(overlays.orh, 2)}
                </span>
              )}
              {isIntraday && effectiveShowOrb && overlays?.orl && (
                <span className="text-[#EF4444]/80">
                  ORL {formatPrice(overlays.orl, 2)}
                </span>
              )}
            </>
          ) : (
            <span className="text-[var(--text-muted)]">OHLCV —</span>
          )}
        </div>

        {loading && normalizedCandles.length === 0 && (
          <div className="absolute inset-0 flex items-center justify-center bg-[#09090B]/80 text-[12px] text-[var(--text-secondary)] gap-2">
            <Loader2 className="h-4 w-4 animate-spin text-[var(--text-secondary)]" strokeWidth={1.5} />
            <span>Загрузка свечей {ticker} ({timeframe.toUpperCase()})…</span>
          </div>
        )}

        {error && (
          <div className="absolute top-3 left-3 px-2.5 py-1.5 rounded border border-red-500/40 bg-red-500/15 text-[11px] text-red-200">
            {error}
          </div>
        )}

        {!loading && !error && normalizedCandles.length === 0 && (
          <div className="absolute inset-0 flex items-center justify-center text-[12px] text-[#71717A] pointer-events-none">
            Нет локальных свечей для {ticker} ({timeframe.toUpperCase()}). Запустите seed_moex.
          </div>
        )}
      </div>

      {/* Slim Bottom Zoom & Intraday Status Bar */}
      <div className="h-6 shrink-0 border-t border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 flex items-center justify-between gap-2 overflow-hidden">
        <div className="flex items-center gap-0.5 shrink-0" role="group" aria-label="Масштаб графика">
          {ZOOM_PRESETS.map((preset) => {
            const active = activeZoomPreset === preset.id;
            return (
              <button
                key={preset.id}
                type="button"
                data-testid={`zoom-${preset.id}`}
                aria-pressed={active}
                title={preset.title}
                onClick={() => handleApplyZoomPreset(preset.id)}
                className={`h-[18px] px-1.5 rounded text-[10px] font-medium transition-colors cursor-pointer whitespace-nowrap ${
                  active
                    ? "bg-[var(--bg-elevated)] text-[var(--text-primary)]"
                    : "text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-white/[0.05]"
                }`}
              >
                {preset.label}
              </button>
            );
          })}
          {isIntraday && overlays?.rvol && (
            <>
              <div className="h-3 w-px bg-[var(--border-subtle)] mx-1 shrink-0" />
              <span
                data-testid="rvol-badge"
                title="Относительный объём к среднему за ту же минуту сессии"
                className="h-[16px] px-1.5 rounded bg-white/[0.05] text-[var(--text-secondary)] text-[9.5px] font-num font-medium inline-flex items-center shrink-0 whitespace-nowrap"
              >
                RVOL {formatRvol(overlays.rvol)}
              </span>
            </>
          )}
        </div>

        <span className="text-[10px] text-[var(--text-muted)] truncate hidden sm:inline">
          Shift + мышь — выделить зону · 2 клика в режиме ножниц
        </span>
      </div>
    </section>
  );
}
