import { useCallback, useEffect, useRef, useState } from "react";
import { deletePocketItem, executePocket, listPocketItems, validatePocket } from "../../lib/pocketApi";
import { formatRub } from "../../lib/format";
import type { BrokerMode, PocketExecutionResult, PocketItemView, PocketValidationReport } from "../../types/api";
import { Button, Input } from "../ui";

export function TransactionPocketPanel({ brokerMode, refreshKey = 0, onChanged }: { brokerMode: BrokerMode; refreshKey?: number; onChanged?: () => void }) {
  const [items, setItems] = useState<PocketItemView[]>([]);
  const [report, setReport] = useState<PocketValidationReport | null>(null);
  const [result, setResult] = useState<PocketExecutionResult | null>(null);
  const [phrase, setPhrase] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const controller = useRef<AbortController | null>(null);
  const mutateAbortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      controller.current?.abort();
      mutateAbortRef.current?.abort();
    };
  }, []);
  const load = useCallback(async () => {
    controller.current?.abort(); const c = new AbortController(); controller.current = c;
    try { const next = (await listPocketItems(c.signal)).items; if (!c.signal.aborted && mountedRef.current) setItems(next); } catch (e) { if (!c.signal.aborted && mountedRef.current) setError(e instanceof Error ? e.message : "Не удалось загрузить карман"); }
  }, []);
  useEffect(() => { setReport(null); void load(); return () => controller.current?.abort(); }, [load, refreshKey]);
  const validate = async () => { mutateAbortRef.current?.abort(); const c = new AbortController(); mutateAbortRef.current = c; setBusy(true); setError(null); try { const next = await validatePocket(c.signal); if (!c.signal.aborted && mountedRef.current) setReport(next); } catch (e) { if (!c.signal.aborted && mountedRef.current) setError(e instanceof Error ? e.message : "Ошибка проверки"); } finally { if (!c.signal.aborted && mountedRef.current) setBusy(false); } };
  const execute = async () => { mutateAbortRef.current?.abort(); const c = new AbortController(); mutateAbortRef.current = c; setBusy(true); setError(null); try { const next = await executePocket({ confirm: true, idempotency_key: crypto.randomUUID(), source: "manual", ...(brokerMode === "tinvest_live" ? { confirm_phrase: phrase } : {}), remove_submitted: false }, c.signal); if (c.signal.aborted || !mountedRef.current) return; setResult(next); await load(); onChanged?.(); } catch (e) { if (!c.signal.aborted && mountedRef.current) setError(e instanceof Error ? e.message : "Ошибка исполнения"); } finally { if (!c.signal.aborted && mountedRef.current) setBusy(false); } };
  const removeItem = async (id: string) => { mutateAbortRef.current?.abort(); const c = new AbortController(); mutateAbortRef.current = c; setBusy(true); setError(null); try { await deletePocketItem(id, c.signal); if (c.signal.aborted || !mountedRef.current) return; setReport(null); await load(); } catch (e) { if (!c.signal.aborted && mountedRef.current) setError(e instanceof Error ? e.message : "Не удалось удалить позицию из кармана"); } finally { if (!c.signal.aborted && mountedRef.current) setBusy(false); } };
  return <div className="flex-1 min-h-0 overflow-y-auto p-3 text-[11px]" data-testid="transaction-pocket-panel">
    <div className="mb-2 flex items-center justify-between"><div><strong>Transaction Pocket</strong><p className="text-[10px] text-[var(--text-muted)]">Ручные DRAFT-заявки · RiskEngine перед исполнением</p></div><div className="flex gap-1"><Button size="xs" onClick={() => void validate()} disabled={busy || items.length === 0}>Проверить</Button><Button size="xs" variant="danger" onClick={() => void execute()} disabled={busy || items.length === 0 || brokerMode === "tinvest_readonly" || (brokerMode === "tinvest_live" && phrase !== "EXECUTE_POCKET")}>Исполнить</Button></div></div>
    {brokerMode === "tinvest_live" && <Input data-testid="pocket-confirm-phrase" aria-label="Подтверждение исполнения кармана" value={phrase} onChange={(e) => setPhrase(e.target.value)} placeholder="EXECUTE_POCKET" />}
    {error && <p role="alert" className="my-2 text-[var(--color-negative)]">{error}</p>}
    <div className="mt-2 divide-y divide-[var(--border-subtle)] border-y border-[var(--border-subtle)]">{items.length === 0 ? <p className="py-6 text-center text-[var(--text-muted)]">Карман пуст. Добавьте заявку из ручного тикета или DOM Pro.</p> : items.map((item) => { const verdict = report?.items.find((value) => value.item_id === item.id); return <div key={item.id} className="grid grid-cols-[80px_70px_1fr_auto] items-center gap-2 py-2 font-num tabular-nums"><strong>{item.ticker}</strong><span className={item.side === "buy" ? "text-[var(--color-positive)]" : "text-[var(--color-negative)]"}>{item.side.toUpperCase()}</span><span>{item.order_type} · {item.lots} лот. · {item.price ?? "MARKET"}{verdict ? ` · ${verdict.verdict} · ${formatRub(verdict.estimated_notional_rub)}` : ""}</span><Button size="xs" variant="ghost" disabled={busy || brokerMode === "tinvest_readonly"} onClick={() => void removeItem(item.id)}>Удалить</Button></div>; })}</div>
    {report && <div data-testid="pocket-validation" className="mt-2 font-num tabular-nums">Итого: {formatRub(report.total_estimated_notional_rub)} · комиссии {formatRub(report.total_estimated_fees_rub)}{report.aggregate_risk_codes.length ? ` · ${report.aggregate_risk_codes.join(", ")}` : ""}</div>}
    {result && <div data-testid="pocket-execution-result" className="mt-2 border-t border-[var(--border-subtle)] pt-2"><strong>{result.status}</strong> · отправлено {result.submitted.length} · заблокировано {result.skipped_blocked.length} · ошибок {result.failed.length}{result.failed.map((item) => <p key={item.item_id} className="text-[var(--color-negative)]">{item.item_id}: {item.error}</p>)}</div>}
  </div>;
}