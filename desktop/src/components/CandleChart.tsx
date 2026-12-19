import { useEffect, useMemo, useRef, useState } from "react";
import { Camera, Crosshair, Minus, Sparkles, X } from "lucide-react";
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
import {
  decimalSign,
  formatDateShort,
  formatPercent,
  formatPrice,
  formatVolume,
  toChartNumber,
} from "../lib/format";
import type {
  AttachmentMeta,
  BacktestTrade,
  Candle,
  ChartAnnotation,
  ChartSelection,
  IntradayOverlaysResponse,
  OrderDiffView,
  Quote,
  Timeframe,
  UserChartLevel,
} from "../types/api";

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
  aiAnnotations?: ChartAnnotation[];
  backtestTrades?: BacktestTrade[] | null;
  onChangeUserLevels?: (levels: UserChartLevel[]) => void;
  onChangeSelection?: (selection: ChartSelection | null) => void;
  onAnalyzeSelection?: (selection: ChartSelection) => void;
  onClearAiAnnotations?: () => void;
  onClearBacktestTrades?: () => void;
  overlays?: IntradayOverlaysResponse | null;
  showVwap?: boolean;
  onToggleVwap?: () => void;
  showOrb?: boolean;
  onToggleOrb?: () => void;
}

const TIMEFRAMES: Timeframe[] = ["1m", "5m", "15m", "1h", "1d"];

function isIntradayTimeframe(tf: Timeframe): boolean {
  return tf === "1m" || tf === "5m" || tf === "15m";
}

