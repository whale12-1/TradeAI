import { useEffect, useState, type FormEvent } from "react";
import { buildMarketWsUrl, fetchCandles } from "../lib/api";
import { formatPrice, formatRub } from "../lib/format";
import { publishLinkedTicker, subscribeLinkedTicker } from "../lib/windowLinking";
import type { DetachParams } from "../lib/tearoff";
import type {
  Candle,
  LinkGroup,
  Orderbook,
  Quote,
  TapePrint,
  Timeframe,
  WsMarketSnapshot,
} from "../types/api";
import { CandleChart } from "./CandleChart";

const LINK_DOT: Record<LinkGroup, string> = {
  none: "bg-[#3F3F46]",
  blue: "bg-[#3B82F6]/[0.12]",
  green: "bg-emerald-400",
  amber: "bg-amber-400",
  red: "bg-red-400",
};

interface DetachedWindowProps {
  params: DetachParams;
}

/** Lean tear-off window (chart or DOM + tape) connected to the same backend `/ws/market`. */
export function DetachedWindow({ params }: DetachedWindowProps) {
  const [ticker, setTicker] = useState(params.ticker);
  const [tickerInput, setTickerInput] = useState(params.ticker);
  const [timeframe, setTimeframe] = useState<Timeframe>("5m");
  const [candles, setCandles] = useState<Candle[]>([]);
  const [candlesError, setCandlesError] = useState<string | null>(null);
  const [candlesLoading, setCandlesLoading] = useState(false);
  const [quote, setQuote] = useState<Quote | null>(null);
  const [orderbook, setOrderbook] = useState<Orderbook | null>(null);
  const [tape, setTape] = useState<TapePrint[]>([]);
  const [wsState, setWsState] = useState<"connecting" | "live" | "closed">("connecting");

  useEffect(() => {
    document.title = `${params.kind === "chart" ? "График" : "Стакан"} ${ticker} · TradeCursor`;
  }, [params.kind, ticker]);

  // Color-link sync: follow ticker changes published by sibling windows of the same group.
  useEffect(() => {
    return subscribeLinkedTicker(params.link, (next) => {
      setTicker(next);
      setTickerInput(next);
    });
  }, [params.link]);

  // Same local backend WebSocket as the main window.
  useEffect(() => {
    let cancelled = false;
    let ws: WebSocket | null = null;
    setWsState("connecting");
    setQuote(null);
    setOrderbook(null);
    setTape([]);
    void (async () => {
      try {
        const url = await buildMarketWsUrl(ticker);
        if (cancelled) {
          return;
        }
        ws = new WebSocket(url);
        ws.onopen = () => !cancelled && setWsState("live");
        ws.onclose = () => !cancelled && setWsState("closed");
        ws.onerror = () => !cancelled && setWsState("closed");
        ws.onmessage = (ev: MessageEvent<string>) => {
          if (cancelled) {
            return;
          }
          try {
            const msg = JSON.parse(ev.data) as WsMarketSnapshot;
            if (msg.type !== "snapshot" && msg.type !== "tick") {
              return;
            }
            const q = msg.quotes?.find((item) => item.ticker === ticker);
            if (q) {
              setQuote(q);
            }
            if (msg.orderbook && (!msg.ticker || msg.ticker === ticker)) {
              setOrderbook(msg.orderbook);
            }
            if (msg.tape) {
              setTape(msg.tape);
            }
          } catch {
            // ignore malformed frames
          }
        };
      } catch {
        if (!cancelled) {
          setWsState("closed");
        }
      }
    })();
    return () => {
      cancelled = true;
      ws?.close();
    };
  }, [ticker]);

  // Chart history (polled; live ticks come through the shared WS quote).
  useEffect(() => {
    if (params.kind !== "chart") {
      return;
    }
    let cancelled = false;
    let activeController: AbortController | null = null;
    const load = async () => {
      if (typeof document !== "undefined" && document.hidden) return;
      activeController?.abort();
      const controller = new AbortController();
      activeController = controller;
      setCandlesLoading(true);
      try {
        const rows = await fetchCandles(ticker, timeframe, 500, controller.signal);
        if (!cancelled && !controller.signal.aborted) {
          setCandles(rows);
          setCandlesError(null);
        }
      } catch (err) {
        const isAborted =
          (err instanceof DOMException && err.name === "AbortError") ||
          (typeof err === "object" &&
            err !== null &&
            (err as { name?: string }).name === "AbortError");
        if (!cancelled && !controller.signal.aborted && !isAborted) {
          setCandlesError(err instanceof Error ? err.message : "Не удалось загрузить свечи");
        }
      } finally {
        if (!cancelled && !controller.signal.aborted) {
          setCandlesLoading(false);
        }
      }
    };
    void load();
    const timer = window.setInterval(() => void load(), 15000);
    return () => {
      cancelled = true;
      activeController?.abort();
      window.clearInterval(timer);
    };
  }, [params.kind, ticker, timeframe]);

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    const next = tickerInput.trim().toUpperCase();
    if (!next) {
      return;
    }
    setTicker(next);
    publishLinkedTicker(params.link, next);
  };

  return (
    <div
      data-testid={`detached-window-${params.kind}`}
      className="h-screen w-screen flex flex-col bg-[var(--bg-canvas)] text-[var(--text-primary)]"
    >
      <header className="h-10 shrink-0 px-3 bg-[var(--bg-surface)] flex items-center gap-2 border-b border-[var(--border-subtle)]">
        <span
          data-testid="detached-link-dot"
          title={`Цветовая линковка: ${params.link}`}
          className={`h-2 w-2 rounded-full ${LINK_DOT[params.link]}`}
        />
        <form onSubmit={handleSubmit}>
          <input
            value={tickerInput}
            onChange={(e) => setTickerInput(e.target.value.toUpperCase())}
            data-testid="detached-ticker-input"
            aria-label="Тикер"
            className="h-7 w-24 px-2 rounded-md bg-[var(--bg-elevated)] border border-[var(--border-subtle)] text-[12px] font-semibold focus:outline-none focus:border-[var(--border-strong)]"
          />
        </form>
        <span className="text-[12px] font-num tabular-nums">
          {quote?.last_price ? formatPrice(quote.last_price) : "—"}
        </span>
        <span
          data-testid="detached-ws-state"
          className={`ml-auto text-[10.5px] ${wsState === "live" ? "text-[#22C55E]" : "text-[#F59E0B]"}`}
        >
          {wsState === "live" ? "WS live" : wsState === "connecting" ? "подключение…" : "нет связи"}
        </span>
      </header>
      <main className="flex-1 min-h-0">
        {params.kind === "chart" ? (
          <CandleChart
            ticker={ticker}
            quote={quote}
            timeframe={timeframe}
            candles={candles}
            loading={candlesLoading}
            error={candlesError}
            onChangeTimeframe={setTimeframe}
          />
        ) : (
          <div className="h-full grid grid-cols-[1fr_180px] gap-0 text-[11px] font-num tabular-nums bg-[var(--bg-surface)]">
            <div className="overflow-y-auto p-2" data-testid="detached-dom-ladder">
              {[...(orderbook?.asks ?? [])].reverse().map((lvl) => (
                <div key={`a-${lvl.price}`} className="flex justify-between text-[#EF4444]">
                  <span>{formatPrice(lvl.price)}</span>
                  <span>{lvl.quantity}</span>
                  <span className="text-[var(--text-muted)]">{formatRub(lvl.total_rub, 0)}</span>
                </div>
              ))}
              <div className="my-1 text-center text-[10px] text-[var(--text-secondary)]">
                спред {orderbook?.spread_abs ?? "—"}
              </div>
              {(orderbook?.bids ?? []).map((lvl) => (
                <div key={`b-${lvl.price}`} className="flex justify-between text-[#22C55E]">
                  <span>{formatPrice(lvl.price)}</span>
                  <span>{lvl.quantity}</span>
                  <span className="text-[var(--text-muted)]">{formatRub(lvl.total_rub, 0)}</span>
                </div>
              ))}
            </div>
            <div className="overflow-y-auto border-l border-[var(--border-subtle)] p-2" data-testid="detached-tape">
              {tape.map((p, idx) => (
                <div
                  key={`${p.ts}-${idx}`}
                  className={p.side === "BUY" ? "text-[#22C55E]" : "text-[#EF4444]"}
                >
                  {formatPrice(p.price)} · {p.lots}
                </div>
              ))}
            </div>
          </div>
        )}
      </main>
    </div>
  );
}
