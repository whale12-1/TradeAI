import { useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, Loader2, ShieldAlert, X } from "lucide-react";
import { createOrderDiff } from "../lib/api";
import type { OrderDiffView, OrderSide, OrderType } from "../types/api";
import { OrderDiffCard } from "./OrderDiffCard";

interface OrderTicketPanelProps {
  ticker: string;
  referencePrice?: string | null;
  tradingHalted: boolean;
  onClose?: () => void;
  onDraftCreated?: (diff: OrderDiffView) => void;
  onApproveDiff: (diffId: string) => Promise<void>;
  onRejectDiff: (diffId: string) => Promise<void>;
  onShowDiffOnChart?: (diff: OrderDiffView) => void;
}

function normalizeDecimalInput(raw: string): string | null {
  const cleaned = raw.trim().replace(/\s+/g, "").replace(",", ".");
  if (!cleaned) {
    return null;
  }
  if (!/^\d+(?:\.\d+)?$/.test(cleaned)) {
    return null;
  }
  return cleaned;
}

export function OrderTicketPanel({
  ticker,
  referencePrice,
  tradingHalted,
  onClose,
  onDraftCreated,
  onApproveDiff,
  onRejectDiff,
  onShowDiffOnChart,
}: OrderTicketPanelProps) {
  const [side, setSide] = useState<OrderSide>("buy");
  const [orderType, setOrderType] = useState<OrderType>("MARKET");
  const [lotsInput, setLotsInput] = useState("1");
  const [limitPriceInput, setLimitPriceInput] = useState("");
  const [stopLossInput, setStopLossInput] = useState("");
  const [takeProfitInput, setTakeProfitInput] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [previewDiff, setPreviewDiff] = useState<OrderDiffView | null>(null);

  useEffect(() => {
    setPreviewDiff(null);
    setError(null);
    if (referencePrice) {
      setLimitPriceInput(referencePrice.replace(".", ","));
    }
  }, [ticker, referencePrice]);

  const handleBuildPreview = async () => {
    setError(null);
    const parsedLots = Number.parseInt(lotsInput.trim(), 10);
    if (!Number.isSafeInteger(parsedLots) || parsedLots <= 0) {
      setError("Укажите положительное целое количество лотов.");
      return;
    }

    let limitPrice: string | undefined;
    if (orderType === "LIMIT") {
      const normalized = normalizeDecimalInput(limitPriceInput);
      if (!normalized) {
        setError("Для лимитной заявки укажите корректную цену лимита.");
        return;
      }
      limitPrice = normalized;
    }

    const stopLoss = stopLossInput.trim() ? normalizeDecimalInput(stopLossInput) : null;
    if (stopLossInput.trim() && !stopLoss) {
      setError("Некорректное значение стоп-лосса.");
      return;
    }

    const takeProfit = takeProfitInput.trim() ? normalizeDecimalInput(takeProfitInput) : null;
    if (takeProfitInput.trim() && !takeProfit) {
      setError("Некорректное значение тейк-профита.");
      return;
    }

    setSubmitting(true);
    try {
      const draft = await createOrderDiff({
        ticker,
        side,
        order_type: orderType,
        lots: parsedLots,
        limit_price: limitPrice,
        stop_loss: stopLoss ?? undefined,
        take_profit: takeProfit ?? undefined,
        source: "manual_ticket",
        reason: `Ручной тикет (${side.toUpperCase()} ${orderType} ${parsedLots} лот.)`,
      });
      setPreviewDiff(draft);
      onDraftCreated?.(draft);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось сформировать Order Diff.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleApprove = async (diffId: string) => {
    setActionBusy(true);
    setError(null);
    try {
      await onApproveDiff(diffId);
      setPreviewDiff(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось исполнить заявку.");
    } finally {
      setActionBusy(false);
    }
  };

  const handleReject = async (diffId: string) => {
    setActionBusy(true);
    setError(null);
    try {
      await onRejectDiff(diffId);
      setPreviewDiff(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось отклонить черновик.");
    } finally {
      setActionBusy(false);
    }
  };

  return (
    <div
      data-testid="manual-order-ticket"
      className="border-b border-white/[0.08] bg-[#09090B] px-3 py-2 flex flex-col gap-2"
    >
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <div className="flex items-center gap-2 min-w-0">
          <span className="text-[11px] font-semibold text-[#FAFAFA]">
            Ручная заявка · <span className="text-[#FAFAFA] font-mono">{ticker}</span>
          </span>
          <span className="px-1.5 py-px rounded border border-blue-500/25 bg-[#3B82F6]/[0.12] text-[9.5px] font-medium text-blue-400">
            RiskEngine + Order Diff
          </span>
          {tradingHalted && (
            <span className="inline-flex items-center gap-1 px-1.5 py-px rounded border border-rose-500/40 bg-rose-500/15 text-[9.5px] text-rose-300">
              <ShieldAlert className="h-3 w-3 shrink-0" />
              Kill Switch активен
            </span>
          )}
        </div>
        {onClose && (
          <button
            type="button"
            onClick={onClose}
            aria-label="Скрыть тикет заявки"
            className="h-5 w-5 rounded border border-white/[0.08] bg-white/[0.03] hover:bg-white/[0.08] flex items-center justify-center text-[#A1A1AA] hover:text-[#FAFAFA] cursor-pointer"
          >
            <X className="h-3 w-3" />
          </button>
        )}
      </div>

      <div className="flex items-end gap-2 flex-wrap">
        {/* Side */}
        <div className="flex items-center rounded-md border border-white/[0.08] bg-[#09090B] p-0.5">
          <button
            type="button"
            data-testid="ticket-side-buy"
            onClick={() => setSide("buy")}
            className={`h-[24px] px-2.5 rounded text-[11px] font-semibold cursor-pointer transition-colors ${
              side === "buy"
                ? "bg-emerald-500/25 text-emerald-300 border border-emerald-500/40"
                : "text-[#A1A1AA] hover:text-[#FAFAFA]"
            }`}
          >
            BUY
          </button>
          <button
            type="button"
            data-testid="ticket-side-sell"
            onClick={() => setSide("sell")}
            className={`h-[24px] px-2.5 rounded text-[11px] font-semibold cursor-pointer transition-colors ${
              side === "sell"
                ? "bg-rose-500/25 text-rose-300 border border-rose-500/40"
                : "text-[#A1A1AA] hover:text-[#FAFAFA]"
            }`}
          >
            SELL
          </button>
        </div>

        {/* Order Type */}
        <div className="flex items-center rounded-md border border-white/[0.08] bg-[#09090B] p-0.5">
          <button
            type="button"
            data-testid="ticket-type-market"
            onClick={() => setOrderType("MARKET")}
            className={`h-[24px] px-2 rounded text-[10.5px] font-mono cursor-pointer transition-colors ${
              orderType === "MARKET"
                ? "bg-white/[0.10] text-[#FAFAFA]"
                : "text-[#A1A1AA] hover:text-[#FAFAFA]"
            }`}
          >
            MARKET
          </button>
          <button
            type="button"
            data-testid="ticket-type-limit"
            onClick={() => setOrderType("LIMIT")}
            className={`h-[24px] px-2 rounded text-[10.5px] font-mono cursor-pointer transition-colors ${
              orderType === "LIMIT"
                ? "bg-white/[0.10] text-[#FAFAFA]"
                : "text-[#A1A1AA] hover:text-[#FAFAFA]"
            }`}
          >
            LIMIT
          </button>
        </div>

        {/* Lots */}
        <label className="flex flex-col gap-0.5 text-[10px] text-[#A1A1AA]">
          <span>Лоты</span>
          <div className="flex items-center gap-1">
            <input
              type="text"
              inputMode="numeric"
              value={lotsInput}
              onChange={(e) => setLotsInput(e.target.value)}
              data-testid="ticket-lots-input"
              className="h-[26px] w-[58px] px-2 rounded border border-white/[0.10] bg-[#09090B] text-[11px] font-num text-[#FAFAFA] focus:outline-none focus:border-white/[0.22]"
            />
            {[1, 5, 10].map((preset) => (
              <button
                key={preset}
                type="button"
                onClick={() => setLotsInput(String(preset))}
                className="h-[26px] px-1.5 rounded border border-white/[0.07] bg-white/[0.03] hover:bg-white/[0.08] text-[10px] font-num text-[#A1A1AA] cursor-pointer"
              >
                {preset}
              </button>
            ))}
          </div>
        </label>

        {/* Limit price */}
        {orderType === "LIMIT" && (
          <label className="flex flex-col gap-0.5 text-[10px] text-[#A1A1AA]">
            <span>Цена лимита, ₽</span>
            <input
              type="text"
              inputMode="decimal"
              value={limitPriceInput}
              onChange={(e) => setLimitPriceInput(e.target.value)}
              data-testid="ticket-limit-price-input"
              placeholder="285,00"
              className="h-[26px] w-[86px] px-2 rounded border border-white/[0.10] bg-[#09090B] text-[11px] font-num text-[#FAFAFA] focus:outline-none focus:border-white/[0.22]"
            />
          </label>
        )}

        {/* Optional SL / TP */}
        <label className="flex flex-col gap-0.5 text-[10px] text-[#A1A1AA]">
          <span>SL (опц.)</span>
          <input
            type="text"
            inputMode="decimal"
            value={stopLossInput}
            onChange={(e) => setStopLossInput(e.target.value)}
            data-testid="ticket-sl-input"
            placeholder="—"
            className="h-[26px] w-[76px] px-2 rounded border border-white/[0.10] bg-[#09090B] text-[11px] font-num text-[#FAFAFA] focus:outline-none focus:border-rose-400/50"
          />
        </label>

        <label className="flex flex-col gap-0.5 text-[10px] text-[#A1A1AA]">
          <span>TP (опц.)</span>
          <input
            type="text"
            inputMode="decimal"
            value={takeProfitInput}
            onChange={(e) => setTakeProfitInput(e.target.value)}
            data-testid="ticket-tp-input"
            placeholder="—"
            className="h-[26px] w-[76px] px-2 rounded border border-white/[0.10] bg-[#09090B] text-[11px] font-num text-[#FAFAFA] focus:outline-none focus:border-emerald-400/50"
          />
        </label>

        <button
          type="button"
          disabled={submitting}
          onClick={() => void handleBuildPreview()}
          data-testid="ticket-preview-btn"
          className="h-[26px] px-3 rounded-md border border-white/[0.12] bg-white/[0.08] hover:bg-white/[0.08] text-[11px] font-semibold text-[#FAFAFA] disabled:opacity-45 cursor-pointer flex items-center gap-1.5 transition-colors whitespace-nowrap"
        >
          {submitting ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin shrink-0" />
          ) : (
            <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
          )}
          <span>Проверить (Order Diff)</span>
        </button>
      </div>

      {error && (
        <div
          data-testid="ticket-error-banner"
          className="px-2.5 py-1 rounded border border-rose-500/35 bg-rose-500/12 text-[10.5px] text-rose-200 flex items-center gap-1.5"
        >
          <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-rose-400" />
          <span>{error}</span>
        </div>
      )}

      {previewDiff && (
        <div className="max-h-[260px] overflow-y-auto">
          <OrderDiffCard
            diff={previewDiff}
            tradingHalted={tradingHalted}
            busy={actionBusy}
            onShowOnChart={onShowDiffOnChart}
            onApprove={handleApprove}
            onReject={handleReject}
          />
        </div>
      )}
    </div>
  );
}
