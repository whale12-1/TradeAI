import { AlertTriangle, X } from "lucide-react";
import type { NewsShockEvent } from "../types/api";

interface NewsShockBannerProps {
  events: NewsShockEvent[];
  onDismiss: (id: string) => void;
}

/**
 * In-flow notification above the status bar, outside the trading workspace.
 */
export function NewsShockBanner({ events, onDismiss }: NewsShockBannerProps) {
  // Stage 30A hard invariant: RUMOR_OR_OPINION must NEVER trigger NewsShockBanner.
  const verifiedEvents = events.filter(
    (ev) =>
      (ev as { verification_status?: string }).verification_status !== "RUMOR_OR_OPINION",
  );
  if (verifiedEvents.length === 0) {
    return null;
  }
  const latest = verifiedEvents[0]!;
  const extraCount = verifiedEvents.length - 1;
  return (
    <div
      data-testid="news-shock-banner"
      className="static shrink-0 self-end w-full max-w-[420px] pointer-events-none"
      role="alert"
    >
      <div
        key={latest.id}
        data-testid={`news-shock-toast-${latest.id}`}
        className="rounded-t-lg border border-rose-500/45 bg-[#18181B] px-2.5 py-1.5 text-[10.5px] text-rose-100"
      >
        <div className="flex items-start gap-1.5">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0 mt-0.5 text-rose-400" strokeWidth={1.5} />
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-1.5 font-semibold text-rose-200 truncate">
              <span className="truncate">
                Шок · {latest.category} · {latest.impact_score}
                {latest.tickers.length > 0 && (
                  <span className="ml-1 font-normal text-rose-300/85">
                    · {latest.tickers.join(", ")}
                  </span>
                )}
              </span>
              {extraCount > 0 && (
                <span className="px-1 rounded bg-rose-500/20 text-[9.5px] font-num shrink-0">
                  +{extraCount}
                </span>
              )}
            </div>
            <div className="leading-snug line-clamp-2 text-[10.5px] text-rose-100/90">
              {latest.title}
            </div>
          </div>
          <button
            type="button"
            aria-label="Скрыть уведомление"
            onClick={() => onDismiss(latest.id)}
            className="pointer-events-auto h-5 w-5 shrink-0 text-rose-300 hover:text-white cursor-pointer focus-visible:outline focus-visible:outline-rose-300"
          >
            <X className="h-3.5 w-3.5" strokeWidth={1.5} />
          </button>
        </div>
      </div>
    </div>
  );
}
