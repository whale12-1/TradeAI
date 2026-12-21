import { useEffect, useMemo, useState, type FormEvent, type MouseEvent } from "react";
import { Play, TrendingUp } from "lucide-react";
import { fetchBacktestStrategies, runBacktest } from "../lib/api";
import {
  decimalSign,
  formatDateShort,
  formatPercent,
  formatPrice,
  formatRub,
  formatSignedRub,
  formatVolume,
  toChartNumber,
} from "../lib/format";
import type {
  BacktestEquityPoint,
  BacktestResult,
  BacktestStrategyId,
  BacktestStrategyMeta,
  BacktestTrade,
  MarketStats,
} from "../types/api";

export interface BacktestLabTabProps {
  ticker: string;
  marketStats?: MarketStats | undefined;
  onShowBacktestTrades?: (trades: BacktestTrade[] | null, ticker: string) => void;
  showingBacktestTrades?: boolean;
}

const DEFAULT_DAILY_STRATEGIES: BacktestStrategyMeta[] = [
  {
    id: "ema_cross",
    name: "EMA Cross",
    description_ru: "Пересечение быстрой и медленной EMA",
    default_params: {},
  },
  {
    id: "rsi_pullback",
    name: "RSI Pullback",
    description_ru: "Вход на откате по RSI в тренде",
    default_params: {},
  },
  {
    id: "volume_breakout",
    name: "Volume Breakout",
    description_ru: "Пробой локального максимума на объёме",
    default_params: {},
  },
  {
    id: "bollinger_mean_reversion",
    name: "Bollinger Mean Reversion",
    description_ru: "Возврат к средней от полос Боллинджера",
    default_params: {},
  },
];

const DEFAULT_INTRADAY_STRATEGIES: BacktestStrategyMeta[] = [
  {
    id: "vwap_reversion",
    name: "VWAP Reversion",
    description_ru: "Возврат к внутридневному VWAP",
    default_params: {},
  },
  {
    id: "orb_breakout",
    name: "ORB Breakout",
    description_ru: "Пробой диапазона открытия (Opening Range)",
    default_params: {},
  },
  {
    id: "rvol_momentum",
    name: "RVOL Momentum",
    description_ru: "Импульс на повышенном относительном объёме",
    default_params: {},
  },
];

const DAILY_STRATEGY_IDS = new Set<BacktestStrategyId>([
  "ema_cross",
  "rsi_pullback",
  "volume_breakout",
  "bollinger_mean_reversion",
]);

const INTRADAY_STRATEGY_IDS = new Set<BacktestStrategyId>([
  "vwap_reversion",
  "orb_breakout",
  "rvol_momentum",
]);

type BacktestMode = "daily" | "intraday";
type IntradayTimeframe = "5m" | "15m";

function normalizeDecimalField(raw: string): string | null {
  const cleaned = raw.trim().replace(/\s+/g, "").replace(",", ".");
  if (!/^\d+(?:\.\d+)?$/.test(cleaned)) {
    return null;
  }
  return cleaned;
}

function signedColorClass(value: string | number | null | undefined): string {
  const sign = decimalSign(value);
  if (sign === 1) {
    return "text-emerald-400";
  }
  if (sign === -1) {
    return "text-rose-400";
  }
  return "text-[#FAFAFA]";
}

function exitReasonLabel(reason: BacktestTrade["exit_reason"]): string {
  switch (reason) {
    case "stop_loss":
      return "SL";
    case "take_profit":
      return "TP";
    case "eod_flat":
      return "EOD Flat";
    case "end_of_period":
      return "Конец";
    default:
      return "Сигнал";
  }
}

interface EquityCurveSvgProps {
  points: BacktestEquityPoint[];
}

