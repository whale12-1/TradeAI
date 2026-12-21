import { useCallback, useEffect, useState } from "react";
import { Brain, Loader2 } from "lucide-react";
import { fetchPostTradeTrades, runPostTradeCoach } from "../lib/api";
import { decimalSign, formatPrice, formatSignedRub } from "../lib/format";
import type { PostTradeCoachResponse, PostTradeMetric } from "../types/api";

interface PostTradePanelProps {
  limit?: number;
}

function rClass(value: string | null): string {
  const sign = decimalSign(value);
  return sign === 1 ? "text-emerald-400" : sign === -1 ? "text-rose-400" : "text-[#A1A1AA]";
}

function StopBadge({ m }: { m: PostTradeMetric }) {
  const cfg =
    m.stop_status === "OK"
      ? { label: "Stop OK", cls: "border-emerald-500/40 bg-emerald-500/12 text-emerald-300" }
      : m.stop_status === "VIOLATED"
        ? { label: "Violated", cls: "border-rose-500/45 bg-rose-500/15 text-rose-200" }
        : { label: "Без стопа", cls: "border-white/10 bg-white/[0.04] text-[#A1A1AA]" };
  return (
    <span
      data-testid="post-trade-stop-badge"
      title={m.stop_reason ?? undefined}
      className={`px-1 py-px rounded border text-[9px] font-semibold ${cfg.cls}`}
    >
      {cfg.label}
    </span>
  );
}

/** Unified Journal + X-Ray post-trade table (MAE/MFE/R/Stop) with AI coach (all values from backend). */
export function PostTradePanel({ limit = 50 }: PostTradePanelProps) {
  const [rows, setRows] = useState<PostTradeMetric[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [coach, setCoach] = useState<PostTradeCoachResponse | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const res = await fetchPostTradeTrades(limit);
      setRows(res?.items ?? []);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Post-Trade метрики недоступны");
    }
  }, [limit]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleCoach = async () => {
    setBusy(true);
    try {
      setCoach(await runPostTradeCoach(limit));
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "AI-разбор недоступен");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      data-testid="post-trade-panel"
      className="rounded-lg border border-white/[0.06] bg-white/[0.02] p-2 space-y-1.5"
    >
      <div className="flex items-center justify-between gap-2">
        <div className="text-[11px] font-semibold text-[#FAFAFA]">
          Post-Trade: MAE · MFE · R · Stop
        </div>
        <button
          type="button"
          onClick={() => void handleCoach()}
          disabled={busy}
          data-testid="post-trade-coach-btn"
          className="h-6 px-2 rounded border border-white/[0.12] bg-white/[0.08] hover:bg-white/[0.08] text-[10px] font-medium text-[#FAFAFA] flex items-center gap-1 cursor-pointer disabled:opacity-50"
        >
          {busy ? <Loader2 className="h-3 w-3 animate-spin" /> : <Brain className="h-3 w-3" />}
          AI-разбор ошибок
        </button>
      </div>
      {error && (
        <div data-testid="post-trade-error" className="text-[10px] text-amber-300">
          {error}
        </div>
      )}
      {rows.length > 0 && (
        <div className="overflow-x-auto max-h-[180px] overflow-y-auto">
          <table className="w-full text-[10px] font-num tabular-nums">
            <thead className="text-[#A1A1AA] text-left">
              <tr>
                <th className="pr-2 font-medium">Тикер</th>
                <th className="pr-2 font-medium text-right">Net ₽</th>
                <th className="pr-2 font-medium text-right">R</th>
                <th className="pr-2 font-medium text-right">MAE</th>
                <th className="pr-2 font-medium text-right">MFE</th>
                <th className="font-medium">Стоп</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((m, idx) => (
                <tr key={`${m.ticker}-${m.exit_ts}-${idx}`} data-testid="post-trade-row">
                  <td className="pr-2 text-[#FAFAFA]">
                    {m.ticker} <span className="text-[#71717A]">{m.side === "LONG" ? "L" : "S"}</span>
                  </td>
                  <td className={`pr-2 text-right ${rClass(m.net_pnl_rub)}`}>
                    {formatSignedRub(m.net_pnl_rub)}
                  </td>
                  <td className={`pr-2 text-right ${rClass(m.realized_r)}`} data-testid="post-trade-r">
                    {m.realized_r === null ? "—" : `${formatPrice(m.realized_r, 2)}R`}
                  </td>
                  <td className="pr-2 text-right text-rose-300" data-testid="post-trade-mae">
                    {m.mae === null ? "—" : formatPrice(m.mae, 2)}
                  </td>
                  <td className="pr-2 text-right text-emerald-300" data-testid="post-trade-mfe">
                    {m.mfe === null ? "—" : formatPrice(m.mfe, 2)}
                  </td>
                  <td>
                    <StopBadge m={m} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {coach && (
        <div data-testid="post-trade-coach-result" className="space-y-1">
          <div className="text-[9.5px] text-[#A1A1AA]">
            Источник разбора: <span data-testid="post-trade-coach-provider">{coach.provider}</span>
          </div>
          <pre className="whitespace-pre-wrap text-[10.5px] leading-relaxed text-[#E4E4E7] font-sans">
            {coach.coach_markdown}
          </pre>
        </div>
      )}
    </div>
  );
}
