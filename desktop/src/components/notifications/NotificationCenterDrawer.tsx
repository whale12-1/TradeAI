import { useEffect, useRef, useState } from "react";
import { Bell, BellOff, CheckCheck, ChevronDown, Settings2, X } from "lucide-react";
import type {
  InboxCategory,
  InboxPriority,
  NotificationInboxItem,
  NotificationInboxPreferences,
} from "../../lib/notificationsInboxApi";

const CATEGORY_TABS: Array<{ id: InboxCategory | "all"; label: string }> = [
  { id: "all", label: "Все" },
  { id: "execution", label: "Исполнение" },
  { id: "bots", label: "Боты" },
  { id: "alerts", label: "Алерты" },
  { id: "news", label: "Новости" },
  { id: "system", label: "Система" },
];

const MSK_FMT = new Intl.DateTimeFormat("ru-RU", {
  timeZone: "Europe/Moscow",
  day: "2-digit",
  month: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
});

function formatMsk(iso: string): string {
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return "—";
  return MSK_FMT.format(dt);
}

function priorityDotClass(priority: InboxPriority, isRead: boolean): string {
  if (isRead) return "bg-[var(--text-muted)] opacity-50";
  if (priority === "P0") return "bg-[#EF4444]";
  if (priority === "P1") return "bg-[#F59E0B]";
  return "bg-[var(--text-secondary)]";
}

function verificationLabel(status: string | null): { text: string; cls: string } | null {
  if (status === "OFFICIAL") {
    return {
      text: "ОФИЦИАЛЬНО",
      cls: "bg-[var(--color-up-tint)] text-[#86EFAC]",
    };
  }
  if (status === "CORROBORATED") {
    return {
      text: "ПОДТВЕРЖДЕНО",
      cls: "bg-[var(--color-accent-tint)] text-[#93C5FD]",
    };
  }
  return null;
}

export interface NotificationCenterDrawerProps {
  open: boolean;
  items: NotificationInboxItem[];
  unreadCount: number;
  unreadByCategory: Record<InboxCategory, number>;
  preferences: NotificationInboxPreferences | null;
  loading?: boolean;
  error?: string | null;
  categoryFilter: InboxCategory | "all";
  onlyMyTickers: boolean;
  onChangeCategory: (next: InboxCategory | "all") => void;
  onToggleOnlyMyTickers: () => void;
  onClose: () => void;
  onMarkAllRead: () => void;
  onSelectItem: (item: NotificationInboxItem) => void;
  onToggleDnd: () => void;
  onUpdateCategoryPref: (
    category: InboxCategory,
    patch: { in_app?: boolean; toast?: boolean; telegram?: boolean; min_priority?: InboxPriority },
  ) => void;
}

