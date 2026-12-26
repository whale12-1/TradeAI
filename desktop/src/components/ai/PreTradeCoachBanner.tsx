import { AlertTriangle, BrainCircuit, CheckCircle2 } from "lucide-react";
import { useEffect, useState } from "react";
import { fetchPreTradeCoach } from "../../lib/aiAdvisorApi";
import type { PreTradeCoachRequest, PreTradeCoachResponse } from "../../types/aiAdvisor";
import { Badge } from "../ui";

export interface PreTradeCoachBannerProps {
  request: PreTradeCoachRequest | null;
}

export function PreTradeCoachBanner({ request }: PreTradeCoachBannerProps) {
  const [result, setResult] = useState<PreTradeCoachResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setResult(null);
    setError(null);
    if (!request) return;
    const controller = new AbortController();
    void fetchPreTradeCoach(request, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) {
          setResult(data);
        }
      })
      .catch((reason: unknown) => {
        if (!controller.signal.aborted) {
          setError(reason instanceof Error ? reason.message : "AI Coach временно недоступен");
        }
      });
    return () => controller.abort();
  }, [request]);

  if (!request) return null;
  const variant = result?.verdict === "CLEAR" ? "positive" : result?.verdict === "CAUTION" ? "warning" : "negative";
  const Icon = result?.verdict === "CLEAR" ? CheckCircle2 : AlertTriangle;
  return (
    <div data-testid="pre-trade-coach-banner" className="rounded-md bg-white/[0.03] border border-white/[0.07] px-2 py-1.5 space-y-1">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-[10.5px] font-medium text-[var(--text-primary)]">
          <BrainCircuit className="h-3.5 w-3.5 text-blue-400" strokeWidth={1.5} />
          AI Pre-Trade Coach
        </div>
        {result && <Badge variant={variant}><Icon className="h-3 w-3" />{result.verdict} · {result.score}</Badge>}
      </div>
      {error ? <div className="text-[10px] text-red-400">{error}</div> : !result ? <div className="text-[10px] text-[var(--text-muted)]">Проверяем риск-контекст…</div> : (
        <>
          <div className="text-[10px] text-[var(--text-secondary)]">{result.summary}</div>
          {result.warnings.slice(0, 3).map((warning) => <div key={warning.code} className="text-[10px] text-amber-300">• {warning.message}</div>)}
          <div className="text-[9.5px] text-[var(--text-muted)]">Только аналитика · исполнение заблокировано</div>
        </>
      )}
    </div>
  );
}