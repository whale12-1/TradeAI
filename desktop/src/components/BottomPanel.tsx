import { useMemo, useState } from "react";
import { Cpu, Database, FlaskConical, ScrollText } from "lucide-react";
import {
  formatPercent,
  formatPrice,
  formatRub,
  formatTimeShort,
  formatVolume,
  toChartNumber,
} from "../lib/format";
import type {
  HardwareTelemetry,
  MarketStats,
  MlDiagnosticsStatus,
  Orderbook,
  OrderbookLevel,
} from "../types/api";

type BottomTab = "orderbook" | "ml" | "backtest" | "journal";

export interface SessionEvent {
  id: number;
  ts: string;
  level: "info" | "warn" | "ok";
  text: string;
}

interface BottomPanelProps {
  ticker: string;
  orderbook: Orderbook | null;
  hardware: HardwareTelemetry | null;
  mlStatus: MlDiagnosticsStatus | null;
  marketStats: MarketStats | undefined;
  events: SessionEvent[];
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

function sourceBadgeLabel(source: string | undefined): { label: string; cls: string } {
  if (!source) {
    return { label: "—", cls: "text-[#5d6d82] border-[#1e2937] bg-[#090c10]" };
  }
  if (source === "moex_live" || source === "tinvest_live") {
    return { label: source, cls: "text-emerald-300 border-emerald-500/30 bg-emerald-500/10" };
  }
  if (source === "tinvest_sandbox") {
    return { label: source, cls: "text-amber-300 border-amber-500/30 bg-amber-500/10" };
  }
  return { label: source, cls: "text-teal-300 border-teal-500/30 bg-teal-500/10" };
}

export function BottomPanel({
  ticker,
  orderbook,
  hardware,
  mlStatus,
  marketStats,
  events,
}: BottomPanelProps) {
  const [tab, setTab] = useState<BottomTab>("orderbook");

  const bids = orderbook?.bids ?? [];
  const asks = orderbook?.asks ?? [];
  const maxTotal = useMemo(
    () => calcMaxTotal(orderbook?.bids ?? [], orderbook?.asks ?? []),
    [orderbook],
  );
  const badge = sourceBadgeLabel(orderbook?.source);

  const rowCount1d = marketStats?.rows_1d ?? marketStats?.row_counts?.["1d"];
  const rowCount1h = marketStats?.rows_1h ?? marketStats?.row_counts?.["1h"];

  return (
    <section className="h-[216px] shrink-0 border-t border-[#1e2937] bg-[#10151d] flex flex-col min-h-0 overflow-hidden">
      {/* Header tabs */}
      <div className="h-[34px] shrink-0 border-b border-[#1e2937] px-2 flex items-center justify-between gap-2">
        <div className="flex items-center h-full gap-1 text-[12px]">
          {(
            [
              ["orderbook", "Стакан"],
              ["ml", "ML-диагностика"],
              ["backtest", "Бэктест"],
              ["journal", "Журнал"],
            ] as [BottomTab, string][]
          ).map(([id, label]) => (
            <button
              key={id}
              type="button"
              onClick={() => setTab(id)}
              data-testid={`bottom-tab-${id}`}
              className={`h-full px-2.5 border-b-2 font-medium transition-colors cursor-pointer whitespace-nowrap ${
                tab === id
                  ? "border-emerald-500 text-[#e6edf3]"
                  : "border-transparent text-[#8b9bb0] hover:text-[#e6edf3]"
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        {/* Spread & source */}
        <div className="flex items-center gap-2 text-[11px] shrink-0">
          <span className="text-[#5d6d82]">
            {ticker} · Спред:{" "}
            <span className="font-num text-[#e6edf3]">
              {formatPrice(orderbook?.spread_abs)} ₽
            </span>{" "}
            <span className="font-num text-[#8b9bb0]">
              ({formatPercent(orderbook?.spread_pct, false, 4)})
            </span>
          </span>
          <span
            className={`px-1.5 py-0.5 rounded border text-[10px] font-mono ${badge.cls}`}
            data-testid="orderbook-source-badge"
          >
            {badge.label}
          </span>
        </div>
      </div>

      {/* Tab Body */}
      {tab === "orderbook" && (
        <div className="flex-1 min-h-0 grid grid-cols-2 divide-x divide-[#1e2937] overflow-hidden" data-testid="orderbook-panel">
          {/* Bids */}
          <div className="flex flex-col min-h-0 overflow-hidden">
            <div className="h-[24px] shrink-0 grid grid-cols-3 px-2.5 items-center text-[10px] uppercase tracking-wider text-[#5d6d82] border-b border-[#1e2937]/60">
              <span>Сумма ₽</span>
              <span className="text-right">Объём</span>
              <span className="text-right text-emerald-400/80">Bid</span>
            </div>
            <div className="flex-1 min-h-0 overflow-y-auto">
              {bids.length === 0 ? (
                <div className="p-3 text-[11px] text-[#5d6d82] text-center">
                  Ожидание стакана…
                </div>
              ) : (
                bids.map((lvl, idx) => (
                  <div
                    key={`b-${idx}-${lvl.price}`}
                    className="relative h-[20px] grid grid-cols-3 px-2.5 items-center text-[11px] font-num hover:bg-[#141b24]/70"
                  >
                    <div
                      className="absolute inset-y-0 right-0 bg-emerald-500/12 pointer-events-none"
                      style={{ width: barWidthPct(lvl, maxTotal) }}
                    />
                    <span className="relative text-[#8b9bb0] truncate">{formatRub(lvl.total_rub)}</span>
                    <span className="relative text-right text-[#e6edf3]">{formatVolume(lvl.quantity)}</span>
                    <span className="relative text-right font-medium text-emerald-400">
                      {formatPrice(lvl.price)}
                    </span>
                  </div>
                ))
              )}
            </div>
          </div>

          {/* Asks */}
          <div className="flex flex-col min-h-0 overflow-hidden">
            <div className="h-[24px] shrink-0 grid grid-cols-3 px-2.5 items-center text-[10px] uppercase tracking-wider text-[#5d6d82] border-b border-[#1e2937]/60">
              <span className="text-red-400/80">Ask</span>
              <span className="text-right">Объём</span>
              <span className="text-right">Сумма ₽</span>
            </div>
            <div className="flex-1 min-h-0 overflow-y-auto">
              {asks.length === 0 ? (
                <div className="p-3 text-[11px] text-[#5d6d82] text-center">
                  Ожидание стакана…
                </div>
              ) : (
                asks.map((lvl, idx) => (
                  <div
                    key={`a-${idx}-${lvl.price}`}
                    className="relative h-[20px] grid grid-cols-3 px-2.5 items-center text-[11px] font-num hover:bg-[#141b24]/70"
                  >
                    <div
                      className="absolute inset-y-0 left-0 bg-red-500/12 pointer-events-none"
                      style={{ width: barWidthPct(lvl, maxTotal) }}
                    />
                    <span className="relative font-medium text-red-400">
                      {formatPrice(lvl.price)}
                    </span>
                    <span className="relative text-right text-[#e6edf3]">{formatVolume(lvl.quantity)}</span>
                    <span className="relative text-right text-[#8b9bb0] truncate">{formatRub(lvl.total_rub)}</span>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      )}

      {tab === "ml" && (
        <div className="flex-1 min-h-0 overflow-y-auto p-3 flex items-start gap-3">
          <div className="h-9 w-9 rounded bg-teal-500/10 border border-teal-500/30 flex items-center justify-center text-teal-400 shrink-0">
            <Cpu className="h-4 w-4" />
          </div>
          <div className="min-w-0 space-y-1.5 text-[12px]">
            <div className="flex items-center gap-2 flex-wrap">
              <span className="font-semibold text-[#e6edf3]">PyTorch CPU-диагностика</span>
              <span className="px-1.5 py-0.5 rounded bg-[#141b24] border border-[#1e2937] text-[10px] font-mono text-teal-300">
                device: {mlStatus?.device ?? hardware?.ml_device_policy ?? "cpu"}
              </span>
              <span className="px-1.5 py-0.5 rounded bg-[#141b24] border border-[#1e2937] text-[10px] font-mono text-[#8b9bb0]">
                PyTorch {mlStatus?.torch_version ?? hardware?.torch_version ?? "—"}
              </span>
              <span className="px-1.5 py-0.5 rounded bg-amber-500/10 border border-amber-500/30 text-[10px] text-amber-300">
                Stage {mlStatus?.stage ?? 3}
              </span>
            </div>
            <p className="text-[#8b9bb0] text-[11px] leading-relaxed">
              {mlStatus?.note ??
                "Диагностика режимов волатильности и аномалий работает строго на CPU-потоках и не занимает память единого LLM-слота."}
            </p>
            <div className="text-[11px] text-[#5d6d82] font-num">
              Политика памяти: {hardware?.max_active_llm_slots ?? 1} активный слот LLM · CUDA:{" "}
              {hardware?.cuda_available ? "доступна" : "не обнаружена (iGPU / DDR5)"}
            </div>
          </div>
        </div>
      )}

      {tab === "backtest" && (
        <div className="flex-1 min-h-0 overflow-y-auto p-3 flex items-start gap-3">
          <div className="h-9 w-9 rounded bg-emerald-500/10 border border-emerald-500/30 flex items-center justify-center text-emerald-400 shrink-0">
            <FlaskConical className="h-4 w-4" />
          </div>
          <div className="space-y-1.5 text-[12px]">
            <div className="flex items-center gap-2">
              <span className="font-semibold text-[#e6edf3]">Векторный бэктестер (DuckDB + Parquet)</span>
              <span className="px-1.5 py-0.5 rounded bg-amber-500/10 border border-amber-500/30 text-[10px] text-amber-300">
                Stage 3
              </span>
            </div>
            <p className="text-[#8b9bb0] text-[11px] leading-relaxed">
              В Stage 3 здесь появятся прогоны стратегий, комиссии 0,05%, проскальзывание, Sharpe/Sortino и кривая капитала поверх локального Parquet-хранилища.
            </p>
            <div className="flex items-center gap-3 text-[11px] font-num text-[#8b9bb0]">
              <span className="flex items-center gap-1">
                <Database className="h-3 w-3 text-teal-400" />
                Тикеров: {marketStats?.unique_tickers ?? "—"}
              </span>
              <span>1D свечей: {rowCount1d !== undefined ? formatVolume(rowCount1d) : "—"}</span>
              <span>1H свечей: {rowCount1h !== undefined ? formatVolume(rowCount1h) : "—"}</span>
            </div>
          </div>
        </div>
      )}

      {tab === "journal" && (
        <div className="flex-1 min-h-0 flex flex-col overflow-hidden">
          <div className="px-3 py-1.5 border-b border-[#1e2937]/60 flex items-center gap-2 text-[11px] text-[#8b9bb0] shrink-0">
            <ScrollText className="h-3.5 w-3.5 text-teal-400" />
            <span>События текущей сессии</span>
            <span className="ml-auto text-[10px] text-[#5d6d82]">Полный журнал с AI post-mortem — Stage 3</span>
          </div>
          <div className="flex-1 min-h-0 overflow-y-auto px-3 py-1.5 space-y-1 font-mono text-[11px]">
            {events.length === 0 ? (
              <div className="text-[#5d6d82] py-2">Пока нет событий</div>
            ) : (
              events.map((ev) => (
                <div key={ev.id} className="flex items-baseline gap-2">
                  <span className="text-[#5d6d82] font-num shrink-0">{formatTimeShort(ev.ts)}</span>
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
        </div>
      )}
    </section>
  );
}