function EquityCurveSvg({ points }: EquityCurveSvgProps) {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const width = 600;
  const height = 148;
  const padX = 8;
  const padY = 10;

  const chart = useMemo(() => {
    if (points.length < 2) {
      return null;
    }
    const eqValues: number[] = [];
    const bhValues: number[] = [];
    for (const p of points) {
      eqValues.push(toChartNumber(p.equity_rub) ?? 0);
      bhValues.push(toChartNumber(p.buy_and_hold_rub) ?? 0);
    }
    let min = Math.min(...eqValues, ...bhValues);
    let max = Math.max(...eqValues, ...bhValues);
    if (max - min < 1) {
      min -= 100;
      max += 100;
    }
    const span = max - min;
    const xStep = (width - padX * 2) / Math.max(1, points.length - 1);
    const toX = (idx: number) => padX + idx * xStep;
    const toY = (val: number) =>
      height - padY - ((val - min) / span) * (height - padY * 2);

    const buildPath = (vals: number[]) =>
      vals
        .map((v, i) => `${i === 0 ? "M" : "L"}${toX(i).toFixed(1)},${toY(v).toFixed(1)}`)
        .join(" ");

    return {
      eqPath: buildPath(eqValues),
      bhPath: buildPath(bhValues),
      toX,
      toY,
      eqValues,
      bhValues,
    };
  }, [points]);

  const handleMouseMove = (e: MouseEvent<SVGSVGElement>) => {
    if (!chart || points.length < 2) {
      return;
    }
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) {
      return;
    }
    const frac = Math.min(1, Math.max(0, (e.clientX - rect.left) / rect.width));
    const idx = Math.round(frac * (points.length - 1));
    setHoverIdx(idx);
  };

  if (!chart) {
    return (
      <div className="h-[140px] flex items-center justify-center text-[11px] text-[#71717A]">
        Недостаточно точек для кривой капитала
      </div>
    );
  }

  const activePoint = hoverIdx !== null ? points[hoverIdx] : null;
  const activeX = hoverIdx !== null ? chart.toX(hoverIdx) : null;
  const activeEqY = hoverIdx !== null ? chart.toY(chart.eqValues[hoverIdx] ?? 0) : null;
  const activeBhY = hoverIdx !== null ? chart.toY(chart.bhValues[hoverIdx] ?? 0) : null;

  return (
    <div className="relative rounded border border-[#27272A] bg-[#09090B] p-1.5 min-w-0">
      <div className="flex items-center justify-between gap-2 text-[10px] mb-1 px-1">
        <div className="flex items-center gap-3">
          <span className="inline-flex items-center gap-1 text-emerald-300">
            <span className="h-0.5 w-3 bg-emerald-400 inline-block" />
            Стратегия
          </span>
          <span className="inline-flex items-center gap-1 text-[#A1A1AA]">
            <span className="h-0 w-3 border-t border-dashed border-[#A1A1AA] inline-block" />
            Buy &amp; Hold
          </span>
        </div>
        {activePoint ? (
          <div className="flex items-center gap-2 font-num truncate">
            <span className="text-[#71717A]">{formatDateShort(activePoint.date)}</span>
            <span className="text-emerald-300">{formatRub(activePoint.equity_rub)}</span>
            <span className="text-[#A1A1AA]">{formatRub(activePoint.buy_and_hold_rub)}</span>
          </div>
        ) : (
          <span className="text-[#71717A] font-num">
            {formatDateShort(points[0]?.date)} — {formatDateShort(points[points.length - 1]?.date)}
          </span>
        )}
      </div>

      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="w-full h-[132px] block overflow-hidden cursor-crosshair"
        preserveAspectRatio="none"
        data-testid="bt-equity-svg"
        onMouseMove={handleMouseMove}
        onMouseLeave={() => setHoverIdx(null)}
        aria-label="Кривая капитала бэктеста"
      >
        <path
          d={chart.bhPath}
          fill="none"
          stroke="#71717A"
          strokeWidth="1.4"
          strokeDasharray="4 3"
          vectorEffect="non-scaling-stroke"
        />
        <path
          d={chart.eqPath}
          fill="none"
          stroke="#10b981"
          strokeWidth="2"
          vectorEffect="non-scaling-stroke"
        />
        {activeX !== null && (
          <line
            x1={activeX}
            y1={0}
            x2={activeX}
            y2={height}
            stroke="#27272A"
            strokeWidth="1"
            strokeDasharray="2 2"
            vectorEffect="non-scaling-stroke"
          />
        )}
        {activeX !== null && activeEqY !== null && (
          <circle cx={activeX} cy={activeEqY} r="3" fill="#10b981" />
        )}
        {activeX !== null && activeBhY !== null && (
          <circle cx={activeX} cy={activeBhY} r="2.5" fill="#A1A1AA" />
        )}
      </svg>
    </div>
  );
}

