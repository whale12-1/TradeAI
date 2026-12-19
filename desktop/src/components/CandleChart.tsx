import { useEffect, useMemo, useRef, useState } from "react";
import { Camera } from "lucide-react";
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
import type { AttachmentMeta, Candle, OrderDiffView, Quote, Timeframe } from "../types/api";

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
}: CandleChartProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const volumeSeriesRef = useRef<ISeriesApi<"Histogram"> | null>(null);
  const ema20SeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const ema50SeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const candleMapRef = useRef<Map<number, Candle>>(new Map());
  const priceLinesRef = useRef<IPriceLine[]>([]);

  const [showEma20, setShowEma20] = useState(true);
  const [showEma50, setShowEma50] = useState(true);
  const [hoveredCandle, setHoveredCandle] = useState<Candle | null>(null);

  const isDiffActive = Boolean(
    activeOrderDiff && activeOrderDiff.ticker === ticker && activeOrderDiff.status === "DRAFT",
  );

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

    chart.subscribeCrosshairMove((param) => {
      if (!param.time || typeof param.time !== "number") {
        setHoveredCandle(null);
        return;
      }
      const hit = candleMapRef.current.get(param.time);
      setHoveredCandle(hit ?? null);
    });

    chartRef.current = chart;
    candleSeriesRef.current = candleSeries;
    volumeSeriesRef.current = volumeSeries;
    ema20SeriesRef.current = ema20Series;
    ema50SeriesRef.current = ema50Series;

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
      chart.remove();
      chartRef.current = null;
      candleSeriesRef.current = null;
      volumeSeriesRef.current = null;
      ema20SeriesRef.current = null;
      ema50SeriesRef.current = null;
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
      timeVisible: timeframe === "1h",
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

      const entryNum = toChartNumber(activeOrderDiff.entry_price);
      if (entryNum !== undefined) {
        created.push(
          candleSeries.createPriceLine({
            price: entryNum,
            color: "#38bdf8",
            lineWidth: 1,
            lineStyle: LineStyle.Dashed,
            axisLabelVisible: true,
            title: `Вход · ${formatPrice(activeOrderDiff.entry_price)}`,
          }),
        );
      }

      if (activeOrderDiff.stop_loss) {
        const slNum = toChartNumber(activeOrderDiff.stop_loss);
        if (slNum !== undefined) {
          const slDist = activeOrderDiff.stop_distance_pct
            ? ` (${formatPercent(activeOrderDiff.stop_distance_pct)})`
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
            ? ` (${formatPercent(activeOrderDiff.take_distance_pct)})`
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
    <section className="flex-1 min-h-[260px] flex flex-col bg-[#090c10] overflow-hidden">
      {/* Header Bar */}
      <div className="h-[38px] shrink-0 border-b border-[#1e2937] bg-[#10151d] px-3 flex items-center gap-3 overflow-hidden">
        {/* Ticker & Quote */}
        <div className="flex items-baseline gap-2 shrink-0">
          <span className="text-[14px] font-semibold text-[#e6edf3]" data-testid="chart-ticker">
            {ticker}
          </span>
          {quote?.name && (
            <span className="text-[11px] text-[#5d6d82] hidden xl:inline truncate max-w-[130px]">
              {quote.name}
            </span>
          )}
          <span className="text-[13px] font-num font-semibold text-[#e6edf3]" data-testid="chart-price">
            {formatPrice(quote?.last_price ?? activeCandle?.close)}
          </span>
          <span className={`text-[11px] font-num font-medium ${quoteColor}`}>
            {formatPercent(quote?.change_pct, true)}
          </span>
        </div>

        <div className="h-4 w-px bg-[#1e2937] shrink-0" />

        {/* Timeframe Switcher */}
        <div className="flex items-center gap-1 shrink-0" role="group" aria-label="Таймфрейм">
          {(["1d", "1h"] as Timeframe[]).map((tf) => {
            const active = timeframe === tf;
            return (
              <button
                key={tf}
                type="button"
                onClick={() => onChangeTimeframe(tf)}
                data-testid={`tf-btn-${tf}`}
                className={`h-6 px-2 rounded text-[11px] font-mono font-semibold transition-colors cursor-pointer ${
                  active
                    ? "bg-emerald-500/20 border border-emerald-500/50 text-emerald-300"
                    : "bg-[#090c10] border border-[#1e2937] text-[#8b9bb0] hover:text-[#e6edf3]"
                }`}
              >
                {tf.toUpperCase()}
              </button>
            );
          })}
        </div>

        <div className="h-4 w-px bg-[#1e2937] shrink-0" />

        {isDiffActive && (
          <span
            data-testid="chart-diff-badge"
            className="h-5 px-1.5 rounded border border-sky-500/40 bg-sky-500/10 text-sky-300 text-[10px] font-mono inline-flex items-center gap-1 shrink-0 whitespace-nowrap"
            title="На графике показаны уровни черновика Order Diff"
          >
            <span className="h-1.5 w-1.5 rounded-full bg-sky-400" />
            Order Diff · DRAFT
          </span>
        )}

        {/* EMA Toggles & Chart Capture */}
        <div className="ml-auto flex items-center gap-1.5 shrink-0">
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
            EMA 20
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
            EMA 50
          </button>
          <button
            type="button"
            onClick={handleCaptureChart}
            disabled={!onCaptureChart}
            data-testid="chart-capture-btn"
            title="Отправить снимок графика в AI Copilot"
            className="h-6 px-2 rounded text-[10px] font-medium border border-[#1e2937] bg-[#141b24] text-[#e6edf3] hover:border-teal-500/50 hover:text-teal-200 disabled:opacity-45 disabled:cursor-not-allowed transition-colors cursor-pointer inline-flex items-center gap-1 whitespace-nowrap"
          >
            <Camera className="h-3 w-3 text-teal-400" />
            В Copilot
          </button>
        </div>
      </div>

      {/* Canvas area */}
      <div className="flex-1 min-h-0 relative overflow-hidden">
        <div ref={containerRef} className="w-full h-full" data-testid="candle-chart-canvas" />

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
