import { useEffect, useRef, useState, type FormEvent, type JSX } from "react";
import { Bell, Check, Plus, Settings, Trash2 } from "lucide-react";
import { createAlert, deleteAlert } from "../../lib/api";
import { markAllNotificationsRead, markNotificationRead, mergeNotifications } from "../../lib/notificationApi";
import { formatPrice } from "../../lib/format";
import type { AlertRuleType, AlertView } from "../../types/api";
import type { NotificationCategory, NotificationSeverity, NotificationView } from "../../types/notifications";
import { Badge, Button, IconButton, Input, Select } from "../ui";

export interface AlertsPopoverProps {
  activeTicker: string;
  lastPrice?: string | null;
  alerts: AlertView[];
  open: boolean;
  onToggle: () => void;
  onRefresh: () => Promise<void> | void;
  onJournalEvent?: (level: "info" | "warn" | "ok", text: string) => void;
  notifications?: NotificationView[];
  onNotificationsChange?: (
    items: NotificationView[] | ((prev: NotificationView[]) => NotificationView[]),
  ) => void;
  onOpenNotificationSettings?: () => void;
}

const RULE_LABEL: Record<AlertRuleType, string> = {
  price_above: "Цена ≥",
  price_below: "Цена ≤",
  change_pct_above: "Изм. % ≥",
  iv_above: "ATM IV ≥",
  vwap_cross: "VWAP кросс",
  rvol_above: "RVOL ≥",
};