export function NotificationCenterDrawer({
  open,
  items,
  unreadCount,
  unreadByCategory,
  preferences,
  loading = false,
  error = null,
  categoryFilter,
  onlyMyTickers,
  onChangeCategory,
  onToggleOnlyMyTickers,
  onClose,
  onMarkAllRead,
  onSelectItem,
  onToggleDnd,
  onUpdateCategoryPref,
}: NotificationCenterDrawerProps) {
  const [prefsOpen, setPrefsOpen] = useState(false);
  const drawer = useRef<HTMLElement>(null);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.shiftKey && !event.altKey && !event.ctrlKey && !event.metaKey) {
        event.preventDefault();
        event.stopImmediatePropagation();
        onClose();
      }
    };
    const onPointerDown = (event: PointerEvent) => {
      if (drawer.current && event.composedPath().includes(drawer.current)) return;
      // The bell owns its toggle; outside pointer events still reach their target.
      if (event.target instanceof Element && event.target.closest('[data-testid="topbar-notifications-btn"]')) return;
      onClose();
    };
    window.addEventListener("keydown", onKeyDown, true);
    window.addEventListener("pointerdown", onPointerDown, true);
    return () => {
      window.removeEventListener("keydown", onKeyDown, true);
      window.removeEventListener("pointerdown", onPointerDown, true);
    };
  }, [open, onClose]);

  if (!open) return null;

  const dndEnabled = Boolean(preferences?.dnd_enabled);

  return (
    <div
      data-testid="notification-center-backdrop"
      className="pointer-events-none fixed inset-x-0 bottom-0 top-[72px] z-40 flex justify-end"
    >
      <aside
        ref={drawer}
        role="dialog"
        aria-label="Центр уведомлений"
        data-testid="notification-center-drawer"
        className="pointer-events-auto h-full w-[420px] max-w-[94vw] bg-[var(--bg-surface)] border-l border-[var(--border-strong)] shadow-2xl shadow-black/80 flex flex-col overflow-hidden text-[var(--text-primary)]"
      >
        {/* Header */}
        <div className="shrink-0 h-11 px-3 border-b border-[var(--border-subtle)] flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 min-w-0">
            <Bell className="h-4 w-4 text-[var(--color-accent)] shrink-0" strokeWidth={1.5} />
            <h2 className="text-[13px] font-semibold truncate">Центр уведомлений</h2>
            {unreadCount > 0 && (
              <span
                data-testid="notif-drawer-unread-count"
                className="px-1.5 py-px rounded-full bg-[var(--color-accent-tint)] text-[#93C5FD] text-[10px] font-num font-semibold"
              >
                {unreadCount}
              </span>
            )}
          </div>
          <div className="flex items-center gap-1 shrink-0">
            <button
              type="button"
              data-testid="notif-dnd-toggle"
              aria-pressed={dndEnabled}
              onClick={onToggleDnd}
              title={dndEnabled ? "Тихий режим включён (DND)" : "Включить тихий режим (DND)"}
              className={`h-7 px-2 rounded-md text-[10.5px] font-medium inline-flex items-center gap-1 cursor-pointer transition-colors ${
                dndEnabled
                  ? "bg-[var(--color-warn-tint)] text-[#FCD34D]"
                  : "hover:bg-white/[0.06] text-[var(--text-secondary)]"
              }`}
            >
              <BellOff className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
              <span>DND</span>
            </button>
            <button
              type="button"
              data-testid="notif-mark-all-read-btn"
              disabled={unreadCount === 0}
              onClick={onMarkAllRead}
              title="Отметить все уведомления прочитанными"
              className="h-7 px-2 rounded-md hover:bg-white/[0.06] text-[10.5px] font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)] inline-flex items-center gap-1 cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed"
            >
              <CheckCheck className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
              <span className="hidden sm:inline">Прочитать все</span>
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="Закрыть центр уведомлений"
              data-testid="notif-drawer-close-btn"
              className="h-7 w-7 rounded-md hover:bg-white/[0.06] flex items-center justify-center text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
            >
              <X className="h-4 w-4" strokeWidth={1.5} />
            </button>
          </div>
        </div>

        {/* Filter strip */}
        <div className="shrink-0 px-2.5 py-2 border-b border-[var(--border-subtle)] bg-[var(--bg-canvas)] space-y-1.5">
          <div className="flex items-center gap-1 overflow-x-auto no-scrollbar">
            {CATEGORY_TABS.map((tab) => {
              const active = categoryFilter === tab.id;
              const cnt =
                tab.id === "all" ? unreadCount : (unreadByCategory[tab.id] ?? 0);
              return (
                <button
                  key={tab.id}
                  type="button"
                  data-testid={`notif-filter-${tab.id}`}
                  onClick={() => onChangeCategory(tab.id)}
                  className={`h-6 px-2 rounded-md text-[10.5px] font-medium whitespace-nowrap cursor-pointer transition-colors shrink-0 inline-flex items-center gap-1 ${
                    active
                      ? "bg-[var(--bg-elevated)] text-[var(--text-primary)]"
                      : "text-[var(--text-secondary)] hover:bg-white/[0.05] hover:text-[var(--text-primary)]"
                  }`}
                >
                  <span>{tab.label}</span>
                  {cnt > 0 && (
                    <span className="text-[9.5px] font-num text-[var(--text-muted)]">{cnt}</span>
                  )}
                </button>
              );
            })}
          </div>
          <div className="flex items-center justify-between gap-2">
            <label className="inline-flex items-center gap-1.5 text-[10.5px] text-[var(--text-secondary)] cursor-pointer select-none">
              <input
                type="checkbox"
                data-testid="notif-my-tickers-toggle"
                checked={onlyMyTickers}
                onChange={onToggleOnlyMyTickers}
                className="accent-[#3B82F6]"
              />
              <span>Только мои тикеры</span>
            </label>
            <button
              type="button"
              data-testid="notif-prefs-toggle"
              aria-expanded={prefsOpen}
              onClick={() => setPrefsOpen((prev) => !prev)}
              className="h-6 px-2 rounded-md hover:bg-white/[0.06] text-[10.5px] text-[var(--text-secondary)] inline-flex items-center gap-1 cursor-pointer"
            >
              <Settings2 className="h-3 w-3" strokeWidth={1.5} />
              <span>Настройки каналов</span>
              <ChevronDown
                className={`h-3 w-3 transition-transform ${prefsOpen ? "rotate-180" : ""}`}
                strokeWidth={1.5}
              />
            </button>
          </div>
        </div>

        {/* Collapsible per-category channel preferences */}
        {prefsOpen && preferences && (
          <div
            data-testid="notif-prefs-panel"
            className="shrink-0 border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3 py-2 space-y-1.5 text-[10.5px]"
          >
            <div className="grid grid-cols-[1fr_auto_auto_auto_auto] gap-2 text-[9.5px] text-[var(--text-muted)] uppercase">
              <span>Категория</span>
              <span>In-App</span>
              <span>Toast</span>
              <span>TG</span>
              <span>Мин.</span>
            </div>
            {(["execution", "bots", "alerts", "news", "system"] as InboxCategory[]).map((cat) => {
              const p = preferences.categories[cat];
              const label = CATEGORY_TABS.find((t) => t.id === cat)?.label ?? cat;
              return (
                <div
                  key={cat}
                  className="grid grid-cols-[1fr_auto_auto_auto_auto] gap-2 items-center"
                >
                  <span className="text-[var(--text-primary)]">{label}</span>
                  <input
                    type="checkbox"
                    checked={p.in_app}
                    onChange={(e) => onUpdateCategoryPref(cat, { in_app: e.target.checked })}
                    className="accent-[#3B82F6]"
                  />
                  <input
                    type="checkbox"
                    checked={p.toast}
                    onChange={(e) => onUpdateCategoryPref(cat, { toast: e.target.checked })}
                    className="accent-[#3B82F6]"
                  />
                  <input
                    type="checkbox"
                    checked={p.telegram}
                    onChange={(e) => onUpdateCategoryPref(cat, { telegram: e.target.checked })}
                    className="accent-[#3B82F6]"
                  />
                  <select
                    value={p.min_priority}
                    onChange={(e) =>
                      onUpdateCategoryPref(cat, {
                        min_priority: e.target.value as InboxPriority,
                      })
                    }
                    className="h-5 px-1 rounded bg-[var(--bg-surface)] border border-[var(--border-subtle)] text-[10px] text-[var(--text-primary)]"
                  >
                    <option value="P0">P0</option>
                    <option value="P1">P1</option>
                    <option value="P2">P2</option>
                  </select>
                </div>
              );
            })}
          </div>
        )}

        {error && (
          <div className="shrink-0 px-3 py-1.5 bg-[var(--color-down-tint)] text-[11px] text-[#FCA5A5]">
            {error}
          </div>
        )}

        {/* Items list */}
        <div className="flex-1 min-h-0 overflow-y-auto divide-y divide-[var(--border-subtle)]">
          {loading && items.length === 0 ? (
            <div className="py-10 text-center text-[11.5px] text-[var(--text-muted)]">
              Загрузка уведомлений…
            </div>
          ) : items.length === 0 ? (
            <div
              data-testid="notif-empty-state"
              className="py-10 text-center text-[11.5px] text-[var(--text-muted)]"
            >
              Нет уведомлений по выбранному фильтру
            </div>
          ) : (
            items.map((item) => {
              const verBadge = verificationLabel(item.verification_status);
              return (
                <button
                  key={item.notif_id}
                  type="button"
                  data-testid="notif-inbox-item"
                  onClick={() => onSelectItem(item)}
                  className={`w-full text-left px-3 py-2.5 hover:bg-[var(--bg-hover)] transition-colors cursor-pointer ${
                    item.is_read ? "opacity-65" : ""
                  }`}
                >
                  <div className="flex items-center gap-1.5 text-[10px]">
                    <span
                      className={`h-2 w-2 rounded-full shrink-0 ${priorityDotClass(item.priority, item.is_read)}`}
                    />
                    <span className="font-mono text-[var(--text-muted)] shrink-0">
                      {item.priority}
                    </span>
                    <span className="font-num text-[var(--text-muted)] shrink-0">
                      {formatMsk(item.ts_utc)}
                    </span>
                    {item.ticker && (
                      <span className="px-1.5 py-px rounded bg-white/[0.06] font-mono font-semibold text-[var(--text-primary)] shrink-0">
                        {item.ticker}
                      </span>
                    )}
                    {verBadge && (
                      <span
                        className={`px-1.5 py-px rounded text-[9px] font-medium shrink-0 ${verBadge.cls}`}
                      >
                        {verBadge.text}
                      </span>
                    )}
                    <span className="ml-auto text-[var(--text-muted)] truncate">
                      {item.source_label}
                    </span>
                  </div>
                  <div className="mt-1 text-[12px] font-medium text-[var(--text-primary)] leading-snug">
                    {item.title}
                  </div>
                  {item.body && (
                    <div className="mt-0.5 text-[11px] text-[var(--text-secondary)] line-clamp-2 leading-snug">
                      {item.body}
                    </div>
                  )}
                </button>
              );
            })
          )}
        </div>
      </aside>
    </div>
  );
}
