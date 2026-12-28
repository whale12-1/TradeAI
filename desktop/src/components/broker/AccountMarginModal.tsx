import { useCallback, useEffect, useRef, useState } from "react";
import { Loader2, RefreshCw, X } from "lucide-react";
import { fetchBrokerAccounts, fetchMarginLimits, selectBrokerAccount } from "../../lib/brokerAccountApi";
import { formatPercent, formatPrice, formatRub } from "../../lib/format";
import type { BrokerMode } from "../../types/api";
import type { BrokerAccount, MarginLimitsView } from "../../types/brokerAccount";
import { Badge, Button } from "../ui";

export interface AccountMarginModalProps {
  brokerMode: BrokerMode;
  onClose: () => void;
  onAccountChanged: () => Promise<void> | void;
  onMarginChange?: (margin: MarginLimitsView | null) => void;
  onFlattenAll?: () => void;
}

const STATUS_LABELS: Record<MarginLimitsView["margin_status"], string> = {
  NORMAL: "Норма",
  CAUTION: "Внимание",
  MARGIN_CALL: "Маржин-колл",
  UNAVAILABLE: "Недоступно",
};

function Metric({ label, value, kind = "rub" }: { label: string; value: string | null; kind?: "rub" | "pct" | "ratio" }) {
  const text = kind === "rub" ? formatRub(value) : kind === "pct" ? formatPercent(value) : formatPrice(value, 4);
  return <div className="flex items-center justify-between gap-3 py-1.5 border-b border-[var(--border-subtle)] last:border-0"><span className="text-[var(--text-muted)]">{label}</span><span className="font-num tabular-nums text-[var(--text-primary)]">{text}{kind === "ratio" && text !== "—" ? "×" : ""}</span></div>;
}

