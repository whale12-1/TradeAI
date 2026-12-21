import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { AlertTriangle, Cpu, Layers, ShieldAlert } from "lucide-react";
import {
  fetchMlRegimes,
  fetchPortfolioDiagnostics,
  fetchTickerDiagnostics,
} from "../lib/api";
import {
  decimalSign,
  formatDateShort,
  formatPercent,
  formatPrice,
  toChartNumber,
} from "../lib/format";
import type {
  AnalogueHorizonStats,
  AnalogueMatchView,
  ChartAnnotation,
  HardwareTelemetry,
  MarketRegimeView,
  MlDiagnosticsStatus,
  PortfolioDiagnosticsView,
  RegimeId,
  StopNoiseView,
  TickerDiagnosticsResponse,
} from "../types/api";

export interface MlDiagnosticsTabProps {
  ticker: string;
  regimes?: Record<string, MarketRegimeView>;
  selectionStartDate?: string | null;
  selectionEndDate?: string | null;
  mlStatus?: MlDiagnosticsStatus | null;
  hardware?: HardwareTelemetry | null;
  onShowNoiseBound?: (annotations: ChartAnnotation[]) => void;
}

type HorizonDays = 5 | 10 | 20;

const HORIZONS: HorizonDays[] = [5, 10, 20];

function regimeBadgeClass(regime: RegimeId | undefined): string {
  switch (regime) {
    case "calm_trend_up":
      return "border-emerald-500/40 bg-emerald-500/12 text-emerald-300";
    case "calm_trend_down":
      return "border-rose-500/40 bg-rose-500/12 text-rose-300";
    case "choppy_range":
      return "border-amber-500/40 bg-amber-500/12 text-amber-300";
    case "high_vol_stress":
      return "border-red-500/45 bg-red-500/15 text-blue-400";
    default:
      return "border-[#27272A] bg-[#09090B] text-[#A1A1AA]";
  }
}

function regimeDotClass(regime: RegimeId | undefined): string {
  switch (regime) {
    case "calm_trend_up":
      return "bg-emerald-400";
    case "calm_trend_down":
      return "bg-rose-400";
    case "choppy_range":
      return "bg-amber-400";
    case "high_vol_stress":
      return "bg-red-400";
    default:
      return "bg-[#71717A]";
  }
}

function normalizeDecimalField(raw: string): string | null {
  const cleaned = raw.trim().replace(/\s+/g, "").replace(",", ".");
  if (!/^\d+(?:\.\d+)?$/.test(cleaned)) {
    return null;
  }
  return cleaned;
}

function noiseBarColor(prob: number): string {
  if (prob >= 65) {
    return "bg-rose-500";
  }
  if (prob >= 35) {
    return "bg-amber-400";
  }
  return "bg-emerald-500";
}

function noiseTextColor(prob: number): string {
  if (prob >= 65) {
    return "text-rose-300";
  }
  if (prob >= 35) {
    return "text-amber-300";
  }
  return "text-emerald-300";
}

function outcomeForHorizon(
  match: AnalogueMatchView,
  horizon: HorizonDays,
): number | null {
  if (horizon === 5) {
    return match.outcome_5d_pct;
  }
  if (horizon === 10) {
    return match.outcome_10d_pct;
  }
  return match.outcome_20d_pct;
}

function formatOutcomeClass(value: number | null): string {
  const sign = decimalSign(value);
  if (sign === 1) {
    return "text-emerald-400";
  }
  if (sign === -1) {
    return "text-rose-400";
  }
  return "text-[#A1A1AA]";
}

function correlationCellStyle(val: number): string {
  const abs = Math.min(1, Math.abs(val));
  if (val >= 0) {
    const alpha = (0.12 + abs * 0.55).toFixed(2);
    return `rgba(244, 63, 94, ${alpha})`;
  }
  const alpha = (0.12 + abs * 0.55).toFixed(2);
  return `rgba(16, 185, 129, ${alpha})`;
}

interface AnalogueMiniSvgProps {
  series: number[];
  matchIndex: number;
}

