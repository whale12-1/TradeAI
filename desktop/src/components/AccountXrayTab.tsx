import { useCallback, useEffect, useMemo, useState, type MouseEvent } from "react";
import {
  AlertCircle,
  AlertTriangle,
  Brain,
  Database,
  Loader2,
  RefreshCw,
  Sparkles,
  Trash2,
  TrendingUp,
  X,
} from "lucide-react";
import {
  clearXrayTrades,
  fetchXraySummary,
  importXrayDemo,
  importXrayPaper,
  importXrayTinvest,
  trainXrayMetaModel,
} from "../lib/api";
import {
  decimalSign,
  formatDateShort,
  formatPercent,
  formatPrice,
  formatRub,
  formatSignedRub,
  toChartNumber,
} from "../lib/format";
import type {
  XrayEquityPoint,
  XrayLeak,
  XrayModelStatus,
  XraySegmentRow,
  XraySummaryResponse,
} from "../types/api";

import { PostTradePanel } from "./PostTradePanel";

export interface AccountXrayTabProps {
  expanded?: boolean;
  onJournalEvent?: (level: "info" | "warn" | "ok", text: string) => void;
  onModelTrained?: (summary: XraySummaryResponse) => void;
}

type BusyAction = "demo" | "tinvest" | "paper" | "train" | "clear" | null;

function formatEngineBadge(engine: string | null | undefined): string {
  if (!engine) {
    return "ML";
  }
  const lower = engine.toLowerCase();
  if (lower.includes("catboost")) {
    return "CatBoost";
  }
  if (lower.includes("hgb") || lower.includes("hist")) {
    return "HGB";
  }
  return engine;
}

function formatTrainDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) {
    return "—";
  }
  if (ms >= 1000) {
    const secStr = new Intl.NumberFormat("ru-RU", {
      minimumFractionDigits: 1,
      maximumFractionDigits: 1,
    }).format(ms / 1000);
    return `${secStr}\u00A0с`;
  }
  return `${new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 }).format(ms)}\u00A0мс`;
}