export function AccountMarginModal({ brokerMode, onClose, onAccountChanged, onMarginChange, onFlattenAll }: AccountMarginModalProps) {
  const [accounts, setAccounts] = useState<BrokerAccount[]>([]);
  const [margin, setMargin] = useState<MarginLimitsView | null>(null);
  const [loading, setLoading] = useState(true);
  const [switchingId, setSwitchingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const controllerRef = useRef<AbortController | null>(null);

  const load = useCallback(async () => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    setLoading(true);
    setError(null);
    const [accountsResult, marginResult] = await Promise.allSettled([
      fetchBrokerAccounts(controller.signal), fetchMarginLimits(controller.signal),
    ]);
    if (controller.signal.aborted) return;
    if (accountsResult.status === "fulfilled") setAccounts(accountsResult.value);
    else setError(accountsResult.reason instanceof Error ? accountsResult.reason.message : "Не удалось загрузить счета");
    if (marginResult.status === "fulfilled") {
      setMargin(marginResult.value);
      onMarginChange?.(marginResult.value);
    } else {
      setMargin(null);
      onMarginChange?.(null);
    }
    setLoading(false);
  }, [onMarginChange]);

  useEffect(() => { void load(); return () => controllerRef.current?.abort(); }, [load]);
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && switchingId === null) {
        event.stopPropagation();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose, switchingId]);

  const switchAccount = async (account: BrokerAccount) => {
    if (account.is_active || switchingId) return;
    if (brokerMode === "tinvest_live" && !window.confirm(`Сменить LIVE-счёт на «${account.name}»?`)) return;
    const controller = new AbortController();
    controllerRef.current?.abort();
    controllerRef.current = controller;
    setSwitchingId(account.account_id);
    setError(null);
    try {
      await selectBrokerAccount(account.account_id, controller.signal);
      await onAccountChanged();
      setSwitchingId(null);
      await load();
    } catch (err) {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "Не удалось переключить счёт");
    } finally {
      if (!controller.signal.aborted) setSwitchingId(null);
    }
  };

  return <div className="fixed inset-0 z-50 bg-black/72 flex items-center justify-center p-4" role="dialog" aria-modal="true" aria-labelledby="account-margin-title" data-testid="account-margin-modal" onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}>
    <div className="w-full max-w-[760px] max-h-[86vh] overflow-hidden rounded-lg border border-[var(--border-strong)] bg-[var(--bg-surface)] shadow-2xl">
      <header className="h-10 px-3 flex items-center justify-between border-b border-[var(--border-subtle)]"><h2 id="account-margin-title" className="text-[13px] font-semibold">Счета и маржа (Ограничения)</h2><button aria-label="Закрыть" data-testid="account-margin-close-btn" onClick={onClose} className="h-6 w-6 inline-flex items-center justify-center rounded hover:bg-white/[0.06]"><X className="h-3.5 w-3.5" /></button></header>
      <div className="grid md:grid-cols-2 min-h-0 max-h-[calc(86vh-40px)] overflow-auto">
        <section className="p-3 border-r border-[var(--border-subtle)]"><h3 className="mb-2 text-[11px] uppercase tracking-wide text-[var(--text-muted)]">Счета текущего контура</h3>
          {loading && accounts.length === 0 ? <Loader2 className="h-4 w-4 animate-spin" /> : <div className="space-y-1.5">{accounts.map((account) => <div key={account.account_id} className="flex items-center gap-2 p-2 rounded border border-[var(--border-subtle)] bg-[var(--bg-elevated)]"><div className="min-w-0 flex-1"><div className="flex items-center gap-1.5"><span className="truncate text-[12px] font-medium">{account.name}</span>{account.is_active && <Badge variant="positive">Активен</Badge>}</div><div className="mt-0.5 text-[10px] text-[var(--text-muted)]">{account.account_type} · {account.status} · {account.access_level}</div></div>{!account.is_active && <Button size="xs" variant="ghost" disabled={switchingId !== null} onClick={() => void switchAccount(account)}>{switchingId === account.account_id ? "Смена…" : "Выбрать"}</Button>}</div>)}</div>}
          {brokerMode === "tinvest_live" && <div className="mt-3 p-2 rounded bg-[var(--color-warn-tint)] text-[#FCD34D] text-[10.5px]">LIVE: смена счёта требует отдельного подтверждения и серверной сверки.</div>}
        </section>
        <section className="p-3"><div className="mb-2 flex items-center justify-between"><div className="flex items-center gap-2"><h3 className="text-[11px] uppercase tracking-wide text-[var(--text-muted)]">Ограничения и маржа</h3>{margin && <Badge variant={margin.margin_status === "MARGIN_CALL" ? "negative" : margin.margin_status === "CAUTION" ? "warning" : "neutral"}>{STATUS_LABELS[margin.margin_status]}</Badge>}</div><Button size="xs" variant="ghost" data-testid="account-margin-refresh-btn" onClick={() => void load()} disabled={loading}><RefreshCw className={`h-3 w-3 ${loading ? "animate-spin" : ""}`} />Обновить</Button></div>
          {margin ? <><div className="grid grid-cols-2 gap-x-3 text-[11px]"><Metric label="НПР1" value={margin.npr1_rub} /><Metric label="НПР2" value={margin.npr2_rub} /><Metric label="УДС" value={margin.uds_pct} kind="pct" /><Metric label="Плечо" value={margin.leverage_ratio} kind="ratio" /><Metric label="Кэш T+0" value={margin.cash_t0_rub} /><Metric label="Кэш T+1" value={margin.cash_t1_rub} /><Metric label="Свободно" value={margin.free_cash_rub} /><Metric label="ГО (FORTS)" value={margin.blocked_go_rub} /><Metric label="В заявках" value={margin.blocked_orders_rub} /><Metric label="Вариац. маржа" value={margin.variation_margin_rub} /></div>{margin.data_issues.length > 0 && <div className="mt-3 p-2 rounded border border-[#F59E0B]/25 bg-[var(--color-warn-tint)] text-[10.5px] text-[#FCD34D]"><div className="font-semibold mb-1">Частично недоступно</div><ul className="list-disc pl-4">{margin.data_issues.map((issue) => <li key={issue}>{issue}</li>)}</ul></div>}</> : !loading && <div className="text-[11px] text-[var(--text-muted)]">Данные маржи недоступны.</div>}
          {error && <div className="mt-3 text-[11px] text-[#FCA5A5]" role="alert">{error}</div>}
          {onFlattenAll && <div className="mt-4 border-t border-red-500/25 pt-3"><Button data-testid="account-flatten-all" size="sm" variant="danger" onClick={onFlattenAll}>Flatten All…</Button><div className="mt-1 text-[10px] text-[var(--text-muted)]">Предпросмотр, отдельное подтверждение и отчёт о частичных ошибках.</div></div>}
        </section>
      </div>
    </div>
  </div>;
}