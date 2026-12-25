import { useEffect, useState, type FormEvent, type JSX } from "react";
import { AlertTriangle, CheckCircle2, ShieldAlert, X } from "lucide-react";
import {
  approveConditionalOrder,
  cancelConditionalOrder,
  createConditionalOrderDraft,
} from "../lib/api";
import { formatPercent, formatPrice, formatRub } from "../lib/format";
import type {
  BrokerMode,
  ConditionalOrderDraftPayload,
  ConditionalOrderType,
  ConditionalOrderView,
  ExecutionVenue,
} from "../types/api";

export interface ConditionalOrdersModalProps {
  open: boolean;
  initialTicker: string;
  referencePrice?: string | null;
  tradingHalted?: boolean;
  brokerMode?: BrokerMode;
  onClose: () => void;
  onChanged?: () => void;
}

const TYPE_OPTIONS: Array<{ id: ConditionalOrderType; label: string; desc: string }> = [
  { id: "STOP_LIMIT", label: "STOP-LIMIT", desc: "Заявка с защитным спредом" },
  { id: "OCO", label: "OCO", desc: "Связанные Take-Profit + Stop-Loss" },
  { id: "TRAILING_STOP", label: "TRAILING", desc: "Скользящий стоп за пиком цены" },
];

function normalizeDecimalField(raw: string): string | null {
  const cleaned = raw.trim().replace(/\s+/g, "").replace(",", ".");
  if (!/^\d+(?:\.\d+)?$/.test(cleaned)) {
    return null;
  }
  return cleaned;
}

function toRuInput(raw: string | null | undefined): string {
  if (!raw) {
    return "";
  }
  return raw.replace(".", ",");
}

