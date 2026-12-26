import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import {
  Bot,
  Landmark,
  Layers,
  LayoutDashboard,
  LineChart,
  Plus,
  SlidersHorizontal,
  Table2,
  X,
} from "lucide-react";
import type {
  ProfilePreset,
  TerminalPresetId,
  UserWorkspace,
  WorkspaceViewType,
} from "../types/api";

const TERMINAL_PRESET_OPTIONS: Array<{
  id: TerminalPresetId;
  label: string;
  title: string;
}> = [
  {
    id: "pure_terminal",
    label: "Чистый",
    title: "Чистый терминал уровня QUIK (без AI, ботов, ML и новостей)",
  },
  {
    id: "ai_pilot",
    label: "AI-пилот",
    title: "Трейдер + AI-пилот (Copilot, коуч, новости и умный скринер)",
  },
  {
    id: "full_algo",
    label: "Алго",
    title: "Алго + Расширения (все 10 модулей, боты, ML, SDK и Bar Replay)",
  },
];

export interface WorkspaceBarProps {
  workspaces: UserWorkspace[];
  activeWorkspaceId: string;
  enabledModules: string[] | null;
  activeProfileId: string | null;
  profiles: ProfilePreset[];
  onSelectWorkspace: (workspaceId: string) => void;
  onCreateWorkspace: (payload: {
    name: string;
    view_type: WorkspaceViewType;
  }) => Promise<void> | void;
  onDeleteWorkspace: (workspaceId: string) => Promise<void> | void;
  onOpenProfilesModal: () => void;
  activePresetId?: string | null;
  onApplyPreset?: (presetId: TerminalPresetId) => Promise<void> | void;
  presetBusy?: boolean;
  embedded?: boolean;
  hideProfileBadge?: boolean;
  hidePresetSwitcher?: boolean;
}

const VIEW_TYPE_MODULE_MAP: Record<string, string | null> = {
  trading: null,
  quik_table: "market_table",
  market_table: "market_table",
  bonds: "bonds_yield",
  analytics: "ml_xray",
  autopilot: null,
  options: null,
};

const VIEW_TYPE_OPTIONS: Array<{ value: WorkspaceViewType; label: string }> = [
  { value: "trading", label: "Торговый (график + стакан)" },
  { value: "quik_table", label: "Таблица торгов (QUIK)" },
  { value: "bonds", label: "Облигации (ОФЗ / ВДО)" },
  { value: "analytics", label: "Анализ и ML (X-Ray)" },
  { value: "autopilot", label: "Автопилот (фоновые боты)" },
  { value: "options", label: "Опционы (ROPD / Black-76)" },
];

function renderViewIcon(viewType: WorkspaceViewType, active: boolean) {
  const cls = `h-3.5 w-3.5 shrink-0 ${active ? "text-[var(--text-primary)]" : "text-[var(--text-muted)]"}`;
  if (viewType === "quik_table" || viewType === "market_table") {
    return <Table2 className={cls} strokeWidth={1.5} />;
  }
  if (viewType === "bonds") return <Landmark className={cls} strokeWidth={1.5} />;
  if (viewType === "analytics") return <LineChart className={cls} strokeWidth={1.5} />;
  if (viewType === "autopilot") return <Bot className={cls} strokeWidth={1.5} />;
  if (viewType === "options") return <Layers className={cls} strokeWidth={1.5} />;
  return <LayoutDashboard className={cls} strokeWidth={1.5} />;
}

function isWorkspaceModuleEnabled(
  workspace: UserWorkspace,
  enabledModules: string[] | null,
): boolean {
  if (!workspace.is_default || enabledModules === null) {
    return true;
  }
  const required = VIEW_TYPE_MODULE_MAP[workspace.view_type] ?? null;
  return required === null || enabledModules.includes(required);
}

