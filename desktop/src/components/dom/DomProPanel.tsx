import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type JSX } from "react";
import { ShieldAlert, ShieldCheck, X, Zap } from "lucide-react";
import { domClickOrder, domPreviewBracket } from "../../lib/api";
import { formatPrice, formatRub, formatSignedRub } from "../../lib/format";
import { decimalCompare } from "../../lib/format";
import { fetchExchangeSpec } from "../../lib/marketExchangeApi";
import { useTickerDropTarget } from "../../lib/useTickerDropTarget";
import { TickerDropOverlay } from "../chart/TickerDropOverlay";
import type { ExchangeSpecView } from "../../types/exchange";
import type {
  ActiveOrder,
  BrokerMode,
  ConditionalOrderView,
  DomBracketPreview,
  MaxLotsView,
  Orderbook,
  OrderbookLevel,
  OrderDiffView,
  OrderSide,
  PocketItemInput,
  Position,
  TimeInForce,
} from "../../types/api";
import { Badge, Button, Input } from "../ui";
const DomClustersPrintsPanel = lazy(() => import("./DomClustersPrintsPanel").then((module) => ({ default: module.DomClustersPrintsPanel })));

export interface DomProPanelProps {
  ticker: string;
  orderbook: Orderbook | null;
  brokerMode?: BrokerMode;
  tradingHalted: boolean;
  position?: Position | null;
  activeOrders?: ActiveOrder[];
  conditionalOrders?: ConditionalOrderView[];
  onOrderDiffCreated?: (diff: OrderDiffView) => void;
  onOrderbookPriceClick?: (side: "BID" | "ASK", price: string, lots?: number) => void;
  onCancelOrder?: (orderId: string) => Promise<void> | void;
  onCancelConditionalOrder?: (orderId: string) => Promise<void> | void;
  onFlattenPosition?: (ticker: string) => Promise<void> | void;
  onCancelAllOrders?: (ticker?: string) => Promise<void> | void;
  onJournalEvent?: (level: "info" | "warn" | "ok", text: string) => void;
  onPositionAction?: (position: Position) => void;
  onReplaceOrder?: (order: ActiveOrder, initialPrice?: string) => void;
  onReplaceStop?: (stop: ConditionalOrderView, initialPrice?: string) => void;
  /** Stage 22-2B — screener ticker drop only switches the DOM instrument (never an order). */
  onDropTicker?: (ticker: string) => void;
  /**
   * Stage 22-3B — stage the currently selected DOM Pro parameters into the
   * Transaction Pocket (`POST /api/v1/pocket/items`). Never submits a broker order.
   */
  onStagePocket?: (item: PocketItemInput) => Promise<void> | void;
}

type SizingMode = "fixed" | "one_r";
type BracketMode = "pct" | "atr";
const TIF_OPTIONS: TimeInForce[] = ["DAY", "IOC", "FOK", "POST_ONLY"];

function formatDecimalRuSimple(raw: string | null | undefined): string {
  if (!raw) return "—";
  const cleaned = String(raw).trim();
  if (!cleaned) return "—";
  return cleaned.replace(".", ",");
}

function isSamePriceLevel(a: string | null | undefined, b: string | null | undefined): boolean {
  if (!a || !b) return false;
  const na = Number(String(a).replace(",", "."));
  const nb = Number(String(b).replace(",", "."));
  return Number.isFinite(na) && Number.isFinite(nb) && Math.abs(na - nb) < 1e-6;
}

function barWidthPct(level: OrderbookLevel, maxTotal: number): string {
  const val = Number(level.total_rub);
  if (!Number.isFinite(val) || val <= 0 || maxTotal <= 0) return "0%";
  const pct = Math.min(100, Math.max(2, (val / maxTotal) * 100));
  return `${pct.toFixed(1)}%`;
}