export function ConditionalOrdersModal({
  open,
  initialTicker,
  referencePrice = null,
  tradingHalted = false,
  brokerMode = "paper",
  onClose,
  onChanged,
}: ConditionalOrdersModalProps): JSX.Element | null {
  const canUseBrokerServer =
    brokerMode === "tinvest_sandbox" || brokerMode === "tinvest_live";
  const [orderType, setOrderType] = useState<ConditionalOrderType>("STOP_LIMIT");
  const [executionVenue, setExecutionVenue] = useState<ExecutionVenue>(
    canUseBrokerServer ? "BROKER_SERVER" : "LOCAL_TERMINAL",
  );
  const [ticker, setTicker] = useState(initialTicker);
  const [triggerTicker, setTriggerTicker] = useState(initialTicker);
  const [side, setSide] = useState<"buy" | "sell">("sell");
  const [lotsInput, setLotsInput] = useState("1");
  const [triggerPriceInput, setTriggerPriceInput] = useState("");
  const [takeProfitInput, setTakeProfitInput] = useState("");
  const [stopLossInput, setStopLossInput] = useState("");
  const [trailOffsetInput, setTrailOffsetInput] = useState("1.50");
  const [refPriceInput, setRefPriceInput] = useState("");
  const [spreadInput, setSpreadInput] = useState("0.30");
  const [thesis, setThesis] = useState("");

  const [draftOrder, setDraftOrder] = useState<ConditionalOrderView | null>(null);
  const [draftLegs, setDraftLegs] = useState<ConditionalOrderView[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) {
      return;
    }
    setTicker(initialTicker.toUpperCase());
    setTriggerTicker(initialTicker.toUpperCase());
    setSide("sell");
    setLotsInput("1");
    setOrderType("STOP_LIMIT");
    setExecutionVenue(canUseBrokerServer ? "BROKER_SERVER" : "LOCAL_TERMINAL");
    setTriggerPriceInput(toRuInput(referencePrice));
    setTakeProfitInput("");
    setStopLossInput("");
    setTrailOffsetInput("1.50");
    setRefPriceInput(toRuInput(referencePrice));
    setSpreadInput("0.30");
    setThesis("");
    setDraftOrder(null);
    setDraftLegs([]);
    setError(null);
  }, [open, initialTicker, referencePrice, canUseBrokerServer]);

  useEffect(() => {
    if (!open) {
      return;
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) {
    return null;
  }

  const clearDraft = () => {
    setDraftOrder(null);
    setDraftLegs([]);
    setError(null);
  };

  const handleSelectType = (next: ConditionalOrderType) => {
    setOrderType(next);
    if (next === "OCO" || next === "TRAILING_STOP") {
      setExecutionVenue("LOCAL_TERMINAL");
    } else if (canUseBrokerServer) {
      setExecutionVenue("BROKER_SERVER");
    }
    clearDraft();
  };

  const handleDraftSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);

    const cleanTicker = ticker.trim().toUpperCase();
    if (!cleanTicker) {
      setError("Укажите тикер инструмента.");
      return;
    }

    const parsedLots = Number.parseInt(lotsInput.trim(), 10);
    if (!Number.isFinite(parsedLots) || parsedLots <= 0) {
      setError("Количество лотов должно быть положительным целым числом.");
      return;
    }

    const spreadPct = normalizeDecimalField(spreadInput);
    if (!spreadPct) {
      setError("Укажите корректный защитный спред (%).");
      return;
    }

    const cleanTriggerTicker = triggerTicker.trim().toUpperCase();
    const isCrossTicker = cleanTriggerTicker !== "" && cleanTriggerTicker !== cleanTicker;

    const payload: ConditionalOrderDraftPayload = {
      ticker: cleanTicker,
      side,
      order_type: orderType,
      lots: parsedLots,
      protective_spread_pct: spreadPct,
      execution_venue: executionVenue,
      thesis: thesis.trim() || undefined,
    };
    if (isCrossTicker) {
      payload.trigger_ticker = cleanTriggerTicker;
    }
    if (isCrossTicker && (brokerMode === "tinvest_live" || brokerMode === "tinvest_readonly")) {
      setError("Кросс-тикерный стоп запрещён в LIVE и Read-Only режимах.");
      return;
    }
    if (isCrossTicker) payload.execution_venue = "LOCAL_TERMINAL";

    if (orderType === "STOP_LIMIT") {
      const trig = normalizeDecimalField(triggerPriceInput);
      if (!trig) {
        setError("Укажите цену активации (trigger_price).");
        return;
      }
      payload.trigger_price = trig;
    } else if (orderType === "OCO") {
      const tp = normalizeDecimalField(takeProfitInput);
      const sl = normalizeDecimalField(stopLossInput);
      if (!tp || !sl) {
        setError("Для OCO-заявки укажите Take-Profit и Stop-Loss.");
        return;
      }
      payload.take_profit_price = tp;
      payload.stop_loss_price = sl;
    } else if (orderType === "TRAILING_STOP") {
      const offset = normalizeDecimalField(trailOffsetInput);
      if (!offset) {
        setError("Укажите отступ трейлинга (%).");
        return;
      }
      payload.trail_offset_pct = offset;
      if (refPriceInput.trim()) {
        const refP = normalizeDecimalField(refPriceInput);
        if (!refP) {
          setError("Некорректная опорная цена.");
          return;
        }
        payload.reference_price = refP;
      }
    }

    setBusy(true);
    try {
      const res = await createConditionalOrderDraft(payload);
      setDraftOrder(res.order);
      if (res.oco_group_id && res.orders?.length) {
        const groupLegs = res.orders.filter((o) => o.oco_group_id === res.oco_group_id);
        setDraftLegs(groupLegs.length > 0 ? groupLegs : [res.order]);
      } else {
        setDraftLegs([res.order]);
      }
      onChanged?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось рассчитать черновик заявки");
    } finally {
      setBusy(false);
    }
  };

  const handleApprove = async () => {
    if (!draftOrder || tradingHalted) {
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await approveConditionalOrder(draftOrder.id);
      onChanged?.();
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось активировать заявку");
    } finally {
      setBusy(false);
    }
  };

  const handleDiscardDraft = async () => {
    if (!draftOrder) {
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await cancelConditionalOrder(draftOrder.id);
      onChanged?.();
    } catch {
      // Allow discarding locally even if backend already cancelled the draft.
    } finally {
      setDraftOrder(null);
      setDraftLegs([]);
      setBusy(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 bg-black/72 backdrop-blur-[2px] flex items-center justify-center p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="conditional-orders-title"
      data-testid="conditional-orders-modal"
      onClick={(e) => {
        if (e.target === e.currentTarget) {
          onClose();
        }
      }}
    >
      <div className="w-full max-w-[560px] max-h-[90vh] flex flex-col rounded-xl border border-white/[0.08] bg-[#111113] shadow-2xl overflow-hidden text-[#FAFAFA]">
        {/* Header */}
        <div className="px-4 py-3 border-b border-white/[0.08] flex items-center justify-between gap-2 bg-[#18181B]">
          <div className="flex items-center gap-2 min-w-0">
            <ShieldAlert className="h-4 w-4 text-amber-400 shrink-0" />
            <h2 id="conditional-orders-title" className="text-[13.5px] font-semibold truncate">
              Условная заявка (QUIK-защита)
            </h2>
            <span
              data-testid="conditional-venue-badge"
              title={
                executionVenue === "BROKER_SERVER"
                  ? "Исполняется сервером брокера Т-Инвестиции — переживёт выключение ПК"
                  : "Отслеживается и исполняется локальным фоновым циклом терминала (не на сервере брокера)"
              }
              className={`shrink-0 px-1.5 py-0.5 rounded border text-[10px] font-medium whitespace-nowrap ${
                executionVenue === "BROKER_SERVER"
                  ? "border-emerald-500/45 bg-emerald-500/12 text-emerald-200"
                  : "border-amber-500/40 bg-amber-500/12 text-amber-200"
              }`}
            >
              {executionVenue === "BROKER_SERVER"
                ? "Серверная (брокер)"
                : "Локальная (терминал)"}
            </span>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Закрыть окно"
            className="h-7 w-7 rounded-md border border-white/[0.08] bg-[#09090B] hover:border-white/[0.08] flex items-center justify-center text-[#A1A1AA] hover:text-[#FAFAFA] cursor-pointer transition-colors"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-4 space-y-4">
          {canUseBrokerServer && orderType === "STOP_LIMIT" && (
            <div className="grid grid-cols-2 gap-1.5" data-testid="cond-venue-selector">
              <button
                type="button"
                onClick={() => {
                  setExecutionVenue("BROKER_SERVER");
                  clearDraft();
                }}
                data-testid="cond-venue-server"
                className={`h-8 px-2 rounded-lg border text-[11px] font-medium cursor-pointer transition-colors ${
                  executionVenue === "BROKER_SERVER"
                    ? "border-emerald-500/55 bg-emerald-500/15 text-emerald-200"
                    : "border-white/[0.08] bg-[#09090B] text-[#A1A1AA]"
                }`}
              >
                Серверная (брокер)
              </button>
              <button
                type="button"
                onClick={() => {
                  setExecutionVenue("LOCAL_TERMINAL");
                  clearDraft();
                }}
                data-testid="cond-venue-local"
                className={`h-8 px-2 rounded-lg border text-[11px] font-medium cursor-pointer transition-colors ${
                  executionVenue === "LOCAL_TERMINAL"
                    ? "border-amber-500/55 bg-amber-500/15 text-amber-200"
                    : "border-white/[0.08] bg-[#09090B] text-[#A1A1AA]"
                }`}
              >
                Локальная (терминал)
              </button>
            </div>
          )}
          <div
            className={`px-3 py-1.5 rounded-lg border text-[11px] ${
              executionVenue === "BROKER_SERVER"
                ? "border-emerald-500/25 bg-emerald-500/[0.06] text-emerald-100/85"
                : "border-amber-500/25 bg-amber-500/[0.06] text-amber-100/85"
            }`}
          >
            {executionVenue === "BROKER_SERVER" ? (
              <>
                Размещается на сервере брокера (<span className="font-mono text-emerald-200">StopOrdersService</span>) — переживёт выключение ПК и отменяется через <span className="font-mono text-rose-300">Kill Switch</span> / <span className="font-mono text-rose-300">Cancel All</span>.
              </>
            ) : (
              <>
                Исполняется локально в терминале (фоновый монитор работает и без открытого графика), проходит через <span className="font-mono text-amber-200">RiskEngine</span> и автоматически отменяется при активации <span className="font-mono text-rose-300">Kill Switch</span>.
              </>
            )}
          </div>
          {tradingHalted && (
            <div
              data-testid="cond-halted-banner"
              className="px-3 py-2 rounded-lg border border-rose-500/40 bg-rose-500/12 text-[11.5px] text-rose-200 flex items-center gap-2"
            >
              <AlertTriangle className="h-4 w-4 shrink-0 text-rose-400" />
              <span>Активен Kill Switch — активация заявок заблокирована.</span>
            </div>
          )}

          {/* Order Type Selector */}
          <div className="grid grid-cols-3 gap-2" role="group" aria-label="Тип условной заявки">
            {TYPE_OPTIONS.map((opt) => (
              <button
                key={opt.id}
                type="button"
                onClick={() => handleSelectType(opt.id)}
                data-testid={`cond-type-${opt.id}`}
                className={`p-2 rounded-lg border text-left cursor-pointer transition-colors ${
                  orderType === opt.id
                    ? "border-white/[0.12] bg-white/[0.08] text-[#FAFAFA]"
                    : "border-white/[0.08] bg-[#09090B] text-[#A1A1AA] hover:border-white/[0.08] hover:text-[#FAFAFA]"
                }`}
              >
                <div className="text-[11.5px] font-semibold font-mono">{opt.label}</div>
                <div className="text-[10px] text-[#A1A1AA] mt-0.5 leading-tight">{opt.desc}</div>
              </button>
            ))}
          </div>

          <form id="conditional-order-form" onSubmit={(e) => void handleDraftSubmit(e)} className="space-y-3">
            {/* Common row */}
            <div className="grid grid-cols-4 gap-2.5">
              <label className="flex flex-col gap-1 text-[10.5px] text-[#A1A1AA]">
                <span>Тикер</span>
                <input
                  type="text"
                  value={ticker}
                  onChange={(e) => {
                    setTicker(e.target.value.toUpperCase());
                    if (draftOrder) clearDraft();
                  }}
                  data-testid="cond-ticker-input"
                  className="h-[30px] px-2.5 rounded-md bg-[#09090B] border border-white/[0.08] focus:border-white/[0.22] focus:outline-none text-[12px] font-semibold text-[#FAFAFA]"
                />
              </label>
              <label className="flex flex-col gap-1 text-[10.5px] text-[#A1A1AA]"><span>Тикер-триггер</span><input type="text" value={triggerTicker} onChange={(e) => { const value = e.target.value.toUpperCase(); setTriggerTicker(value); if (value.trim() && value.trim() !== ticker.trim()) setExecutionVenue("LOCAL_TERMINAL"); if (draftOrder) clearDraft(); }} data-testid="cond-trigger-ticker-input" className="h-[30px] rounded-md border border-white/[0.08] bg-[#09090B] px-2.5 text-[12px] font-semibold text-[#FAFAFA]" /></label>

              <div className="flex flex-col gap-1 text-[10.5px] text-[#A1A1AA]">
                <span>Сторона</span>
                <div className="grid grid-cols-2 gap-1 h-[30px]">
                  <button
                    type="button"
                    onClick={() => {
                      setSide("buy");
                      if (draftOrder) clearDraft();
                    }}
                    data-testid="cond-side-buy"
                    className={`rounded-md border text-[11px] font-medium cursor-pointer transition-colors ${
                      side === "buy"
                        ? "border-emerald-500/50 bg-emerald-500/15 text-emerald-300"
                        : "border-white/[0.08] bg-[#09090B] text-[#A1A1AA]"
                    }`}
                  >
                    Покупка
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setSide("sell");
                      if (draftOrder) clearDraft();
                    }}
                    data-testid="cond-side-sell"
                    className={`rounded-md border text-[11px] font-medium cursor-pointer transition-colors ${
                      side === "sell"
                        ? "border-rose-500/50 bg-rose-500/15 text-rose-300"
                        : "border-white/[0.08] bg-[#09090B] text-[#A1A1AA]"
                    }`}
                  >
                    Продажа
                  </button>
                </div>
              </div>

              <label className="flex flex-col gap-1 text-[10.5px] text-[#A1A1AA]">
                <span>Лоты</span>
                <input
                  type="text"
                  inputMode="numeric"
                  value={lotsInput}
                  onChange={(e) => {
                    setLotsInput(e.target.value);
                    if (draftOrder) clearDraft();
                  }}
                  data-testid="cond-lots-input"
                  className="h-[30px] px-2.5 rounded-md bg-[#09090B] border border-white/[0.08] focus:border-white/[0.22] focus:outline-none text-right font-num tabular-nums text-[12px] text-[#FAFAFA]"
                />
              </label>
            </div>

            {/* Type-specific fields */}
            {orderType === "STOP_LIMIT" && (
              <div className="grid grid-cols-2 gap-2.5">
                <label className="flex flex-col gap-1 text-[10.5px] text-[#A1A1AA]">
                  <span>Цена активации (trigger) ₽</span>
                  <input
                    type="text"
                    inputMode="decimal"
                    value={triggerPriceInput}
                    onChange={(e) => {
                      setTriggerPriceInput(e.target.value);
                      if (draftOrder) clearDraft();
                    }}
                    placeholder="280,00"
                    data-testid="cond-trigger-price-input"
                    className="h-[30px] px-2.5 rounded-md bg-[#09090B] border border-white/[0.08] focus:border-white/[0.22] focus:outline-none text-right font-num tabular-nums text-[12px] text-[#FAFAFA]"
                  />
                </label>

                <label className="flex flex-col gap-1 text-[10.5px] text-[#A1A1AA]">
                  <span>Защитный спред, %</span>
                  <input
                    type="text"
                    inputMode="decimal"
                    value={spreadInput}
                    onChange={(e) => {
                      setSpreadInput(e.target.value);
                      if (draftOrder) clearDraft();
                    }}
                    placeholder="0,30"
                    data-testid="cond-spread-input"
                    className="h-[30px] px-2.5 rounded-md bg-[#09090B] border border-white/[0.08] focus:border-white/[0.22] focus:outline-none text-right font-num tabular-nums text-[12px] text-[#FAFAFA]"
                  />
                </label>
              </div>
            )}

            {orderType === "OCO" && (
              <div className="grid grid-cols-3 gap-2.5">
                <label className="flex flex-col gap-1 text-[10.5px] text-[#A1A1AA]">
                  <span>Take-Profit ₽</span>
                  <input
                    type="text"
                    inputMode="decimal"
                    value={takeProfitInput}
                    onChange={(e) => {
                      setTakeProfitInput(e.target.value);
                      if (draftOrder) clearDraft();
                    }}
                    placeholder="310,00"
                    data-testid="cond-tp-price-input"
                    className="h-[30px] px-2.5 rounded-md bg-[#09090B] border border-emerald-500/30 focus:border-emerald-500/60 focus:outline-none text-right font-num tabular-nums text-[12px] text-emerald-200"
                  />
                </label>

                <label className="flex flex-col gap-1 text-[10.5px] text-[#A1A1AA]">
                  <span>Stop-Loss ₽</span>
                  <input
                    type="text"
                    inputMode="decimal"
                    value={stopLossInput}
                    onChange={(e) => {
                      setStopLossInput(e.target.value);
                      if (draftOrder) clearDraft();
                    }}
                    placeholder="270,00"
                    data-testid="cond-sl-price-input"
                    className="h-[30px] px-2.5 rounded-md bg-[#09090B] border border-rose-500/30 focus:border-rose-500/60 focus:outline-none text-right font-num tabular-nums text-[12px] text-rose-200"
                  />
                </label>

                <label className="flex flex-col gap-1 text-[10.5px] text-[#A1A1AA]">
                  <span>Защитный спред, %</span>
                  <input
                    type="text"
                    inputMode="decimal"
                    value={spreadInput}
                    onChange={(e) => {
                      setSpreadInput(e.target.value);
                      if (draftOrder) clearDraft();
                    }}
                    placeholder="0,30"
                    data-testid="cond-spread-input"
                    className="h-[30px] px-2.5 rounded-md bg-[#09090B] border border-white/[0.08] focus:border-white/[0.22] focus:outline-none text-right font-num tabular-nums text-[12px] text-[#FAFAFA]"
                  />
                </label>
              </div>
            )}

            {orderType === "TRAILING_STOP" && (
              <div className="grid grid-cols-3 gap-2.5">
                <label className="flex flex-col gap-1 text-[10.5px] text-[#A1A1AA]">
                  <span>Отступ трейлинга, %</span>
                  <input
                    type="text"
                    inputMode="decimal"
                    value={trailOffsetInput}
                    onChange={(e) => {
                      setTrailOffsetInput(e.target.value);
                      if (draftOrder) clearDraft();
                    }}
                    placeholder="1,50"
                    data-testid="cond-trail-offset-input"
                    className="h-[30px] px-2.5 rounded-md bg-[#09090B] border border-white/[0.08] focus:border-white/[0.22] focus:outline-none text-right font-num tabular-nums text-[12px] text-[#FAFAFA]"
                  />
                </label>

                <label className="flex flex-col gap-1 text-[10.5px] text-[#A1A1AA]">
                  <span>Опорная цена ₽</span>
                  <input
                    type="text"
                    inputMode="decimal"
                    value={refPriceInput}
                    onChange={(e) => {
                      setRefPriceInput(e.target.value);
                      if (draftOrder) clearDraft();
                    }}
                    placeholder="285,00"
                    data-testid="cond-ref-price-input"
                    className="h-[30px] px-2.5 rounded-md bg-[#09090B] border border-white/[0.08] focus:border-white/[0.22] focus:outline-none text-right font-num tabular-nums text-[12px] text-[#FAFAFA]"
                  />
                </label>

                <label className="flex flex-col gap-1 text-[10.5px] text-[#A1A1AA]">
                  <span>Защитный спред, %</span>
                  <input
                    type="text"
                    inputMode="decimal"
                    value={spreadInput}
                    onChange={(e) => {
                      setSpreadInput(e.target.value);
                      if (draftOrder) clearDraft();
                    }}
                    placeholder="0,30"
                    data-testid="cond-spread-input"
                    className="h-[30px] px-2.5 rounded-md bg-[#09090B] border border-white/[0.08] focus:border-white/[0.22] focus:outline-none text-right font-num tabular-nums text-[12px] text-[#FAFAFA]"
                  />
                </label>
              </div>
            )}

            <label className="flex flex-col gap-1 text-[10.5px] text-[#A1A1AA]">
              <span>Тезис сделки (опционально)</span>
              <input
                type="text"
                value={thesis}
                onChange={(e) => setThesis(e.target.value)}
                placeholder="Например: защита прибыли при пробое уровня"
                data-testid="cond-thesis-input"
                className="h-[30px] px-2.5 rounded-md bg-[#09090B] border border-white/[0.08] focus:border-white/[0.22] focus:outline-none text-[11.5px] text-[#FAFAFA] placeholder:text-[#71717A]"
              />
            </label>
          </form>

          {error && (
            <div
              data-testid="cond-error-banner"
              className="px-3 py-2 rounded-lg border border-rose-500/35 bg-rose-500/10 text-[11.5px] text-rose-200"
            >
              {error}
            </div>
          )}

          {/* DRAFT Preview Card */}
          {draftOrder && (
            <div
              data-testid="cond-draft-preview"
              className="rounded-lg border border-blue-500/25 bg-[#18181B] p-3 space-y-2.5"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5">
                  <span className="px-1.5 py-px rounded border border-blue-500/25 bg-[#3B82F6]/[0.12] text-[10px] font-mono font-semibold text-blue-400">
                    {draftOrder.status}
                  </span>
                  <span className="text-[11.5px] font-semibold text-[#FAFAFA]">
                    Предпросмотр защиты RiskEngine
                  </span>
                </div>
                {draftOrder.oco_group_id && (
                  <span className="px-1.5 py-px rounded border border-white/[0.12] bg-white/[0.08] text-[9.5px] font-mono text-[#FAFAFA]">
                    OCO ×{draftLegs.length}
                  </span>
                )}
              </div>

              <div className="space-y-2">
                {draftLegs.map((leg) => (
                  <div
                    key={leg.id}
                    className="rounded-md border border-white/[0.08] bg-[#09090B] p-2.5 space-y-1.5 text-[11px]"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-[10.5px] text-[#E4E4E7]">
                        {leg.order_type}
                        {leg.oco_leg_role ? ` · ${leg.oco_leg_role}` : ""}
                      </span>
                      <span className="font-num tabular-nums text-[#A1A1AA]">
                        {leg.lots} лот. ({leg.quantity} шт.)
                      </span>
                    </div>

                    <div className="grid grid-cols-2 gap-x-3 gap-y-1">
                      <div className="flex items-center justify-between">
                        <span className="text-[#A1A1AA]">Триггер:</span>
                        <span className="font-num tabular-nums text-[#FAFAFA]">
                          {formatPrice(leg.trigger_price)} ₽
                        </span>
                      </div>
                      <div className="flex items-center justify-between">
                        <span className="text-[#A1A1AA]">Лимит защиты:</span>
                        <span
                          data-testid="cond-preview-limit-price"
                          className="font-num tabular-nums font-semibold text-amber-300"
                        >
                          {formatPrice(leg.limit_price)} ₽
                        </span>
                      </div>
                      <div className="flex items-center justify-between">
                        <span className="text-[#A1A1AA]">Объём:</span>
                        <span className="font-num tabular-nums text-[#E4E4E7]">
                          {formatRub(leg.estimated_notional_rub, 2)}
                        </span>
                      </div>
                      <div className="flex items-center justify-between">
                        <span className="text-[#A1A1AA]">Комиссия:</span>
                        <span className="font-num tabular-nums text-[#E4E4E7]">
                          {formatRub(leg.estimated_commission_rub, 2)}
                        </span>
                      </div>
                      <div className="flex items-center justify-between col-span-2 pt-1 border-t border-white/[0.08]">
                        <span className="text-[#A1A1AA]">
                          Макс. проскальзывание ({formatPercent(leg.protective_spread_pct, false, 2)}):
                        </span>
                        <span className="font-num tabular-nums text-rose-300">
                          {formatRub(leg.max_slippage_rub, 2)}
                        </span>
                      </div>
                    </div>

                    {leg.risk_notes?.length > 0 && (
                      <ul className="pt-1 border-t border-white/[0.08] space-y-0.5 text-[10.5px] text-[#A1A1AA]">
                        {leg.risk_notes.map((note, idx) => (
                          <li key={idx} className="flex items-start gap-1.5">
                            <span className="text-[#FAFAFA] mt-0.5">•</span>
                            <span>{note}</span>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>

        {/* Footer Actions */}
        <div className="px-4 py-3 border-t border-white/[0.08] bg-[#18181B] flex items-center justify-between gap-2">
          {!draftOrder ? (
            <>
              <button
                type="button"
                onClick={onClose}
                className="h-[32px] px-3 rounded-md border border-white/[0.08] bg-[#09090B] hover:text-[#FAFAFA] text-[11.5px] text-[#A1A1AA] cursor-pointer transition-colors"
              >
                Отмена
              </button>
              <button
                type="submit"
                form="conditional-order-form"
                disabled={busy}
                data-testid="cond-draft-btn"
                className="h-[32px] px-4 rounded-md border border-blue-500/25 bg-[#3B82F6]/[0.12] hover:bg-white/[0.08] text-[11.5px] font-semibold text-blue-400 cursor-pointer disabled:opacity-50 transition-colors"
              >
                {busy ? "Расчёт…" : "Рассчитать DRAFT"}
              </button>
            </>
          ) : (
            <>
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleDiscardDraft()}
                data-testid="cond-discard-draft-btn"
                className="h-[32px] px-3 rounded-md border border-white/[0.08] bg-[#09090B] hover:border-rose-500/40 hover:text-rose-200 text-[11.5px] text-[#A1A1AA] cursor-pointer disabled:opacity-50 transition-colors"
              >
                Отменить черновик
              </button>
              <button
                type="button"
                disabled={busy || tradingHalted || ((draftOrder.trigger_ticker ?? draftOrder.ticker) !== draftOrder.ticker && (brokerMode === "tinvest_live" || brokerMode === "tinvest_readonly"))}
                onClick={() => void handleApprove()}
                data-testid="cond-approve-btn"
                className="h-[32px] px-4 rounded-md border border-emerald-500/50 bg-emerald-500/20 hover:bg-emerald-500/30 text-[11.5px] font-semibold text-emerald-200 flex items-center gap-1.5 cursor-pointer disabled:opacity-45 disabled:cursor-not-allowed transition-colors"
              >
                <CheckCircle2 className="h-3.5 w-3.5" />
                <span>{busy ? "Активация…" : "Подтвердить и активировать"}</span>
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
