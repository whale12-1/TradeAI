import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Download, RefreshCw } from "lucide-react";
import { formatPrice, formatTimeShort } from "../../lib/format";
import { exportTransactionsCsv, fetchTransactions } from "../../lib/transactionsApi";
import type {
  BrokerTransactionStatus,
  BrokerTransactionView,
  TransactionsSummary,
} from "../../types/api";

type LedgerFilter = "all" | "errors" | "stops_oto";

export interface TransactionsLedgerPanelProps {
  liveEvents?: BrokerTransactionView[];
  fillContainer?: boolean;
}

const STOP_OTO_ACTIONS = "PLACE_STOP,REPLACE_STOP,CANCEL_STOP,FORCE_STOP,OTO_ARM,OTO_TRIGGER";

function statusClass(status: BrokerTransactionStatus): string {
  switch (status) {
    case "FILLED":
    case "ACCEPTED":
      return "bg-[var(--color-up-tint)] text-[var(--color-up)]";
    case "PARTIAL":
      return "bg-[var(--color-accent-tint)] text-[var(--color-accent)]";
    case "REJECTED":
    case "BLOCKED_RISK":
    case "ERROR":
      return "bg-[var(--color-down-tint)] text-[var(--color-down)]";
    case "CANCELLED":
    default:
      return "bg-white/[0.06] text-[var(--text-secondary)]";
  }
}

function fmtSignedBps(raw: string | null | undefined): string {
  if (raw === null || raw === undefined || raw === "") return "—";
  const formatted = formatPrice(raw);
  if (formatted === "—") return "—";
  return raw.startsWith("-") ? formatted : `${formatted}`;
}

function fmtMs(raw: string | number | null | undefined): string {
  if (raw === null || raw === undefined || raw === "") return "—";
  const str = String(raw);
  return `${str.replace(".", ",")} мс`;
}