function AnalogueMiniSvg({ series, matchIndex }: AnalogueMiniSvgProps) {
  const width = 104;
  const height = 36;
  const padX = 4;
  const padY = 4;

  const { priorPath, forwardPath, splitX, forwardColor, baselineY } = useMemo(() => {
    if (series.length < 2) {
      return {
        priorPath: "",
        forwardPath: "",
        splitX: width / 2,
        forwardColor: "#A1A1AA",
        baselineY: height / 2,
      };
    }
    let min = series[0] ?? 100;
    let max = series[0] ?? 100;
    for (const v of series) {
      if (v < min) min = v;
      if (v > max) max = v;
    }
    const span = max - min;
    const safeSpan = span > 0.0001 ? span : 1;
    const xStep = (width - padX * 2) / Math.max(1, series.length - 1);
    const toX = (idx: number) => padX + idx * xStep;
    const toY = (val: number) =>
      height - padY - ((val - min) / safeSpan) * (height - padY * 2);

    const clampedSplit = Math.max(0, Math.min(series.length - 1, matchIndex));
    const buildPath = (start: number, end: number): string => {
      const parts: string[] = [];
      for (let i = start; i <= end; i += 1) {
        const val = series[i];
        if (val === undefined) continue;
        parts.push(`${parts.length === 0 ? "M" : "L"}${toX(i).toFixed(1)},${toY(val).toFixed(1)}`);
      }
      return parts.join(" ");
    };

    const lastVal = series[series.length - 1] ?? 100;
    const refVal = series[clampedSplit] ?? 100;

    return {
      priorPath: buildPath(0, clampedSplit),
      forwardPath: buildPath(clampedSplit, series.length - 1),
      splitX: toX(clampedSplit),
      forwardColor: lastVal >= 100 ? "#10b981" : "#f43f5e",
      baselineY: toY(refVal),
    };
  }, [series, matchIndex]);

  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      className="w-full h-[36px] block overflow-hidden"
      data-testid="ml-analogue-svg"
      aria-label="Мини-график исторического аналога"
    >
      <line
        x1={padX}
        y1={baselineY}
        x2={width - padX}
        y2={baselineY}
        stroke="#27272A"
        strokeWidth="0.75"
      />
      <line
        x1={splitX}
        y1={2}
        x2={splitX}
        y2={height - 2}
        stroke="#71717A"
        strokeWidth="1"
        strokeDasharray="2 2"
      />
      {priorPath && (
        <path
          d={priorPath}
          fill="none"
          stroke="#A1A1AA"
          strokeWidth="1.4"
          strokeLinejoin="round"
          strokeLinecap="round"
        />
      )}
      {forwardPath && (
        <path
          d={forwardPath}
          fill="none"
          stroke={forwardColor}
          strokeWidth="1.6"
          strokeLinejoin="round"
          strokeLinecap="round"
        />
      )}
    </svg>
  );
}

interface DistributionBarProps {
  stats: AnalogueHorizonStats;
}

function DistributionBar({ stats }: DistributionBarProps) {
  const minBound = Math.min(stats.p10_pct, -5);
  const maxBound = Math.max(stats.p90_pct, 5);
  const span = Math.max(1, maxBound - minBound);
  const toPct = (val: number) =>
    Math.min(100, Math.max(0, ((val - minBound) / span) * 100));

  const p10Pos = toPct(stats.p10_pct);
  const p50Pos = toPct(stats.p50_pct);
  const p90Pos = toPct(stats.p90_pct);
  const zeroPos = toPct(0);

  return (
    <div className="space-y-1">
      <div className="relative h-2.5 rounded bg-[#09090B] border border-[#27272A] overflow-hidden">
        <div
          className="absolute inset-y-0 w-px bg-[#3F3F46]/80"
          style={{ left: `${zeroPos.toFixed(1)}%` }}
        />
        <div
          className="absolute top-[2px] bottom-[2px] rounded-sm bg-white/[0.08] border border-white/[0.12]"
          style={{
            left: `${Math.min(p10Pos, p90Pos).toFixed(1)}%`,
            width: `${Math.max(2, Math.abs(p90Pos - p10Pos)).toFixed(1)}%`,
          }}
        />
        <div
          className="absolute top-0 bottom-0 w-[2px] bg-emerald-300"
          style={{ left: `${p50Pos.toFixed(1)}%` }}
        />
      </div>
      <div className="flex items-center justify-between text-[10px] font-num">
        <span className="text-rose-300">P10: {formatPercent(stats.p10_pct, true, 1)}</span>
        <span className="text-[#FAFAFA] font-medium">
          Медиана: {formatPercent(stats.p50_pct, true, 1)}
        </span>
        <span className="text-emerald-300">P90: {formatPercent(stats.p90_pct, true, 1)}</span>
      </div>
    </div>
  );
}