export function AlertsPopover({
  activeTicker,
  lastPrice = null,
  alerts,
  open,
  onToggle,
  onRefresh,
  onJournalEvent,
  notifications = [],
  onNotificationsChange,
  onOpenNotificationSettings,
}: AlertsPopoverProps): JSX.Element {
  const [tab, setTab] = useState<"alerts" | "notifications">("alerts");
  const [category, setCategory] = useState<NotificationCategory | "ALL">("ALL");
  const [severity, setSeverity] = useState<NotificationSeverity | "ALL">("ALL");
  const [ruleType, setRuleType] = useState<AlertRuleType>("price_above");
  const [threshold, setThreshold] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        onToggle();
      }
    };
    const onMouseDown = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        onToggle();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    document.addEventListener("mousedown", onMouseDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("mousedown", onMouseDown);
    };
  }, [open, onToggle]);

  const triggeredCount = alerts.filter((a) => a.status === "TRIGGERED").length;
  const activeCount = alerts.filter((a) => a.status === "ACTIVE").length;
  const unreadCount = notifications.filter((item) => !item.is_read).length;
  const visibleNotifications = notifications.filter((item) => (category === "ALL" || item.category === category) && (severity === "ALL" || item.severity === severity));

  const handleRead = async (id: string) => {
    abortRef.current?.abort();
    const c = new AbortController();
    abortRef.current = c;
    try {
      const updated = await markNotificationRead(id, c.signal);
      if (c.signal.aborted || !mountedRef.current) return;
      onNotificationsChange?.((prev) => mergeNotifications(prev, [updated]));
    } catch (err) {
      if (!c.signal.aborted && mountedRef.current) {
        setError(err instanceof Error ? err.message : "Ошибка обновления уведомления");
      }
    }
  };
  const handleReadAll = async () => {
    abortRef.current?.abort();
    const c = new AbortController();
    abortRef.current = c;
    try {
      await markAllNotificationsRead(c.signal);
      if (c.signal.aborted || !mountedRef.current) return;
      onNotificationsChange?.((prev) => prev.map((item) => ({ ...item, is_read: true })));
    } catch (err) {
      if (!c.signal.aborted && mountedRef.current) {
        setError(err instanceof Error ? err.message : "Ошибка обновления уведомлений");
      }
    }
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    const norm = threshold.trim().replace(",", ".");
    if (!/^\d+(?:\.\d+)?$/.test(norm)) {
      setError("Введите положительный порог.");
      return;
    }
    setBusy(true);
    try {
      await createAlert({
        ticker: activeTicker,
        rule_type: ruleType,
        threshold: norm,
        mode: "one_shot",
      });
      setThreshold("");
      onJournalEvent?.("ok", `Алерт ${RULE_LABEL[ruleType]} ${norm} по ${activeTicker}`);
      await onRefresh();
    } catch (err) {
      if (mountedRef.current) {
        setError(err instanceof Error ? err.message : "Ошибка создания алерта");
      }
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const handleDelete = async (id: string) => {
    setBusy(true);
    try {
      await deleteAlert(id);
      await onRefresh();
    } catch {
      // keep silent
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  return (
    <div ref={rootRef} className="relative" data-testid="alerts-popover-root">
      <IconButton
        size="sm"
        active={open}
        data-testid="topbar-alerts-btn"
        aria-label="Алерты"
        title={`Алерты (${activeCount} активных, ${triggeredCount} сработало)`}
        onClick={onToggle}
        className="relative"
      >
        <Bell className="h-3.5 w-3.5" strokeWidth={1.5} />
        {(unreadCount > 0 || triggeredCount > 0 || activeCount > 0) && (
          <span
            data-testid="topbar-alerts-badge"
            className={`absolute -top-0.5 -right-0.5 min-w-[14px] h-[14px] px-0.5 rounded-full text-[9px] font-semibold font-num flex items-center justify-center ${
              triggeredCount > 0 ? "bg-[#F59E0B] text-[#09090B]" : "bg-[#3B82F6] text-[#FAFAFA]"
            }`}
          >
            {unreadCount > 0 ? unreadCount : triggeredCount > 0 ? triggeredCount : activeCount}
          </span>
        )}
      </IconButton>

      {open && (
        <div
          data-testid="alerts-popover-panel"
          className="absolute right-0 top-full mt-1.5 w-[310px] rounded-xl border border-white/[0.12] bg-[#18181B] shadow-2xl shadow-black/80 z-[95] overflow-hidden text-[11px] text-[#FAFAFA]"
        >
          <div className="px-2 py-1.5 border-b border-white/[0.07] flex items-center justify-between">
            <div className="flex gap-1"><button type="button" onClick={() => setTab("alerts")} className={`px-2 py-1 rounded ${tab === "alerts" ? "bg-white/[0.08]" : "text-[#A1A1AA]"}`}>Алерты</button><button type="button" onClick={() => setTab("notifications")} className={`px-2 py-1 rounded ${tab === "notifications" ? "bg-white/[0.08]" : "text-[#A1A1AA]"}`}>События {unreadCount > 0 ? `(${unreadCount})` : ""}</button></div>
            {onOpenNotificationSettings && <button type="button" aria-label="Настройки уведомлений" onClick={onOpenNotificationSettings} className="p-1 text-[#A1A1AA] hover:text-[#FAFAFA]"><Settings className="h-3.5 w-3.5" /></button>}
          </div>
          {tab === "alerts" ? <>
          <form
            onSubmit={(e) => void handleSubmit(e)}
            className="p-2.5 border-b border-white/[0.07] flex items-center gap-1.5"
          >
            <Select
              uiSize="sm"
              value={ruleType}
              data-testid="alerts-popover-rule"
              onChange={(e) => setRuleType(e.target.value as AlertRuleType)}
              className="h-6 text-[10px] w-28"
            >
              <option value="price_above">Цена ≥</option>
              <option value="price_below">Цена ≤</option>
              <option value="change_pct_above">Изм. % ≥</option>
              <option value="iv_above">ATM IV ≥</option>
            </Select>
            <Input
              type="text"
              uiSize="sm"
              inputMode="decimal"
              value={threshold}
              data-testid="alerts-popover-threshold"
              onChange={(e) => setThreshold(e.target.value)}
              placeholder={
                ruleType === "iv_above"
                  ? "35"
                  : ruleType === "change_pct_above"
                    ? "2,5"
                    : lastPrice
                      ? formatPrice(lastPrice)
                      : "Порог"
              }
              className="h-6 flex-1 min-w-0 font-num text-[10.5px]"
            />
            <Button
              type="submit"
              variant="primary"
              size="xs"
              disabled={busy}
              data-testid="alerts-popover-create-btn"
              className="h-6 px-2"
            >
              <Plus className="h-3 w-3" strokeWidth={1.5} />
            </Button>
          </form>

          {error && (
            <div className="px-3 py-1 bg-red-500/10 text-[10px] text-red-300">{error}</div>
          )}

          <div className="max-h-[220px] overflow-y-auto divide-y divide-white/[0.05]">
            {alerts.length === 0 ? (
              <div className="p-4 text-center text-[10.5px] text-[#71717A]">
                Нет активных алертов
              </div>
            ) : (
              alerts.slice(0, 12).map((a) => (
                <div
                  key={a.id}
                  data-testid={`alerts-popover-row-${a.id}`}
                  className="px-3 py-1.5 flex items-center justify-between gap-2 hover:bg-white/[0.03]"
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5">
                      <span className="font-semibold text-[#FAFAFA]">{a.ticker}</span>
                      <span className="text-[#A1A1AA] text-[10px]">
                        {RULE_LABEL[a.rule_type]} {a.threshold ?? "—"}
                      </span>
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    <Badge variant={a.status === "TRIGGERED" ? "warning" : "positive"}>
                      {a.status === "TRIGGERED" ? "Сраб." : "Акт."}
                    </Badge>
                    <button
                      type="button"
                      aria-label={`Удалить алерт ${a.id}`}
                      onClick={() => void handleDelete(a.id)}
                      className="text-[#71717A] hover:text-[#EF4444] cursor-pointer"
                    >
                      <Trash2 className="h-3 w-3" strokeWidth={1.5} />
                    </button>
                  </div>
                </div>
              ))
            )}
          </div>
          </> : <div>
            <div className="p-2 flex gap-1.5 border-b border-white/[0.07]">
              <Select uiSize="sm" value={category} onChange={(e) => setCategory(e.target.value as NotificationCategory | "ALL")} className="h-6 flex-1 text-[10px]"><option value="ALL">Все категории</option>{["EXECUTION","STOPS","MARGIN","DRIFT_GUARD","MARKET_ALERT","SYSTEM"].map((x) => <option key={x}>{x}</option>)}</Select>
              <Select uiSize="sm" value={severity} onChange={(e) => setSeverity(e.target.value as NotificationSeverity | "ALL")} className="h-6 w-24 text-[10px]"><option value="ALL">Все</option><option>INFO</option><option>WARN</option><option>CRITICAL</option></Select>
              <button type="button" onClick={() => void handleReadAll()} disabled={!unreadCount} title="Прочитать всё" className="h-6 px-2 rounded hover:bg-white/[0.06] disabled:opacity-40"><Check className="h-3 w-3" /></button>
            </div>
            <div className="max-h-[300px] overflow-y-auto divide-y divide-white/[0.05]">
              {visibleNotifications.length === 0 ? <div className="p-4 text-center text-[#71717A]">Нет событий</div> : visibleNotifications.map((item) => <button type="button" key={item.id} onClick={() => !item.is_read && void handleRead(item.id)} className={`w-full text-left px-3 py-2 hover:bg-white/[0.03] ${item.is_read ? "opacity-65" : ""}`}><div className="flex items-center gap-1.5"><span className={`h-1.5 w-1.5 rounded-full ${item.is_read ? "bg-[#71717A]" : item.severity === "CRITICAL" ? "bg-[#EF4444]" : item.severity === "WARN" ? "bg-[#F59E0B]" : "bg-[#3B82F6]"}`} /><strong className="truncate">{item.title}</strong><span className="ml-auto text-[9px] text-[#71717A]">{item.category}</span></div><div className="mt-0.5 text-[10px] text-[#A1A1AA] line-clamp-2">{item.message}</div></button>)}
            </div>
          </div>}
        </div>
      )}
    </div>
  );
}