export function TransactionsLedgerPanel({
  liveEvents = [],
  fillContainer = false,
}: TransactionsLedgerPanelProps) {
  const [filter, setFilter] = useState<LedgerFilter>("all");
  const [tickerInput, setTickerInput] = useState("");
  const [items, setItems] = useState<BrokerTransactionView[]>([]);
  const [totalCount, setTotalCount] = useState(0);
  const [summary, setSummary] = useState<TransactionsSummary>({
    total: 0,
    accepted_or_filled: 0,
    rejected_or_blocked: 0,
    avg_latency_ms: null,
    median_slippage_bps: null,
  });
  const [loading, setLoading] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortRef.current?.abort();
    };
  }, []);

  const queryParams = useMemo(
    () => ({
      ticker: tickerInput.trim() ? tickerInput.trim().toUpperCase() : undefined,
      only_errors: filter === "errors" ? true : undefined,
      action: filter === "stops_oto" ? STOP_OTO_ACTIONS : undefined,
      limit: 100,
    }),
    [filter, tickerInput],
  );

  const load = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    setError(null);
    try {
      const data = await fetchTransactions(queryParams, controller.signal);
      if (controller.signal.aborted || !mountedRef.current) return;
      setItems(data.items ?? []);
      setTotalCount(data.total_count ?? 0);
      setSummary(
        data.summary ?? {
          total: 0,
          accepted_or_filled: 0,
          rejected_or_blocked: 0,
          avg_latency_ms: null,
          median_slippage_bps: null,
        },
      );
    } catch (err) {
      if (controller.signal.aborted || !mountedRef.current) return;
      if (err instanceof DOMException && err.name === "AbortError") return;
      setError(err instanceof Error ? err.message : "Не удалось загрузить журнал транзакций.");
    } finally {
      if (!controller.signal.aborted && mountedRef.current) {
        setLoading(false);
      }
    }
  }, [queryParams]);

  useEffect(() => {
    void load();
  }, [load]);

  const mergeEvent = useCallback(
    (ev: BrokerTransactionView) => {
      if (!ev || !ev.tx_id) return;
      if (filter === "errors" && !["REJECTED", "BLOCKED_RISK", "ERROR"].includes(ev.status)) {
        return;
      }
      if (filter === "stops_oto" && !STOP_OTO_ACTIONS.split(",").includes(ev.action)) {
        return;
      }
      const normTicker = tickerInput.trim().toUpperCase();
      if (normTicker && ev.ticker.toUpperCase() !== normTicker) {
        return;
      }
      setItems((prev) => {
        const idx = prev.findIndex((row) => row.tx_id === ev.tx_id);
        if (idx >= 0) {
          const next = [...prev];
          next[idx] = ev;
          return next;
        }
        return [ev, ...prev].slice(0, 200);
      });
    },
    [filter, tickerInput],
  );

  // Deduplicated live events from parent WS ring
  useEffect(() => {
    if (!liveEvents.length) return;
    for (const ev of liveEvents) {
      mergeEvent(ev);
    }
  }, [liveEvents, mergeEvent]);

  // Direct CustomEvent listener (dispatched from App WS handler)
  useEffect(() => {
    const onTx = (event: Event) => {
      const detail = (event as CustomEvent<BrokerTransactionView>).detail;
      if (detail) mergeEvent(detail);
    };
    window.addEventListener("tradecursor:transaction-event", onTx);
    return () => window.removeEventListener("tradecursor:transaction-event", onTx);
  }, [mergeEvent]);

  const handleExportCsv = async () => {
    if (exporting) return;
    setExporting(true);
    setError(null);
    try {
      const { blob, filename } = await exportTransactionsCsv(queryParams);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (err) {
      if (mountedRef.current) {
        setError(err instanceof Error ? err.message : "Ошибка экспорта CSV.");
      }
    } finally {
      if (mountedRef.current) setExporting(false);
    }
  };

  return (
    <div
      data-testid="transactions-ledger-panel"
      className={`flex flex-col min-h-0 overflow-hidden bg-[var(--bg-canvas)] ${
        fillContainer ? "h-full" : "flex-1"
      }`}
    >
      {/* Toolbar */}
      <div className="h-[36px] shrink-0 px-3 border-b border-[var(--border-subtle)] flex items-center justify-between gap-2 overflow-hidden">
        <div className="flex items-center gap-2 min-w-0">
          <div className="flex items-center gap-0.5 rounded-lg bg-white/[0.04] p-0.5">
            {(
              [
                ["all", "Все", "tx-filter-all"],
                ["errors", "Отказы / Блоки", "tx-filter-errors"],
                ["stops_oto", "Стопы / OTO", "tx-filter-stops-oto"],
              ] as const
            ).map(([id, label, testId]) => (
              <button
                key={id}
                type="button"
                data-testid={testId}
                onClick={() => setFilter(id)}
                className={`h-[22px] px-2 rounded-md text-[10.5px] font-medium whitespace-nowrap cursor-pointer transition-colors ${
                  filter === id
                    ? "bg-white/[0.10] text-[var(--text-primary)]"
                    : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          <input
            type="text"
            value={tickerInput}
            onChange={(e) => setTickerInput(e.target.value)}
            placeholder="Тикер…"
            aria-label="Фильтр по тикеру"
            data-testid="tx-filter-ticker"
            className="h-[24px] w-[88px] px-2 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[11px] font-mono uppercase text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:outline-none focus:border-[var(--border-strong)]"
          />

          <div
            data-testid="tx-summary-strip"
            className="hidden lg:flex items-center gap-3 text-[10.5px] text-[var(--text-muted)] font-num tabular-nums whitespace-nowrap"
          >
            <span>
              Всего: <strong className="text-[var(--text-primary)]">{summary.total}</strong>
            </span>
            <span>
              Ок: <strong className="text-[var(--color-up)]">{summary.accepted_or_filled}</strong>
            </span>
            <span>
              Отказы:{" "}
              <strong className="text-[var(--color-down)]">{summary.rejected_or_blocked}</strong>
            </span>
            <span>
              Задержка:{" "}
              <strong className="text-[var(--text-primary)]">
                {fmtMs(summary.avg_latency_ms)}
              </strong>
            </span>
            <span>
              Слиппедж:{" "}
              <strong className="text-[var(--text-primary)]">
                {summary.median_slippage_bps !== null
                  ? `${fmtSignedBps(summary.median_slippage_bps)} б.п.`
                  : "—"}
              </strong>
            </span>
          </div>
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          <button
            type="button"
            onClick={() => void load()}
            disabled={loading}
            aria-label="Обновить транзакции"
            data-testid="transactions-refresh-btn"
            className="h-[24px] px-2 rounded-md border border-transparent hover:bg-white/[0.06] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer flex items-center"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} strokeWidth={1.5} />
          </button>
          <button
            type="button"
            onClick={() => void handleExportCsv()}
            disabled={exporting}
            data-testid="transactions-export-csv"
            className="h-[24px] px-2 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] hover:bg-[var(--bg-hover)] text-[10.5px] font-medium text-[var(--text-primary)] cursor-pointer flex items-center gap-1 whitespace-nowrap disabled:opacity-45"
          >
            <Download className="h-3 w-3 shrink-0" strokeWidth={1.5} />
            <span>CSV</span>
          </button>
        </div>
      </div>

      {error && (
        <div
          data-testid="transactions-error-banner"
          className="px-3 py-1 bg-[var(--color-down-tint)] text-[10.5px] text-[var(--color-down)] border-b border-[var(--border-subtle)]"
        >
          {error}
        </div>
      )}

      {/* Table */}
      <div className="flex-1 min-h-0 overflow-auto">
        {loading && items.length === 0 ? (
          <div className="px-3 py-6 text-center text-[11px] text-[var(--text-muted)]">
            Загрузка журнала транзакций…
          </div>
        ) : items.length === 0 ? (
          <div
            data-testid="transactions-empty-state"
            className="px-3 py-6 text-center text-[11px] text-[var(--text-muted)]"
          >
            Записей транзакций по выбранному фильтру пока нет
          </div>
        ) : (
          <table
            data-testid="transactions-table"
            className="w-full min-w-[900px] text-[11px] border-collapse"
          >
            <thead className="sticky top-0 bg-[var(--bg-surface)] z-10 border-b border-[var(--border-subtle)] text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
              <tr>
                <th className="py-1 px-2.5 text-left font-medium">Время</th>
                <th className="py-1 px-2 text-left font-medium">Инструмент</th>
                <th className="py-1 px-2 text-left font-medium">Действие</th>
                <th className="py-1 px-2 text-left font-medium">Источник</th>
                <th className="py-1 px-2 text-center font-medium">Статус</th>
                <th className="py-1 px-2 text-right font-medium">Цена / Исп.</th>
                <th className="py-1 px-2 text-right font-medium">Слиппедж (б.п.)</th>
                <th className="py-1 px-2 text-right font-medium">Задержка</th>
                <th className="py-1 px-2.5 text-left font-medium">Детали / Ошибка</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/[0.04] font-num tabular-nums">
              {items.map((row) => (
                <tr
                  key={row.tx_id}
                  data-testid={`tx-row-${row.tx_id}`}
                  className="hover:bg-white/[0.04] transition-colors"
                >
                  <td className="py-1 px-2.5 text-[var(--text-secondary)] whitespace-nowrap">
                    {formatTimeShort(row.ts_utc)}
                  </td>
                  <td className="py-1 px-2 font-sans font-semibold text-[var(--text-primary)] whitespace-nowrap">
                    {row.ticker}
                    {row.side && (
                      <span
                        className={`ml-1.5 text-[9.5px] font-medium ${
                          row.side === "buy" ? "text-[var(--color-up)]" : "text-[var(--color-down)]"
                        }`}
                      >
                        {row.side.toUpperCase()}
                      </span>
                    )}
                  </td>
                  <td className="py-1 px-2 font-mono text-[10px] text-[var(--text-primary)] whitespace-nowrap">
                    {row.action}
                  </td>
                  <td className="py-1 px-2 font-sans text-[10.5px] text-[var(--text-secondary)] whitespace-nowrap">
                    {row.source}
                  </td>
                  <td className="py-1 px-2 text-center whitespace-nowrap">
                    <span
                      className={`inline-block px-1.5 py-px rounded text-[9.5px] font-mono ${statusClass(row.status)}`}
                    >
                      {row.status}
                    </span>
                  </td>
                  <td className="py-1 px-2 text-right text-[var(--text-primary)] whitespace-nowrap">
                    {formatPrice(row.requested_price)} / {formatPrice(row.filled_price)}
                  </td>
                  <td className="py-1 px-2 text-right text-[var(--text-primary)] whitespace-nowrap">
                    {fmtSignedBps(row.slippage_bps)}
                  </td>
                  <td className="py-1 px-2 text-right text-[var(--text-secondary)] whitespace-nowrap">
                    {fmtMs(row.latency_ms)}
                  </td>
                  <td
                    className="py-1 px-2.5 font-sans text-[10.5px] text-[var(--text-secondary)] max-w-[260px] truncate"
                    title={row.error_message || row.error_code || row.broker_order_id || undefined}
                  >
                    {row.error_message || row.error_code || row.broker_order_id || "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <div className="h-[22px] shrink-0 px-3 border-t border-[var(--border-subtle)] bg-[var(--bg-surface)] flex items-center justify-between text-[10px] text-[var(--text-muted)] font-num">
        <span>Показано: {items.length} из {totalCount}</span>
        <span>UTC · Redacted Ledger</span>
      </div>
    </div>
  );
}
