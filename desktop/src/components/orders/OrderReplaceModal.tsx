import { useEffect, useRef, useState } from "react";
import type { ActiveOrder, BrokerMode } from "../../types/api";
import { ApiError } from "../../lib/api";
import { replaceActiveOrder } from "../../lib/orderReplaceApi";
import { formatPrice } from "../../lib/format";
import { Button, Input } from "../ui";

interface Props {
  order: ActiveOrder;
  brokerMode: BrokerMode;
  onClose: () => void;
  onReplaced: () => Promise<void> | void;
  initialPrice?: string;
}

export function OrderReplaceModal({ order, brokerMode, onClose, onReplaced, initialPrice }: Props) {
  const [price, setPrice] = useState(initialPrice ?? order.limit_price);
  const [quantity, setQuantity] = useState(String(order.quantity));
  const [liveConfirmed, setLiveConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [outcomeUnknown, setOutcomeUnknown] = useState(false);
  const controllerRef = useRef<AbortController | null>(null);
  const readOnly = brokerMode === "tinvest_readonly";
  const live = brokerMode === "tinvest_live";

  useEffect(() => () => controllerRef.current?.abort(), []);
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

  const submit = async () => {
    if (busy || readOnly) return;
    const nextQuantity = Number(quantity);
    if (!Number.isInteger(nextQuantity) || nextQuantity <= 0 || nextQuantity % order.lot_size !== 0) {
      setError(`Количество должно быть положительным и кратным ${order.lot_size} шт.`);
      return;
    }
    if (live && !liveConfirmed) {
      setError("Для Live Replace требуется явное подтверждение.");
      return;
    }
    const controller = new AbortController();
    controllerRef.current = controller;
    setBusy(true);
    setError(null);
    setOutcomeUnknown(false);
    try {
      await replaceActiveOrder(
        order.id,
        {
          ...(price !== order.limit_price ? { new_price: price } : {}),
          ...(nextQuantity !== order.quantity ? { new_quantity: nextQuantity } : {}),
          ...(live
            ? { confirm_live: true, idempotency_key: crypto.randomUUID() }
            : {}),
        },
        controller.signal,
      );
      await onReplaced();
      onClose();
    } catch (err) {
      if (controller.signal.aborted) return;
      const apiError = err instanceof ApiError ? err : null;
      const message = err instanceof Error ? err.message : "Не удалось заменить заявку";
      const unknown = apiError?.status === 502 || message.includes("REPLACE_OUTCOME_UNKNOWN");
      setOutcomeUnknown(unknown);
      setError(
        unknown
          ? "Исход замены неизвестен. Не повторяйте запрос вслепую — обновите ордера и портфель."
          : message === "LIVE_CONFIRMATION_REQUIRED"
            ? "Сервер требует новое явное подтверждение Live Replace."
            : message,
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-[90] grid place-items-center bg-black/65" role="dialog" aria-modal="true" data-testid="order-replace-modal">
      <div className="w-[360px] rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 shadow-2xl">
        <div className="mb-3 flex items-start justify-between gap-3">
          <div>
            <h2 className="text-sm font-semibold text-[var(--text-primary)]">Replace {order.ticker}</h2>
            <p className="text-[10.5px] text-[var(--text-muted)]">{order.side === "buy" ? "Покупка" : "Продажа"} · {formatPrice(order.limit_price)} · {order.quantity} шт.</p>
          </div>
          <Button size="xs" variant="ghost" onClick={onClose}>Закрыть</Button>
        </div>
        <div className="space-y-3">
          <label className="block text-[11px] text-[var(--text-secondary)]">Новая цена
            <Input data-testid="replace-price" value={price} onChange={(e) => setPrice(e.target.value.replace(",", "."))} className="mt-1 font-num tabular-nums" />
          </label>
          <label className="block text-[11px] text-[var(--text-secondary)]">Количество, шт. (шаг {order.lot_size})
            <Input data-testid="replace-quantity" type="number" min={order.lot_size} step={order.lot_size} value={quantity} onChange={(e) => setQuantity(e.target.value)} className="mt-1 font-num tabular-nums" />
          </label>
          {readOnly && <p className="rounded border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-2 text-[11px] text-[var(--text-muted)]">T-Invest Read-Only запрещает изменение заявок.</p>}
          {live && <label className="flex items-start gap-2 text-[11px] text-[var(--text-secondary)]"><input data-testid="replace-live-confirm" type="checkbox" checked={liveConfirmed} onChange={(e) => setLiveConfirmed(e.target.checked)} /><span>Подтверждаю замену реальной заявки. Будет создан свежий idempotency key.</span></label>}
          {error && <p role="alert" className={`text-[11px] ${outcomeUnknown ? "text-[var(--color-warning)]" : "text-[var(--color-negative)]"}`}>{error}</p>}
          <div className="flex justify-end gap-2">
            {outcomeUnknown && <Button size="sm" variant="secondary" onClick={() => void onReplaced()}>Обновить состояние</Button>}
            <Button data-testid="replace-submit" size="sm" variant="primary" disabled={readOnly || busy || (live && !liveConfirmed)} onClick={() => void submit()}>{busy ? "Замена…" : "Заменить"}</Button>
          </div>
        </div>
      </div>
    </div>
  );
}