function formatMetricRatio(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  return new Intl.NumberFormat("ru-RU", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(value);
}

function formatAccuracyPct(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  // Backend may report 0..1 ratio or 0..100 percentage.
  const pctValue = value <= 1 ? value * 100 : value;
  return `${new Intl.NumberFormat("ru-RU", {
    minimumFractionDigits: 1,
    maximumFractionDigits: 1,
  }).format(pctValue)}%`;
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

function extractErrorMessage(err: unknown): string {
  if (err instanceof Error && err.message.trim()) {
    return err.message;
  }
  return "Не удалось выполнить запрос. Проверьте подключение backend.";
}

interface XrayEquityCurveProps {
  points: XrayEquityPoint[];
  expanded: boolean;
  excludedTradesCount: number;
}

function XrayEquityCurve({
  points,
  expanded,
  excludedTradesCount,
}: XrayEquityCurveProps) {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const width = 640;
  const height = expanded ? 220 : 160;
  const padLeft = 10;
  const padRight = 10;
  const padTop = 14;
  const padBottom = 18;

  const chart = useMemo(() => {
    if (points.length === 0) {
      return null;
    }
    const actualVals = points.map((p) => toChartNumber(p.actual_equity_rub) ?? 0);
    const filteredVals = points.map((p) => toChartNumber(p.filtered_equity_rub) ?? 0);
    let min = Math.min(0, ...actualVals, ...filteredVals);
    let max = Math.max(0, ...actualVals, ...filteredVals);
    if (max - min < 1) {
      min -= 100;
      max += 100;
    }
    const span = max - min;
    const innerW = width - padLeft - padRight;
    const innerH = height - padTop - padBottom;
    const denom = Math.max(1, points.length - 1);
    const toX = (i: number) => (points.length === 1 ? width / 2 : padLeft + (i / denom) * innerW);
    const toY = (v: number) => height - padBottom - ((v - min) / span) * innerH;

    const actualCoords = actualVals.map((v, i) => ({ x: toX(i), y: toY(v) }));
    const filteredCoords = filteredVals.map((v, i) => ({ x: toX(i), y: toY(v) }));
    const zeroY = toY(0);

    const buildPath = (coords: Array<{ x: number; y: number }>) =>
      coords
        .map((c, idx) => `${idx === 0 ? "M" : "L"}${c.x.toFixed(1)},${c.y.toFixed(1)}`)
        .join(" ");

    const actualPath = buildPath(actualCoords);
    const filteredPath = buildPath(filteredCoords);

    const firstCoord = filteredCoords[0];
    const lastCoord = filteredCoords[filteredCoords.length - 1];
    const areaPath =
      firstCoord && lastCoord
        ? `${filteredPath} L${lastCoord.x.toFixed(1)},${zeroY.toFixed(1)} L${firstCoord.x.toFixed(1)},${zeroY.toFixed(1)} Z`
        : "";

    return {
      actualCoords,
      filteredCoords,
      actualPath,
      filteredPath,
      areaPath,
      zeroY,
      min,
      max,
    };
  }, [points, height]);

  const handleMouseMove = (event: MouseEvent<SVGSVGElement>) => {
    if (!chart || points.length === 0) {
      return;
    }
    const rect = event.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) {
      return;
    }
    const relX = ((event.clientX - rect.left) / rect.width) * width;
    const innerW = width - padLeft - padRight;
    const norm = Math.min(1, Math.max(0, (relX - padLeft) / Math.max(1, innerW)));
    const idx = Math.round(norm * Math.max(0, points.length - 1));
    setHoverIdx(idx);
  };

  if (!chart) {
    return (
      <div className="rounded border border-[#27272A] bg-[#09090B] px-3 py-6 text-center text-[11px] text-[#71717A]">
        Недостаточно точек для построения кривой капитала.
      </div>
    );
  }

  const activePoint = hoverIdx !== null ? points[hoverIdx] : undefined;
  const activeActualCoord = hoverIdx !== null ? chart.actualCoords[hoverIdx] : undefined;
  const activeFilteredCoord = hoverIdx !== null ? chart.filteredCoords[hoverIdx] : undefined;
  const tooltipAlignRight = activeFilteredCoord !== undefined && activeFilteredCoord.x > width * 0.6;

  return (
    <div className="rounded-md border border-[#27272A] bg-[#09090B] px-2.5 py-2 space-y-1.5">
      <div className="flex items-center justify-between gap-2 flex-wrap text-[10px]">
        <div className="flex items-center gap-3">
          <span className="font-semibold text-[#FAFAFA]">Кривая Net P&L</span>
          <span className="inline-flex items-center gap-1 text-[#A1A1AA]">
            <span className="inline-block w-3 h-0.5 border-t border-dashed border-[#A1A1AA]" />
            Факт
          </span>
          <span className="inline-flex items-center gap-1 text-emerald-300">
            <span className="inline-block w-3 h-0.5 bg-emerald-400 rounded-full" />
            Без топ-2 утечек
          </span>
        </div>
        {excludedTradesCount > 0 && (
          <span className="text-[10px] text-[#71717A] font-num">
            исключено {excludedTradesCount} сд.
          </span>
        )}
      </div>

      <div className="relative w-full">
        <svg
          data-testid="xray-equity-svg"
          viewBox={`0 0 ${width} ${height}`}
          preserveAspectRatio="xMidYMid meet"
          className="w-full h-auto block select-none cursor-crosshair"
          onMouseMove={handleMouseMove}
          onMouseLeave={() => setHoverIdx(null)}
          role="img"
          aria-label="Кривая капитала: Факт против Без топ-2 утечек"
        >
          <defs>
            <linearGradient id="xrayFilteredGrad" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="#10b981" stopOpacity="0.22" />
              <stop offset="100%" stopColor="#10b981" stopOpacity="0.01" />
            </linearGradient>
          </defs>

          {/* Horizontal zero line */}
          <line
            x1={padLeft}
            x2={width - padRight}
            y1={chart.zeroY}
            y2={chart.zeroY}
            stroke="#27272A"
            strokeWidth="1"
            strokeDasharray="3 3"
          />
          <text
            x={padLeft + 2}
            y={Math.max(10, chart.zeroY - 3)}
            fill="#71717A"
            fontSize="9"
            fontFamily="ui-monospace, SFMono-Regular, monospace"
          >
            0 ₽
          </text>

          {/* Subtle gradient area under filtered curve */}
          {chart.areaPath && (
            <path d={chart.areaPath} fill="url(#xrayFilteredGrad)" />
          )}

          {/* Actual P&L curve */}
          <path
            d={chart.actualPath}
            fill="none"
            stroke="#A1A1AA"
            strokeWidth="1.5"
            strokeDasharray="4 3"
            strokeLinejoin="round"
            strokeLinecap="round"
          />

          {/* Filtered ("without top-2 leaks") curve */}
          <path
            d={chart.filteredPath}
            fill="none"
            stroke="#10b981"
            strokeWidth="2"
            strokeLinejoin="round"
            strokeLinecap="round"
          />

          {/* Hover crosshair & markers */}
          {activeFilteredCoord && activeActualCoord && (
            <g>
              <line
                x1={activeFilteredCoord.x}
                x2={activeFilteredCoord.x}
                y1={padTop}
                y2={height - padBottom}
                stroke="#3F3F46"
                strokeWidth="1"
                strokeDasharray="2 2"
              />
              <circle
                cx={activeActualCoord.x}
                cy={activeActualCoord.y}
                r="3"
                fill="#A1A1AA"
                stroke="#09090B"
                strokeWidth="1"
              />
              <circle
                cx={activeFilteredCoord.x}
                cy={activeFilteredCoord.y}
                r="3.5"
                fill="#10b981"
                stroke="#09090B"
                strokeWidth="1"
              />
            </g>
          )}
        </svg>

        {activePoint && activeFilteredCoord && (
          <div
            data-testid="xray-equity-tooltip"
            className="pointer-events-none absolute top-1.5 z-10 rounded border border-[#27272A] bg-[#111113]/95 px-2 py-1.5 text-[10px] shadow-lg backdrop-blur-sm space-y-0.5 min-w-[150px]"
            style={tooltipAlignRight ? { left: "8px" } : { right: "8px" }}
          >
            <div className="flex items-center justify-between gap-2 text-[#A1A1AA] font-num">
              <span>#{activePoint.idx}</span>
              <span>{formatDateShort(activePoint.ts)}</span>
            </div>
            <div className="flex items-center justify-between gap-3">
              <span className="text-[#A1A1AA]">Факт</span>
              <span className={`font-num font-medium ${signedColorClass(activePoint.actual_equity_rub)}`}>
                {formatSignedRub(activePoint.actual_equity_rub)}
              </span>
            </div>
            <div className="flex items-center justify-between gap-3">
              <span className="text-emerald-300">Без утечек</span>
              <span className={`font-num font-semibold ${signedColorClass(activePoint.filtered_equity_rub)}`}>
                {formatSignedRub(activePoint.filtered_equity_rub)}
              </span>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

function LeakCards({ leaks }: { leaks: XrayLeak[] }) {
  const topLeaks = leaks.slice(0, 3);
  return (
    <div className="rounded-md border border-[#27272A] bg-[#09090B] px-2.5 py-2 space-y-1.5 min-w-0">
      <div className="flex items-center justify-between gap-2">
        <span className="text-[10px] font-semibold uppercase tracking-wider text-[#A1A1AA] flex items-center gap-1">
          <AlertTriangle className="h-3 w-3 text-rose-400 shrink-0" />
          Главные утечки P&amp;L
        </span>
        <span className="text-[10px] text-[#71717A] font-num">{topLeaks.length}</span>
      </div>
      {topLeaks.length === 0 ? (
        <div className="text-[10px] text-[#71717A] py-2">
          Явных убыточных сегментов не найдено.
        </div>
      ) : (
        <div className="space-y-1.5">
          {topLeaks.map((leak) => (
            <div
              key={leak.id}
              data-testid="xray-leak-card"
              title={leak.description_ru}
              className="rounded border border-rose-500/25 bg-rose-500/8 px-2 py-1.5 flex items-center justify-between gap-2 min-w-0"
            >
              <div className="min-w-0">
                <div className="text-[11px] font-medium text-[#FAFAFA] truncate">
                  {leak.title_ru}
                </div>
                <div className="text-[10px] text-[#A1A1AA] font-num flex items-center gap-2">
                  <span>{leak.trades_count} сделок</span>
                  <span className="text-[#27272A]">•</span>
                  <span>WR {formatPercent(leak.win_rate_pct, false, 0)}</span>
                </div>
              </div>
              <div className="text-[11px] font-semibold font-num text-rose-400 shrink-0 text-right">
                {formatSignedRub(leak.net_pnl_rub)}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function SessionBars({ rows }: { rows: XraySegmentRow[] }) {
  const maxAbs = useMemo(() => {
    let m = 0;
    for (const r of rows) {
      const v = Math.abs(toChartNumber(r.net_pnl_rub) ?? 0);
      if (v > m) {
        m = v;
      }
    }
    return m;
  }, [rows]);

  return (
    <div className="rounded-md border border-[#27272A] bg-[#09090B] px-2.5 py-2 space-y-1.5 min-w-0">
      <div className="flex items-center justify-between gap-2">
        <span className="text-[10px] font-semibold uppercase tracking-wider text-[#A1A1AA]">
          Сессии МСК
        </span>
        <span className="text-[10px] text-[#71717A] font-num">{rows.length}</span>
      </div>
      {rows.length === 0 ? (
        <div className="text-[10px] text-[#71717A] py-2">
          Нет данных по торговым сессиям.
        </div>
      ) : (
        <div className="space-y-1.5">
          {rows.map((row) => {
            const val = toChartNumber(row.net_pnl_rub) ?? 0;
            const sign = decimalSign(row.net_pnl_rub);
            const widthPct = maxAbs > 0 ? Math.min(100, (Math.abs(val) / maxAbs) * 100) : 0;
            const isPos = sign === 1;
            const isNeg = sign === -1;

            return (
              <div
                key={row.key}
                data-testid={`xray-session-row-${row.key}`}
                className="grid grid-cols-[minmax(80px,118px)_1fr_auto] items-center gap-2 text-[10px]"
              >
                <div className="min-w-0">
                  <div className="text-[#FAFAFA] truncate font-medium">{row.label_ru}</div>
                  <div className="text-[9.5px] text-[#71717A] font-num">
                    {row.trades_count} сд. · WR {formatPercent(row.win_rate_pct, false, 0)}
                  </div>
                </div>
                <div className="relative h-3 rounded-sm bg-[#111113] border border-[#27272A]/80 overflow-hidden flex items-center">
                  {/* Center zero divider */}
                  <div className="absolute left-1/2 top-0 bottom-0 w-px bg-[#27272A]" />
                  {isPos && (
                    <div
                      className="absolute left-1/2 h-full bg-emerald-500/65 rounded-r-sm transition-all"
                      style={{ width: `${(widthPct / 2).toFixed(1)}%` }}
                    />
                  )}
                  {isNeg && (
                    <div
                      className="absolute right-1/2 h-full bg-rose-500/65 rounded-l-sm transition-all"
                      style={{ width: `${(widthPct / 2).toFixed(1)}%` }}
                    />
                  )}
                </div>
                <div
                  className={`font-num font-semibold text-right min-w-[78px] ${
                    isPos ? "text-emerald-400" : isNeg ? "text-rose-400" : "text-[#A1A1AA]"
                  }`}
                >
                  {formatSignedRub(row.net_pnl_rub)}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

function ModelStatusStrip({ status }: { status: XrayModelStatus }) {
  const isTrained = status.is_trained || status.status === "trained";
  if (!isTrained) {
    return null;
  }
  const engineLabel = formatEngineBadge(status.engine);
  const valSavedSign = decimalSign(status.val_pnl_saved_rub);

  return (
    <div
      data-testid="xray-model-status"
      className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded border border-white/[0.12] bg-white/[0.08] px-2.5 py-1.5 text-[10px]"
    >
      <span
        data-testid="xray-model-engine-badge"
        className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-white/[0.12] bg-white/[0.08] text-[#FAFAFA] font-semibold font-mono text-[9.5px]"
      >
        <Brain className="h-2.5 w-2.5" />
        {engineLabel}
      </span>
      <span className="text-[#A1A1AA] font-num">
        Обучено: <strong className="text-[#FAFAFA]">{status.trades_count}</strong> сд.
      </span>
      <span className="text-[#A1A1AA] font-num">
        Время: <strong className="text-[#FAFAFA]">{formatTrainDuration(status.train_time_ms)}</strong>
      </span>
      <span className="text-[#A1A1AA] font-num">
        OOS ROC-AUC:{" "}
        <strong className="text-[#FAFAFA]" data-testid="xray-model-auc">
          {formatMetricRatio(status.val_auc)}
        </strong>
      </span>
      <span className="text-[#A1A1AA] font-num">
        Accuracy:{" "}
        <strong className="text-[#FAFAFA]">{formatAccuracyPct(status.val_accuracy)}</strong>
      </span>
      <span className="text-[#A1A1AA] font-num">
        Вал. экономия:{" "}
        <strong
          className={
            valSavedSign === 1
              ? "text-emerald-400"
              : valSavedSign === -1
                ? "text-rose-400"
                : "text-[#FAFAFA]"
          }
        >
          {formatSignedRub(status.val_pnl_saved_rub)}
        </strong>
      </span>
    </div>
  );
}

export function AccountXrayTab({
  expanded = false,
  onJournalEvent,
  onModelTrained,
}: AccountXrayTabProps) {
  const [summary, setSummary] = useState<XraySummaryResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [busy, setBusy] = useState<BusyAction>(null);
  const [error, setError] = useState<string | null>(null);

  const loadSummary = useCallback(async () => {
    setLoading(true);
    try {
      const data = await fetchXraySummary();
      setSummary(data);
      setError(null);
    } catch (err) {
      setError(extractErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    const run = async () => {
      try {
        const data = await fetchXraySummary();
        if (active) {
          setSummary(data);
          setError(null);
        }
      } catch (err) {
        if (active) {
          setError(extractErrorMessage(err));
        }
      } finally {
        if (active) {
          setLoading(false);
        }
      }
    };
    void run();
    return () => {
      active = false;
    };
  }, []);

  const handleAction = async (
    action: Exclude<BusyAction, null>,
    fn: () => Promise<XraySummaryResponse>,
    okText: (res: XraySummaryResponse) => string,
  ) => {
    setBusy(action);
    setError(null);
    try {
      const res = await fn();
      setSummary(res);
      onJournalEvent?.("ok", okText(res));
      if (action === "train") {
        onModelTrained?.(res);
      }
    } catch (err) {
      const msg = extractErrorMessage(err);
      setError(msg);
      onJournalEvent?.("warn", `Рентген счёта: ${msg}`);
    } finally {
      setBusy(null);
    }
  };

  const totalTrades = summary?.total_trades ?? 0;
  const minTrades = summary?.model_status.min_trades ?? 30;
  const canTrain = totalTrades >= minTrades && busy === null;
  const trainTooltip =
    totalTrades < minTrades
      ? `Нужно минимум ${minTrades} сделок для обучения личного ML (сейчас ${totalTrades})`
      : "Обучить персональную мета-модель фильтрации убыточных сделок (out-of-sample)";

  const actualSign = decimalSign(summary?.actual_net_pnl_rub);
  const filteredSign = decimalSign(summary?.what_if.filtered_net_pnl_rub);
  const savedSign = decimalSign(summary?.what_if.saved_rub);

  return (
    <div
      data-testid="account-xray-tab"
      className="h-full min-h-0 flex flex-col overflow-y-auto overflow-x-hidden px-3 py-2 space-y-2 text-[11px] bg-[#111113]"
    >
      {/* Source Action Bar */}
      <div className="flex flex-wrap items-center justify-between gap-1.5 shrink-0">
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            disabled={busy !== null}
            onClick={() =>
              void handleAction(
                "demo",
                () => importXrayDemo(180),
                (res) => `Рентген: загружено демо MOEX (${res.total_trades} сделок)`,
              )
            }
            data-testid="xray-import-demo-btn"
            className="h-6 px-2 rounded border border-[#27272A] bg-[#18181B] hover:border-white/[0.18] hover:text-[#FAFAFA] text-[#FAFAFA] text-[10.5px] font-medium inline-flex items-center gap-1 transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
          >
            {busy === "demo" ? (
              <Loader2 className="h-3 w-3 animate-spin text-[#FAFAFA]" />
            ) : (
              <Sparkles className="h-3 w-3 text-[#FAFAFA]" />
            )}
            Демо (180 сделок MOEX)
          </button>

          <button
            type="button"
            disabled={busy !== null}
            onClick={() =>
              void handleAction(
                "tinvest",
                () => importXrayTinvest(180),
                (res) => `Рентген: импорт из Т-Инвестиций (всего ${res.total_trades} сд.)`,
              )
            }
            data-testid="xray-import-tinvest-btn"
            className="h-6 px-2 rounded border border-[#27272A] bg-[#18181B] hover:border-amber-500/50 hover:text-amber-200 text-[#FAFAFA] text-[10.5px] font-medium inline-flex items-center gap-1 transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
          >
            {busy === "tinvest" ? (
              <Loader2 className="h-3 w-3 animate-spin text-amber-400" />
            ) : (
              <Database className="h-3 w-3 text-amber-400" />
            )}
            Из Т-Инвестиций (Read-Only)
          </button>

          <button
            type="button"
            disabled={busy !== null}
            onClick={() =>
              void handleAction(
                "paper",
                () => importXrayPaper(),
                (res) => `Рентген: импорт из Paper (всего ${res.total_trades} сд.)`,
              )
            }
            data-testid="xray-import-paper-btn"
            className="h-6 px-2 rounded border border-[#27272A] bg-[#18181B] hover:border-white/[0.18] hover:text-[#FAFAFA] text-[#FAFAFA] text-[10.5px] font-medium inline-flex items-center gap-1 transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
          >
            {busy === "paper" ? (
              <Loader2 className="h-3 w-3 animate-spin text-blue-400" />
            ) : (
              <RefreshCw className="h-3 w-3 text-blue-400" />
            )}
            Из Paper
          </button>
        </div>

        <div className="flex items-center gap-1.5">
          <button
            type="button"
            disabled={!canTrain}
            title={trainTooltip}
            onClick={() =>
              void handleAction(
                "train",
                () => trainXrayMetaModel(),
                (res) =>
                  `Личный ML обучен (${formatEngineBadge(res.model_status.engine)}, AUC ${formatMetricRatio(res.model_status.val_auc)})`,
              )
            }
            data-testid="xray-train-btn"
            className={`h-6 px-2.5 rounded border text-[10.5px] font-semibold inline-flex items-center gap-1 transition-colors whitespace-nowrap ${
              canTrain
                ? "border-white/[0.12] bg-white/[0.08] hover:bg-white/[0.08] text-white cursor-pointer"
                : "border-[#27272A] bg-[#18181B] text-[#71717A] cursor-not-allowed"
            }`}
          >
            {busy === "train" ? (
              <Loader2 className="h-3 w-3 animate-spin" />
            ) : (
              <Brain className="h-3 w-3" />
            )}
            Обучить личный ML
          </button>

          {summary?.has_trades && (
            <button
              type="button"
              disabled={busy !== null}
              title="Очистить загруженные сделки рентгена"
              aria-label="Очистить сделки рентгена"
              onClick={() =>
                void handleAction(
                  "clear",
                  () => clearXrayTrades(),
                  () => "Рентген: история сделок очищена",
                )
              }
              data-testid="xray-clear-btn"
              className="h-6 w-6 rounded border border-[#27272A] bg-[#09090B] hover:border-rose-500/50 hover:text-rose-300 text-[#71717A] inline-flex items-center justify-center transition-colors cursor-pointer disabled:opacity-50"
            >
              {busy === "clear" ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <Trash2 className="h-3 w-3" />
              )}
            </button>
          )}
        </div>
      </div>

      {/* Inline error banner */}
      {error && (
        <div
          role="alert"
          data-testid="xray-error-banner"
          className="flex items-start justify-between gap-2 rounded border border-rose-500/45 bg-rose-500/12 px-2.5 py-1.5 text-[10.5px] text-rose-200 shrink-0"
        >
          <div className="flex items-start gap-1.5 min-w-0">
            <AlertCircle className="h-3.5 w-3.5 shrink-0 text-rose-400 mt-0.5" />
            <span className="break-words">{error}</span>
          </div>
          <button
            type="button"
            onClick={() => setError(null)}
            aria-label="Скрыть ошибку"
            className="text-rose-300/80 hover:text-rose-100 cursor-pointer shrink-0"
          >
            <X className="h-3 w-3" />
          </button>
        </div>
      )}

      {/* Trained Model Metrics Strip */}
      {summary?.model_status && <ModelStatusStrip status={summary.model_status} />}

      {/* Loading / Empty / Main Content */}
      {loading ? (
        <div className="flex-1 flex items-center justify-center gap-2 text-[#A1A1AA] py-6">
          <Loader2 className="h-4 w-4 animate-spin text-[#FAFAFA]" />
          <span>Загрузка рентгена счёта…</span>
        </div>
      ) : !summary || !summary.has_trades ? (
        <div
          data-testid="xray-empty-state"
          className="flex-1 min-h-[120px] rounded-md border border-dashed border-[#27272A] bg-[#09090B]/70 px-4 py-5 flex flex-col items-center justify-center text-center gap-2"
        >
          <TrendingUp className="h-6 w-6 text-[#FAFAFA]" />
          <div className="text-[12px] font-semibold text-[#FAFAFA]">
            Нет сделок для рентгена счёта
          </div>
          <p className="text-[10.5px] text-[#A1A1AA] max-w-[460px] leading-relaxed">
            Импортируйте историю из Т-Инвестиций (read-only), Paper-счёта или загрузите демо-набор MOEX выше, чтобы увидеть главные утечки P&amp;L, What-If экономию и обучить персональную ML-модель.
          </p>
          {error && (
            <button
              type="button"
              onClick={() => void loadSummary()}
              className="mt-1 h-6 px-2.5 rounded border border-[#27272A] bg-[#18181B] hover:border-white/[0.18] text-[10px] text-[#FAFAFA] cursor-pointer"
            >
              Повторить загрузку
            </button>
          )}
        </div>
      ) : (
        <div className="space-y-2 pb-1">
          {/* KPI + What-If Strip */}
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-1.5">
            <KpiCard
              label="Факт Net P&L"
              value={formatSignedRub(summary.actual_net_pnl_rub)}
              valueClass={
                actualSign === 1
                  ? "text-emerald-400"
                  : actualSign === -1
                    ? "text-rose-400"
                    : "text-[#FAFAFA]"
              }
              sub={`${summary.total_trades} сделок`}
              testId="xray-kpi-actual"
            />
            <KpiCard
              label="Без топ-2 утечек"
              value={formatSignedRub(summary.what_if.filtered_net_pnl_rub)}
              valueClass={
                filteredSign === 1
                  ? "text-emerald-300"
                  : filteredSign === -1
                    ? "text-rose-300"
                    : "text-[#FAFAFA]"
              }
              highlight={savedSign === 1}
              sub={`Экономия: ${formatSignedRub(summary.what_if.saved_rub)}`}
              subClass={
                savedSign === 1
                  ? "text-emerald-400"
                  : savedSign === -1
                    ? "text-rose-400"
                    : "text-[#A1A1AA]"
              }
              testId="xray-kpi-whatif"
            />
            <KpiCard
              label="Win Rate"
              value={formatPercent(summary.win_rate_pct, false, 1)}
              valueClass="text-[#FAFAFA]"
              sub={`${summary.win_count}W / ${summary.loss_count}L`}
              testId="xray-kpi-wr"
            />
            <KpiCard
              label="Profit Factor"
              value={formatPrice(summary.profit_factor, 2)}
              valueClass="text-[#FAFAFA]"
              sub={`Ср. удерж. ${new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 }).format(summary.avg_hold_minutes)} мин`}
              testId="xray-kpi-pf"
            />
            <KpiCard
              label="Комиссии"
              value={formatRub(summary.total_commission_rub)}
              valueClass="text-amber-300"
              sub={`Gross ${formatSignedRub(summary.gross_pnl_rub)}`}
              testId="xray-kpi-comm"
            />
          </div>

          {/* Native SVG Equity Curve */}
          <XrayEquityCurve
            points={summary.what_if.equity_curve}
            expanded={expanded}
            excludedTradesCount={summary.what_if.excluded_trades_count}
          />

          {/* Leaks + Sessions */}
          <div className={`grid gap-2 ${expanded ? "grid-cols-1 md:grid-cols-2" : "grid-cols-1 lg:grid-cols-2"}`}>
            <LeakCards leaks={summary.leaks} />
            <SessionBars rows={summary.by_session} />
          </div>

          <PostTradePanel />
        </div>
      )}
    </div>
  );
}

interface KpiCardProps {
  label: string;
  value: string;
  valueClass: string;
  sub?: string;
  subClass?: string;
  highlight?: boolean;
  testId?: string;
}

function KpiCard({
  label,
  value,
  valueClass,
  sub,
  subClass = "text-[#71717A]",
  highlight = false,
  testId,
}: KpiCardProps) {
  return (
    <div
      data-testid={testId}
      className={`rounded-md border px-2 py-1.5 min-w-0 ${
        highlight
          ? "border-emerald-500/35 bg-emerald-500/8"
          : "border-[#27272A] bg-[#09090B]"
      }`}
    >
      <div className="text-[9.5px] uppercase tracking-wider text-[#71717A] truncate">
        {label}
      </div>
      <div className={`text-[12.5px] font-semibold font-num truncate ${valueClass}`}>
        {value}
      </div>
      {sub && (
        <div className={`text-[9.5px] font-num truncate ${subClass}`}>{sub}</div>
      )}
    </div>
  );
}
