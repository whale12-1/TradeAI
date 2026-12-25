import type { JSX } from "react";

/** Restrained Obsidian drop overlay shown while a screener ticker is dragged over a pane. */
export function TickerDropOverlay({
  visible,
  ticker,
}: {
  visible: boolean;
  ticker: string | null;
}): JSX.Element | null {
  if (!visible) {
    return null;
  }
  return (
    <div
      data-testid="ticker-drop-overlay"
      className="pointer-events-none absolute inset-0 z-40 flex items-center justify-center bg-[#09090B]/70 backdrop-blur-[1px]"
    >
      <span className="px-3 py-1.5 rounded-md border border-[var(--border-strong)] bg-[var(--bg-elevated)] text-[12px] font-medium text-[var(--text-primary)] tabular-nums">
        {ticker ? `Открыть ${ticker}` : "Открыть тикер"}
      </span>
    </div>
  );
}
