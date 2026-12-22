import { BrainCircuit, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { fetchStage19cJournalReview } from "../../lib/aiAdvisorApi";
import { formatPercent, formatRub } from "../../lib/format";
import type { Stage19cJournalReviewResponse } from "../../types/aiAdvisor";
import { Badge, Button } from "../ui";

export function JournalAiReviewCard() {
  const [data, setData] = useState<Stage19cJournalReviewResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback((signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    void fetchStage19cJournalReview("ALL", 30, signal)
      .then(setData)
      .catch((reason: unknown) => {
        if (!signal?.aborted) setError(reason instanceof Error ? reason.message : "AI-разбор недоступен");
      })
      .finally(() => { if (!signal?.aborted) setLoading(false); });
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal);
    return () => controller.abort();
  }, [load]);

  return (
    <section data-testid="journal-ai-review-card" className="rounded-lg border border-white/[0.07] bg-[#111113] p-3 space-y-2">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-1.5 text-[12px] font-semibold"><BrainCircuit className="h-4 w-4 text-blue-400" />AI-разбор · 30 дней</div>
        <Button size="xs" variant="ghost" onClick={() => load()} disabled={loading}><RefreshCw className={`h-3 w-3 ${loading ? "animate-spin" : ""}`} />Обновить</Button>
      </div>
      {error ? <div className="text-[10.5px] text-red-400">{error}</div> : !data ? <div className="text-[10.5px] text-[var(--text-muted)]">Считаем метрики…</div> : (
        <>
          <div className="grid grid-cols-2 gap-2">
            {(["MANUAL", "AUTOPILOT"] as const).map((source) => { const row = data.comparison[source]; return <div key={source} className="rounded bg-white/[0.03] p-2 text-[10px]"><div className="flex justify-between"><Badge variant={source === "MANUAL" ? "neutral" : "accent"}>{source}</Badge><span>{row.closed_trades} сделок</span></div><div className="mt-1 font-num">P&L {formatRub(row.net_pnl_rub)} · Win {formatPercent(row.winrate)}</div></div>; })}
          </div>
          {data.insights.map((item) => <div key={item} className="text-[10.5px] text-[var(--text-secondary)]">• {item}</div>)}
          <div className="text-[9.5px] text-[var(--text-muted)]">{data.summary} · только аналитика</div>
        </>
      )}
    </section>
  );
}