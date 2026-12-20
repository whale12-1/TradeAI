import { ExternalLink } from "lucide-react";
import type { DetachKind } from "../lib/tearoff";

interface TearOffControlsProps {
  onDetach: (kind: DetachKind) => void;
}

/** Compact ghost "tear-off" buttons: detach chart / DOM into separate (second-monitor) windows. */
export function TearOffControls({ onDetach }: TearOffControlsProps) {
  const cls =
    "h-7 px-1.5 rounded-md border border-transparent hover:bg-white/[0.06] text-[11px] font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)] inline-flex items-center gap-1 transition-colors cursor-pointer whitespace-nowrap shrink-0";
  return (
    <div className="flex items-center gap-0.5 shrink-0" data-testid="tearoff-controls">
      <button
        type="button"
        onClick={() => onDetach("chart")}
        data-testid="detach-chart-btn"
        title="Открепить график в отдельное окно (второй монитор)"
        aria-label="Открепить график"
        className={cls}
      >
        <ExternalLink className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
        <span className="hidden 2xl:inline">График</span>
      </button>
      <button
        type="button"
        onClick={() => onDetach("dom")}
        data-testid="detach-dom-btn"
        title="Открепить стакан DOM и ленту в отдельное окно"
        aria-label="Открепить DOM"
        className={cls}
      >
        <ExternalLink className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
        <span className="hidden 2xl:inline">DOM</span>
      </button>
    </div>
  );
}