export function BacktestLabTab({
  ticker,
  marketStats,
  onShowBacktestTrades,
  showingBacktestTrades = false,
}: BacktestLabTabProps) {
  const [mode, setMode] = useState<BacktestMode>("daily");
  const [strategies, setStrategies] = useState<BacktestStrategyMeta[]>([
    ...DEFAULT_DAILY_STRATEGIES,
    ...DEFAULT_INTRADAY_STRATEGIES,
  ]);
  const [strategy, setStrategy] = useState<BacktestStrategyId>("ema_cross");
  const [intradayTimeframe, setIntradayTimeframe] = useState<IntradayTimeframe>("5m");
  const [eodFlat, setEodFlat] = useState(true);
  const [periodYears, setPeriodYears] = useState<number>(3);
  const [slInput, setSlInput] = useState("5,0");
  const [tpInput, setTpInput] = useState("10,0");
  const [skipStress, setSkipStress] = useState(false);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<BacktestResult | null>(null);

  useEffect(() => {
    let active = true;
    fetchBacktestStrategies()
      .then((list) => {
        if (active && list.length > 0) {
          const byId = new Map<BacktestStrategyId, BacktestStrategyMeta>();
          for (const item of [...DEFAULT_DAILY_STRATEGIES, ...DEFAULT_INTRADAY_STRATEGIES]) {
            byId.set(item.id, item);
          }
          for (const item of list) {
            byId.set(item.id, item);
          }
          setStrategies(Array.from(byId.values()));
        }
      })
      .catch(() => {
        // Keep default strategy options if endpoint is unavailable.
      });
    return () => {
      active = false;
    };
  }, []);

  const visibleStrategies = useMemo(
    () =>
      strategies.filter((item) =>
        mode === "intraday"
          ? INTRADAY_STRATEGY_IDS.has(item.id)
          : DAILY_STRATEGY_IDS.has(item.id),
      ),
    [mode, strategies],
  );

  const handleModeChange = (nextMode: BacktestMode) => {
    setMode(nextMode);
    setError(null);
    if (nextMode === "intraday") {
      if (!INTRADAY_STRATEGY_IDS.has(strategy)) {
        setStrategy("vwap_reversion");
      }
    } else if (!DAILY_STRATEGY_IDS.has(strategy)) {
      setStrategy("ema_cross");
    }
  };

  const handleRun = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const sl = slInput.trim() ? normalizeDecimalField(slInput) : null;
    const tp = tpInput.trim() ? normalizeDecimalField(tpInput) : null;
    if ((slInput.trim() && sl === null) || (tpInput.trim() && tp === null)) {
      setError("Проверьте формат SL / TP (например, 5,0)");
      return;
    }

    setRunning(true);
    setError(null);
    try {
      const res = await runBacktest(
        mode === "intraday"
          ? {
              ticker,
              strategy,
              period_years: periodYears,
              timeframe: intradayTimeframe,
              eod_flat: eodFlat,
              stop_loss_pct: sl,
              take_profit_pct: tp,
              skip_high_vol_stress: skipStress,
            }
          : {
              ticker,
              strategy,
              period_years: periodYears,
              timeframe: "1d",
              stop_loss_pct: sl,
              take_profit_pct: tp,
              skip_high_vol_stress: skipStress,
            },
      );
      setResult(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка запуска бэктеста");
    } finally {
      setRunning(false);
    }
  };

  const handleToggleTrades = () => {
    if (!result || !onShowBacktestTrades) {
      return;
    }
    onShowBacktestTrades(showingBacktestTrades ? null : result.trades, result.ticker);
  };

  const rowCount1d = marketStats?.rows_1d ?? marketStats?.row_counts?.["1d"];

  return (
    <div
      className="flex-1 min-h-0 flex flex-col overflow-hidden bg-[#111113]"
      data-testid="backtest-lab-tab"
    >
      {/* Parameter bar */}
      <form
        onSubmit={(e) => void handleRun(e)}
        className="shrink-0 border-b border-[#27272A] px-2.5 py-1.5 flex items-center gap-2 flex-wrap text-[11px]"
      >
        <div className="inline-flex rounded border border-[#27272A] bg-[#09090B] p-0.5 shrink-0">
          <button
            type="button"
            onClick={() => handleModeChange("daily")}
            data-testid="bt-mode-daily"
            className={`h-[20px] px-2 rounded text-[10px] font-medium cursor-pointer transition-colors whitespace-nowrap ${
              mode === "daily"
                ? "bg-white/[0.08] text-[#FAFAFA] border border-white/[0.12]"
                : "text-[#A1A1AA] hover:text-[#FAFAFA] border border-transparent"
            }`}
          >
            Дневной (1D)
          </button>
          <button
            type="button"
            onClick={() => handleModeChange("intraday")}
            data-testid="bt-mode-intraday"
            className={`h-[20px] px-2 rounded text-[10px] font-medium cursor-pointer transition-colors whitespace-nowrap ${
              mode === "intraday"
                ? "bg-[#3B82F6]/[0.12] text-blue-400 border border-blue-500/25"
                : "text-[#A1A1AA] hover:text-[#FAFAFA] border border-transparent"
            }`}
          >
            Интрадей (5m · EOD Flat)
          </button>
        </div>

        <select
          value={strategy}
          onChange={(e) => setStrategy(e.target.value as BacktestStrategyId)}
          data-testid="bt-strategy-select"
          className="h-[24px] px-1.5 rounded bg-[#09090B] border border-[#27272A] text-[#FAFAFA] text-[11px] focus:border-white/[0.22] focus:outline-none"
        >
          {visibleStrategies.map((item) => (
            <option key={item.id} value={item.id}>
              {item.name}
            </option>
          ))}
        </select>

        {mode === "intraday" ? (
          <select
            value={intradayTimeframe}
            onChange={(e) => setIntradayTimeframe(e.target.value as IntradayTimeframe)}
            data-testid="bt-timeframe-select"
            className="h-[24px] px-1.5 rounded bg-[#09090B] border border-[#27272A] text-[#FAFAFA] text-[11px] focus:border-white/[0.22] focus:outline-none"
          >
            <option value="5m">5m</option>
            <option value="15m">15m</option>
          </select>
        ) : (
          <select
            value={periodYears}
            onChange={(e) => setPeriodYears(Number(e.target.value))}
            data-testid="bt-period-select"
            className="h-[24px] px-1.5 rounded bg-[#09090B] border border-[#27272A] text-[#FAFAFA] text-[11px] focus:border-white/[0.22] focus:outline-none"
          >
            <option value={1}>1 год</option>
            <option value={2}>2 года</option>
            <option value={3}>3 года</option>
          </select>
        )}

        <label className="flex items-center gap-1 text-[10px] text-[#A1A1AA]">
          <span>SL %</span>
          <input
            type="text"
            inputMode="decimal"
            value={slInput}
            onChange={(e) => setSlInput(e.target.value)}
            data-testid="bt-sl-input"
            className="w-[46px] h-[24px] px-1 rounded bg-[#09090B] border border-[#27272A] text-right font-num text-[11px] text-[#FAFAFA] focus:border-white/[0.22] focus:outline-none"
          />
        </label>

        <label className="flex items-center gap-1 text-[10px] text-[#A1A1AA]">
          <span>TP %</span>
          <input
            type="text"
            inputMode="decimal"
            value={tpInput}
            onChange={(e) => setTpInput(e.target.value)}
            data-testid="bt-tp-input"
            className="w-[46px] h-[24px] px-1 rounded bg-[#09090B] border border-[#27272A] text-right font-num text-[11px] text-[#FAFAFA] focus:border-white/[0.22] focus:outline-none"
          />
        </label>

        {mode === "intraday" && (
          <label className="flex items-center gap-1.5 text-[10px] text-blue-400 cursor-pointer select-none whitespace-nowrap">
            <input
              type="checkbox"
              checked={eodFlat}
              onChange={(e) => setEodFlat(e.target.checked)}
              data-testid="bt-eod-flat-toggle"
              className="accent-[#3B82F6]"
            />
            <span>Закрывать всё в кэш к концу дня (EOD Flat)</span>
          </label>
        )}

        <label className="flex items-center gap-1.5 text-[10px] text-[#A1A1AA] cursor-pointer select-none whitespace-nowrap">
          <input
            type="checkbox"
            checked={skipStress}
            onChange={(e) => setSkipStress(e.target.checked)}
            data-testid="bt-ml-filter-toggle"
            className="accent-[#3B82F6]"
          />
          <span>ML-фильтр: пропускать стресс</span>
        </label>

        <button
          type="submit"
          disabled={running}
          data-testid="bt-run-btn"
          className="h-[24px] px-2.5 inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/15 text-emerald-300 text-[11px] font-medium hover:bg-emerald-500/25 disabled:opacity-45 cursor-pointer transition-colors whitespace-nowrap"
        >
          <Play className="h-3 w-3" />
          {running ? "Расчёт…" : "Запустить бэктест"}
        </button>

        {result && (
          <button
            type="button"
            disabled={!onShowBacktestTrades}
            onClick={handleToggleTrades}
            data-testid="bt-show-trades-btn"
            className={`ml-auto h-[24px] px-2 rounded border text-[10px] font-medium cursor-pointer disabled:opacity-40 transition-colors whitespace-nowrap ${
              showingBacktestTrades
                ? "border-white/[0.12] bg-white/[0.08] text-[#FAFAFA]"
                : "border-[#27272A] bg-[#09090B] text-[#A1A1AA] hover:text-[#FAFAFA]"
            }`}
          >
            {showingBacktestTrades ? "Скрыть сделки с графика" : "Показать сделки на графике"}
          </button>
        )}
      </form>

      {/* Body */}
      {error && (
        <div className="px-2.5 py-1 text-[10px] text-rose-300 border-b border-[#27272A]/60">
          {error}
        </div>
      )}

      {!result ? (
        <div className="flex-1 flex flex-col items-center justify-center gap-1.5 text-[11px] text-[#71717A] px-3 text-center">
          <TrendingUp className="h-5 w-5 text-emerald-500/50" />
          <span>
            Выберите стратегию для <strong className="text-[#FAFAFA]">{ticker}</strong> и нажмите{" "}
            <strong className="text-[#FAFAFA]">«Запустить бэктест»</strong>
          </span>
          {rowCount1d !== undefined && (
            <span className="text-[10px] font-num">
              В локальном Parquet-хранилище: {formatVolume(rowCount1d)} дневных свечей
            </span>
          )}
        </div>
      ) : (
        <div className="flex-1 min-h-0 overflow-y-auto px-2.5 py-2 space-y-2">
          {/* KPI row */}
          <div
            className="grid grid-cols-4 lg:grid-cols-8 gap-1.5"
            data-testid="bt-kpi-row"
          >
            <div className="rounded border border-[#27272A] bg-[#09090B]/80 px-2 py-1 min-w-0">
              <div className="text-[9px] text-[#71717A] truncate">Доходность</div>
              <div className={`text-[11px] font-num font-semibold ${signedColorClass(result.total_return_pct)}`}>
                {formatPercent(result.total_return_pct, true, 2)}
              </div>
            </div>
            <div className="rounded border border-[#27272A] bg-[#09090B]/80 px-2 py-1 min-w-0">
              <div className="text-[9px] text-[#71717A] truncate">vs Buy &amp; Hold</div>
              <div className={`text-[11px] font-num font-semibold ${signedColorClass(result.alpha_vs_bh_pct)}`}>
                {formatPercent(result.alpha_vs_bh_pct, true, 2)}
              </div>
            </div>
            <div className="rounded border border-[#27272A] bg-[#09090B]/80 px-2 py-1 min-w-0">
              <div className="text-[9px] text-[#71717A] truncate">vs КС ЦБ</div>
              <div className="text-[11px] font-num font-semibold text-[#FAFAFA]">
                {formatPercent(result.risk_free_benchmark_pct, false, 1)}
              </div>
            </div>
            <div className="rounded border border-[#27272A] bg-[#09090B]/80 px-2 py-1 min-w-0">
              <div className="text-[9px] text-[#71717A] truncate">Макс. просадка</div>
              <div className="text-[11px] font-num font-semibold text-rose-300">
                {formatPercent(result.max_drawdown_pct, false, 2)}
              </div>
            </div>
            <div className="rounded border border-[#27272A] bg-[#09090B]/80 px-2 py-1 min-w-0">
              <div className="text-[9px] text-[#71717A] truncate">Sharpe</div>
              <div className="text-[11px] font-num font-semibold text-[#FAFAFA]">
                {formatPrice(result.sharpe_ratio, 2)}
              </div>
            </div>
            <div className="rounded border border-[#27272A] bg-[#09090B]/80 px-2 py-1 min-w-0">
              <div className="text-[9px] text-[#71717A] truncate">Win Rate</div>
              <div className="text-[11px] font-num font-semibold text-[#FAFAFA]">
                {formatPercent(result.win_rate_pct, false, 1)}
              </div>
            </div>
            <div className="rounded border border-[#27272A] bg-[#09090B]/80 px-2 py-1 min-w-0">
              <div className="text-[9px] text-[#71717A] truncate">Комиссии</div>
              <div
                data-testid="bt-kpi-commission"
                className="text-[11px] font-num font-semibold text-amber-200 truncate"
              >
                {formatRub(result.total_commission_rub, 2)}
              </div>
            </div>
            <div className="rounded border border-[#27272A] bg-[#09090B]/80 px-2 py-1 min-w-0">
              <div className="text-[9px] text-[#71717A] truncate">Сделок</div>
              <div className="text-[11px] font-num font-semibold text-[#FAFAFA] flex items-baseline gap-1 flex-wrap">
                <span>{result.trades_count}</span>
                {result.skip_high_vol_stress && (
                  <span className="text-[9px] font-normal text-amber-300 truncate">
                    (−{result.stress_bars_skipped} стр.)
                  </span>
                )}
                {((result.eod_flat_exits ?? 0) > 0 || mode === "intraday" || result.eod_flat) && (
                  <span
                    data-testid="bt-eod-flat-count"
                    className="text-[9px] font-normal text-blue-400 whitespace-nowrap"
                  >
                    EOD-закрытий: {result.eod_flat_exits ?? 0}
                  </span>
                )}
              </div>
            </div>
          </div>

          {/* Equity curve + compact trades table */}
          <div className="grid grid-cols-1 lg:grid-cols-[1.35fr_1fr] gap-2 min-w-0">
            <EquityCurveSvg points={result.equity_curve} />

            <div className="rounded border border-[#27272A] bg-[#09090B] overflow-hidden flex flex-col min-w-0 max-h-[168px]">
              <div className="overflow-y-auto flex-1">
                {result.trades.length === 0 ? (
                  <div className="p-3 text-[11px] text-[#71717A] text-center">
                    Сделок за период не было
                  </div>
                ) : (
                  <table className="w-full text-[10px] border-collapse">
                    <thead className="sticky top-0 bg-[#111113] border-b border-[#27272A] text-[9px] uppercase tracking-wider text-[#71717A]">
                      <tr>
                        <th className="py-1 px-1.5 text-left font-medium">Вход</th>
                        <th className="py-1 px-1.5 text-left font-medium">Выход</th>
                        <th className="py-1 px-1 text-left font-medium">Причина</th>
                        <th className="py-1 px-1.5 text-right font-medium">P&amp;L ₽</th>
                        <th className="py-1 px-1.5 text-right font-medium">P&amp;L %</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[#27272A]/40 font-num">
                      {result.trades.map((tr, idx) => (
                        <tr key={`${tr.entry_date}-${idx}`} className="hover:bg-[#18181B]/70">
                          <td className="py-1 px-1.5 text-[#A1A1AA] whitespace-nowrap">
                            {formatDateShort(tr.entry_date)}
                          </td>
                          <td className="py-1 px-1.5 text-[#A1A1AA] whitespace-nowrap">
                            {formatDateShort(tr.exit_date)}
                          </td>
                          <td className="py-1 px-1 font-sans text-[#FAFAFA] whitespace-nowrap">
                            {exitReasonLabel(tr.exit_reason)}
                          </td>
                          <td className={`py-1 px-1.5 text-right whitespace-nowrap ${signedColorClass(tr.pnl_rub)}`}>
                            {formatSignedRub(tr.pnl_rub)}
                          </td>
                          <td className={`py-1 px-1.5 text-right whitespace-nowrap ${signedColorClass(tr.pnl_pct)}`}>
                            {formatPercent(tr.pnl_pct, true, 1)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
