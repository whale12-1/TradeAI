import { BrainCircuit, X } from "lucide-react";
import { useEffect, useState } from "react";
import { fetchDailyBrief } from "../../lib/aiAdvisorApi";
import { formatRub } from "../../lib/format";
import type { DailyBriefResponse } from "../../types/aiAdvisor";
import { Badge, Button } from "../ui";

export function DailyBriefModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [data, setData] = useState<DailyBriefResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setData(null);
    setError(null);
    void fetchDailyBrief(controller.signal)
      .then(setData)
      .catch((reason: unknown) => {
        if (!controller.signal.aborted) {
          setError(reason instanceof Error ? reason.message : "Бриф недоступен");
        }
      });
    return () => controller.abort();
  }, [open]);

  if (!open) return null;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="daily-brief-title"
      data-testid="daily-brief-modal"
      className="fixed inset-0 z-[100] bg-black/70 flex items-center justify-center p-4"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="w-full max-w-2xl min-h-[320px] max-h-[85vh] overflow-hidden rounded-xl border border-white/[0.1] bg-[#111113] shadow-2xl flex flex-col">
        <div className="h-12 shrink-0 border-b border-white/[0.07] px-4 flex items-center justify-between gap-3">
          <div id="daily-brief-title" className="flex items-center gap-2 font-semibold text-[13px]">
            <BrainCircuit className="h-4 w-4 text-blue-400" />
            Утренний AI-бриф
          </div>
          <Button variant="ghost" size="xs" aria-label="Закрыть утренний AI-бриф" data-testid="daily-brief-close-btn" onClick={onClose}>
            <X className="h-4 w-4" />
          </Button>
        </div>

        <div className="flex-1 min-h-0 overflow-y-auto p-4 text-[11px]">
          {error ? (
            <div className="h-full min-h-[220px] grid place-items-center text-center">
              <div className="max-w-md rounded-lg border border-red-500/20 bg-red-500/8 px-4 py-3 text-red-300">
                {error}
              </div>
            </div>
          ) : !data ? (
            <div className="h-full min-h-[220px] grid place-items-center text-[var(--text-muted)]">
              Собираем терминальный контекст…
            </div>
          ) : (
            <div className="space-y-4">
              <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
                {[
                  ["Капитал", formatRub(data.terminal.total_equity_rub)],
                  ["P&L дня", formatRub(data.terminal.daily_pnl_rub)],
                  ["Боты", String(data.autopilot?.active_bots_count ?? "—")],
                  ["RAM", data.terminal.process_rss_mb == null ? "—" : `${data.terminal.process_rss_mb.toFixed(0)} MB`],
                ].map(([label, value]) => (
                  <div key={label} className="rounded-lg border border-white/[0.06] bg-white/[0.03] p-2.5">
                    <div className="text-[var(--text-muted)]">{label}</div>
                    <div className="mt-0.5 font-num tabular-nums text-[var(--text-primary)]">{value}</div>
                  </div>
                ))}
              </div>

              <div className="flex gap-2 flex-wrap">
                <Badge variant={data.terminal.kill_switch_active ? "negative" : "positive"}>
                  Kill Switch {data.terminal.kill_switch_active ? "ON" : "OFF"}
                </Badge>
                {data.forward_test && (
                  <Badge variant="accent">
                    Forward {data.forward_test.active_trading_days}/{data.forward_test.target_days}
                  </Badge>
                )}
              </div>

              <section className="space-y-1.5">
                <h3 className="text-[11px] font-semibold text-[var(--text-primary)]">Ключевые наблюдения</h3>
                {data.highlights.map((item) => (
                  <div key={item} className="text-[var(--text-secondary)] leading-relaxed">
                    • {item}
                  </div>
                ))}
              </section>

              {data.top_ofz.length > 0 && (
                <section>
                  <h3 className="text-[11px] font-semibold mb-1.5">Top OFZ G-spread</h3>
                  {data.top_ofz.map((bond) => (
                    <div key={bond.secid} className="flex justify-between gap-3 py-1.5 border-b border-white/[0.05]">
                      <span className="min-w-0 truncate">{bond.short_name}</span>
                      <span className="font-num tabular-nums shrink-0">+{bond.g_spread_bps} б.п.</span>
                    </div>
                  ))}
                </section>
              )}

              <div className="border-t border-white/[0.07] pt-3 text-[var(--text-muted)] leading-relaxed">
                {data.summary} · только аналитика, без исполнения
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
