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
    setData(null); setError(null);
    void fetchDailyBrief(controller.signal).then(setData).catch((reason: unknown) => {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : "Бриф недоступен");
    });
    return () => controller.abort();
  }, [open]);
  if (!open) return null;
  return <div role="dialog" aria-modal="true" data-testid="daily-brief-modal" className="fixed inset-0 z-[100] bg-black/70 flex items-center justify-center p-4" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
    <div className="w-full max-w-2xl max-h-[85vh] overflow-auto rounded-xl border border-white/[0.1] bg-[#111113] shadow-2xl">
      <div className="sticky top-0 bg-[#111113] border-b border-white/[0.07] px-4 py-3 flex items-center justify-between"><div className="flex items-center gap-2 font-semibold"><BrainCircuit className="h-4 w-4 text-blue-400" />Утренний AI-бриф</div><Button variant="ghost" size="xs" onClick={onClose}><X className="h-4 w-4" /></Button></div>
      <div className="p-4 space-y-3 text-[11px]">
        {error ? <div className="text-red-400">{error}</div> : !data ? <div className="text-[var(--text-muted)]">Собираем терминальный контекст…</div> : <>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-2">{[["Капитал", formatRub(data.terminal.total_equity_rub)], ["P&L дня", formatRub(data.terminal.daily_pnl_rub)], ["Боты", String(data.autopilot?.active_bots_count ?? "—")], ["RAM", data.terminal.process_rss_mb == null ? "—" : `${data.terminal.process_rss_mb.toFixed(0)} MB`]].map(([label, value]) => <div key={label} className="rounded bg-white/[0.03] p-2"><div className="text-[var(--text-muted)]">{label}</div><div className="font-num text-[var(--text-primary)]">{value}</div></div>)}</div>
          <div className="flex gap-2 flex-wrap"><Badge variant={data.terminal.kill_switch_active ? "negative" : "positive"}>Kill Switch {data.terminal.kill_switch_active ? "ON" : "OFF"}</Badge>{data.forward_test && <Badge variant="accent">Forward {data.forward_test.active_trading_days}/{data.forward_test.target_days}</Badge>}</div>
          {data.highlights.map((item) => <div key={item} className="text-[var(--text-secondary)]">• {item}</div>)}
          {data.top_ofz.length > 0 && <div><div className="font-medium mb-1">Top OFZ G-spread</div>{data.top_ofz.map((bond) => <div key={bond.secid} className="flex justify-between py-1 border-b border-white/[0.05]"><span>{bond.short_name}</span><span className="font-num">+{bond.g_spread_bps} б.п.</span></div>)}</div>}
          <div className="text-[var(--text-muted)]">{data.summary} · только аналитика, без исполнения</div>
        </>}
      </div>
    </div>
  </div>;
}