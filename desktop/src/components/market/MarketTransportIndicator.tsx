import { useEffect, useRef, useState } from "react";
import { fetchMarketTransportStatus } from "../../lib/marketExchangeApi";
import type { MarketTransportStatus } from "../../types/exchange";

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
  const isPush = transport.transport_mode === "grpc_stream" && transport.stream_connected;
  const label = isPush ? "Push" : transport.transport_mode === "paper_sim" ? "Paper" : "REST";
  const dotClass = isPush
    ? "bg-[#22C55E]"
    : transport.transport_mode === "paper_sim"
      ? "bg-[#71717A]"
      : "bg-[#F59E0B]";
  const title = `Переподключения: ${transport.stream_reconnects ?? 0}${
    transport.last_fallback_reason ? ` · Fallback: ${transport.last_fallback_reason}` : ""
  }`;

  return (
    <>
      <span
        data-testid="transport-status"
        title={title}
        className="inline-flex items-center gap-1 text-[10.5px] whitespace-nowrap shrink-0"
      >
        <span className={`h-1.5 w-1.5 rounded-full ${dotClass}`} />
        {label}
      </span>
      <span className="h-3 w-px bg-[var(--border-subtle)] shrink-0" aria-hidden="true" />
    </>
  );
}