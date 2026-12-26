import { useCallback, useEffect, useRef, useState } from "react";
import { FlaskConical, Loader2, Pin, Play, ShieldAlert, X } from "lucide-react";
import { formatPercent, formatRub } from "../../lib/format";
import {
  adoptShadowCandidate,
  fetchQuantRuns,
  runQuantInvestigation,
} from "../../lib/quantMcpApi";
import type { AiWidgetSpecV1 } from "../../types/aiWorkspace";
import type { BrokerMode } from "../../types/api";
import type { QuantResearchRunView } from "../../types/quantMcp";

export interface QuantInvestigatorModalProps {
  open: boolean;
  brokerMode?: BrokerMode;
  tradingHalted?: boolean;
  onClose: () => void;
  onPinWidget?: (spec: AiWidgetSpecV1) => void;
}

function verdictBadgeClass(verdict: string): string {
  switch (verdict) {
    case "SHADOW_CANDIDATE_FOUND":
    case "PROMOTED_SHADOW":
      return "bg-[var(--color-up-tint)] text-[var(--color-up)]";
    case "WATCH_ONLY":
    case "CANDIDATE_WATCH":
      return "bg-[var(--color-warn-tint)] text-[var(--color-warn)]";
    default:
      return "bg-white/[0.06] text-[var(--text-secondary)]";
  }
}