export function DomProPanel({
  ticker,
  orderbook,
  brokerMode = "paper",
  tradingHalted,
  position = null,
  activeOrders = [],
  conditionalOrders = [],
  onOrderDiffCreated,
  onOrderbookPriceClick,
  onCancelOrder,
  onCancelConditionalOrder,
  onFlattenPosition,
  onCancelAllOrders,
  onJournalEvent,
  onPositionAction,
  onReplaceOrder,
  onReplaceStop,
  onDropTicker,
  onStagePocket,
}: DomProPanelProps): JSX.Element {
  const tickerDrop = useTickerDropTarget(onDropTicker);
  const [sizingMode, setSizingMode] = useState<SizingMode>("fixed");
  const [lots, setLots] = useState<number>(1);
  const [customLotsInput, setCustomLotsInput] = useState<string>("1");

  const [autoBracket, setAutoBracket] = useState<boolean>(true);
  const [bracketMode, setBracketMode] = useState<BracketMode>("pct");
  const [slInput, setSlInput] = useState<string>("1.0");
  const [tpInput, setTpInput] = useState<string>("2.5");

  const [oneClickArmed, setOneClickArmed] = useState<boolean>(false);
  const [busyPrice, setBusyPrice] = useState<string | null>(null);
  const [execBusy, setExecBusy] = useState<"flatten" | "cancel" | null>(null);
  const [pocketBusy, setPocketBusy] = useState<boolean>(false);
  const [hoverPreview, setHoverPreview] = useState<DomBracketPreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [exchangeSpec, setExchangeSpec] = useState<ExchangeSpecView | null>(null);
  const [maxLots, setMaxLots] = useState<MaxLotsView | null>(null);
  const [timeInForce, setTimeInForce] = useState<TimeInForce>("DAY");
  const [domView, setDomView] = useState<"book" | "clusters" | "prints">("book");
  const [dragged, setDragged] = useState<{ kind: "order" | "stop"; id: string } | null>(null);

  const previewAbortRef = useRef<AbortController | null>(null);
  const hoverTimerRef = useRef<number | null>(null);
  const exchangeAbortRef = useRef<AbortController | null>(null);
  const maxLotsAbortRef = useRef<AbortController | null>(null);
  const submitAbortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef<boolean>(true);

  const isLiveOrReadonly = brokerMode === "tinvest_live" || brokerMode === "tinvest_readonly";

  useEffect(() => {
    if (isLiveOrReadonly && oneClickArmed) {
      setOneClickArmed(false);
    }
  }, [isLiveOrReadonly, oneClickArmed]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      previewAbortRef.current?.abort();
      maxLotsAbortRef.current?.abort();
      submitAbortRef.current?.abort();
      if (hoverTimerRef.current !== null) {
        window.clearTimeout(hoverTimerRef.current);
      }
    };
  }, []);

  useEffect(() => {
    exchangeAbortRef.current?.abort();
    previewAbortRef.current?.abort();
    submitAbortRef.current?.abort();
    if (hoverTimerRef.current !== null) {
      window.clearTimeout(hoverTimerRef.current);
      hoverTimerRef.current = null;
    }
    setExchangeSpec(null);
    setHoverPreview(null);
    setBusyPrice(null);
    setError(null);
    const controller = new AbortController();
    exchangeAbortRef.current = controller;
    void fetchExchangeSpec(ticker, controller.signal).then((value) => { if (!controller.signal.aborted) setExchangeSpec(value); }).catch(() => undefined);
    return () => controller.abort();
  }, [ticker]);

  useEffect(() => {
    const supported = exchangeSpec?.supported_time_in_force ?? ["DAY"];
    if (!supported.includes(timeInForce)) setTimeInForce("DAY");
  }, [exchangeSpec?.supported_time_in_force, timeInForce]);

  useEffect(() => {
    maxLotsAbortRef.current?.abort();
    setMaxLots(null);
    if (document.hidden) return;
    const controller = new AbortController();
    maxLotsAbortRef.current = controller;
    void import("../../lib/executionApi")
      .then(({ fetchMaxLots }) => fetchMaxLots(ticker, null, null, controller.signal))
      .then((value) => {
        if (!controller.signal.aborted) setMaxLots(value);
      })
      .catch(() => undefined);
    return () => controller.abort();
  }, [ticker, brokerMode]);

  const priceOutsideLimits = useCallback((price: string) => {
    if (!exchangeSpec || exchangeSpec.market_data_stale) return false;
    const below = exchangeSpec.price_limit_down !== null && decimalCompare(price, exchangeSpec.price_limit_down) === -1;
    const above = exchangeSpec.price_limit_up !== null && decimalCompare(price, exchangeSpec.price_limit_up) === 1;
    return below || above;
  }, [exchangeSpec]);

  const bids = useMemo(() => orderbook?.bids ?? [], [orderbook?.bids]);
  const asks = useMemo(() => orderbook?.asks ?? [], [orderbook?.asks]);
  const maxTotal = useMemo(() => {
    let m = 0;
    for (const lvl of [...bids, ...asks]) {
      const v = Number(lvl.total_rub);
      if (Number.isFinite(v) && v > m) m = v;
    }
    return m;
  }, [bids, asks]);

  const tickerOrders = useMemo(
    () => activeOrders.filter((o) => o.ticker.toUpperCase() === ticker.toUpperCase()),
    [activeOrders, ticker],
  );
  const tickerConds = useMemo(
    () =>
      conditionalOrders.filter(
        (c) =>
          c.ticker.toUpperCase() === ticker.toUpperCase() &&
          (c.status === "ACTIVE" || c.status === "DRAFT"),
      ),
    [conditionalOrders, ticker],
  );

  const spreadText = useMemo(() => {
    if (!orderbook?.spread_abs) return "—";
    const absStr = formatPrice(orderbook.spread_abs);
    if (!orderbook.spread_pct) return `${absStr} ₽`;
    // Convert decimal pct string strictly for display
    const pctNum = Number(orderbook.spread_pct);
    const bpsLabel = Number.isFinite(pctNum) ? (pctNum * 100).toFixed(1).replace(".", ",") : "—";
    return `${absStr} ₽ · ${bpsLabel} б.п.`;
  }, [orderbook?.spread_abs, orderbook?.spread_pct]);

  const handleSelectBracketMode = (nextMode: BracketMode) => {
    setBracketMode(nextMode);
    if (nextMode === "atr") {
      setSlInput("1.5");
      setTpInput("3.0");
    } else {
      setSlInput("1.0");
      setTpInput("2.5");
    }
  };

  const handleHoverLevel = useCallback(
    (side: "BID" | "ASK", price: string) => {
      if (!autoBracket) {
        setHoverPreview(null);
        return;
      }
      if (hoverTimerRef.current !== null) {
        window.clearTimeout(hoverTimerRef.current);
      }
      hoverTimerRef.current = window.setTimeout(() => {
        previewAbortRef.current?.abort();
        const controller = new AbortController();
        previewAbortRef.current = controller;
        const orderSide: OrderSide = side === "BID" ? "buy" : "sell";
        void domPreviewBracket(
          {
            ticker,
            side: orderSide,
            price,
            sizing_mode: sizingMode,
            lots,
            bracket_mode: bracketMode,
            sl_value: slInput.replace(",", "."),
            tp_value: tpInput.replace(",", "."),
          },
          controller.signal,
        )
          .then((res) => {
            if (!controller.signal.aborted) {
              setHoverPreview(res);
            }
          })
          .catch(() => {
            // Silent ignore on abort/transient error
          });
      }, 90);
    },
    [autoBracket, bracketMode, lots, sizingMode, slInput, ticker, tpInput],
  );

  const handleClickLevel = useCallback(
    async (side: "BID" | "ASK", price: string) => {
      setError(null);
      if (brokerMode === "tinvest_readonly") {
        setError("В режиме T-Invest Read-Only выставление заявок запрещено.");
        return;
      }
      if (tradingHalted) {
        setError("Kill Switch активен — выставление заявок заблокировано.");
        return;
      }
      const orderSide: OrderSide = side === "BID" ? "buy" : "sell";
      setBusyPrice(`${side}-${price}`);
      submitAbortRef.current?.abort();
      const controller = new AbortController();
      submitAbortRef.current = controller;
      try {
        if (timeInForce !== "DAY") {
          const preview = await domPreviewBracket(
            {
              ticker,
              side: orderSide,
              price,
              sizing_mode: sizingMode,
              lots,
              bracket_mode: bracketMode,
              sl_value: autoBracket ? slInput.replace(",", ".") : null,
              tp_value: autoBracket ? tpInput.replace(",", ".") : null,
            },
            controller.signal,
          );
          const { createExecutionOrderDiff } = await import("../../lib/executionApi");
          const diff = await createExecutionOrderDiff(
            {
              ticker,
              side: orderSide,
              order_type: "LIMIT",
              lots: preview.lots,
              limit_price: price,
              stop_loss: autoBracket ? preview.stop_loss : null,
              take_profit: autoBracket ? preview.take_profit : null,
              time_in_force: timeInForce,
              source: "dom_pro",
              reason: `DOM Pro Предпросмотр ${orderSide.toUpperCase()} ${preview.lots} л. @ ${price} · TIF ${timeInForce}`,
            },
            controller.signal,
          );
          if (!controller.signal.aborted) {
            onOrderDiffCreated?.(diff);
            onOrderbookPriceClick?.(side, price, diff.lots);
          }
          return;
        }
        const res = await domClickOrder(
          {
            ticker,
            side: orderSide,
            price,
            sizing_mode: sizingMode,
            lots,
            auto_bracket: autoBracket,
            bracket_mode: bracketMode,
            sl_value: autoBracket ? slInput.replace(",", ".") : null,
            tp_value: autoBracket ? tpInput.replace(",", ".") : null,
            one_click: oneClickArmed && !isLiveOrReadonly,
            armed: oneClickArmed && !isLiveOrReadonly,
          },
          controller.signal,
        );
        if (controller.signal.aborted) return;
        if (res.diff) {
          onOrderDiffCreated?.(res.diff);
        }
        if (res.executed) {
          onJournalEvent?.(
            "ok",
            `DOM 1-Click: ${orderSide === "buy" ? "BUY" : "SELL"} ${ticker} @ ${formatPrice(price)} (${lots} л.)`,
          );
        } else {
          onOrderbookPriceClick?.(side, price, res.diff?.lots ?? lots);
        }
      } catch (err) {
        if (controller.signal.aborted) return;
        const message = err instanceof Error ? err.message : "Ошибка отправки заявки из стакана";
        setError(message);
        onOrderbookPriceClick?.(side, price, lots);
      } finally {
        if (!controller.signal.aborted) setBusyPrice(null);
      }
    },
    [
      autoBracket,
      bracketMode,
      brokerMode,
      isLiveOrReadonly,
      lots,
      onJournalEvent,
      onOrderDiffCreated,
      onOrderbookPriceClick,
      oneClickArmed,
      sizingMode,
      slInput,
      ticker,
      timeInForce,
      tpInput,
      tradingHalted,
    ],
  );

  /**
   * Stage 22-3B — «В карман» mirrors `OrderTicketPanel`: it only stages the selected
   * DOM Pro parameters into Transaction Pocket (`POST /api/v1/pocket/items`) and never
   * touches the order diff / broker execution paths.
   */
  const handleStagePocket = useCallback(async () => {
    if (!onStagePocket) return;
    setError(null);
    if (!Number.isSafeInteger(lots) || lots < 1) {
      setError("Проверьте количество лотов перед добавлением в карман.");
      return;
    }
    const price = bids[0]?.price ?? asks[0]?.price ?? null;
    const payload: PocketItemInput = {
      ticker,
      side: "buy",
      order_type: price ? "LIMIT" : "MARKET",
      lots: String(lots),
      price,
      time_in_force: price ? timeInForce : "DAY",
      note: "DOM Pro",
    };
    setPocketBusy(true);
    try {
      await onStagePocket(payload);
    } catch (err) {
      if (mountedRef.current) {
        setError(err instanceof Error ? err.message : "Не удалось добавить в карман");
      }
    } finally {
      if (mountedRef.current) setPocketBusy(false);
    }
  }, [asks, bids, lots, onStagePocket, ticker, timeInForce]);

  const renderOrderBadges = (lvlPrice: string) => {
    const matchedLimits = tickerOrders.filter((o) => isSamePriceLevel(o.limit_price, lvlPrice));
    const matchedConds = tickerConds.filter((c) => isSamePriceLevel(c.trigger_price, lvlPrice));
    if (matchedLimits.length === 0 && matchedConds.length === 0) return null;
    return (
      <span className="relative z-[2] inline-flex items-center gap-1 ml-1 shrink-0">
        {matchedLimits.map((ord) => (
          <span
            key={ord.id}
            draggable={Boolean(onReplaceOrder) && brokerMode !== "tinvest_readonly"}
            onDragStart={(event) => {
              event.stopPropagation();
              event.dataTransfer?.setData("text/plain", ord.id);
              setDragged({ kind: "order", id: ord.id });
            }}
            onDragEnd={() => setDragged(null)}
            className="inline-flex select-none items-center gap-0.5 px-1 rounded bg-[#3B82F6]/20 text-[#93C5FD] text-[9px] font-num"
          >
            {ord.lots}л
            {onCancelOrder && brokerMode !== "tinvest_readonly" && (
              <button
                type="button"
                aria-label={`Снять заявку ${ord.id}`}
                data-testid={`dom-cancel-order-${ord.id}`}
                onClick={(e) => {
                  e.stopPropagation();
                  void onCancelOrder(ord.id);
                }}
                className="hover:text-[#FAFAFA] cursor-pointer"
              >
                <X className="h-2.5 w-2.5" strokeWidth={2} />
              </button>
            )}
          </span>
        ))}
        {matchedConds.map((c) => (
          <span
            key={c.id}
            draggable={Boolean(onReplaceStop) && c.status === "ACTIVE" && c.execution_venue === "BROKER_SERVER" && brokerMode !== "tinvest_readonly"}
            onDragStart={(event) => { event.stopPropagation(); setDragged({ kind: "stop", id: c.id }); }}
            onDragEnd={() => setDragged(null)}
            className="inline-flex items-center gap-0.5 px-1 rounded bg-amber-500/20 text-[#F59E0B] text-[9px] font-num"
          >
            {c.order_type === "STOP_LIMIT" ? "SL" : "TP"}
            {onCancelConditionalOrder && brokerMode !== "tinvest_readonly" && (
              <button
                type="button"
                aria-label={`Снять стоп ${c.id}`}
                onClick={(e) => {
                  e.stopPropagation();
                  void onCancelConditionalOrder(c.id);
                }}
                className="hover:text-[#FAFAFA] cursor-pointer"
              >
                <X className="h-2.5 w-2.5" strokeWidth={2} />
              </button>
            )}
          </span>
        ))}
      </span>
    );
  };

  return (
    <div
      data-testid="dom-pro-panel"
      className="relative flex flex-col flex-1 min-h-0 bg-[#111113] text-[#FAFAFA] overflow-hidden"
      {...tickerDrop.bindings}
    >
      <TickerDropOverlay visible={tickerDrop.dragging} ticker={tickerDrop.hoverTicker} />
      {/* DOM Pro Quick Controls Bar */}
      <div className="shrink-0 max-h-[58%] overflow-y-auto px-2.5 py-1.5 border-b border-white/[0.07] flex flex-wrap items-center justify-between gap-2 text-[10.5px]">
        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded border border-[var(--border-subtle)]">{(["book", "clusters", "prints"] as const).map((value) => <button key={value} type="button" data-testid={`dom-view-${value}`} onClick={() => setDomView(value)} className={`h-5 px-2 text-[10px] ${domView === value ? "bg-[var(--bg-elevated)] text-[var(--text-primary)]" : "text-[var(--text-muted)]"}`}>{value === "book" ? "Стакан" : value === "clusters" ? "Кластеры" : "Принты"}</button>)}</div>
          {position && position.quantity !== 0 && onPositionAction && <Button data-testid="dom-position-actions" size="xs" variant="secondary" onClick={() => onPositionAction(position)}>Позиция · действия</Button>}
          {/* Volume presets: 1R, 1, 5, 10, 25 + custom */}
          <div
            data-testid="dom-pro-lots-bar"
            className="inline-flex items-center gap-0.5 rounded-md bg-[#18181B] border border-white/[0.07] p-0.5"
          >
            <button
              type="button"
              data-testid="dom-pro-lots-1r"
              onClick={() => setSizingMode("one_r")}
              className={`h-[20px] px-1.5 rounded text-[10px] font-semibold cursor-pointer transition-colors ${
                sizingMode === "one_r"
                  ? "bg-[#3B82F6] text-[#FAFAFA]"
                  : "text-[#A1A1AA] hover:text-[#FAFAFA]"
              }`}
              title="Автоматический расчёт объёма 1R от капитала и стоп-дистанции (Decimal)"
            >
              1R
            </button>
            {[1, 5, 10, 25].map((preset) => (
              <button
                key={preset}
                type="button"
                data-testid={`dom-pro-lots-${preset}`}
                onClick={() => {
                  setSizingMode("fixed");
                  setLots(preset);
                  setCustomLotsInput(String(preset));
                }}
                className={`h-[20px] px-1.5 rounded text-[10px] font-num cursor-pointer transition-colors ${
                  sizingMode === "fixed" && lots === preset
                    ? "bg-white/[0.12] text-[#FAFAFA] font-semibold"
                    : "text-[#A1A1AA] hover:text-[#FAFAFA]"
                }`}
              >
                {preset}
              </button>
            ))}
            <Input
              type="number"
              uiSize="sm"
              min={1}
              max={10000}
              data-testid="dom-pro-lots-custom"
              value={customLotsInput}
              onChange={(e) => {
                setCustomLotsInput(e.target.value);
                const parsed = Number.parseInt(e.target.value, 10);
                if (Number.isFinite(parsed) && parsed >= 1) {
                  setSizingMode("fixed");
                  setLots(parsed);
                }
              }}
              className="w-10 h-[20px] px-1 text-right text-[10px] font-num border-0 bg-transparent"
            />
          </div>

          <div className="inline-flex items-center gap-1 text-[10px]" data-testid="dom-max-lots">
            <span className="text-[var(--text-muted)]">Макс.</span>
            {([
              ["buy", "Покупка", maxLots?.max_buy_lots],
              ["sell", "Продажа", maxLots?.max_sell_lots],
            ] as const).map(([key, label, value]) => (
              <button
                key={key}
                type="button"
                data-testid={`dom-max-${key}`}
                disabled={value == null || value === 0 || brokerMode === "tinvest_readonly"}
                onClick={() => {
                  if (value == null || value === 0 || brokerMode === "tinvest_readonly") return;
                  setSizingMode("fixed");
                  setLots(value);
                  setCustomLotsInput(String(value));
                }}
                className="h-5 px-1.5 rounded bg-white/[0.05] text-[var(--text-secondary)] font-num tabular-nums disabled:opacity-35 disabled:cursor-not-allowed hover:bg-white/[0.08]"
              >
                {label}: {value == null ? "—" : value}
              </button>
            ))}
            {(maxLots?.max_buy_margin_lots != null || maxLots?.max_sell_margin_lots != null) && (
              <span className="text-[var(--text-muted)] font-num tabular-nums" data-testid="dom-max-margin">
                Маржа: {maxLots.max_buy_margin_lots ?? "—"} / {maxLots.max_sell_margin_lots ?? "—"}
              </span>
            )}
            {maxLots && maxLots.data_status !== "ok" && (
              <span className="text-[#F59E0B]" data-testid="dom-max-lots-status">
                {maxLots.data_status === "stale" ? "устарело" : "недоступно"}
              </span>
            )}
          </div>

          {/* Auto SL/TP Bracket controls */}
          <div className="inline-flex items-center gap-1.5">
            <button
              type="button"
              data-testid="dom-pro-bracket-toggle"
              aria-pressed={autoBracket}
              onClick={() => setAutoBracket((v) => !v)}
              className={`h-6 px-2 rounded-md border text-[10px] font-medium cursor-pointer transition-colors ${
                autoBracket
                  ? "border-emerald-500/35 bg-emerald-500/12 text-emerald-400"
                  : "border-white/[0.08] bg-[#18181B] text-[#71717A] hover:text-[#FAFAFA]"
              }`}
              title="Автоматически привязывать защитный BROKER_SERVER SL/TP брэкет"
            >
              Auto SL/TP
            </button>
            {autoBracket && (
              <>
                <div className="inline-flex rounded bg-[#18181B] border border-white/[0.07] p-0.5 text-[9.5px]">
                  <button
                    type="button"
                    data-testid="dom-pro-bracket-pct"
                    onClick={() => handleSelectBracketMode("pct")}
                    className={`px-1.5 py-0.5 rounded cursor-pointer ${
                      bracketMode === "pct"
                        ? "bg-white/[0.12] text-[#FAFAFA]"
                        : "text-[#71717A]"
                    }`}
                  >
                    %
                  </button>
                  <button
                    type="button"
                    data-testid="dom-pro-bracket-atr"
                    onClick={() => handleSelectBracketMode("atr")}
                    className={`px-1.5 py-0.5 rounded cursor-pointer ${
                      bracketMode === "atr"
                        ? "bg-white/[0.12] text-[#FAFAFA]"
                        : "text-[#71717A]"
                    }`}
                  >
                    ATR
                  </button>
                </div>
                <label className="inline-flex items-center gap-1 text-[10px] text-[#71717A]">
                  <span>SL</span>
                  <Input
                    type="text"
                    uiSize="sm"
                    value={slInput}
                    onChange={(e) => setSlInput(e.target.value)}
                    data-testid="dom-pro-sl-input"
                    className="w-10 h-6 px-1 text-right text-[10px] font-num"
                  />
                </label>
                <label className="inline-flex items-center gap-1 text-[10px] text-[#71717A]">
                  <span>TP</span>
                  <Input
                    type="text"
                    uiSize="sm"
                    value={tpInput}
                    onChange={(e) => setTpInput(e.target.value)}
                    data-testid="dom-pro-tp-input"
                    className="w-10 h-6 px-1 text-right text-[10px] font-num"
                  />
                </label>
              </>
            )}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <label className="inline-flex items-center gap-1 text-[10px] text-[var(--text-muted)]">
            <span>TIF</span>
            <select
              value={timeInForce}
              onChange={(event) => setTimeInForce(event.target.value as TimeInForce)}
              data-testid="dom-tif-select"
              className="h-6 rounded bg-[var(--bg-elevated)] px-1.5 text-[10px] text-[var(--text-primary)] outline-none"
            >
              {TIF_OPTIONS.map((value) => (
                <option
                  key={value}
                  value={value}
                  disabled={!(exchangeSpec?.supported_time_in_force ?? ["DAY"]).includes(value)}
                >
                  {value}
                </option>
              ))}
            </select>
          </label>
          {/* Execution mode: Preview vs 1-Click Armed */}
          <div className="inline-flex items-center gap-0.5 rounded-md bg-[#18181B] border border-white/[0.07] p-0.5">
            <button
              type="button"
              data-testid="dom-pro-mode-preview"
              onClick={() => setOneClickArmed(false)}
              className={`h-[20px] px-2 rounded text-[10px] cursor-pointer inline-flex items-center gap-1 ${
                !oneClickArmed
                  ? "bg-white/[0.12] text-[#FAFAFA] font-medium"
                  : "text-[#71717A] hover:text-[#FAFAFA]"
              }`}
            >
              <ShieldCheck className="h-3 w-3" strokeWidth={1.5} />
              <span>Предпросмотр</span>
            </button>
            <button
              type="button"
              data-testid="dom-pro-mode-oneclick"
              disabled={isLiveOrReadonly}
              title={
                isLiveOrReadonly
                  ? "В боевом контуре подтверждение обязательно"
                  : "1-Click исполнение (только Paper / Sandbox после прохождения RiskEngine)"
              }
              onClick={() => {
                if (!isLiveOrReadonly) setOneClickArmed(true);
              }}
              className={`h-[20px] px-2 rounded text-[10px] inline-flex items-center gap-1 transition-colors ${
                isLiveOrReadonly
                  ? "opacity-40 cursor-not-allowed text-[#71717A]"
                  : oneClickArmed
                    ? "bg-[#F59E0B]/20 text-[#F59E0B] font-semibold cursor-pointer"
                    : "text-[#A1A1AA] hover:text-[#FAFAFA] cursor-pointer"
              }`}
            >
              <Zap className="h-3 w-3" strokeWidth={1.5} />
              <span>1-Click</span>
            </button>
          </div>

          {onStagePocket && (
            <Button
              variant="ghost"
              size="xs"
              data-testid="dom-pro-stage-pocket"
              disabled={pocketBusy || brokerMode === "tinvest_readonly"}
              title={
                brokerMode === "tinvest_readonly"
                  ? "В режиме T-Invest Read-Only добавление в карман запрещено"
                  : "В карман: LIMIT BUY по лучшей цене стакана в Transaction Pocket (без отправки заявки брокеру)"
              }
              onClick={() => void handleStagePocket()}
              className="h-6 px-2 text-[10px]"
            >
              В карман
            </Button>
          )}
          {onFlattenPosition && (
            <Button
              variant="ghost"
              size="xs"
              data-testid="dom-pro-flatten-btn"
              disabled={tradingHalted || execBusy !== null || brokerMode === "tinvest_readonly"}
              onClick={() => {
                setExecBusy("flatten");
                Promise.resolve(onFlattenPosition(ticker)).finally(() => {
                  if (mountedRef.current) setExecBusy(null);
                });
              }}
              className="h-6 px-2 text-[10px]"
            >
              Закрыть (Flatten)
            </Button>
          )}
          {onCancelAllOrders && (
            <Button
              variant="danger"
              size="xs"
              data-testid="dom-pro-cancel-all-btn"
              disabled={execBusy !== null || brokerMode === "tinvest_readonly"}
              onClick={() => {
                setExecBusy("cancel");
                Promise.resolve(onCancelAllOrders(ticker)).finally(() => {
                  if (mountedRef.current) setExecBusy(null);
                });
              }}
              className="h-6 px-2 text-[10px]"
            >
              Снять заявки
            </Button>
          )}
        </div>
      </div>
      {domView !== "book" && <Suspense fallback={<div className="p-2 text-[11px] text-[var(--text-muted)]">Загрузка…</div>}><DomClustersPrintsPanel ticker={ticker} view={domView} /></Suspense>}
      {domView === "book" && <>

      {/* Position + Spread + Hover Risk/RR Strip */}
      {(exchangeSpec?.dlong != null || exchangeSpec?.dshort != null) && (
        <div className="shrink-0 h-6 px-2.5 border-b border-[var(--border-subtle)] flex items-center gap-3 text-[10px] text-[var(--text-muted)]">
          <span className="font-num tabular-nums" data-testid="dom-dlong">dlong: {formatDecimalRuSimple(exchangeSpec.dlong)}</span>
          <span className="font-num tabular-nums" data-testid="dom-dshort">dshort: {formatDecimalRuSimple(exchangeSpec.dshort)}</span>
        </div>
      )}
      {exchangeSpec && !exchangeSpec.market_data_stale && (exchangeSpec.price_limit_down !== null || exchangeSpec.price_limit_up !== null || exchangeSpec.is_discrete_auction) && <div className="shrink-0 h-6 px-2.5 border-b border-[var(--border-subtle)] flex items-center gap-2 text-[10px] bg-[var(--bg-surface)]"><span data-testid="dom-price-limits" className="font-num tabular-nums text-[var(--text-secondary)]">Планки: {formatPrice(exchangeSpec.price_limit_down)} — {formatPrice(exchangeSpec.price_limit_up)}</span>{exchangeSpec.is_discrete_auction === true && <Badge variant="warning" data-testid="dom-discrete-auction">Дискретный аукцион</Badge>}</div>}
      <div className="shrink-0 px-2.5 h-6 border-b border-white/[0.06] bg-[#09090B] flex items-center justify-between gap-2 text-[10px]">
        <div className="flex items-center gap-2 min-w-0">
          <span data-testid="dom-pro-spread" className="text-[#A1A1AA] whitespace-nowrap">
            Спред: <span className="font-num text-[#FAFAFA] font-medium">{spreadText}</span>
          </span>
          {position && position.lots !== 0 && (
            <Badge variant="neutral" className="text-[9.5px] font-num">
              Поз.: {position.lots > 0 ? `+${position.lots}` : position.lots} л. · Ср.{" "}
              {formatPrice(position.avg_price)} ₽ · {formatSignedRub(position.unrealized_pnl)}
            </Badge>
          )}
        </div>
        <div className="flex items-center gap-2 text-[#A1A1AA] font-num whitespace-nowrap truncate">
          {hoverPreview ? (
            <span data-testid="dom-pro-hover-risk">
              Риск:{" "}
              <span className="text-[#EF4444]">
                {hoverPreview.risk_rub ? formatRub(hoverPreview.risk_rub, 0) : "—"}
              </span>{" "}
              · R/R:{" "}
              <span className="text-[#22C55E]">
                {hoverPreview.rr_ratio ? formatDecimalRuSimple(hoverPreview.rr_ratio) : "—"}
              </span>{" "}
              · {hoverPreview.lots} л.
            </span>
          ) : isLiveOrReadonly ? (
            <span className="inline-flex items-center gap-1 text-[#F59E0B]">
              <ShieldAlert className="h-3 w-3" strokeWidth={1.5} />
              В боевом контуре подтверждение обязательно
            </span>
          ) : null}
        </div>
      </div>

      {error && (
        <div className="shrink-0 px-2.5 py-1 bg-red-500/10 border-b border-red-500/20 text-[10px] text-red-300">
          {error}
        </div>
      )}

      {/* Split Bid / Ask Orderbook */}
      <div
        className="flex-1 min-h-0 grid grid-cols-2 divide-x divide-white/[0.07] overflow-hidden"
        data-testid="dom-pro-ladder"
      >
        {/* Bids */}
        <div className="flex flex-col min-h-0 overflow-hidden">
          <div className="h-[22px] shrink-0 grid grid-cols-[minmax(0,1fr)_40px_minmax(0,1fr)] gap-1 px-2 items-center text-[9.5px] uppercase tracking-wider text-[#71717A]">
            <span>Сумма</span>
            <span className="text-right">Лоты</span>
            <span className="text-right text-emerald-400">Bid</span>
          </div>
          <div className="flex-1 min-h-0 overflow-y-auto">
            {bids.map((lvl, idx) => {
              const isAvg = position ? isSamePriceLevel(position.avg_price, lvl.price) : false;
              const isBusy = busyPrice === `BID-${lvl.price}`;
              return (
                <div
                  key={`b-${idx}-${lvl.price}`}
                  data-testid={`dom-bid-row-${idx}`}
                  onMouseEnter={() => handleHoverLevel("BID", lvl.price)}
                  onDragOver={(event) => { if (dragged) event.preventDefault(); }}
                  onDrop={(event) => { event.preventDefault(); event.stopPropagation(); if (!dragged) return; if (dragged.kind === "order") { const order = tickerOrders.find((item) => item.id === dragged.id); if (order) onReplaceOrder?.(order, lvl.price); } else { const stop = tickerConds.find((item) => item.id === dragged.id); if (stop) onReplaceStop?.(stop, lvl.price); } setDragged(null); }}
                  className={`relative w-full h-[22px] px-2 grid grid-cols-[minmax(0,1fr)_40px_minmax(0,1fr)] gap-1 items-center text-[11px] font-num cursor-pointer disabled:cursor-not-allowed disabled:opacity-60 transition-colors hover:bg-white/[0.05] ${
                    isAvg ? "shadow-[inset_2px_0_0_#3B82F6] bg-[#3B82F6]/[0.08]" : ""
                  } ${priceOutsideLimits(lvl.price) ? "bg-[var(--color-warn-tint)]" : ""
                  } ${isBusy ? "opacity-60" : ""}`}
                >
                  <button type="button" className="absolute inset-0 z-[1] disabled:cursor-not-allowed"
                    aria-label={`Bid ${formatPrice(lvl.price)}`} disabled={brokerMode === "tinvest_readonly"}
                    onClick={() => void handleClickLevel("BID", lvl.price)} />
                  <span
                    aria-hidden="true"
                    className="absolute right-0 top-0 bottom-0 bg-[#22C55E]/[0.12] pointer-events-none"
                    style={{ width: barWidthPct(lvl, maxTotal) }}
                  />
                  <span className="relative text-left text-[#71717A] truncate">
                    {formatRub(lvl.total_rub, 0)}
                  </span>
                  <span className="relative text-right text-[#A1A1AA]">{lvl.quantity}</span>
                  <span className="relative text-right text-[#22C55E] font-medium flex items-center justify-end">
                    {formatPrice(lvl.price)}
                    {renderOrderBadges(lvl.price)}
                  </span>
                </div>
              );
            })}
          </div>
        </div>

        {/* Asks */}
        <div className="flex flex-col min-h-0 overflow-hidden">
          <div className="h-[22px] shrink-0 grid grid-cols-[minmax(0,1fr)_40px_minmax(0,1fr)] gap-1 px-2 items-center text-[9.5px] uppercase tracking-wider text-[#71717A]">
            <span className="text-red-400">Ask</span>
            <span className="text-right">Лоты</span>
            <span className="text-right">Сумма</span>
          </div>
          <div className="flex-1 min-h-0 overflow-y-auto">
            {asks.map((lvl, idx) => {
              const isAvg = position ? isSamePriceLevel(position.avg_price, lvl.price) : false;
              const isBusy = busyPrice === `ASK-${lvl.price}`;
              return (
                <div
                  key={`a-${idx}-${lvl.price}`}
                  data-testid={`dom-ask-row-${idx}`}
                  onMouseEnter={() => handleHoverLevel("ASK", lvl.price)}
                  onDragOver={(event) => { if (dragged) event.preventDefault(); }}
                  onDrop={(event) => { event.preventDefault(); event.stopPropagation(); if (!dragged) return; if (dragged.kind === "order") { const order = tickerOrders.find((item) => item.id === dragged.id); if (order) onReplaceOrder?.(order, lvl.price); } else { const stop = tickerConds.find((item) => item.id === dragged.id); if (stop) onReplaceStop?.(stop, lvl.price); } setDragged(null); }}
                  className={`relative w-full h-[22px] px-2 grid grid-cols-[minmax(0,1fr)_40px_minmax(0,1fr)] gap-1 items-center text-[11px] font-num cursor-pointer disabled:cursor-not-allowed disabled:opacity-60 transition-colors hover:bg-white/[0.05] ${
                    isAvg ? "shadow-[inset_-2px_0_0_#3B82F6] bg-[#3B82F6]/[0.08]" : ""
                  } ${priceOutsideLimits(lvl.price) ? "bg-[var(--color-warn-tint)]" : ""
                  } ${isBusy ? "opacity-60" : ""}`}
                >
                  <button type="button" className="absolute inset-0 z-[1] disabled:cursor-not-allowed"
                    aria-label={`Ask ${formatPrice(lvl.price)}`} disabled={brokerMode === "tinvest_readonly"}
                    onClick={() => void handleClickLevel("ASK", lvl.price)} />
                  <span
                    aria-hidden="true"
                    className="absolute left-0 top-0 bottom-0 bg-[#EF4444]/[0.12] pointer-events-none"
                    style={{ width: barWidthPct(lvl, maxTotal) }}
                  />
                  <span className="relative text-left text-[#EF4444] font-medium flex items-center">
                    {formatPrice(lvl.price)}
                    {renderOrderBadges(lvl.price)}
                  </span>
                  <span className="relative text-right text-[#A1A1AA]">{lvl.quantity}</span>
                  <span className="relative text-right text-[#71717A] truncate">
                    {formatRub(lvl.total_rub, 0)}
                  </span>
                </div>
              );
            })}
          </div>
        </div>
      </div>
      </>}
    </div>
  );
}
