import { useCallback, useEffect, useRef, useState } from "react";
import { CheckCircle2, Circle, RefreshCw, ShieldCheck } from "lucide-react";
import { fetchForwardTelemetry } from "../../lib/forwardTelemetryApi";
import { formatPercent, formatPrice, formatSignedRub } from "../../lib/format";
import type { ForwardCorridorStatus, ForwardTelemetryResponse } from "../../types/api";

function corridorBadge(status: ForwardCorridorStatus): { label: string; cls: string } {
  switch (status) {
    case "ON_TRACK":
      return {
        label: "ON_TRACK",
        cls: "bg-[var(--color-up-tint)] text-[var(--color-up)]",
      };
    case "SLIPPAGE_DRIFT":
      return {
        label: "SLIPPAGE_DRIFT",
        cls: "bg-[var(--color-warn-tint)] text-[var(--color-warn)]",
      };
    case "DD_WARNING":
      return {
        label: "DD_WARNING",
        cls: "bg-[var(--color-warn-tint)] text-[var(--color-warn)]",
      };
    case "OUT_OF_CORRIDOR":
      return {
        label: "OUT_OF_CORRIDOR",
        cls: "bg-[var(--color-down-tint)] text-[var(--color-down)]",
      };
    case "INSUFFICIENT_SAMPLE":
    default:
      return {
        label: "INSUFFICIENT_SAMPLE",
        cls: "bg-white/[0.06] text-[var(--text-secondary)]",
      };
  }
}

function fmtBps(val: string | null | undefined): string {
  if (val === null || val === undefined || val === "") return "—";
  const p = formatPrice(val);
  return p === "—" ? "—" : p;
}