export function QuantInvestigatorModal({
  open,
  brokerMode,
  tradingHalted = false,
  onClose,
  onPinWidget,
}: QuantInvestigatorModalProps) {
  const [goal, setGoal] = useState("Проверка импульса ликвидных акций MOEX");
  const [tickersInput, setTickersInput] = useState("SBER, GAZP");
  const [maxIterations, setMaxIterations] = useState(2);
  const [runs, setRuns] = useState<QuantResearchRunView[]>([]);
  const [activeRun, setActiveRun] = useState<QuantResearchRunView | null>(null);
  const [busy, setBusy] = useState(false);
  const [adopting, setAdopting] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const loadRuns = useCallback(async () => {
    abortRef.current?.abort();
    const c = new AbortController();
    abortRef.current = c;
    try {
      const list = await fetchQuantRuns(20, c.signal);
      if (!c.signal.aborted) {
        setRuns(list);
        setActiveRun((prev) => prev ?? list[0] ?? null);
      }
    } catch (err) {
      if (!c.signal.aborted) {
        setError(err instanceof Error ? err.message : "Не удалось загрузить исследования");
      }
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    void loadRuns();
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      abortRef.current?.abort();
    };
  }, [open, loadRuns, onClose]);

  if (!open) return null;

  const handleInvestigate = async () => {
    const tickers = tickersInput
      .split(",")
      .map((s) => s.trim().toUpperCase())
      .filter(Boolean)
      .slice(0, 6);
    if (!goal.trim() || tickers.length === 0) {
      setError("Укажите цель исследования и хотя бы один тикер.");
      return;
    }
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await runQuantInvestigation({
        goal: goal.trim(),
        tickers,
        timeframes: ["1h"],
        max_iterations: maxIterations,
        max_trials_per_iter: 6,
      });
      setActiveRun(res);
      setRuns((prev) => [res, ...prev.filter((r) => r.run_id !== res.run_id)]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка исследования");
    } finally {
      setBusy(false);
    }
  };

  const canAdoptShadow =
    Boolean(activeRun?.adopt_shadow_candidate_id) &&
    activeRun?.verdict === "SHADOW_CANDIDATE_FOUND" &&
    !tradingHalted &&
    brokerMode !== "tinvest_readonly" &&
    brokerMode !== "tinvest_live";

  const handleAdoptShadow = async () => {
    if (!activeRun?.adopt_shadow_candidate_id || !canAdoptShadow) return;
    setAdopting(true);
    setError(null);
    setNotice(null);
    try {
      await adoptShadowCandidate(activeRun.adopt_shadow_candidate_id);
      setNotice("Кандидат сохранён строго в SHADOW (автоторговля не включена).");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось сохранить в SHADOW");
    } finally {
      setAdopting(false);
    }
  };

  return (
    <div
      data-testid="quant-investigator-modal"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4"
      onClick={onClose}
    >
      <div
        className="w-full max-w-4xl rounded-xl bg-[var(--bg-surface)] border border-[var(--border-strong)] shadow-2xl overflow-hidden flex flex-col max-h-[86vh]"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between px-4 py-3 border-b border-[var(--border-subtle)] shrink-0">
          <div className="flex items-center gap-2 min-w-0">
            <FlaskConical className="h-4 w-4 text-[var(--color-accent)] shrink-0" strokeWidth={1.5} />
            <div>
              <h2 className="text-[13px] font-semibold text-[var(--text-primary)]">
                Квант-исследователь
              </h2>
              <p className="text-[10.5px] text-[var(--text-muted)]">
                Ограниченный цикл Walk-Forward (до 3 итер.) · Read-Only · Только SHADOW по клику
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="h-7 w-7 rounded-md hover:bg-white/[0.06] flex items-center justify-center text-[var(--text-secondary)] cursor-pointer"
          >
            <X className="h-4 w-4" strokeWidth={1.5} />
          </button>
        </div>

        <div className="px-4 py-3 border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)]/40 shrink-0">
          <div className="grid grid-cols-1 md:grid-cols-12 gap-2 items-end">
            <div className="md:col-span-5">
              <label className="block text-[10px] text-[var(--text-muted)] mb-1">Гипотеза</label>
              <input
                value={goal}
                onChange={(e) => setGoal(e.target.value)}
                data-testid="quant-goal-input"
                className="w-full h-8 px-2.5 rounded-md bg-[var(--bg-canvas)] border border-[var(--border-subtle)] text-[11px] text-[var(--text-primary)]"
              />
            </div>
            <div className="md:col-span-3">
              <label className="block text-[10px] text-[var(--text-muted)] mb-1">Тикеры</label>
              <input
                value={tickersInput}
                onChange={(e) => setTickersInput(e.target.value)}
                className="w-full h-8 px-2.5 rounded-md bg-[var(--bg-canvas)] border border-[var(--border-subtle)] text-[11px] text-[var(--text-primary)]"
              />
            </div>
            <div className="md:col-span-2">
              <label className="block text-[10px] text-[var(--text-muted)] mb-1">Итерации</label>
              <select
                value={maxIterations}
                onChange={(e) => setMaxIterations(Number(e.target.value))}
                className="w-full h-8 px-2 rounded-md bg-[var(--bg-canvas)] border border-[var(--border-subtle)] text-[11px] text-[var(--text-primary)]"
              >
                <option value={1}>1</option>
                <option value={2}>2</option>
                <option value={3}>3</option>
              </select>
            </div>
            <div className="md:col-span-2">
              <button
                type="button"
                data-testid="quant-run-btn"
                disabled={busy}
                onClick={() => void handleInvestigate()}
                className="w-full h-8 px-3 rounded-md bg-[var(--color-accent)] hover:opacity-90 disabled:opacity-40 text-[var(--text-primary)] text-[11px] font-medium inline-flex items-center justify-center gap-1.5 cursor-pointer"
              >
                {busy ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" strokeWidth={1.5} />
                ) : (
                  <Play className="h-3.5 w-3.5" strokeWidth={1.5} />
                )}
                <span>Запуск</span>
              </button>
            </div>
          </div>
        </div>

        <div className="flex-1 min-h-0 overflow-y-auto p-4 space-y-3">
          {error && (
            <div className="rounded-md bg-[var(--color-down-tint)] text-[var(--color-down)] px-3 py-2 text-[11px]">
              {error}
            </div>
          )}
          {notice && (
            <div className="rounded-md bg-[var(--color-up-tint)] text-[var(--color-up)] px-3 py-2 text-[11px]">
              {notice}
            </div>
          )}

          {runs.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {runs.slice(0, 8).map((r) => (
                <button
                  key={r.run_id}
                  type="button"
                  onClick={() => setActiveRun(r)}
                  className={`px-2 py-1 rounded-md text-[10.5px] cursor-pointer border transition-colors ${
                    activeRun?.run_id === r.run_id
                      ? "bg-[var(--color-accent-tint)] border-[var(--color-accent)]/40 text-[var(--text-primary)]"
                      : "bg-[var(--bg-elevated)] border-[var(--border-subtle)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                  }`}
                >
                  {r.goal.slice(0, 28)} · {r.verdict}
                </button>
              ))}
            </div>
          )}

          {!activeRun ? (
            <div className="py-10 text-center text-[11.5px] text-[var(--text-muted)]">
              Запустите исследование, чтобы увидеть пошаговый диагноз воронки и сравнение кандидатов.
            </div>
          ) : (
            <div className="space-y-3" data-testid="quant-active-run">
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-subtle)] px-3 py-2">
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span
                      data-testid="quant-verdict-badge"
                      className={`px-2 py-0.5 rounded text-[10px] font-medium ${verdictBadgeClass(activeRun.verdict)}`}
                    >
                      {activeRun.verdict}
                    </span>
                    <span className="text-[11.5px] font-medium text-[var(--text-primary)] truncate">
                      {activeRun.goal}
                    </span>
                  </div>
                  <p className="text-[10.5px] text-[var(--text-secondary)] mt-1">
                    {activeRun.summary}
                  </p>
                </div>
                <div className="flex items-center gap-1.5 shrink-0">
                  {onPinWidget && (
                    <button
                      type="button"
                      data-testid="quant-pin-widget-btn"
                      onClick={() => onPinWidget(activeRun.pinnable_widget)}
                      className="h-7 px-2.5 rounded-md bg-white/[0.06] hover:bg-[var(--color-accent-tint)] text-[10.5px] text-[var(--text-primary)] inline-flex items-center gap-1 cursor-pointer"
                    >
                      <Pin className="h-3 w-3" strokeWidth={1.5} />
                      <span>На рабочий стол</span>
                    </button>
                  )}
                  <button
                    type="button"
                    data-testid="quant-adopt-shadow-btn"
                    disabled={!canAdoptShadow || adopting}
                    onClick={() => void handleAdoptShadow()}
                    title={
                      !canAdoptShadow
                        ? "Доступно только для SHADOW_CANDIDATE_FOUND при выключенном Kill Switch и вне LIVE/Read-Only"
                        : "Сохранить проверенного кандидата в режим SHADOW"
                    }
                    className="h-7 px-2.5 rounded-md bg-[var(--color-up-tint)] text-[var(--color-up)] hover:opacity-90 disabled:opacity-40 disabled:cursor-not-allowed text-[10.5px] font-medium inline-flex items-center gap-1 cursor-pointer"
                  >
                    {adopting && <Loader2 className="h-3 w-3 animate-spin" />}
                    <span>Сохранить в SHADOW</span>
                  </button>
                </div>
              </div>

              {(tradingHalted || brokerMode === "tinvest_live") && (
                <div className="rounded-md bg-[var(--color-warn-tint)] text-[var(--color-warn)] px-3 py-1.5 text-[10.5px] flex items-center gap-1.5">
                  <ShieldAlert className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
                  <span>
                    {tradingHalted
                      ? "Kill Switch активен — сохранение кандидатов в SHADOW заблокировано."
                      : "Режим tinvest_live: прямое продвижение автопилота заблокировано (AI-to-Money wall)."}
                  </span>
                </div>
              )}

              <div className="space-y-1.5">
                <div className="text-[11px] font-medium text-[var(--text-primary)]">
                  Шаги: Гипотеза → Диагноз воронки → Результат
                </div>
                {activeRun.iterations.map((it) => (
                  <div
                    key={it.iteration}
                    data-testid={`quant-iteration-${it.iteration}`}
                    className="rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-subtle)] p-2.5 text-[10.5px] space-y-1"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium text-[var(--text-primary)]">
                        Итерация {it.iteration}: {it.hypothesis}
                      </span>
                      <span className="px-1.5 py-0.5 rounded bg-white/[0.06] font-mono text-[9.5px] text-[var(--text-secondary)]">
                        {it.bottleneck_code}
                      </span>
                    </div>
                    <div className="text-[var(--text-secondary)]">{it.bottleneck_diagnosis}</div>
                    <div className="flex flex-wrap gap-3 text-[10px] font-num text-[var(--text-muted)] pt-0.5">
                      <span>OOS сделок: {it.oos_trades}</span>
                      <span>Net: {formatRub(it.oos_net_pnl_rub)}</span>
                      <span>Stress 2×: {formatRub(it.stress_2x_net_pnl_rub)}</span>
                      <span>Издержки: {formatPercent(it.fees_to_gross_pct)}</span>
                    </div>
                  </div>
                ))}
              </div>

              {activeRun.comparison_rows.length > 0 && (
                <div className="overflow-x-auto rounded-lg border border-[var(--border-subtle)]">
                  <table className="w-full text-[10.5px] border-collapse">
                    <thead className="bg-[var(--bg-elevated)] text-[var(--text-muted)]">
                      <tr>
                        <th className="px-2 py-1.5 text-center border-b border-[var(--border-subtle)]">Итер.</th>
                        <th className="px-2 py-1.5 text-left border-b border-[var(--border-subtle)]">Стратегия</th>
                        <th className="px-2 py-1.5 text-left border-b border-[var(--border-subtle)]">Инструмент</th>
                        <th className="px-2 py-1.5 text-right border-b border-[var(--border-subtle)]">OOS</th>
                        <th className="px-2 py-1.5 text-right border-b border-[var(--border-subtle)]">Net ₽</th>
                        <th className="px-2 py-1.5 text-right border-b border-[var(--border-subtle)]">Stress 2×</th>
                        <th className="px-2 py-1.5 text-right border-b border-[var(--border-subtle)]">Max DD</th>
                        <th className="px-2 py-1.5 text-center border-b border-[var(--border-subtle)]">Вердикт</th>
                      </tr>
                    </thead>
                    <tbody>
                      {activeRun.comparison_rows.map((row, idx) => (
                        <tr
                          key={idx}
                          className="border-b border-[var(--border-subtle)] last:border-b-0 hover:bg-white/[0.03]"
                        >
                          <td className="px-2 py-1 text-center font-num">{row.iteration}</td>
                          <td className="px-2 py-1 font-mono">{row.strategy}</td>
                          <td className="px-2 py-1">
                            {row.ticker} {row.timeframe}
                          </td>
                          <td className="px-2 py-1 text-right font-num">{row.oos_trades}</td>
                          <td className="px-2 py-1 text-right font-num">{formatRub(row.oos_net_pnl_rub)}</td>
                          <td className="px-2 py-1 text-right font-num">
                            {formatRub(row.stress_2x_net_pnl_rub)}
                          </td>
                          <td className="px-2 py-1 text-right font-num">{formatPercent(row.max_dd_pct)}</td>
                          <td className="px-2 py-1 text-center">
                            <span className={`px-1.5 py-0.5 rounded text-[9.5px] ${verdictBadgeClass(row.verdict)}`}>
                              {row.verdict}
                            </span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