function buildNoiseAnnotations(stopNoise: StopNoiseView): ChartAnnotation[] {
  return [
    {
      price: stopNoise.noise_band_low,
      label: "Нижняя граница шума",
      kind: "noise_bound",
      color: "#f59e0b",
    },
    {
      price: stopNoise.noise_band_high,
      label: "Верхняя граница шума",
      kind: "noise_bound",
      color: "#f59e0b",
    },
    {
      price: stopNoise.safe_stop_price,
      label: "Безопасный стоп",
      kind: "stop_suggestion",
      color: "#10b981",
    },
  ];
}

export function MlDiagnosticsTab({
  ticker,
  regimes,
  selectionStartDate = null,
  selectionEndDate = null,
  mlStatus = null,
  hardware = null,
  onShowNoiseBound,
}: MlDiagnosticsTabProps) {
  const [diagnostics, setDiagnostics] = useState<TickerDiagnosticsResponse | null>(null);
  const [fetchedImoexRegime, setFetchedImoexRegime] = useState<MarketRegimeView | null>(null);
  const [portfolioDiag, setPortfolioDiag] = useState<PortfolioDiagnosticsView | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [horizon, setHorizon] = useState<HorizonDays>(10);
  const [stopInput, setStopInput] = useState("");
  const [stopError, setStopError] = useState<string | null>(null);
  const [checkingStop, setCheckingStop] = useState(false);

  const loadDiagnostics = useCallback(
    async (stopLoss?: string | null) => {
      if (stopLoss) {
        setCheckingStop(true);
      } else {
        setLoading(true);
      }
      setError(null);
      try {
        const res = await fetchTickerDiagnostics(ticker, {
          stop_loss: stopLoss ?? undefined,
          start_date: selectionStartDate ?? undefined,
          end_date: selectionEndDate ?? undefined,
        });
        setDiagnostics(res);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Ошибка загрузки ML-диагностики");
      } finally {
        setLoading(false);
        setCheckingStop(false);
      }
    },
    [ticker, selectionStartDate, selectionEndDate],
  );

  useEffect(() => {
    void loadDiagnostics(null);
  }, [loadDiagnostics]);

  useEffect(() => {
    let active = true;
    fetchPortfolioDiagnostics(60)
      .then((res) => {
        if (active) setPortfolioDiag(res);
      })
      .catch(() => {
        if (active) setPortfolioDiag(null);
      });
    return () => {
      active = false;
    };
  }, [ticker]);

  useEffect(() => {
    if (regimes?.IMOEX) {
      return;
    }
    let active = true;
    fetchMlRegimes()
      .then((list) => {
        if (!active) return;
        const found = list.find((item) => item.ticker === "IMOEX") ?? null;
        setFetchedImoexRegime(found);
      })
      .catch(() => {
        if (active) setFetchedImoexRegime(null);
      });
    return () => {
      active = false;
    };
  }, [regimes]);

  const tickerRegime = diagnostics?.regime ?? regimes?.[ticker] ?? null;
  const imoexRegime = regimes?.IMOEX ?? fetchedImoexRegime;
  const analogues = diagnostics?.analogues ?? null;
  const stopNoise = diagnostics?.stop_noise ?? null;
  const mode = diagnostics?.ml_status_mode ?? analogues?.mode ?? "feature_fallback";

  const selectedHorizonStats = useMemo(() => {
    if (!analogues?.horizons?.length) {
      return null;
    }
    return (
      analogues.horizons.find((h) => h.horizon_days === horizon) ??
      analogues.horizons[0] ??
      null
    );
  }, [analogues, horizon]);

  const handleCheckStop = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const normalized = normalizeDecimalField(stopInput);
    if (normalized === null) {
      setStopError("Введите цену");
      return;
    }
    setStopError(null);
    await loadDiagnostics(normalized);
  };

  const handleShowNoise = () => {
    if (!stopNoise || !onShowNoiseBound) {
      return;
    }
    onShowNoiseBound(buildNoiseAnnotations(stopNoise));
  };

  const hasSelection = Boolean(selectionStartDate && selectionEndDate);
  const topMatches = (analogues?.matches ?? []).slice(0, 5);
  const noiseProb = toChartNumber(stopNoise?.noise_hit_prob_pct) ?? 0;

  return (
    <div
      className="flex-1 min-h-0 flex flex-col overflow-hidden bg-[#111113]"
      data-testid="ml-diagnostics-tab"
    >
      {/* Top row: regime badges + mode pill + stop-loss noise checker */}
      <div className="shrink-0 border-b border-[#27272A] px-2.5 py-1.5 flex items-center justify-between gap-2 flex-wrap">
        <div className="flex items-center gap-1.5 min-w-0 flex-wrap">
          <span
            className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded border text-[11px] font-medium whitespace-nowrap ${regimeBadgeClass(
              tickerRegime?.regime,
            )}`}
            data-testid="ml-ticker-regime-badge"
          >
            <span className={`h-1.5 w-1.5 rounded-full ${regimeDotClass(tickerRegime?.regime)}`} />
            <span>{ticker}:</span>
            <span>{tickerRegime?.label_ru ?? "—"}</span>
          </span>

          <span
            className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded border text-[11px] whitespace-nowrap ${regimeBadgeClass(
              imoexRegime?.regime,
            )}`}
            data-testid="ml-imoex-regime-badge"
          >
            <span className={`h-1.5 w-1.5 rounded-full ${regimeDotClass(imoexRegime?.regime)}`} />
            <span>IMOEX:</span>
            <span>{imoexRegime?.label_ru ?? "—"}</span>
          </span>

          <span
            className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-white/[0.12] bg-white/[0.08] text-[10px] font-mono text-[#FAFAFA] whitespace-nowrap"
            data-testid="ml-mode-pill"
            title={`device: ${mlStatus?.device ?? hardware?.ml_device_policy ?? "cpu"}`}
          >
            <Cpu className="h-3 w-3" />
            {mode === "cnn_embedding" ? "1D-CNN" : "Fallback"}
          </span>

          {hasSelection && (
            <span
              className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-blue-500/25 bg-[#3B82F6]/[0.12] text-[10px] text-blue-400 whitespace-nowrap"
              data-testid="ml-selection-badge"
            >
              <Layers className="h-3 w-3" />
              Выделенный участок: {formatDateShort(selectionStartDate)} — {formatDateShort(selectionEndDate)}
            </span>
          )}
        </div>

        {/* Stop-loss noise checker */}
        <form
          onSubmit={(e) => void handleCheckStop(e)}
          className="flex items-center gap-1.5 shrink-0 flex-wrap"
        >
          <label className="flex items-center gap-1 text-[10px] text-[#A1A1AA] whitespace-nowrap">
            <span>Проверить стоп-лосс (₽)</span>
            <input
              type="text"
              inputMode="decimal"
              value={stopInput}
              onChange={(e) => {
                setStopInput(e.target.value);
                setStopError(null);
              }}
              placeholder="250,0"
              data-testid="ml-stop-input"
              className="w-[70px] h-[22px] px-1.5 rounded bg-[#09090B] border border-[#27272A] focus:border-white/[0.22] focus:outline-none text-right font-num text-[11px] text-[#FAFAFA]"
            />
          </label>
          <button
            type="submit"
            disabled={checkingStop}
            data-testid="ml-check-stop-btn"
            className="h-[22px] px-2 rounded border border-white/[0.12] bg-white/[0.08] text-[#FAFAFA] text-[11px] font-medium hover:bg-white/[0.08] disabled:opacity-45 cursor-pointer transition-colors whitespace-nowrap"
          >
            {checkingStop ? "…" : "Проверить"}
          </button>

          {stopNoise && (
            <div className="flex items-center gap-1.5 pl-1" data-testid="ml-stop-noise-result">
              <div className="w-[64px] h-2 rounded bg-[#09090B] border border-[#27272A] overflow-hidden">
                <div
                  className={`h-full ${noiseBarColor(noiseProb)}`}
                  style={{ width: `${Math.min(100, Math.max(0, noiseProb)).toFixed(0)}%` }}
                />
              </div>
              <span className={`text-[10px] font-num font-medium ${noiseTextColor(noiseProb)}`}>
                {formatPercent(stopNoise.noise_hit_prob_pct, false, 0)}
              </span>
              <span className="text-[10px] text-[#71717A] font-num hidden xl:inline">
                safe {formatPrice(stopNoise.safe_stop_price, 2)}
              </span>
            </div>
          )}

          <button
            type="button"
            disabled={!stopNoise || !onShowNoiseBound}
            onClick={handleShowNoise}
            data-testid="ml-show-noise-btn"
            className="h-[22px] px-2 rounded border border-amber-500/40 bg-amber-500/10 text-amber-200 text-[11px] hover:bg-amber-500/20 disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed transition-colors whitespace-nowrap"
          >
            На график
          </button>

          {stopError && <span className="text-[10px] text-rose-300">{stopError}</span>}
        </form>
      </div>

      {/* Main body */}
      {loading && !diagnostics ? (
        <div className="flex-1 flex items-center justify-center text-[11px] text-[#71717A]">
          Расчёт ML-диагностики для {ticker}…
        </div>
      ) : error && !diagnostics ? (
        <div className="flex-1 flex items-center justify-center text-[11px] text-rose-300 px-3">
          {error}
        </div>
      ) : (
        <div className="flex-1 min-h-0 overflow-y-auto px-2.5 py-2 grid grid-cols-1 lg:grid-cols-[1fr_240px] gap-2.5">
          {/* Left: Analogues */}
          <div className="min-w-0 space-y-2">
            <div className="rounded border border-[#27272A] bg-[#09090B]/70 p-2 space-y-2">
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <div className="flex items-center gap-2 min-w-0">
                  <span className="text-[11px] font-semibold text-[#FAFAFA]">
                    На что похожа текущая ситуация
                  </span>
                  {selectedHorizonStats && (
                    <span className="text-[10px] font-num text-[#A1A1AA] whitespace-nowrap">
                      +{formatPercent(selectedHorizonStats.positive_pct, false, 0)} положит. · MAE{" "}
                      {formatPercent(selectedHorizonStats.median_mae_pct, false, 1)}
                    </span>
                  )}
                </div>

                <div className="inline-flex items-center rounded border border-[#27272A] bg-[#09090B] p-0.5 gap-0.5">
                  {HORIZONS.map((h) => (
                    <button
                      key={h}
                      type="button"
                      onClick={() => setHorizon(h)}
                      data-testid={`ml-horizon-${h}`}
                      className={`h-[18px] px-2 rounded text-[10px] font-medium cursor-pointer transition-colors whitespace-nowrap ${
                        horizon === h
                          ? "bg-white/[0.08] text-[#FAFAFA] border border-white/[0.12]"
                          : "text-[#A1A1AA] hover:text-[#FAFAFA] border border-transparent"
                      }`}
                    >
                      {h} дн.
                    </button>
                  ))}
                </div>
              </div>

              {selectedHorizonStats ? (
                <DistributionBar stats={selectedHorizonStats} />
              ) : (
                <div className="text-[11px] text-[#71717A]">
                  Недостаточно данных для распределения горизонтов.
                </div>
              )}

              {analogues?.summary_ru && (
                <p className="text-[10px] text-[#A1A1AA] leading-snug">{analogues.summary_ru}</p>
              )}
            </div>

            {/* Top-5 analogues */}
            <div
              className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-5 gap-1.5"
              data-testid="ml-analogues-list"
            >
              {topMatches.map((match) => {
                const outcome = outcomeForHorizon(match, horizon);
                return (
                  <div
                    key={`${match.ticker}-${match.date}`}
                    className="rounded border border-[#27272A] bg-[#09090B]/80 p-1.5 min-w-0 flex flex-col gap-1"
                  >
                    <div className="flex items-center justify-between gap-1 text-[10px]">
                      <span className="font-semibold text-[#FAFAFA] truncate">{match.ticker}</span>
                      <span className="font-num text-[#FAFAFA] shrink-0">
                        {formatPercent(match.similarity_pct, false, 0)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-1 text-[10px] font-num">
                      <span className="text-[#71717A] truncate">
                        {formatDateShort(match.date)}
                      </span>
                      <span className={`font-medium shrink-0 ${formatOutcomeClass(outcome)}`}>
                        {formatPercent(outcome, true, 1)}
                      </span>
                    </div>
                    <AnalogueMiniSvg
                      series={match.preview_series}
                      matchIndex={match.match_index}
                    />
                  </div>
                );
              })}
              {topMatches.length === 0 && (
                <div className="col-span-full text-[11px] text-[#71717A] py-2">
                  Исторические аналоги не найдены.
                </div>
              )}
            </div>
          </div>

          {/* Right: Portfolio correlations */}
          <div className="rounded border border-[#27272A] bg-[#09090B]/70 p-2 flex flex-col gap-1.5 min-w-0">
            <div className="flex items-center justify-between gap-1">
              <span className="text-[11px] font-semibold text-[#FAFAFA] truncate">
                Корреляции портфеля
              </span>
              {portfolioDiag && portfolioDiag.tickers.length > 0 && (
                <span className="text-[10px] font-num text-[#A1A1AA] shrink-0">
                  avg {formatPrice(portfolioDiag.avg_correlation, 2)}
                </span>
              )}
            </div>

            {!portfolioDiag || portfolioDiag.tickers.length === 0 ? (
              <div className="flex-1 flex flex-col items-center justify-center text-center text-[11px] text-[#71717A] py-3 gap-1">
                <ShieldAlert className="h-4 w-4 text-[#3F3F46]" />
                <span>Нет открытых позиций для матрицы корреляций</span>
              </div>
            ) : (
              <>
                {portfolioDiag.diversification_warning && (
                  <div
                    className="flex items-start gap-1.5 px-1.5 py-1 rounded border border-amber-500/40 bg-amber-500/10 text-[10px] text-amber-200 leading-tight"
                    data-testid="ml-diversification-warning"
                  >
                    <AlertTriangle className="h-3 w-3 shrink-0 mt-0.5 text-amber-300" />
                    <span>
                      {portfolioDiag.warning_text_ru ??
                        "Высокая корреляция позиций (> 0,75)"}
                    </span>
                  </div>
                )}

                <div className="overflow-x-auto">
                  <div
                    className="grid gap-px text-[9px] font-num"
                    style={{
                      gridTemplateColumns: `38px repeat(${portfolioDiag.tickers.length}, minmax(26px, 1fr))`,
                    }}
                    data-testid="ml-corr-matrix"
                  >
                    <div />
                    {portfolioDiag.tickers.map((tk) => (
                      <div
                        key={`h-${tk}`}
                        className="text-center text-[#A1A1AA] truncate px-0.5"
                      >
                        {tk.slice(0, 4)}
                      </div>
                    ))}
                    {portfolioDiag.tickers.map((rowTk, rIdx) => (
                      <div key={`row-${rowTk}`} className="contents">
                        <div className="text-[#A1A1AA] truncate pr-1 flex items-center">
                          {rowTk.slice(0, 5)}
                        </div>
                        {portfolioDiag.tickers.map((colTk, cIdx) => {
                          const cellVal = portfolioDiag.matrix[rIdx]?.[cIdx] ?? 0;
                          return (
                            <div
                              key={`${rowTk}-${colTk}`}
                              className="h-[22px] rounded-sm flex items-center justify-center text-[#FAFAFA]"
                              style={{ backgroundColor: correlationCellStyle(cellVal) }}
                              title={`${rowTk} / ${colTk}: ${formatPrice(cellVal, 2)}`}
                            >
                              {formatPrice(cellVal, 2)}
                            </div>
                          );
                        })}
                      </div>
                    ))}
                  </div>
                </div>

                {portfolioDiag.sector_concentration.length > 0 && (
                  <div className="flex flex-wrap gap-1 pt-0.5">
                    {portfolioDiag.sector_concentration.map((sec) => (
                      <span
                        key={sec.sector}
                        className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-[#27272A] bg-[#09090B] text-[9px] text-[#A1A1AA]"
                      >
                        <span className="truncate max-w-[90px]">{sec.sector}</span>
                        <span className="font-num text-[#FAFAFA]">
                          {formatPercent(sec.weight_pct, false, 0)}
                        </span>
                      </span>
                    ))}
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