function formatTfLabel(tf: Timeframe): string {
  return tf === "1h" || tf === "1d" ? tf.toUpperCase() : tf;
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

function findClosestCandleIndex(indexed: IndexedCandle[], targetDate: string): number {
  if (indexed.length === 0) {
    return -1;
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

interface IndexedCandle {
  time: UTCTimestamp;
  candle: Candle;
}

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
  onClearAiAnnotations,
  onClearBacktestTrades,
  overlays = null,
  showVwap,
  onToggleVwap,
  showOrb,
  onToggleOrb,
}: CandleChartProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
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

  const [showEma20, setShowEma20] = useState(true);
  const [showEma50, setShowEma50] = useState(true);
  const [internalShowVwap, setInternalShowVwap] = useState(true);
  const [internalShowOrb, setInternalShowOrb] = useState(true);
  const [hoveredCandle, setHoveredCandle] = useState<Candle | null>(null);
  const [drawMode, setDrawMode] = useState<DrawMode>("none");
  const [pendingRangeStart, setPendingRangeStart] = useState<UTCTimestamp | null>(null);

  const isIntraday = isIntradayTimeframe(timeframe);
  const effectiveShowVwap = showVwap ?? internalShowVwap;
  const effectiveShowOrb = showOrb ?? internalShowOrb;
  const handleToggleVwap = onToggleVwap ?? (() => setInternalShowVwap((v) => !v));
  const handleToggleOrb = onToggleOrb ?? (() => setInternalShowOrb((v) => !v));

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

  const latestCandle =
    normalizedCandles.length > 0
      ? (normalizedCandles[normalizedCandles.length - 1]?.candle ?? null)
      : null;
  const activeCandle = hoveredCandle ?? latestCandle;

  // Refs for stable click handler without re-creating chart
  const drawModeRef = useRef<DrawMode>(drawMode);
  drawModeRef.current = drawMode;
  const pendingRangeRef = useRef<UTCTimestamp | null>(pendingRangeStart);
  pendingRangeRef.current = pendingRangeStart;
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

  // Reset range anchor when ticker or timeframe changes
  useEffect(() => {
    setPendingRangeStart(null);
  }, [ticker, timeframe]);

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
        background: { type: ColorType.Solid, color: "#090c10" },
        textColor: "#8b9bb0",
        fontFamily: '"JetBrains Mono", "Cascadia Mono", Consolas, ui-monospace, monospace',
        fontSize: 11,
      },
      grid: {
        vertLines: { color: "rgba(30, 41, 55, 0.45)" },
        horzLines: { color: "rgba(30, 41, 55, 0.45)" },
      },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: {
          color: "rgba(20, 184, 166, 0.45)",
          labelBackgroundColor: "#141b24",
        },
        horzLine: {
          color: "rgba(20, 184, 166, 0.45)",
          labelBackgroundColor: "#141b24",
        },
      },
      rightPriceScale: {
        borderColor: "#1e2937",
        scaleMargins: { top: 0.08, bottom: 0.24 },
      },
      timeScale: {
        borderColor: "#1e2937",
        timeVisible: true,
        secondsVisible: false,
      },
      localization: {
        locale: "ru-RU",
      },
    });

    const candleSeries = chart.addCandlestickSeries({
      upColor: "#10b981",
      downColor: "#ef4444",
      borderVisible: false,
      wickUpColor: "#10b981",
      wickDownColor: "#ef4444",
    });

    const volumeSeries = chart.addHistogramSeries({
      priceFormat: { type: "volume" },
      priceScaleId: "volume",
    });
    chart.priceScale("volume").applyOptions({
      scaleMargins: { top: 0.78, bottom: 0 },
    });

    const ema20Series = chart.addLineSeries({
      color: "#14b8a6",
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });

    const ema50Series = chart.addLineSeries({
      color: "#f59e0b",
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });

    const vwapSeries = chart.addLineSeries({
      color: "#22d3ee",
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
        const rounded = rawPrice.toFixed(2);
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
      if (mode === "select_range") {
        if (!param.time || typeof param.time !== "number") {
          return;
        }
        const clickedTime = param.time as UTCTimestamp;
        const firstTime = pendingRangeRef.current;
        if (firstTime === null) {
          setPendingRangeStart(clickedTime);
          return;
        }
        const minTime = Math.min(firstTime, clickedTime);
        const maxTime = Math.max(firstTime, clickedTime);
        const slice = normalizedCandlesRef.current.filter(
          (item) => item.time >= minTime && item.time <= maxTime,
        );
        if (slice.length > 0) {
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
          onChangeSelectionRef.current?.({
            from: slice[0]!.candle.ts.slice(0, 10),
            to: slice[slice.length - 1]!.candle.ts.slice(0, 10),
            bars_count: slice.length,
            high: maxHigh,
            low: minLow,
            change_pct: null,
          });
        }
        setPendingRangeStart(null);
        setDrawMode("none");
      }
    });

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
        const entry = entries[0];
        if (!entry) {
          return;
        }
        const { width, height } = entry.contentRect;
        if (width > 0 && height > 0) {
          chart.applyOptions({ width: Math.floor(width), height: Math.floor(height) });
        }
      });
      observer.observe(el);
    }

    return () => {
      observer?.disconnect();
      priceLinesRef.current = [];
      userLevelLinesRef.current = [];
      aiAnnotationLinesRef.current = [];
      orbLinesRef.current = [];
      chart.remove();
      chartRef.current = null;
      candleSeriesRef.current = null;
      volumeSeriesRef.current = null;
      ema20SeriesRef.current = null;
      ema50SeriesRef.current = null;
      vwapSeriesRef.current = null;
      vwapUpperSeriesRef.current = null;
      vwapLowerSeriesRef.current = null;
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
        color: isUp ? "rgba(16, 185, 129, 0.28)" : "rgba(239, 68, 68, 0.28)",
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

    if (ohlcData.length > 0) {
      chart.timeScale().fitContent();
    }
  }, [normalizedCandles, timeframe]);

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

    if (!isIntraday || !overlays?.points?.length) {
      vwapSeries.setData([]);
      upperSeries.setData([]);
      lowerSeries.setData([]);
      return;
    }

    const vwapMap = new Map<number, number>();
    const upperMap = new Map<number, number>();
    const lowerMap = new Map<number, number>();

    for (const pt of overlays.points) {
      const t = toChartTimestamp(pt.ts, timeframe);
      if (t === null) continue;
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
  }, [overlays, timeframe, isIntraday, effectiveShowVwap]);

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
            color: "#38bdf8",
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
      const lineColor = ann.kind === "noise_bound" ? "#f59e0b" : ann.color || "#38bdf8";
      created.push(
        candleSeries.createPriceLine({
          price: priceNum,
          color: lineColor,
          lineWidth: 1,
          lineStyle: ann.kind === "noise_bound" ? LineStyle.Dotted : LineStyle.Dashed,
          axisLabelVisible: true,
          title: `${ann.label} · ${formatPrice(ann.price)}`,
        }),
      );
    }
    aiAnnotationLinesRef.current = created;
    return clearLines;
  }, [aiAnnotations]);

  // Render backtest trade markers natively on candleSeries
  useEffect(() => {
    const candleSeries = candleSeriesRef.current;
    if (!candleSeries) {
      return;
    }
    if (!backtestTrades || backtestTrades.length === 0 || normalizedCandles.length === 0) {
      candleSeries.setMarkers([]);
      return;
    }
    const markers: SeriesMarker<UTCTimestamp>[] = [];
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
    markers.sort((a, b) => a.time - b.time);
    candleSeries.setMarkers(markers);
  }, [backtestTrades, normalizedCandles]);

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

  const quoteSign = decimalSign(quote?.change_pct);
  const quoteColor =
    quoteSign === 1
      ? "text-emerald-400"
      : quoteSign === -1
        ? "text-red-400"
        : "text-[#8b9bb0]";

  return (
    <section className="flex-1 min-h-[200px] min-w-0 flex flex-col bg-[#090c10] overflow-hidden">
      {/* Header Bar */}
      <div className="h-[38px] shrink-0 border-b border-[#1e2937] bg-[#10151d] px-2.5 flex items-center gap-2 overflow-hidden">
        {/* Ticker & Quote */}
        <div className="flex items-baseline gap-1.5 shrink-0">
          <span className="text-[13px] font-semibold text-[#e6edf3]" data-testid="chart-ticker">
            {ticker}
          </span>
          {quote?.name && (
            <span className="text-[11px] text-[#5d6d82] hidden 2xl:inline truncate max-w-[130px]">
              {quote.name}
            </span>
          )}
          <span className="text-[12.5px] font-num font-semibold text-[#e6edf3]" data-testid="chart-price">
            {formatPrice(quote?.last_price ?? activeCandle?.close)}
          </span>
          <span className={`text-[11px] font-num font-medium ${quoteColor}`}>
            {formatPercent(quote?.change_pct, true)}
          </span>
        </div>

        <div className="h-4 w-px bg-[#1e2937] shrink-0" />

        {/* Timeframe Switcher */}
        <div className="flex items-center gap-0.5 shrink-0" role="group" aria-label="Таймфрейм">
          {TIMEFRAMES.map((tf) => {
            const active = timeframe === tf;
            return (
              <button
                key={tf}
                type="button"
                onClick={() => onChangeTimeframe(tf)}
                data-testid={`tf-${tf}`}
                className={`h-6 px-1.5 rounded text-[10.5px] font-mono font-semibold transition-colors cursor-pointer whitespace-nowrap ${
                  active
                    ? "bg-emerald-500/20 border border-emerald-500/50 text-emerald-300"
                    : "bg-[#090c10] border border-[#1e2937] text-[#8b9bb0] hover:text-[#e6edf3]"
                }`}
              >
                {formatTfLabel(tf)}
              </button>
            );
          })}
        </div>

        {overlays?.rvol && (
          <span
            data-testid="rvol-badge"
            title="Относительный объём к среднему за ту же минуту сессии"
            className="h-5 px-1.5 rounded border border-cyan-500/35 bg-cyan-500/10 text-cyan-300 text-[10px] font-num font-semibold inline-flex items-center shrink-0 whitespace-nowrap"
          >
            RVOL {formatRvol(overlays.rvol)}
          </span>
        )}

        <div className="h-4 w-px bg-[#1e2937] shrink-0" />

        {/* Drawing / Bidirectional Controls */}
        <div className="flex items-center gap-1 shrink-0">
          <button
            type="button"
            data-testid="chart-add-level-btn"
            aria-pressed={drawMode === "add_level"}
            onClick={() => {
              setPendingRangeStart(null);
              setDrawMode((prev) => (prev === "add_level" ? "none" : "add_level"));
            }}
            title="Кликните на график, чтобы добавить горизонтальный уровень"
            className={`h-6 px-1.5 rounded text-[10px] font-medium border transition-colors cursor-pointer inline-flex items-center gap-1 whitespace-nowrap ${
              drawMode === "add_level"
                ? "border-emerald-500/60 bg-emerald-500/20 text-emerald-200"
                : "border-[#1e2937] bg-[#090c10] text-[#8b9bb0] hover:text-[#e6edf3]"
            }`}
          >
            <Minus className="h-3 w-3 shrink-0" />
            <span className="hidden xl:inline">Уровень</span>
          </button>
          <button
            type="button"
            data-testid="chart-select-range-btn"
            aria-pressed={drawMode === "select_range"}
            onClick={() => {
              setPendingRangeStart(null);
              setDrawMode((prev) => (prev === "select_range" ? "none" : "select_range"));
            }}
            title="Кликните 2 бара, чтобы выделить участок графика для Copilot"
            className={`h-6 px-1.5 rounded text-[10px] font-medium border transition-colors cursor-pointer inline-flex items-center gap-1 whitespace-nowrap ${
              drawMode === "select_range"
                ? "border-teal-500/60 bg-teal-500/20 text-teal-200"
                : "border-[#1e2937] bg-[#090c10] text-[#8b9bb0] hover:text-[#e6edf3]"
            }`}
          >
            <Crosshair className="h-3 w-3 shrink-0" />
            <span className="hidden 2xl:inline">Участок</span>
          </button>
        </div>

        {isDiffActive && (
          <span
            data-testid="chart-diff-badge"
            className="h-5 px-1.5 rounded border border-sky-500/40 bg-sky-500/10 text-sky-300 text-[10px] font-mono hidden xl:inline-flex items-center gap-1 shrink-0 whitespace-nowrap"
            title={
              isDiffLimit
                ? "На графике показан лимитный черновик Order Diff"
                : "На графике показаны уровни черновика Order Diff"
            }
          >
            <span className="h-1.5 w-1.5 rounded-full bg-sky-400" />
            {isDiffLimit ? "LIMIT" : "MARKET"}
          </span>
        )}

        {/* EMA / VWAP / ORB Toggles & Chart Capture */}
        <div className="ml-auto flex items-center gap-1 shrink-0">
          <button
            type="button"
            onClick={handleToggleVwap}
            disabled={!isIntraday}
            aria-pressed={isIntraday && effectiveShowVwap}
            data-testid="toggle-vwap"
            title={isIntraday ? "Показать/скрыть VWAP и ±1σ (клавиша V)" : "Доступно на таймфреймах 1m/5m/15m"}
            className={`h-6 px-1.5 rounded text-[10px] font-mono border transition-colors flex items-center gap-1 whitespace-nowrap disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer ${
              isIntraday && effectiveShowVwap
                ? "border-cyan-500/45 bg-cyan-500/15 text-cyan-300"
                : "border-[#1e2937] bg-[#090c10] text-[#5d6d82]"
            }`}
          >
            <span className="h-1.5 w-1.5 rounded-full bg-cyan-400" />
            VWAP
          </button>
          <button
            type="button"
            onClick={handleToggleOrb}
            disabled={!isIntraday}
            aria-pressed={isIntraday && effectiveShowOrb}
            data-testid="toggle-orb"
            title={isIntraday ? "Показать/скрыть уровни Opening Range (ORH/ORL)" : "Доступно на таймфреймах 1m/5m/15m"}
            className={`h-6 px-1.5 rounded text-[10px] font-mono border transition-colors flex items-center gap-1 whitespace-nowrap disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer ${
              isIntraday && effectiveShowOrb
                ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
                : "border-[#1e2937] bg-[#090c10] text-[#5d6d82]"
            }`}
          >
            ORB
          </button>
          <button
            type="button"
            onClick={() => setShowEma20((v) => !v)}
            aria-pressed={showEma20}
            className={`h-6 px-1.5 rounded text-[10px] font-mono border transition-colors cursor-pointer flex items-center gap-1 whitespace-nowrap ${
              showEma20
                ? "border-teal-500/40 bg-teal-500/10 text-teal-300"
                : "border-[#1e2937] bg-[#090c10] text-[#5d6d82]"
            }`}
          >
            <span className="h-1.5 w-1.5 rounded-full bg-teal-400" />
            E20
          </button>
          <button
            type="button"
            onClick={() => setShowEma50((v) => !v)}
            aria-pressed={showEma50}
            className={`h-6 px-1.5 rounded text-[10px] font-mono border transition-colors cursor-pointer flex items-center gap-1 whitespace-nowrap ${
              showEma50
                ? "border-amber-500/40 bg-amber-500/10 text-amber-300"
                : "border-[#1e2937] bg-[#090c10] text-[#5d6d82]"
            }`}
          >
            <span className="h-1.5 w-1.5 rounded-full bg-amber-400" />
            E50
          </button>
          <button
            type="button"
            onClick={handleCaptureChart}
            disabled={!onCaptureChart}
            data-testid="chart-capture-btn"
            title="Отправить снимок графика в AI Copilot"
            className="h-6 px-1.5 rounded text-[10px] font-medium border border-[#1e2937] bg-[#141b24] text-[#e6edf3] hover:border-teal-500/50 hover:text-teal-200 disabled:opacity-45 disabled:cursor-not-allowed transition-colors cursor-pointer inline-flex items-center gap-1 whitespace-nowrap"
          >
            <Camera className="h-3 w-3 text-teal-400 shrink-0" />
            <span className="hidden 2xl:inline">В Copilot</span>
          </button>
        </div>
      </div>

      {/* Compact User Levels, Overlays & Draw Mode Hint Strip */}
      {(userLevels.length > 0 ||
        drawMode !== "none" ||
        aiAnnotations.length > 0 ||
        (backtestTrades && backtestTrades.length > 0)) && (
        <div
          className="h-6 shrink-0 border-b border-[#1e2937] bg-[#0d1219] px-2.5 flex items-center gap-1.5 overflow-x-auto"
          data-testid="chart-levels-strip"
        >
          {drawMode === "add_level" && (
            <span className="text-[10px] text-emerald-300 shrink-0 whitespace-nowrap">
              Кликните на цену для установки уровня…
            </span>
          )}
          {drawMode === "select_range" && (
            <span className="text-[10px] text-teal-300 shrink-0 whitespace-nowrap">
              {pendingRangeStart === null
                ? "Кликните первый бар участка…"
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
        className={`flex-1 min-h-0 relative overflow-hidden ${drawMode !== "none" ? "cursor-crosshair" : ""}`}
      >
        <div ref={containerRef} className="w-full h-full" data-testid="candle-chart-canvas" />

        {/* Selection Floating Pill */}
        {selection && (
          <div className="absolute bottom-8 left-1/2 -translate-x-1/2 z-10 flex items-center gap-1 rounded-full border border-teal-500/50 bg-[#0d1219]/95 px-2.5 py-1 shadow-lg shadow-black/40">
            <span className="text-[10px] font-num text-[#8b9bb0] mr-1 whitespace-nowrap">
              {selection.bars_count} баров
            </span>
            {onAnalyzeSelection && (
              <button
                type="button"
                data-testid="chart-analyze-selection-btn"
                onClick={() => onAnalyzeSelection(selection)}
                className="text-[10.5px] font-medium text-teal-300 hover:text-teal-200 inline-flex items-center gap-1 cursor-pointer whitespace-nowrap"
              >
                <Sparkles className="h-3 w-3" />
                <span>Разобрать @selection в Copilot</span>
              </button>
            )}
            {onChangeSelection && (
              <button
                type="button"
                onClick={() => onChangeSelection(null)}
                aria-label="Снять выделение"
                className="ml-1 text-[#8b9bb0] hover:text-white cursor-pointer"
              >
                <X className="h-3 w-3" />
              </button>
            )}
          </div>
        )}

        {/* TradingView-style floating OHLCV + EMA readout */}
        <div
          className="absolute top-2 left-2.5 z-10 pointer-events-none flex flex-wrap items-center gap-x-2.5 gap-y-0.5 px-2 py-0.5 rounded bg-[#090c10]/75 border border-[#1e2937]/60 text-[10px] font-num text-[#8b9bb0] max-w-[calc(100%-90px)]"
          data-testid="ohlcv-readout"
        >
          {activeCandle ? (
            <>
              <span className="text-[#5d6d82]">{formatDateShort(activeCandle.ts)}</span>
              <span>
                O <span className="text-[#e6edf3]">{formatPrice(activeCandle.open)}</span>
              </span>
              <span>
                H <span className="text-emerald-400">{formatPrice(activeCandle.high)}</span>
              </span>
              <span>
                L <span className="text-red-400">{formatPrice(activeCandle.low)}</span>
              </span>
              <span>
                C <span className="text-[#e6edf3]">{formatPrice(activeCandle.close)}</span>
              </span>
              <span>
                V <span className="text-[#e6edf3]">{formatVolume(activeCandle.volume)}</span>
              </span>
              {showEma20 && activeCandle.ema20 && (
                <span className="text-teal-300">
                  E20 {formatPrice(activeCandle.ema20, 2)}
                </span>
              )}
              {showEma50 && activeCandle.ema50 && (
                <span className="text-amber-300">
                  E50 {formatPrice(activeCandle.ema50, 2)}
                </span>
              )}
              {isIntraday && effectiveShowVwap && overlays?.vwap && (
                <span className="text-cyan-300">
                  VWAP {formatPrice(overlays.vwap, 2)}
                </span>
              )}
              {isIntraday && effectiveShowOrb && overlays?.orh && (
                <span className="text-emerald-300">
                  ORH {formatPrice(overlays.orh, 2)}
                </span>
              )}
              {isIntraday && effectiveShowOrb && overlays?.orl && (
                <span className="text-rose-300">
                  ORL {formatPrice(overlays.orl, 2)}
                </span>
              )}
            </>
          ) : (
            <span className="text-[#5d6d82]">OHLCV —</span>
          )}
        </div>

        {loading && normalizedCandles.length === 0 && (
          <div className="absolute inset-0 flex items-center justify-center bg-[#090c10]/80 text-[12px] text-[#8b9bb0]">
            Загрузка свечей {ticker} ({timeframe.toUpperCase()})…
          </div>
        )}

        {error && (
          <div className="absolute top-3 left-3 px-2.5 py-1.5 rounded border border-red-500/40 bg-red-500/15 text-[11px] text-red-200">
            {error}
          </div>
        )}

        {!loading && !error && normalizedCandles.length === 0 && (
          <div className="absolute inset-0 flex items-center justify-center text-[12px] text-[#5d6d82] pointer-events-none">
            Нет локальных свечей для {ticker} ({timeframe.toUpperCase()}). Запустите seed_moex.
          </div>
        )}
      </div>
    </section>
  );
}