export function ForwardTestTelemetryCard() {
  const [data, setData] = useState<ForwardTelemetryResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);

  const load = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    try {
      const next = await fetchForwardTelemetry(controller.signal);
      if (!controller.signal.aborted && mountedRef.current) {
        setData(next);
        setError(null);
      }
    } catch (err) {
      if (controller.signal.aborted || !mountedRef.current) return;
      if (err instanceof DOMException && err.name === "AbortError") return;
      setError(err instanceof Error ? err.message : "Не удалось загрузить форвард-телеметрию.");
    } finally {
      if (!controller.signal.aborted && mountedRef.current) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    void load();
    const timer = window.setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      void load();
    }, 30_000);
    return () => {
      mountedRef.current = false;
      window.clearInterval(timer);
      abortRef.current?.abort();
    };
  }, [load]);

  return (
    <section
      data-testid="forward-test-telemetry-card"
      className="shrink-0 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)]"
    >
      <div className="h-8 px-3 border-b border-[var(--border-subtle)] flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <ShieldCheck className="h-3.5 w-3.5 text-[var(--color-accent)] shrink-0" strokeWidth={1.5} />
          <span className="text-[11px] font-medium text-[var(--text-primary)] truncate">
            Форвард-тест vs Модель
          </span>
          {data && (
            <span className="text-[10px] text-[var(--text-muted)] font-num tabular-nums whitespace-nowrap">
              · Дней: {data.observed_forward_days} · Транзакций: {data.execution_quality.transactions_count}
            </span>
          )}
        </div>
        <div className="flex items-center gap-2 shrink-0">
          {data && (
            <span
              data-testid="forward-ready-badge"
              className={`px-1.5 py-px rounded text-[9.5px] font-medium ${
                data.readiness.ready_for_paper_review
                  ? "bg-[var(--color-up-tint)] text-[var(--color-up)]"
                  : "bg-white/[0.06] text-[var(--text-secondary)]"
              }`}
            >
              {data.readiness.ready_for_paper_review
                ? "Готово к ревью"
                : "Идёт накопление данных"}
            </span>
          )}
          <button
            type="button"
            onClick={() => void load()}
            disabled={loading}
            aria-label="Обновить форвард-телеметрию"
            className="h-6 w-6 rounded border border-transparent hover:bg-white/[0.06] flex items-center justify-center text-[var(--text-secondary)] cursor-pointer"
          >
            <RefreshCw className={`h-3 w-3 ${loading ? "animate-spin" : ""}`} strokeWidth={1.5} />
          </button>
        </div>
      </div>

      {error && (
        <div className="px-3 py-1.5 text-[10.5px] text-[var(--color-down)] bg-[var(--color-down-tint)]">
          {error}
        </div>
      )}

      {data && (
        <div className="flex flex-col">
          <div className="overflow-x-auto">
            <table className="w-full min-w-[780px] text-[11px] border-collapse">
              <thead className="bg-[var(--bg-canvas)] border-b border-[var(--border-subtle)] text-[9.5px] uppercase tracking-wider text-[var(--text-muted)]">
                <tr>
                  <th className="py-1.5 px-3 text-left font-medium">Рукав</th>
                  <th className="py-1.5 px-2 text-right font-medium">Сделок</th>
                  <th className="py-1.5 px-2 text-right font-medium">Live P&amp;L</th>
                  <th className="py-1.5 px-2 text-right font-medium">Слиппедж (факт / мод.)</th>
                  <th className="py-1.5 px-2 text-right font-medium">Задержка</th>
                  <th className="py-1.5 px-2 text-right font-medium">Базис / Фандинг (vs 5 б.п.)</th>
                  <th className="py-1.5 px-2 text-right font-medium">Коридор 30д p5–p95</th>
                  <th className="py-1.5 px-3 text-center font-medium">Статус</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-white/[0.04] font-num tabular-nums">
                {data.sleeves.map((sleeve) => {
                  const badge = corridorBadge(sleeve.corridor_status);
                  return (
                    <tr
                      key={sleeve.sleeve_id}
                      data-testid={`forward-sleeve-${sleeve.sleeve_id}`}
                      className="hover:bg-white/[0.03]"
                    >
                      <td className="py-1.5 px-3 font-sans text-[var(--text-primary)] whitespace-nowrap">
                        <div className="font-medium">{sleeve.label_ru}</div>
                        <div className="text-[9.5px] text-[var(--text-muted)]">
                          {sleeve.target_mode} · ботов: {sleeve.bot_ids.length}
                        </div>
                      </td>
                      <td className="py-1.5 px-2 text-right text-[var(--text-primary)]">
                        {sleeve.observed.observed_trades_count}
                      </td>
                      <td className="py-1.5 px-2 text-right text-[var(--text-primary)] whitespace-nowrap">
                        {sleeve.observed.realized_net_pnl_rub !== null
                          ? formatSignedRub(sleeve.observed.realized_net_pnl_rub)
                          : "—"}
                      </td>
                      <td className="py-1.5 px-2 text-right text-[var(--text-primary)] whitespace-nowrap">
                        {fmtBps(sleeve.observed.observed_median_slippage_bps)} /{" "}
                        {fmtBps(sleeve.model.modeled_slippage_bps)} б.п.
                      </td>
                      <td className="py-1.5 px-2 text-right text-[var(--text-secondary)] whitespace-nowrap">
                        {sleeve.observed.observed_avg_latency_ms !== null
                          ? `${sleeve.observed.observed_avg_latency_ms.replace(".", ",")} мс`
                          : "—"}
                      </td>
                      <td className="py-1.5 px-2 text-right text-[var(--text-primary)] whitespace-nowrap">
                        {fmtBps(sleeve.observed.implied_daily_funding_bps)} /{" "}
                        {fmtBps(sleeve.model.modeled_long_funding_bps_day)} б.п.
                      </td>
                      <td className="py-1.5 px-2 text-right text-[var(--text-secondary)] whitespace-nowrap">
                        {formatPercent(sleeve.model.corridor_30d.p5, false, 2)} …{" "}
                        {formatPercent(sleeve.model.corridor_30d.p95, false, 2)}
                      </td>
                      <td className="py-1.5 px-3 text-center whitespace-nowrap">
                        <span
                          data-testid={`forward-status-${sleeve.sleeve_id}`}
                          className={`inline-block px-1.5 py-px rounded text-[9.5px] font-mono ${badge.cls}`}
                        >
                          {badge.label}
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <div
            data-testid="forward-readiness-checklist"
            className="px-3 py-1.5 border-t border-[var(--border-subtle)] bg-[var(--bg-canvas)] flex flex-wrap items-center gap-x-4 gap-y-1 text-[10px] text-[var(--text-secondary)]"
          >
            {data.readiness.items.map((item) => (
              <span key={item.key} className="inline-flex items-center gap-1 whitespace-nowrap">
                {item.ok ? (
                  <CheckCircle2 className="h-3 w-3 text-[var(--color-up)] shrink-0" strokeWidth={1.5} />
                ) : (
                  <Circle className="h-3 w-3 text-[var(--text-muted)] shrink-0" strokeWidth={1.5} />
                )}
                <span className={item.ok ? "text-[var(--text-primary)]" : undefined}>
                  {item.label_ru}
                </span>
              </span>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}
