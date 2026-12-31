import { useEffect, useRef, useState } from "react";
import { AlertTriangle, CheckCircle2, Loader2, ShieldAlert, X } from "lucide-react";
import { fetchExchangeSpec } from "../lib/marketExchangeApi";
import { createOtoOrder, previewOtoOrder } from "../lib/otoApi";
import { formatPrice, formatRub } from "../lib/format";
import type {
  BondPriceFromYtmResult,
  BrokerMode,
  ExchangeSpecView,
  OrderDiffView,
  OrderSide,
  OrderType,
  OtoPreviewResponse,
  TimeInForce,
} from "../types/api";
import { OrderDiffCard } from "./OrderDiffCard";

interface OrderTicketPanelProps {
  ticker: string;
  referencePrice?: string | null;
  tradingHalted: boolean;
  brokerMode?: BrokerMode;
  onClose?: () => void;
  onDraftCreated?: (diff: OrderDiffView) => void;
  onApproveDiff: (diffId: string) => Promise<void>;
  onRejectDiff: (diffId: string) => Promise<void>;
  onShowDiffOnChart?: (diff: OrderDiffView) => void;
  onStagePocket?: (item: { ticker: string; side: OrderSide; order_type: OrderType; lots: string; price?: string | null; time_in_force: TimeInForce; note?: string | null }) => Promise<void> | void;
}

