import { useEffect, useRef, useState } from "react";
import { Loader2, X } from "lucide-react";
import { executeFlattenAll, previewFlattenAll } from "../../lib/guardedExecutionApi";
import type { BrokerMode, FlattenExecutionResult, FlattenPreviewResult } from "../../types/api";
import { Button, Input } from "../ui";

export function FlattenAllModal({ brokerMode, onClose, onCompleted }: { brokerMode: BrokerMode; onClose: () => void; onCompleted: () => Promise<void> | void }) {
  const [preview, setPreview] = useState<FlattenPreviewResult | null>(null);
  const [result, setResult] = useState<FlattenExecutionResult | null>(null);
  const [phrase, setPhrase] = useState("");
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const controllerRef = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController(); controllerRef.current = controller;
    void previewFlattenAll(controller.signal).then((value) => { if (!controller.signal.aborted) setPreview(value); }).catch((err) => { if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "Предпросмотр недоступен"); }).finally(() => { if (!controller.signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, []);
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) {
        event.stopPropagation();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [busy, onClose]);
  const execute = async () => {
    controllerRef.current?.abort(); const controller = new AbortController(); controllerRef.current = controller;
    setBusy(true); setError(null);
    try { const value = await executeFlattenAll(crypto.randomUUID(), brokerMode === "tinvest_live" ? phrase : null, controller.signal); setResult(value); await onCompleted(); }
    catch (err) { if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "Flatten All не выполнен"); }
    finally { if (!controller.signal.aborted) setBusy(false); }
  };
  const summary = preview?.summary;
  return <div className="fixed inset-0 z-[70] grid place-items-center bg-black/72 p-4" role="dialog" aria-modal="true" data-testid="flatten-all-modal"><div className="w-full max-w-[620px] rounded-lg border border-red-500/35 bg-[var(--bg-surface)] shadow-2xl"><header className="flex h-10 items-center justify-between border-b border-[var(--border-subtle)] px-3"><h2 className="text-[13px] font-semibold text-red-200">Flatten All</h2><button aria-label="Закрыть" onClick={onClose} disabled={busy}><X className="h-4 w-4" /></button></header><div className="space-y-3 p-3 text-[11px]">
    {busy && !preview ? <Loader2 className="h-4 w-4 animate-spin" /> : summary && <div className="grid grid-cols-4 gap-2 font-num tabular-nums"><div>Позиции<br/><b>{summary.positions.length}</b></div><div>Заявки<br/><b>{summary.active_orders.length}</b></div><div>Серверные стопы<br/><b>{summary.server_stops.length}</b></div><div>Локальные стопы<br/><b>{summary.local_stops.length}</b></div></div>}
    <div className="rounded border border-red-500/25 bg-red-500/10 p-2 text-red-200">Сначала будут отменены заявки и стопы, затем все позиции будут закрыты reduce-only рыночными заявками. Kill Switch не блокирует аварийный выход.</div>
    {brokerMode === "tinvest_readonly" && <div className="text-amber-300">Read-Only: исполнение запрещено, предпросмотр доступен.</div>}
    {brokerMode === "tinvest_live" && <label>Введите FLATTEN<Input data-testid="flatten-confirm-phrase" value={phrase} onChange={(e) => setPhrase(e.target.value)} /></label>}
    {result && <div data-testid="flatten-result" className={result.status === "PARTIAL_FAILURE" ? "text-amber-300" : "text-emerald-300"}>{result.status}: закрывающих заявок {result.closing_orders.length}, ошибок {result.failed.length}{result.failed.map((item) => <div key={`${item.stage}-${item.id}`} className="text-red-300">{item.stage} · {item.id}: {item.error}</div>)}</div>}
    {error && <div role="alert" className="text-red-300">{error}</div>}
    <div className="flex justify-end gap-2"><Button variant="ghost" onClick={onClose} disabled={busy}>Закрыть</Button><Button data-testid="flatten-execute" variant="danger" disabled={busy || !preview || brokerMode === "tinvest_readonly" || (brokerMode === "tinvest_live" && phrase !== "FLATTEN")} onClick={() => void execute()}>{busy && <Loader2 className="h-3 w-3 animate-spin" />}Flatten All</Button></div>
  </div></div></div>;
}