import { useEffect, useRef, useState } from "react";
import { Loader2, X } from "lucide-react";
import { forceExecuteStop, replaceStop } from "../../lib/guardedExecutionApi";
import type { BrokerMode, ConditionalOrderView } from "../../types/api";
import { Button, Input } from "../ui";

interface Props {
  stop: ConditionalOrderView;
  brokerMode: BrokerMode;
  initialPrice?: string;
  initialAction?: "replace" | "force";
  onClose: () => void;
  onCompleted: () => Promise<void> | void;
}

export function StopActionModal({ stop, brokerMode, initialPrice, initialAction = "replace", onClose, onCompleted }: Props) {
  const [action, setAction] = useState(initialAction);
  const [price, setPrice] = useState(initialPrice ?? stop.trigger_price);
  const [trailingIndent, setTrailingIndent] = useState(stop.trailing_indent ?? "");
  const [trailingSpread, setTrailingSpread] = useState(stop.trailing_spread ?? "");
  const [indentType, setIndentType] = useState(stop.indent_type ?? "PERCENT");
  const [liveConfirmed, setLiveConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const controllerRef = useRef<AbortController | null>(null);
  useEffect(() => () => controllerRef.current?.abort(), []);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape" && !busy) onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [busy, onClose]);

  const readonly = brokerMode === "tinvest_readonly";
  const liveBlocked = brokerMode === "tinvest_live" && !liveConfirmed;
  const submit = async () => {
    if (readonly || liveBlocked || busy) return;
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    setBusy(true); setError(null);
    try {
      const key = crypto.randomUUID();
      if (action === "force") await forceExecuteStop(stop.id, key, controller.signal);
      else await replaceStop(stop.id, {
        target_price: price.trim().replace(",", "."),
        trailing_indent: trailingIndent.trim() ? trailingIndent.trim().replace(",", ".") : null,
        trailing_spread: trailingSpread.trim() ? trailingSpread.trim().replace(",", ".") : null,
        indent_type: trailingIndent.trim() || trailingSpread.trim() ? indentType : null,
        confirm: true, idempotency_key: key, source: "manual",
      }, controller.signal);
      await onCompleted();
      onClose();
    } catch (err) {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "Операция со стопом не выполнена");
    } finally { if (!controller.signal.aborted) setBusy(false); }
  };

  return <div className="fixed inset-0 z-[70] grid place-items-center bg-black/72 p-4" role="dialog" aria-modal="true" data-testid="stop-action-modal" onClick={(e) => { if (e.target === e.currentTarget && !busy) onClose(); }}>
    <div className="w-full max-w-[500px] rounded-lg border border-[var(--border-strong)] bg-[var(--bg-surface)] shadow-2xl">
      <header className="flex h-10 items-center justify-between border-b border-[var(--border-subtle)] px-3"><h2 className="text-[13px] font-semibold">Стоп {stop.ticker} · {stop.order_type}</h2><button aria-label="Закрыть" onClick={onClose} disabled={busy}><X className="h-4 w-4" /></button></header>
      <div className="space-y-3 p-3 text-[11px]">
        <div className="flex gap-1"><Button size="xs" variant={action === "replace" ? "primary" : "ghost"} onClick={() => setAction("replace")}>Заменить</Button><Button size="xs" variant={action === "force" ? "danger" : "ghost"} onClick={() => setAction("force")}>Исполнить принудительно</Button></div>
        {action === "replace" ? <div className="grid grid-cols-2 gap-2"><label>Цена<Input data-testid="stop-target-price" value={price} onChange={(e) => setPrice(e.target.value)} /></label><label>Тип отступа<Input value={indentType} onChange={(e) => setIndentType(e.target.value)} /></label><label>Trailing indent<Input value={trailingIndent} onChange={(e) => setTrailingIndent(e.target.value)} /></label><label>Trailing spread<Input value={trailingSpread} onChange={(e) => setTrailingSpread(e.target.value)} /></label></div> : <div className="rounded border border-red-500/30 bg-red-500/10 p-2 text-red-200">Стоп будет отменён, затем будет отправлена reduce-only рыночная заявка.</div>}
        {readonly && <div className="text-amber-300">T-Invest Read-Only запрещает изменение и исполнение стопов.</div>}
        {brokerMode === "tinvest_live" && <label className="flex items-center gap-2"><input type="checkbox" checked={liveConfirmed} onChange={(e) => setLiveConfirmed(e.target.checked)} />Подтверждаю LIVE-операцию</label>}
        {error && <div role="alert" className="text-red-300">{error}</div>}
        <div className="flex justify-end gap-2"><Button variant="ghost" onClick={onClose} disabled={busy}>Отмена</Button><Button data-testid="stop-action-submit" variant={action === "force" ? "danger" : "primary"} disabled={readonly || liveBlocked || busy || (action === "replace" && !price.trim())} onClick={() => void submit()}>{busy && <Loader2 className="h-3 w-3 animate-spin" />}{action === "force" ? "Исполнить" : "Подтвердить замену"}</Button></div>
      </div>
    </div>
  </div>;
}