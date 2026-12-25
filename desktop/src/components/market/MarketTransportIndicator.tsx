import { useEffect, useRef, useState } from "react";
import { formatTimeShort } from "../../lib/format";
import { fetchMarketTransportStatus } from "../../lib/marketExchangeApi";
import type { MarketTransportStatus } from "../../types/exchange";

function streamState(value: boolean | undefined): string {
  return value ? "вкл" : "выкл";
}

/**
 * Stage 22-3B — human-readable Russian hints for backend `fallback_reason` codes.
 * The backend falls back to proxied HTTPS/REST (never to a direct socket) when a
 * SOCKS5 proxy cannot carry the `wss://` push stream.
 */
const FALLBACK_REASON_HINTS: Record<string, string> = {
  WSS_PROXY_UNSUPPORTED: "Прокси не поддерживает WSS — активен REST-фоллбэк",
};

function fallbackHintFor(reason: string | null): string | null {
  if (!reason) return null;
  return FALLBACK_REASON_HINTS[reason] ?? null;
}

export function MarketTransportIndicator() {
  const [transport, setTransport] = useState<MarketTransportStatus | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    const poll = () => {
      if (document.hidden) return;
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      void fetchMarketTransportStatus(controller.signal)
        .then((value) => {
          if (!controller.signal.aborted) setTransport(value);
        })
        .catch(() => undefined);
    };
    poll();
    const timer = window.setInterval(poll, 15_000);
    const onVisibility = () => {
      if (document.hidden) abortRef.current?.abort();
      else poll();
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);
      abortRef.current?.abort();
    };
  }, []);

  if (!transport?.transport_mode) return null;
  const mode = transport.transport_mode;
  const isPaper = mode === "paper_sim";
  const isPush = (mode === "push" || mode === "grpc_stream") && Boolean(transport.stream_connected);
  const degraded = Boolean(transport.broker_degraded);
  const label = isPush ? "Push" : isPaper ? "Paper" : "REST";
  const dotClass = degraded
    ? "bg-[#F59E0B]"
    : isPush
      ? "bg-[#22C55E]"
      : isPaper
        ? "bg-[#71717A]"
        : "bg-[#F59E0B]";
  const reconnects = transport.reconnect_count ?? transport.stream_reconnects ?? 0;
  const fallbackReason = transport.fallback_reason ?? transport.last_fallback_reason ?? null;
  const marketStream = transport.market_stream_connected ?? transport.stream_connected ?? false;
  const lastPush = transport.last_push_ts_utc ? formatTimeShort(transport.last_push_ts_utc) : "—";
  const fallbackHint = fallbackHintFor(fallbackReason);
  const title = `Переподключения: ${reconnects} · Поток рынка: ${streamState(
    marketStream,
  )} · Поток заявок: ${streamState(transport.orders_stream_connected)} · Последний push: ${lastPush}${
    fallbackReason ? ` · Fallback: ${fallbackReason}` : ""
  }${fallbackHint ? ` — ${fallbackHint}` : ""}${degraded ? " · Брокер деградирован" : ""}`;

  return (
    <>
      <span
        data-testid="transport-status"
        title={title}
        data-transport-mode={mode}
        data-broker-degraded={degraded ? "true" : "false"}
        className={`inline-flex items-center gap-1 text-[10.5px] whitespace-nowrap shrink-0 ${
          degraded ? "text-[#F59E0B]" : ""
        }`}
      >
        <span className={`h-1.5 w-1.5 rounded-full ${dotClass}`} />
        {label}
        {fallbackHint && (
          <span
            data-testid="transport-fallback-hint"
            title={fallbackHint}
            className="hidden xl:inline max-w-[250px] truncate text-[10px] text-[var(--text-muted)]"
          >
            {" · "}
            {fallbackHint}
          </span>
        )}
        {degraded && (
          <span
            data-testid="transport-degraded-badge"
            aria-label="Брокер деградирован"
            className="font-semibold"
          >
            !
          </span>
        )}
      </span>
      <span className="h-3 w-px bg-[var(--border-subtle)] shrink-0" aria-hidden="true" />
    </>
  );
}