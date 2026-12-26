import { AlertTriangle, X } from "lucide-react";
import type { NewsShockEvent } from "../types/api";

interface NewsShockBannerProps {
  events: NewsShockEvent[];
  onDismiss: (id: string) => void;
}

/** Fixed toast stack for critical (HIGH shock) news pushed via /ws/market news_shock_events[]. */
export function NewsShockBanner({ events, onDismiss }: NewsShockBannerProps) {
  if (events.length === 0) {
    return null;
  }
  return (
    <div
      data-testid="news-shock-banner"
      className="fixed bottom-8 left-3 z-40 w-[340px] space-y-1.5 pointer-events-none"
      role="alert"
    >
      {events.slice(0, 3).map((ev) => (
        <div
          key={ev.id}
          data-testid={`news-shock-toast-${ev.id}`}
          className="pointer-events-auto rounded-lg border border-rose-500/50 bg-[#18181B]/95 px-2.5 py-2 shadow-xl text-[11px] text-rose-100"
        >
          <div className="flex items-start gap-1.5">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0 mt-px text-rose-400" />
            <div className="min-w-0 flex-1">
              <div className="font-semibold text-rose-200 truncate">
                Шок-новость · {ev.category} · {ev.impact_score}
              </div>
              <div className="leading-snug">{ev.title}</div>
              {ev.tickers.length > 0 && (
                <div className="mt-0.5 text-[10px] text-rose-300/80">{ev.tickers.join(", ")}</div>
              )}
            </div>
            <button
              type="button"
              aria-label="Скрыть уведомление"
              onClick={() => onDismiss(ev.id)}
              className="h-4 w-4 shrink-0 text-rose-300 hover:text-white cursor-pointer"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}
