import { ExternalLink } from "lucide-react";
import type { DetachKind } from "../lib/tearoff";

interface TearOffControlsProps {
  onDetach: (kind: DetachKind) => void;
}

/** Compact "tear-off" buttons: detach chart / DOM into separate (second-monitor) windows. */
export function TearOffControls({ onDetach }: TearOffControlsProps) {
  const cls =
    "h-8 px-2 rounded-xl bg-white/[0.04] hover:bg-white/[0.08] border border-white/[0.07] text-[10.5px] font-medium text-[#cbd5e1] hover:text-[#f1f5f9] flex items-center gap-1 transition-all cursor-pointer whitespace-nowrap shrink-0";
  return (
    <div className="flex items-center gap-1 shrink-0" data-testid="tearoff-controls">
      <button
        type="button"
        onClick={() => onDetach("chart")}
        data-testid="detach-chart-btn"
        title="Открепить график в отдельное окно (второй монитор)"
        className={cls}
      >
        <ExternalLink className="h-3 w-3 text-teal-400" />
        <span className="hidden 2xl:inline">График</span>
      </button>
      <button
        type="button"
        onClick={() => onDetach("dom")}
        data-testid="detach-dom-btn"
        title="Открепить стакан DOM и ленту в отдельное окно"
        className={cls}
      >
        <ExternalLink className="h-3 w-3 text-teal-400" />
        <span className="hidden 2xl:inline">DOM</span>
      </button>
    </div>
  );
}