const TIF_OPTIONS: TimeInForce[] = ["DAY", "IOC", "FOK", "POST_ONLY"];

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
  brokerMode = "paper",
  onClose,
  onDraftCreated,
  onApproveDiff,
  onRejectDiff,
  onShowDiffOnChart,
  onStagePocket,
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
  const [exchangeSpec, setExchangeSpec] = useState<ExchangeSpecView | null>(null);
  const [timeInForce, setTimeInForce] = useState<TimeInForce>("DAY");
  const [bondMode, setBondMode] = useState<"price" | "ytm">("price");
  const [ytmInput, setYtmInput] = useState("");
  const [ytmPricing, setYtmPricing] = useState<BondPriceFromYtmResult | null>(null);
  const [ytmLoading, setYtmLoading] = useState(false);
  const [otoEnabled, setOtoEnabled] = useState(false);
  const [otoSpreadInput, setOtoSpreadInput] = useState("0,20");
  const [otoPreview, setOtoPreview] = useState<OtoPreviewResponse | null>(null);
  const [otoBusy, setOtoBusy] = useState(false);
  const [otoSuccess, setOtoSuccess] = useState<string | null>(null);
  const [otoLiveConfirm, setOtoLiveConfirm] = useState(false);
  const [otoLivePhrase, setOtoLivePhrase] = useState("");
  const otoAbortRef = useRef<AbortController | null>(null);
  const exchangeAbortRef = useRef<AbortController | null>(null);
  const ytmAbortRef = useRef<AbortController | null>(null);
  const submitAbortRef = useRef<AbortController | null>(null);
  const previousTickerRef = useRef<string>(ticker);
  const isBond = exchangeSpec?.board === "TQOB" || exchangeSpec?.board === "TQCB";
  const isReadOnly = brokerMode === "tinvest_readonly";
  const isLive = brokerMode === "tinvest_live";

  useEffect(() => {
    const tickerChanged = previousTickerRef.current !== ticker;
    previousTickerRef.current = ticker;
    if (!tickerChanged) {
      // Stage 22-QA: live quote ticks must never wipe operator input — only prefill an empty price.
      if (referencePrice) {
        const formatted = referencePrice.replace(".", ",");
        setLimitPriceInput((prev) => (prev.trim() ? prev : formatted));
      }
      return;
    }
    setPreviewDiff(null);
    setOtoPreview(null);
    setOtoSuccess(null);
    setError(null);
    setBondMode("price");
    setYtmInput("");
    setYtmPricing(null);
    setYtmLoading(false);
    submitAbortRef.current?.abort();
    setSubmitting(false);
    setLimitPriceInput(referencePrice ? referencePrice.replace(".", ",") : "");
  }, [ticker, referencePrice]);

  useEffect(() => {
    exchangeAbortRef.current?.abort();
    setExchangeSpec(null);
    const controller = new AbortController();
    exchangeAbortRef.current = controller;
    void fetchExchangeSpec(ticker, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setExchangeSpec(value);
      })
      .catch(() => undefined);
    return () => controller.abort();
  }, [ticker]);

  useEffect(() => {
    const supported = exchangeSpec?.supported_time_in_force ?? ["DAY"];
    const validForOrderType = orderType === "LIMIT" || timeInForce === "DAY";
    if (!supported.includes(timeInForce) || !validForOrderType) setTimeInForce("DAY");
  }, [exchangeSpec?.supported_time_in_force, orderType, timeInForce]);

  useEffect(() => {
    ytmAbortRef.current?.abort();
    setYtmPricing(null);
    setYtmLoading(false);
    if (!isBond || bondMode !== "ytm" || document.hidden) return;
    const targetYtm = normalizeDecimalInput(ytmInput);
    const lots = Number.parseInt(lotsInput.trim(), 10);
    if (!targetYtm || !Number.isSafeInteger(lots) || lots < 1) return;
    const controller = new AbortController();
    ytmAbortRef.current = controller;
    const timer = window.setTimeout(() => {
      setYtmLoading(true);
      void import("../lib/bondOrderApi")
        .then(({ priceBondFromYtm }) => priceBondFromYtm(ticker, targetYtm, lots, controller.signal))
        .then((value) => {
          if (!controller.signal.aborted) setYtmPricing(value);
        })
        .catch((err) => {
          if (!controller.signal.aborted) {
            setError(err instanceof Error ? err.message : "Не удалось рассчитать цену по YTM.");
          }
        })
        .finally(() => {
          if (!controller.signal.aborted) setYtmLoading(false);
        });
    }, 300);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [bondMode, isBond, lotsInput, ticker, ytmInput]);

  useEffect(
    () => () => {
      exchangeAbortRef.current?.abort();
      ytmAbortRef.current?.abort();
      submitAbortRef.current?.abort();
      otoAbortRef.current?.abort();
    },
    [],
  );

  const [pocketBusy, setPocketBusy] = useState(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const handleStagePocket = async () => {
    if (!onStagePocket || isReadOnly || pocketBusy) return;
    const lots = Number.parseInt(lotsInput, 10);
    const price =
      orderType === "LIMIT"
        ? isBond && bondMode === "ytm"
          ? ytmPricing?.price_pct ?? null
          : normalizeDecimalInput(limitPriceInput)
        : null;
    if (!Number.isSafeInteger(lots) || lots < 1 || (orderType === "LIMIT" && !price)) {
      setError("Проверьте лоты и цену перед добавлением в карман.");
      return;
    }
    setError(null);
    setPocketBusy(true);
    try {
      await onStagePocket({
        ticker,
        side,
        order_type: orderType,
        lots: String(lots),
        price,
        time_in_force: orderType === "LIMIT" ? timeInForce : "DAY",
        note: "Ручной тикет",
      });
    } catch (e) {
      if (mountedRef.current) {
        setError(e instanceof Error ? e.message : "Не удалось добавить в карман");
      }
    } finally {
      if (mountedRef.current) setPocketBusy(false);
    }
  };

  const handleBuildPreview = async () => {
    setError(null);
    const parsedLots = Number.parseInt(lotsInput.trim(), 10);
    if (!Number.isSafeInteger(parsedLots) || parsedLots <= 0) {
      setError("Укажите положительное целое количество лотов.");
      return;
    }

    let limitPrice: string | undefined;
    if (orderType === "LIMIT") {
      const normalized = isBond && bondMode === "ytm" ? ytmPricing?.price_pct ?? null : normalizeDecimalInput(limitPriceInput);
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
    submitAbortRef.current?.abort();
    const controller = new AbortController();
    submitAbortRef.current = controller;
    try {
      const { createExecutionOrderDiff } = await import("../lib/executionApi");
      const draft = await createExecutionOrderDiff({
        ticker,
        side,
        order_type: orderType,
        lots: parsedLots,
        limit_price: limitPrice,
        stop_loss: stopLoss ?? undefined,
        take_profit: takeProfit ?? undefined,
        time_in_force: timeInForce,
        source: "manual_ticket",
        reason: `Ручной тикет (${side.toUpperCase()} ${orderType} ${parsedLots} лот.)`,
      }, controller.signal);
      if (controller.signal.aborted) return;
      setPreviewDiff(draft);
      onDraftCreated?.(draft);
    } catch (err) {
      if (controller.signal.aborted) return;
      setError(err instanceof Error ? err.message : "Не удалось сформировать Order Diff.");
    } finally {
      if (!controller.signal.aborted) setSubmitting(false);
    }
  };

  const handlePreviewOto = async () => {
    setError(null);
    setOtoSuccess(null);
    const parsedLots = Number.parseInt(lotsInput.trim(), 10);
    const entryPrice =
      isBond && bondMode === "ytm"
        ? ytmPricing?.price_pct ?? null
        : normalizeDecimalInput(limitPriceInput);
    const slPrice = stopLossInput.trim() ? normalizeDecimalInput(stopLossInput) : null;
    const tpPrice = takeProfitInput.trim() ? normalizeDecimalInput(takeProfitInput) : null;
    const spreadPct = normalizeDecimalInput(otoSpreadInput) ?? "0.20";
    if (!Number.isSafeInteger(parsedLots) || parsedLots < 1 || !entryPrice) {
      setError("Для OTO укажите корректные лоты и цену лимита.");
      return;
    }
    if (!slPrice && !tpPrice) {
      setError("Для OTO укажите SL и/или TP.");
      return;
    }
    otoAbortRef.current?.abort();
    const controller = new AbortController();
    otoAbortRef.current = controller;
    setOtoBusy(true);
    try {
      const result = await previewOtoOrder(
        {
          ticker,
          entry_side: side,
          entry_lots: parsedLots,
          entry_price: entryPrice,
          time_in_force: timeInForce,
          sl_price: slPrice,
          tp_price: tpPrice,
          protective_spread_pct: spreadPct,
        },
        controller.signal,
      );
      if (!controller.signal.aborted && mountedRef.current) {
        setOtoPreview(result);
      }
    } catch (err) {
      if (!controller.signal.aborted && mountedRef.current) {
        setError(err instanceof Error ? err.message : "Не удалось рассчитать OTO-превью.");
      }
    } finally {
      if (!controller.signal.aborted && mountedRef.current) {
        setOtoBusy(false);
      }
    }
  };

  const handleSubmitOto = async () => {
    if (!otoPreview || isReadOnly || otoBusy) return;
    if (isLive && (!otoLiveConfirm || otoLivePhrase.trim() !== "LIVE")) {
      setError("В режиме LIVE отметьте подтверждение и введите LIVE.");
      return;
    }
    setError(null);
    setOtoSuccess(null);
    setOtoBusy(true);
    try {
      const key =
        typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
          ? crypto.randomUUID()
          : `oto-${Date.now()}-${Math.random().toString(16).slice(2)}`;
      const created = await createOtoOrder({
        ticker: otoPreview.ticker,
        entry_side: otoPreview.entry_side,
        entry_lots: otoPreview.entry_lots,
        entry_price: otoPreview.entry_price,
        time_in_force: otoPreview.time_in_force,
        sl_price: otoPreview.sl_price,
        tp_price: otoPreview.tp_price,
        protective_spread_pct: otoPreview.protective_spread_pct,
        idempotency_key: key,
        source: "manual",
        confirm: true,
        confirm_live: isLive ? otoLiveConfirm : false,
        confirm_phrase: isLive ? otoLivePhrase.trim() : undefined,
      });
      if (!mountedRef.current) return;
      setOtoPreview(null);
      setOtoLiveConfirm(false);
      setOtoLivePhrase("");
      setOtoSuccess(`OTO выставлена: ${created.oto_id} (${created.status})`);
      window.dispatchEvent(new Event("tradecursor:oto-updated"));
    } catch (err) {
      if (mountedRef.current) {
        setError(err instanceof Error ? err.message : "Не удалось выставить OTO-заявку.");
      }
    } finally {
      if (mountedRef.current) setOtoBusy(false);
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

      {exchangeSpec?.ticker === ticker && ["RFUD", "SPBDMFUT"].includes(exchangeSpec.board) && (
        <details data-testid="forts-contract-spec" className="text-xs tabular-nums text-[var(--text-secondary)]">
          <summary className="cursor-pointer">Спецификация контракта · RFUD</summary>
          <dl className="flex flex-wrap gap-3">
            <div><dt>Лот</dt><dd data-testid="forts-lot">{exchangeSpec.lot_size}</dd></div>
            <div><dt>Шаг цены</dt><dd data-testid="forts-price-step">{exchangeSpec.price_step}</dd></div>
            <div><dt>Стоимость шага, ₽</dt><dd data-testid="forts-step-value">{exchangeSpec.step_price}</dd></div>
            <div><dt>ГО, ₽</dt><dd data-testid="forts-go">{exchangeSpec.initial_margin_rub ?? "—"}</dd></div>
            {exchangeSpec.board === "SPBDMFUT" && <>
              <div><dt>Площадка</dt><dd data-testid="contract-board">{exchangeSpec.board}</dd></div>
              <div><dt>Фандинг Long, б.п./день</dt><dd data-testid="contract-funding-long">{exchangeSpec.default_long_funding_bps_per_day ?? "—"}</dd></div>
              <div><dt>Фандинг Short, б.п./день</dt><dd data-testid="contract-funding-short">{exchangeSpec.default_short_funding_bps_per_day ?? "—"}</dd></div>
            </>}
          </dl>
        </details>
      )}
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

        <label className="flex flex-col gap-0.5 text-[10px] text-[var(--text-muted)]">
          <span>TIF</span>
          <select
            value={timeInForce}
            onChange={(event) => setTimeInForce(event.target.value as TimeInForce)}
            data-testid="ticket-tif-select"
            className="h-[26px] rounded bg-[var(--bg-elevated)] px-2 text-[10.5px] text-[var(--text-primary)] outline-none"
          >
            {TIF_OPTIONS.map((value) => (
              <option
                key={value}
                value={value}
                disabled={
                  !(exchangeSpec?.supported_time_in_force ?? ["DAY"]).includes(value) ||
                  (orderType !== "LIMIT" && value !== "DAY")
                }
              >
                {value}
              </option>
            ))}
          </select>
        </label>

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
        {isBond && orderType === "LIMIT" && (
          <div className="inline-flex h-[26px] items-center rounded bg-[var(--bg-elevated)] p-0.5 text-[10px]">
            <button
              type="button"
              data-testid="bond-mode-price"
              onClick={() => setBondMode("price")}
              className={`h-5 rounded px-2 ${bondMode === "price" ? "bg-white/[0.10] text-[var(--text-primary)]" : "text-[var(--text-muted)]"}`}
            >
              По цене %
            </button>
            <button
              type="button"
              data-testid="bond-mode-ytm"
              onClick={() => setBondMode("ytm")}
              className={`h-5 rounded px-2 ${bondMode === "ytm" ? "bg-white/[0.10] text-[var(--text-primary)]" : "text-[var(--text-muted)]"}`}
            >
              По доходности (YTM %)
            </button>
          </div>
        )}
        {orderType === "LIMIT" && (
          <label className="flex flex-col gap-0.5 text-[10px] text-[#A1A1AA]">
            <span>{isBond ? (bondMode === "ytm" ? "YTM, %" : "Цена, %") : "Цена лимита, ₽"}</span>
            <input
              type="text"
              inputMode="decimal"
              value={isBond && bondMode === "ytm" ? ytmInput : limitPriceInput}
              onChange={(e) => isBond && bondMode === "ytm" ? setYtmInput(e.target.value) : setLimitPriceInput(e.target.value)}
              data-testid={isBond && bondMode === "ytm" ? "ticket-ytm-input" : "ticket-limit-price-input"}
              placeholder="285,00"
              className="h-[26px] w-[86px] px-2 rounded border border-white/[0.10] bg-[#09090B] text-[11px] font-num text-[#FAFAFA] focus:outline-none focus:border-white/[0.22]"
            />
          </label>
        )}

        {isBond && bondMode === "ytm" && orderType === "LIMIT" && (
          <div className="flex items-center gap-3 text-[10px] text-[var(--text-muted)] font-num tabular-nums" data-testid="bond-ytm-result">
            <span>Цена: {ytmLoading ? "…" : formatPrice(ytmPricing?.price_pct)}</span>
            <span>НКД: {formatRub(ytmPricing?.nkd_rub)}</span>
            <span>Комиссия: {formatRub(ytmPricing?.estimated_fee_rub)}</span>
            <span className="text-[var(--text-primary)]">Итого: {formatRub(ytmPricing?.total_cost_rub)}</span>
          </div>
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
          disabled={submitting || isReadOnly}
          title={isReadOnly ? "В режиме T-Invest Read-Only создание заявки запрещено" : undefined}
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
        {onStagePocket && (
          <button
            type="button"
            data-testid="ticket-stage-pocket"
            disabled={submitting || pocketBusy || isReadOnly}
            onClick={() => void handleStagePocket()}
            className="h-[26px] rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3 text-[11px] disabled:opacity-45 cursor-pointer"
          >
            В карман
          </button>
        )}
        {orderType === "LIMIT" && (
          <label className="inline-flex items-center gap-1.5 h-[26px] px-2 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[10.5px] text-[var(--text-primary)] cursor-pointer select-none whitespace-nowrap">
            <input
              type="checkbox"
              checked={otoEnabled}
              disabled={isReadOnly}
              data-testid="ticket-oto-toggle"
              onChange={(e) => {
                setOtoEnabled(e.target.checked);
                setOtoPreview(null);
                setOtoSuccess(null);
              }}
              className="accent-[#3B82F6]"
            />
            <span>По исполнению (OTO: SL/TP)</span>
          </label>
        )}
      </div>

      {orderType === "LIMIT" && otoEnabled && (
        <div
          data-testid="ticket-oto-box"
          className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 py-2 flex flex-col gap-2 text-[10.5px]"
        >
          <div className="flex items-center justify-between gap-2 flex-wrap">
            <span
              data-testid="oto-venue-badge"
              className="px-1.5 py-0.5 rounded bg-[var(--color-warn-tint)] text-[var(--color-warn)] text-[10px] font-medium"
            >
              Триггер: Терминал (OrdersStream) → Защита: Сервер брокера
            </span>
            <div className="flex items-center gap-2">
              <label className="inline-flex items-center gap-1 text-[var(--text-secondary)]">
                <span>Защитный спред %</span>
                <input
                  type="text"
                  inputMode="decimal"
                  value={otoSpreadInput}
                  disabled={isReadOnly}
                  onChange={(e) => setOtoSpreadInput(e.target.value)}
                  data-testid="ticket-oto-spread"
                  className="h-[22px] w-[54px] px-1.5 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] text-[10.5px] font-num text-[var(--text-primary)]"
                />
              </label>
              <button
                type="button"
                disabled={isReadOnly || otoBusy}
                onClick={() => void handlePreviewOto()}
                data-testid="ticket-oto-preview-btn"
                className="h-[22px] px-2.5 rounded border border-[var(--border-subtle)] bg-[var(--bg-elevated)] hover:bg-[var(--bg-hover)] text-[var(--text-primary)] cursor-pointer disabled:opacity-45"
              >
                {otoBusy ? "…" : "Проверить OTO"}
              </button>
            </div>
          </div>

          {otoPreview && (
            <div
              data-testid="ticket-oto-preview"
              className="flex flex-col gap-1.5 border-t border-[var(--border-subtle)] pt-1.5"
            >
              <div className="flex items-center justify-between gap-3 flex-wrap font-num tabular-nums">
                <span className="text-[var(--text-secondary)]">
                  Вердикт:{" "}
                  <strong
                    className={
                      otoPreview.verdict === "OK"
                        ? "text-[var(--color-up)]"
                        : otoPreview.verdict === "WARN"
                          ? "text-[var(--color-warn)]"
                          : "text-[var(--color-down)]"
                    }
                  >
                    {otoPreview.verdict}
                  </strong>
                </span>
                <span>Риск: {otoPreview.risk_rub ? `${formatRub(otoPreview.risk_rub)}` : "—"}</span>
                <span>Прибыль: {otoPreview.reward_rub ? `${formatRub(otoPreview.reward_rub)}` : "—"}</span>
                <span>R/R: {otoPreview.rr_ratio ? otoPreview.rr_ratio.replace(".", ",") : "—"}</span>
              </div>

              {isLive && (
                <div className="flex items-center gap-2 flex-wrap">
                  <label className="inline-flex items-center gap-1 text-[var(--color-down)]">
                    <input
                      type="checkbox"
                      checked={otoLiveConfirm}
                      data-testid="ticket-oto-live-confirm"
                      onChange={(e) => setOtoLiveConfirm(e.target.checked)}
                    />
                    <span>Подтверждаю LIVE OTO</span>
                  </label>
                  <input
                    type="text"
                    value={otoLivePhrase}
                    onChange={(e) => setOtoLivePhrase(e.target.value)}
                    placeholder="Введите LIVE"
                    data-testid="ticket-oto-live-phrase"
                    className="h-[22px] w-[100px] px-1.5 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] text-[10.5px] font-mono text-[var(--text-primary)]"
                  />
                </div>
              )}

              <div className="flex items-center justify-end gap-2">
                <button
                  type="button"
                  onClick={() => setOtoPreview(null)}
                  className="h-[24px] px-2.5 rounded border border-transparent hover:bg-white/[0.06] text-[var(--text-secondary)] cursor-pointer"
                >
                  Отмена
                </button>
                <button
                  type="button"
                  data-testid="ticket-oto-submit"
                  disabled={
                    isReadOnly ||
                    otoBusy ||
                    otoPreview.verdict === "BLOCK" ||
                    tradingHalted ||
                    (isLive && (!otoLiveConfirm || otoLivePhrase.trim() !== "LIVE"))
                  }
                  onClick={() => void handleSubmitOto()}
                  className="h-[24px] px-3 rounded border border-[var(--color-accent)] bg-[var(--color-accent-tint)] text-[var(--text-primary)] font-medium cursor-pointer disabled:opacity-45 disabled:cursor-not-allowed"
                >
                  Выставить OTO
                </button>
              </div>
            </div>
          )}

          {otoSuccess && (
            <div data-testid="ticket-oto-success" className="text-[var(--color-up)]">
              {otoSuccess}
            </div>
          )}
        </div>
      )}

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