export function WorkspaceBar({
  workspaces,
  activeWorkspaceId,
  enabledModules,
  activeProfileId,
  profiles,
  onSelectWorkspace,
  onCreateWorkspace,
  onDeleteWorkspace,
  onOpenProfilesModal,
  activePresetId = null,
  onApplyPreset,
  presetBusy = false,
  embedded = false,
  hideProfileBadge = false,
  hidePresetSwitcher = false,
}: WorkspaceBarProps) {
  const [popoverOpen, setPopoverOpen] = useState(false);
  const [newName, setNewName] = useState("");
  const [newViewType, setNewViewType] = useState<WorkspaceViewType>("trading");
  const [createBusy, setCreateBusy] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);

  const visibleWorkspaces = useMemo(() => {
    const sorted = [...workspaces].sort((a, b) => a.sort_order - b.sort_order);
    return sorted.filter((ws) => isWorkspaceModuleEnabled(ws, enabledModules));
  }, [workspaces, enabledModules]);

  const activeProfile = useMemo(
    () => profiles.find((p) => p.id === activeProfileId) ?? null,
    [profiles, activeProfileId],
  );

  const profileLabel = activeProfile?.name_ru ?? "Пользовательский";

  useEffect(() => {
    if (!popoverOpen) return;
    requestAnimationFrame(() => inputRef.current?.focus());

    const handleOutsideClick = (event: MouseEvent) => {
      if (popoverRef.current && !popoverRef.current.contains(event.target as Node)) {
        setPopoverOpen(false);
      }
    };
    const handleEsc = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setPopoverOpen(false);
      }
    };
    document.addEventListener("mousedown", handleOutsideClick);
    document.addEventListener("keydown", handleEsc);
    return () => {
      document.removeEventListener("mousedown", handleOutsideClick);
      document.removeEventListener("keydown", handleEsc);
    };
  }, [popoverOpen]);

  const handleSubmitCreate = async (e: FormEvent) => {
    e.preventDefault();
    const trimmed = newName.trim();
    if (!trimmed) {
      setCreateError("Введите название стола");
      return;
    }
    setCreateBusy(true);
    setCreateError(null);
    try {
      await onCreateWorkspace({ name: trimmed, view_type: newViewType });
      setNewName("");
      setNewViewType("trading");
      setPopoverOpen(false);
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : "Не удалось создать стол");
    } finally {
      setCreateBusy(false);
    }
  };

  const compactLabel = (ws: UserWorkspace): string => {
    if (ws.name === "Таблица торгов") return "Таблица";
    if (ws.name === "Анализ и ML") return "Анализ";
    if (ws.name.startsWith("Облигации")) return "Облигации";
    return ws.name;
  };

  if (embedded) {
    return (
      <div
        className="flex items-center gap-0.5 min-w-0 flex-1 select-none relative z-20"
        data-testid="workspace-bar"
      >
        <nav className="flex items-center gap-0.5 min-w-0 overflow-x-auto no-scrollbar" aria-label="Рабочие столы">
          {visibleWorkspaces.map((ws) => {
            const isActive = ws.id === activeWorkspaceId;
            const shortName = compactLabel(ws);
            const hasShort = shortName !== ws.name;
            return (
              <div
                key={ws.id}
                className="group relative flex items-center shrink-0 h-10"
              >
                <button
                  type="button"
                  onClick={() => onSelectWorkspace(ws.id)}
                  data-testid={`workspace-tab-${ws.id}`}
                  aria-current={isActive ? "page" : undefined}
                  title={ws.description || ws.name}
                  className={`h-7 px-2 rounded-md flex items-center gap-1 text-[11.5px] font-medium whitespace-nowrap cursor-pointer transition-colors ${
                    isActive
                      ? "bg-[var(--bg-elevated)] text-[var(--text-primary)]"
                      : "text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-white/[0.05]"
                  } ${!ws.is_default ? "pr-5" : ""}`}
                >
                  {hasShort ? (
                    <>
                      <span className="hidden 2xl:inline">{ws.name}</span>
                      <span className="2xl:hidden">{shortName}</span>
                    </>
                  ) : (
                    <span>{ws.name}</span>
                  )}
                </button>
                {isActive && (
                  <span className="pointer-events-none absolute bottom-0 left-2 right-2 h-[2px] bg-[var(--color-accent)]" />
                )}
                {!ws.is_default && (
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      void onDeleteWorkspace(ws.id);
                    }}
                    data-testid={`workspace-delete-${ws.id}`}
                    aria-label={`Удалить стол ${ws.name}`}
                    title="Удалить стол"
                    className="absolute right-0.5 top-1/2 -translate-y-1/2 h-4 w-4 rounded flex items-center justify-center text-[var(--text-muted)] hover:text-[#FCA5A5] hover:bg-[var(--color-down-tint)] cursor-pointer"
                  >
                    <X className="h-2.5 w-2.5" strokeWidth={1.5} />
                  </button>
                )}
              </div>
            );
          })}
        </nav>

        <div className="relative shrink-0" ref={popoverRef}>
          <button
            type="button"
            onClick={() => {
              setCreateError(null);
              setPopoverOpen((v) => !v);
            }}
            data-testid="workspace-add-btn"
            aria-label="Создать рабочий стол"
            title="Создать пользовательский рабочий стол"
            className={`h-7 w-7 rounded-md flex items-center justify-center cursor-pointer transition-colors ${
              popoverOpen
                ? "bg-[var(--bg-elevated)] text-[var(--text-primary)]"
                : "text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-white/[0.06]"
            }`}
          >
            <Plus className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
          </button>

          {popoverOpen && (
            <form
              onSubmit={(e) => void handleSubmitCreate(e)}
              data-testid="workspace-create-popover"
              className="absolute left-0 top-[calc(100%+6px)] z-50 w-[272px] rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-strong)] p-3.5 shadow-2xl shadow-black/75 space-y-2.5"
            >
              <div className="flex items-center justify-between">
                <span className="text-[12px] font-semibold text-[var(--text-primary)]">
                  Новый рабочий стол
                </span>
                <button
                  type="button"
                  onClick={() => setPopoverOpen(false)}
                  aria-label="Закрыть"
                  className="h-6 w-6 rounded-md hover:bg-white/[0.06] flex items-center justify-center text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
                >
                  <X className="h-3.5 w-3.5" strokeWidth={1.5} />
                </button>
              </div>

              <div className="space-y-1">
                <label
                  htmlFor="workspace-name-input"
                  className="block text-[10px] uppercase tracking-wider text-[var(--text-secondary)]"
                >
                  Название
                </label>
                <input
                  ref={inputRef}
                  id="workspace-name-input"
                  type="text"
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                  placeholder="Например: Скальпинг FORTS"
                  data-testid="workspace-name-input"
                  className="w-full h-8 px-2.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[11.5px] text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--border-strong)]"
                />
              </div>

              <div className="space-y-1">
                <label
                  htmlFor="workspace-viewtype-select"
                  className="block text-[10px] uppercase tracking-wider text-[var(--text-secondary)]"
                >
                  Режим
                </label>
                <select
                  id="workspace-viewtype-select"
                  value={newViewType}
                  onChange={(e) => setNewViewType(e.target.value as WorkspaceViewType)}
                  data-testid="workspace-viewtype-select"
                  className="w-full h-8 px-2.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[11.5px] text-[var(--text-primary)] focus:border-[var(--border-strong)]"
                >
                  {VIEW_TYPE_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>

              {createError && (
                <div className="text-[10.5px] text-[#FCA5A5]">{createError}</div>
              )}

              <div className="flex items-center justify-end gap-1.5 pt-1">
                <button
                  type="button"
                  onClick={() => setPopoverOpen(false)}
                  className="h-7 px-3 rounded-md hover:bg-white/[0.06] text-[11px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
                >
                  Отмена
                </button>
                <button
                  type="submit"
                  disabled={createBusy}
                  data-testid="workspace-create-submit"
                  className="h-7 px-3 rounded-md bg-[#FAFAFA] hover:bg-white/90 text-[11px] font-semibold text-[#09090B] cursor-pointer disabled:opacity-50"
                >
                  {createBusy ? "Создание…" : "Создать"}
                </button>
              </div>
            </form>
          )}
        </div>

        {!hideProfileBadge && (
          <button
            type="button"
            onClick={onOpenProfilesModal}
            data-testid="workspace-profile-badge"
            title="Открыть управление профилями и модулями"
            className="h-7 px-2 rounded-md hover:bg-white/[0.06] text-[11px] font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)] flex items-center gap-1.5 shrink-0 whitespace-nowrap cursor-pointer"
          >
            <SlidersHorizontal className="h-3 w-3 shrink-0" strokeWidth={1.5} />
            <span>Профиль: {profileLabel}</span>
          </button>
        )}

        {!hidePresetSwitcher && onApplyPreset && (
          <div
            data-testid="terminal-preset-switcher"
            role="group"
            aria-label="Режим терминала"
            className="inline-flex items-center rounded-md bg-white/[0.04] p-0.5 gap-0.5 shrink-0"
          >
            {TERMINAL_PRESET_OPTIONS.map((opt) => {
              const isSelected = activePresetId === opt.id;
              return (
                <button
                  key={opt.id}
                  type="button"
                  disabled={presetBusy}
                  aria-pressed={isSelected}
                  data-testid={`preset-btn-${opt.id}`}
                  title={opt.title}
                  onClick={() => void onApplyPreset(opt.id)}
                  className={`h-6 px-1.5 rounded text-[10.5px] font-medium whitespace-nowrap cursor-pointer transition-colors disabled:opacity-50 ${
                    isSelected
                      ? "bg-[var(--bg-elevated)] text-[var(--text-primary)]"
                      : "text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-white/[0.05]"
                  }`}
                >
                  {opt.label}
                </button>
              );
            })}
          </div>
        )}
      </div>
    );
  }

  return (
    <div
      className="h-8 shrink-0 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 flex items-center gap-1.5 select-none relative z-20"
      data-testid="workspace-bar"
    >
      {/* Tabs */}
      <nav
        className="flex items-center gap-0.5 min-w-0 overflow-x-auto no-scrollbar"
        aria-label="Рабочие столы"
      >
        {visibleWorkspaces.map((ws) => {
          const isActive = ws.id === activeWorkspaceId;
          return (
            <div
              key={ws.id}
              className={`group relative h-8 flex items-center shrink-0 transition-colors ${
                isActive
                  ? "text-[var(--text-primary)]"
                  : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
              }`}
            >
              <button
                type="button"
                onClick={() => onSelectWorkspace(ws.id)}
                data-testid={`workspace-tab-${ws.id}`}
                aria-current={isActive ? "page" : undefined}
                title={ws.description || ws.name}
                className={`h-full px-2.5 flex items-center gap-1.5 text-[11.5px] font-medium whitespace-nowrap cursor-pointer ${
                  isActive ? "bg-[var(--bg-elevated)]" : "hover:bg-white/[0.04]"
                } ${!ws.is_default ? "pr-6" : ""}`}
              >
                {renderViewIcon(ws.view_type, isActive)}
                <span>{ws.name}</span>
              </button>
              {isActive && (
                <span className="pointer-events-none absolute bottom-0 left-0 right-0 h-[2px] bg-[var(--color-accent)]" />
              )}
              {!ws.is_default && (
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    void onDeleteWorkspace(ws.id);
                  }}
                  data-testid={`workspace-delete-${ws.id}`}
                  aria-label={`Удалить стол ${ws.name}`}
                  title="Удалить стол"
                  className="absolute right-1 top-1/2 -translate-y-1/2 h-4 w-4 rounded flex items-center justify-center text-[var(--text-muted)] hover:text-[#FCA5A5] hover:bg-[var(--color-down-tint)] cursor-pointer"
                >
                  <X className="h-2.5 w-2.5" strokeWidth={1.5} />
                </button>
              )}
            </div>
          );
        })}
      </nav>

      {/* Add custom workspace */}
      <div className="relative shrink-0" ref={popoverRef}>
        <button
          type="button"
          onClick={() => {
            setCreateError(null);
            setPopoverOpen((v) => !v);
          }}
          data-testid="workspace-add-btn"
          title="Создать пользовательский рабочий стол"
          className={`h-6 px-2 rounded-md border border-transparent text-[11px] font-medium flex items-center gap-1 whitespace-nowrap cursor-pointer ${
            popoverOpen
              ? "bg-[var(--bg-elevated)] text-[var(--text-primary)]"
              : "text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-white/[0.06]"
          }`}
        >
          <Plus className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
          <span>Стол</span>
        </button>

        {popoverOpen && (
          <form
            onSubmit={(e) => void handleSubmitCreate(e)}
            data-testid="workspace-create-popover"
            className="absolute left-0 top-[calc(100%+6px)] z-50 w-[268px] rounded-lg border border-[var(--border-strong)] bg-[var(--bg-elevated)] p-3 shadow-2xl shadow-black/75 space-y-2.5"
          >
            <div className="flex items-center justify-between">
              <span className="text-[11.5px] font-semibold text-[var(--text-primary)]">
                Новый рабочий стол
              </span>
              <button
                type="button"
                onClick={() => setPopoverOpen(false)}
                aria-label="Закрыть"
                className="text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
              >
                <X className="h-3.5 w-3.5" strokeWidth={1.5} />
              </button>
            </div>

            <div className="space-y-1">
              <label
                htmlFor="workspace-name-input"
                className="block text-[10px] uppercase tracking-wider text-[var(--text-secondary)]"
              >
                Название
              </label>
              <input
                ref={inputRef}
                id="workspace-name-input"
                type="text"
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                placeholder="Например: Скальпинг FORTS"
                data-testid="workspace-name-input"
                className="w-full h-7 px-2 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[11.5px] text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--border-strong)]"
              />
            </div>

            <div className="space-y-1">
              <label
                htmlFor="workspace-viewtype-select"
                className="block text-[10px] uppercase tracking-wider text-[var(--text-secondary)]"
              >
                Режим
              </label>
              <select
                id="workspace-viewtype-select"
                value={newViewType}
                onChange={(e) => setNewViewType(e.target.value as WorkspaceViewType)}
                data-testid="workspace-viewtype-select"
                className="w-full h-7 px-2 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[11.5px] text-[var(--text-primary)] focus:border-[var(--border-strong)]"
              >
                {VIEW_TYPE_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>

            {createError && (
              <div className="text-[10.5px] text-[#FCA5A5]">{createError}</div>
            )}

            <div className="flex items-center justify-end gap-1.5 pt-0.5">
              <button
                type="button"
                onClick={() => setPopoverOpen(false)}
                className="h-6 px-2.5 rounded-md hover:bg-white/[0.06] text-[11px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
              >
                Отмена
              </button>
              <button
                type="submit"
                disabled={createBusy}
                data-testid="workspace-create-submit"
                className="h-6 px-2.5 rounded-md bg-[#FAFAFA] hover:bg-white/90 text-[11px] font-medium text-[#09090B] cursor-pointer disabled:opacity-50"
              >
                {createBusy ? "Создание…" : "Создать"}
              </button>
            </div>
          </form>
        )}
      </div>

      {/* Right side: Compact Preset Switcher + Active profile pill */}
      {!hidePresetSwitcher && onApplyPreset && (
        <div
          data-testid="terminal-preset-switcher"
          role="group"
          aria-label="Режим терминала"
          className="ml-auto inline-flex items-center rounded-md bg-white/[0.04] p-0.5 gap-0.5 shrink-0"
        >
          {TERMINAL_PRESET_OPTIONS.map((opt) => {
            const isSelected = activePresetId === opt.id;
            return (
              <button
                key={opt.id}
                type="button"
                disabled={presetBusy}
                aria-pressed={isSelected}
                data-testid={`preset-btn-${opt.id}`}
                title={opt.title}
                onClick={() => void onApplyPreset(opt.id)}
                className={`h-[18px] px-1.5 rounded text-[10.5px] font-medium whitespace-nowrap cursor-pointer transition-colors disabled:opacity-50 ${
                  isSelected
                    ? "bg-[var(--bg-elevated)] text-[var(--text-primary)]"
                    : "text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-white/[0.05]"
                }`}
              >
                {opt.label}
              </button>
            );
          })}
        </div>
      )}

      {!hideProfileBadge && (
        <button
          type="button"
          onClick={onOpenProfilesModal}
          data-testid="workspace-profile-badge"
          title="Открыть управление профилями и модулями"
          className={`${!hidePresetSwitcher && onApplyPreset ? "" : "ml-auto "}h-6 px-2 rounded-md hover:bg-white/[0.06] text-[10.5px] font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)] flex items-center gap-1.5 shrink-0 whitespace-nowrap cursor-pointer`}
        >
          <SlidersHorizontal className="h-3 w-3 shrink-0" strokeWidth={1.5} />
          <span>Профиль: {profileLabel}</span>
        </button>
      )}
    </div>
  );
}
