import { useEffect, useMemo, useState, type FormEvent } from "react";
import { Cpu, Database, FlaskConical, ScrollText, Shield } from "lucide-react";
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
  OrderDiffStatus,
  OrderDiffView,
  Orderbook,
  OrderbookLevel,
  RiskCheckSeverity,
  RiskLimits,
  RiskLimitsUpdatePayload,
  TradeRecordView,
} from "../types/api";

type BottomTab = "orderbook" | "ml" | "backtest" | "journal";
type JournalSubTab = "trades" | "diffs" | "events";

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
  trades?: TradeRecordView[];
  orderDiffs?: OrderDiffView[];
  riskLimits?: RiskLimits | null;
  onSaveRiskLimits?: (payload: RiskLimitsUpdatePayload) => Promise<void>;
  onSelectOrderDiff?: (diff: OrderDiffView) => void;
  onApproveOrderDiff?: (diffId: string) => Promise<void>;
  onRejectOrderDiff?: (diffId: string) => Promise<void>;
  tradingHalted?: boolean;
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

export function BottomPanel({
  ticker,
  orderbook,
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
}: BottomPanelProps) {
  const [tab, setTab] = useState<BottomTab>("orderbook");
  const [journalSubTab, setJournalSubTab] = useState<JournalSubTab>("trades");
  const [diffBusyId, setDiffBusyId] = useState<string | null>(null);
  const [diffError, setDiffError] = useState<string | null>(null);

  const [perTradeInput, setPerTradeInput] = useState(() =>
    toRuDecimalInput(riskLimits?.max_risk_per_trade_pct),
  );
  const [positionWeightInput, setPositionWeightInput] = useState(() =>
    toRuDecimalInput(riskLimits?.max_position_weight_pct ?? riskLimits?.max_position_pct),
  );
  const [dailyLossInput, setDailyLossInput] = useState(() =>
    toRuDecimalInput(riskLimits?.daily_loss_limit_pct),
  );
  const [savingLimits, setSavingLimits] = useState(false);
  const [limitsMessage, setLimitsMessage] = useState<{ kind: "ok" | "err"; text: string } | null>(
    null,
  );

  useEffect(() => {
    if (!riskLimits) {
      return;
    }
    setPerTradeInput(toRuDecimalInput(riskLimits.max_risk_per_trade_pct));
    setPositionWeightInput(
      toRuDecimalInput(riskLimits.max_position_weight_pct ?? riskLimits.max_position_pct),
    );
    setDailyLossInput(toRuDecimalInput(riskLimits.daily_loss_limit_pct));
  }, [riskLimits]);

  const bids = orderbook?.bids ?? [];
  const asks = orderbook?.asks ?? [];
  const maxTotal = useMemo(
    () => calcMaxTotal(orderbook?.bids ?? [], orderbook?.asks ?? []),
    [orderbook],
  );
  const badge = sourceBadgeLabel(orderbook?.source);

  const rowCount1d = marketStats?.rows_1d ?? marketStats?.row_counts?.["1d"];
  const rowCount1h = marketStats?.rows_1h ?? marketStats?.row_counts?.["1h"];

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

    setSavingLimits(true);
    setLimitsMessage(null);
    try {
      await onSaveRiskLimits({
        max_risk_per_trade_pct: perTrade,
        max_position_weight_pct: posWeight,
        daily_loss_limit_pct: dailyLoss,
      });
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

  return (
    <section className="h-[232px] shrink-0 border-t border-[#1e2937] bg-[#10151d] flex flex-col min-h-0 overflow-hidden">
      {/* Header tabs */}
      <div className="h-[34px] shrink-0 border-b border-[#1e2937] px-2 flex items-center justify-between gap-2">
        <div className="flex items-center h-full gap-1 text-[12px]">
          {(
            [
              ["orderbook", "Стакан"],
              ["ml", "ML-диагностика"],
              ["backtest", "Бэктест"],
              ["journal", "Журнал и Лимиты"],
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
        <div className="flex-1 min-h-0 flex divide-x divide-[#1e2937] overflow-hidden" data-testid="journal-panel">
          {/* Left main area: trades / order diffs / session events */}
          <div className="flex-1 min-w-0 flex flex-col min-h-0 overflow-hidden">
            <div className="h-[30px] shrink-0 px-2.5 border-b border-[#1e2937]/60 flex items-center gap-1.5 overflow-x-auto">
              {(
                [
                  ["trades", `Сделки (${trades.length})`],
                  ["diffs", `Order Diff (${orderDiffs.length})`],
                  ["events", `Сессия (${events.length})`],
                ] as [JournalSubTab, string][]
              ).map(([id, label]) => (
                <button
                  key={id}
                  type="button"
                  onClick={() => setJournalSubTab(id)}
                  data-testid={`journal-subtab-${id}`}
                  className={`h-[20px] px-2 rounded text-[11px] font-medium transition-colors cursor-pointer whitespace-nowrap border ${
                    journalSubTab === id
                      ? "bg-teal-500/15 border-teal-500/40 text-teal-200"
                      : "bg-[#090c10] border-[#1e2937] text-[#8b9bb0] hover:text-[#e6edf3]"
                  }`}
                >
                  {label}
                </button>
              ))}
              {diffError && (
                <span className="ml-auto text-[10px] text-red-300 truncate max-w-[260px]" title={diffError}>
                  {diffError}
                </span>
              )}
            </div>

            {journalSubTab === "trades" && (
              <div className="flex-1 min-h-0 overflow-y-auto">
                {trades.length === 0 ? (
                  <div className="px-3 py-3 text-[11px] text-[#5d6d82]">Сделок пока нет</div>
                ) : (
                  <table className="w-full text-[11px] border-collapse">
                    <thead className="sticky top-0 bg-[#10151d] z-10 border-b border-[#1e2937]/70 text-[10px] uppercase tracking-wider text-[#5d6d82]">
                      <tr>
                        <th className="py-1 px-2 text-left font-medium">Время</th>
                        <th className="py-1 px-2 text-left font-medium">Тикер</th>
                        <th className="py-1 px-2 text-left font-medium">Сторона</th>
                        <th className="py-1 px-2 text-right font-medium">Лоты</th>
                        <th className="py-1 px-2 text-right font-medium">Цена</th>
                        <th className="py-1 px-2 text-right font-medium">Сумма ₽</th>
                        <th className="py-1 px-1.5 text-right font-medium">Комис. ₽</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[#1e2937]/40 font-num">
                      {trades.map((tr) => (
                        <tr key={tr.id} className="hover:bg-[#141b24]/70">
                          <td className="py-1 px-2 text-[#5d6d82] whitespace-nowrap">
                            {formatTimeShort(tr.executed_at)}
                          </td>
                          <td className="py-1 px-2 font-sans font-medium text-[#e6edf3]">
                            {tr.ticker}
                          </td>
                          <td
                            className={`py-1 px-2 font-sans ${
                              tr.side === "buy" ? "text-emerald-400" : "text-rose-400"
                            }`}
                          >
                            {tr.side === "buy" ? "Покупка" : "Продажа"}
                          </td>
                          <td className="py-1 px-2 text-right text-[#e6edf3]">{tr.lots}</td>
                          <td className="py-1 px-2 text-right text-[#e6edf3]">
                            {formatPrice(tr.price)}
                          </td>
                          <td className="py-1 px-2 text-right text-[#e6edf3]">
                            {formatRub(tr.notional_rub)}
                          </td>
                          <td className="py-1 px-2 text-right text-[#8b9bb0]">
                            {formatRub(tr.commission_rub)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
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
          <div className="w-[216px] shrink-0 flex flex-col min-h-0 overflow-hidden bg-[#0c1017]/60">
            <div className="h-[30px] shrink-0 px-2.5 border-b border-[#1e2937]/60 flex items-center gap-1.5 text-[11px] font-medium text-[#e6edf3]">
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
                  className="w-[68px] h-[22px] px-1.5 rounded bg-[#090c10] border border-[#1e2937] focus:border-teal-500/60 focus:outline-none text-right font-num text-[11px] text-[#e6edf3]"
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
                  className="w-[68px] h-[22px] px-1.5 rounded bg-[#090c10] border border-[#1e2937] focus:border-teal-500/60 focus:outline-none text-right font-num text-[11px] text-[#e6edf3]"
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
                  className="w-[68px] h-[22px] px-1.5 rounded bg-[#090c10] border border-[#1e2937] focus:border-teal-500/60 focus:outline-none text-right font-num text-[11px] text-[#e6edf3]"
                />
              </label>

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
