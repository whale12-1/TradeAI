import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  Activity,
  Bell,
  Blocks,
  Download,
  ExternalLink,
  Flame,
  Minus,
  PanelLeftClose,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
  Search,
  Settings,
  ShieldAlert,
  ShieldCheck,
  SlidersHorizontal,
  Square,
  X,
} from "lucide-react";
import { IconButton } from "./ui";
import {
  decimalSign,
  formatPercent,
  formatRub,
  formatSignedRub,
} from "../lib/format";
import { readUiDensity, toggleUiDensity, type UiDensity } from "../lib/density";
import {
  closeWindow,
  isDesktopWindow,
  isWindowMaximized,
  minimizeWindow,
  toggleMaximizeWindow,
} from "../lib/windowControls";
import type {
  PortfolioSummary,
  SessionGuardStatus,
  TerminalPresetId,
  UserWorkspace,
  WorkspaceViewType,
} from "../types/api";
import { WorkspaceBar } from "./WorkspaceBar";
import type { DetachKind } from "../lib/tearoff";

export interface TopBarProps {
  portfolio: PortfolioSummary | null;
  liveSummary: {
    total_equity_rub: string;
    daily_pnl_rub: string;
    daily_pnl_pct: string;
  } | null;
  tradingHalted: boolean;
  killSwitchBusy: boolean;
  leftSidebarOpen?: boolean;
  onToggleLeftSidebar?: () => void;
  copilotOpen: boolean;
  onToggleKillSwitch: () => void;
  onOpenCopilot?: () => void;
  onToggleCopilot?: () => void;
  sessionStatus?: SessionGuardStatus | null;
  onResetCooldown?: (reason: string) => Promise<void>;
  onOpenCommandPalette?: () => void;
  onDetachWindow?: (kind: DetachKind) => void;
  workspaces?: UserWorkspace[];
  activeWorkspaceId?: string;
  enabledModules?: string[] | null;
  onSelectWorkspace?: (workspaceId: string) => void;
  onCreateWorkspace?: (payload: {
    name: string;
    view_type: WorkspaceViewType;
  }) => Promise<void> | void;
  onDeleteWorkspace?: (workspaceId: string) => Promise<void> | void;
  /** Kept optional for backwards-compatible callers; preset switcher removed in Stage 30C. */
  activePresetId?: string | null;
  onApplyPreset?: (presetId: TerminalPresetId) => Promise<void> | void;
  presetBusy?: boolean;
  copilotAllowed?: boolean;
  showWindowControls?: boolean;
  alertsSlot?: React.ReactNode;
  dailyBriefSlot?: React.ReactNode;
  onOpenAccountMargin?: () => void;
  marginStatus?: "CAUTION" | "MARGIN_CALL" | null;
  unreadNotificationsCount?: number;
  hasP0Unread?: boolean;
  onOpenNotifications?: () => void;
  onOpenSettings?: () => void;
  onOpenExtensionsHub?: () => void;
  onOpenConfigTransfer?: () => void;
}

function formatCountdown(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(totalSeconds));
  const mm = String(Math.floor(safe / 60)).padStart(2, "0");
  const ss = String(safe % 60).padStart(2, "0");
  return `${mm}:${ss}`;
}

export function TopBar({
  portfolio,
  liveSummary,
  tradingHalted,
  killSwitchBusy,
  leftSidebarOpen = true,
  onToggleLeftSidebar,
  copilotOpen,
  onToggleKillSwitch,
  onOpenCopilot,
  onToggleCopilot,
  sessionStatus = null,
  onResetCooldown,
  onOpenCommandPalette,
  onDetachWindow,
  workspaces,
  activeWorkspaceId,
  enabledModules = null,
  onSelectWorkspace,
  onCreateWorkspace,
  onDeleteWorkspace,
  copilotAllowed = true,
  showWindowControls,
  alertsSlot,
  onOpenAccountMargin,
  marginStatus = null,
  unreadNotificationsCount = 0,
  hasP0Unread = false,
  onOpenNotifications,
  onOpenSettings,
  onOpenExtensionsHub,
  onOpenConfigTransfer,
}: TopBarProps) {
  const [cooldownModalOpen, setCooldownModalOpen] = useState(false);
  const [cooldownReason, setCooldownReason] = useState("");
  const [cooldownBusy, setCooldownBusy] = useState(false);
  const [cooldownError, setCooldownError] = useState<string | null>(null);
  const [utilityOpen, setUtilityOpen] = useState(false);
  const [density, setDensity] = useState<UiDensity>(() => readUiDensity());
  const [remainingSec, setRemainingSec] = useState(
    sessionStatus?.cooldown_remaining_seconds ?? 0,
  );
  const [maximized, setMaximized] = useState(false);

  const renderWindowControls = showWindowControls ?? isDesktopWindow();
  const antitiltEnabled = sessionStatus?.antitilt_enabled !== false;
  const cooldownActive = Boolean(sessionStatus?.cooldown_active) && antitiltEnabled;
  const mountedRef = useRef(true);
  const utilityRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (!utilityOpen) return;
    const onMouseDown = (event: MouseEvent) => {
      if (utilityRef.current && !utilityRef.current.contains(event.target as Node)) {
        setUtilityOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        setUtilityOpen(false);
      }
    };
    document.addEventListener("mousedown", onMouseDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onMouseDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [utilityOpen]);

  useEffect(() => {
    if (!cooldownModalOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        setCooldownModalOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [cooldownModalOpen]);

  useEffect(() => {
    if (!renderWindowControls) return;
    let cancelled = false;
    void isWindowMaximized().then((value) => {
      if (!cancelled) {
        setMaximized(value);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [renderWindowControls]);

  useEffect(() => {
    setRemainingSec(sessionStatus?.cooldown_remaining_seconds ?? 0);
  }, [sessionStatus?.cooldown_remaining_seconds, sessionStatus?.cooldown_until_utc]);

  useEffect(() => {
    if (!cooldownActive) return;
    const timer = window.setInterval(() => {
      setRemainingSec((prev) => (prev > 0 ? prev - 1 : 0));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [cooldownActive]);

  const equity = liveSummary?.total_equity_rub ?? portfolio?.total_equity_rub ?? null;
  const dailyPnl = liveSummary?.daily_pnl_rub ?? portfolio?.daily_pnl_rub ?? null;
  const dailyPct = liveSummary?.daily_pnl_pct ?? portfolio?.daily_pnl_pct ?? null;
  const pnlSign = decimalSign(dailyPnl);

  const pnlColor =
    pnlSign === 1
      ? "text-[#22C55E]"
      : pnlSign === -1
        ? "text-[#EF4444]"
        : "text-[var(--text-secondary)]";

  const trimmedReason = cooldownReason.trim();
  const canResetCooldown = Boolean(onResetCooldown && trimmedReason.length >= 3 && !cooldownBusy);

  const hasEmbeddedWorkspaces = Boolean(
    workspaces &&
      workspaces.length > 0 &&
      activeWorkspaceId &&
      onSelectWorkspace &&
      onCreateWorkspace &&
      onDeleteWorkspace,
  );

  const handleSubmitCooldownReset = async (e: FormEvent) => {
    e.preventDefault();
    if (!onResetCooldown || trimmedReason.length < 3) {
      setCooldownError("Укажите причину сброса (минимум 3 символа).");
      return;
    }
    setCooldownBusy(true);
    setCooldownError(null);
    try {
      await onResetCooldown(trimmedReason);
      if (!mountedRef.current) return;
      setCooldownReason("");
      setCooldownModalOpen(false);
    } catch (err) {
      if (mountedRef.current) {
        setCooldownError(err instanceof Error ? err.message : "Не удалось сбросить охлаждение");
      }
    } finally {
      if (mountedRef.current) setCooldownBusy(false);
    }
  };

  const handleToggleMaximize = () => {
    void toggleMaximizeWindow().then(async (ok) => {
      if (!mountedRef.current) return;
      if (ok) {
        const next = await isWindowMaximized();
        if (mountedRef.current) setMaximized(next);
      } else {
        setMaximized((prev) => !prev);
      }
    });
  };

  const showUtilityMenu = Boolean(
    onOpenSettings ||
      onOpenExtensionsHub ||
      onDetachWindow ||
      onOpenConfigTransfer ||
      (copilotAllowed && (onToggleCopilot || onOpenCopilot)),
  );

  return (
    <>
      <header
        data-tauri-drag-region
        className={`h-10 shrink-0 bg-[var(--bg-surface)] border-b border-[var(--border-subtle)] pl-2 flex items-center gap-2 select-none relative z-30 min-w-0 overflow-visible ${
          renderWindowControls ? "pr-0" : "pr-2"
        }`}
      >
        {/* Left cluster: Brand + Sidebar Toggle + Workspace Tabs */}
        <div className="flex items-center gap-1 min-w-0 flex-1 overflow-hidden">
          {onToggleLeftSidebar && (
            <IconButton
              size="sm"
              onClick={onToggleLeftSidebar}
              aria-label={leftSidebarOpen ? "Свернуть левую панель" : "Развернуть левую панель"}
              aria-pressed={leftSidebarOpen}
              title={leftSidebarOpen ? "Свернуть Watchlist" : "Показать Watchlist"}
              data-testid="toggle-left-sidebar-btn"
              className="shrink-0"
            >
              {leftSidebarOpen ? (
                <PanelLeftClose className="h-3.5 w-3.5" strokeWidth={1.5} />
              ) : (
                <PanelLeftOpen className="h-3.5 w-3.5" strokeWidth={1.5} />
              )}
            </IconButton>
          )}
          <div className="flex items-center gap-1.5 shrink-0 pointer-events-none mr-0.5">
            <div className="h-6 w-6 rounded-md bg-[var(--bg-elevated)] flex items-center justify-center text-[var(--text-primary)]">
              <Activity className="h-3.5 w-3.5" strokeWidth={1.5} />
            </div>
            <span className="text-[12.5px] font-semibold tracking-tight text-[var(--text-primary)] whitespace-nowrap hidden min-[1560px]:inline">
              TradeCursor
            </span>
          </div>

          {hasEmbeddedWorkspaces && (
            <WorkspaceBar
              embedded
              hideProfileBadge
              hidePresetSwitcher
              workspaces={workspaces!}
              activeWorkspaceId={activeWorkspaceId!}
              enabledModules={enabledModules}
              activeProfileId={null}
              profiles={[]}
              onSelectWorkspace={onSelectWorkspace!}
              onCreateWorkspace={onCreateWorkspace!}
              onDeleteWorkspace={onDeleteWorkspace!}
              onOpenProfilesModal={() => undefined}
            />
          )}
        </div>

        {/* Right cluster: Search, Equity, Cooldown, Bell, Kill Switch, Utility ⚙, Window Controls */}
        <div className="flex items-center gap-1.5 shrink-0">
          <button
            type="button"
            onClick={onOpenCommandPalette}
            data-testid="open-command-palette"
            title="Палитра команд и поиск MOEX (Ctrl+P)"
            aria-label="Открыть палитру команд"
            className="h-7 px-2 min-[1440px]:w-[188px] shrink-0 rounded-md bg-[var(--bg-elevated)] hover:bg-[var(--bg-hover)] border border-[var(--border-subtle)] hover:border-[var(--border-strong)] flex items-center gap-1.5 text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer transition-colors whitespace-nowrap"
          >
            <Search className="h-3.5 w-3.5 text-[var(--text-muted)] shrink-0" strokeWidth={1.5} />
            <span className="text-[11.5px] truncate text-left flex-1 hidden min-[1440px]:inline">
              Поиск MOEX…
            </span>
            <kbd className="px-1 py-px rounded bg-white/[0.06] text-[9.5px] font-mono text-[var(--text-muted)] shrink-0 whitespace-nowrap">
              Ctrl+P
            </kbd>
          </button>

          <button
            type="button"
            onClick={onOpenAccountMargin}
            disabled={!onOpenAccountMargin}
            data-testid="topbar-account-margin"
            title={`Счета и маржа · ${formatRub(equity)} · ${formatSignedRub(dailyPnl)}${dailyPct !== null ? ` (${formatPercent(dailyPct, true)})` : ""}`}
            className="h-7 px-1.5 rounded-md hover:bg-white/[0.05] flex items-center gap-1.5 shrink-0 whitespace-nowrap cursor-pointer disabled:cursor-default"
          >
            {marginStatus && (
              <span
                data-testid="topbar-margin-alert"
                className={`h-1.5 w-1.5 rounded-full shrink-0 ${marginStatus === "MARGIN_CALL" ? "bg-[#EF4444] animate-pulse" : "bg-[#F59E0B]"}`}
              />
            )}
            <span
              className="text-[12px] font-semibold font-num text-[var(--text-primary)]"
              data-testid="topbar-equity"
            >
              {formatRub(equity)}
            </span>
            <span
              className={`text-[11px] font-medium font-num hidden min-[1400px]:inline ${pnlColor}`}
              data-testid="topbar-daily-pnl"
            >
              {formatSignedRub(dailyPnl)}
              {dailyPct !== null ? ` (${formatPercent(dailyPct, true)})` : ""}
            </span>
          </button>

          {cooldownActive && (
            <button
              type="button"
              onClick={() => {
                setCooldownError(null);
                setCooldownModalOpen(true);
              }}
              data-testid="cooldown-badge"
              title="Анти-тильт охлаждение активно — нажмите для деталей или сброса"
              className="h-7 px-2 rounded-md bg-[var(--color-down-tint)] hover:bg-[#EF4444]/20 text-[#FCA5A5] text-[11px] font-num font-semibold inline-flex items-center gap-1 whitespace-nowrap cursor-pointer shrink-0 animate-pulse"
            >
              <Flame className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
              <span>Охлаждение {formatCountdown(remainingSec)}</span>
            </button>
          )}

          {onOpenNotifications ? (
            <button
              type="button"
              onClick={onOpenNotifications}
              data-testid="topbar-notifications-btn"
              aria-label="Центр уведомлений"
              title="Центр уведомлений (Ctrl+Shift+N)"
              className="relative h-7 w-7 rounded-md hover:bg-white/[0.06] flex items-center justify-center text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer shrink-0 transition-colors"
            >
              <Bell className="h-3.5 w-3.5" strokeWidth={1.5} />
              {unreadNotificationsCount > 0 && (
                <span
                  data-testid="topbar-notifications-badge"
                  className={`absolute -top-0.5 -right-0.5 min-w-[14px] h-[14px] px-1 rounded-full text-[9px] font-num font-semibold flex items-center justify-center text-white ${
                    hasP0Unread ? "bg-[#EF4444]" : "bg-[#3B82F6]"
                  }`}
                >
                  {unreadNotificationsCount > 99 ? "99+" : unreadNotificationsCount}
                </span>
              )}
            </button>
          ) : (
            alertsSlot
          )}

          {/* Restrained Kill Switch */}
          <button
            type="button"
            onClick={onToggleKillSwitch}
            disabled={killSwitchBusy}
            aria-pressed={tradingHalted}
            data-testid="kill-switch-btn"
            className={`h-7 px-2.5 rounded-md text-[11px] font-semibold inline-flex items-center gap-1.5 transition-colors cursor-pointer whitespace-nowrap shrink-0 disabled:opacity-60 ${
              tradingHalted
                ? "bg-red-600 text-white hover:bg-red-500"
                : "bg-[var(--bg-elevated)] hover:bg-[var(--bg-hover)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
            }`}
          >
            {tradingHalted ? (
              <>
                <ShieldAlert className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
                <span>Стоп · Kill Switch</span>
              </>
            ) : (
              <>
                <ShieldCheck
                  className="h-3.5 w-3.5 shrink-0 text-[var(--text-muted)]"
                  strokeWidth={1.5}
                />
                <span>Kill Switch</span>
              </>
            )}
          </button>

          {/* Consolidated Utility Menu (Settings / Extensions / Density / Pop-outs / Copilot / Config) */}
          {showUtilityMenu && (
            <div className="relative shrink-0" ref={utilityRef}>
              <button
                type="button"
                data-testid="topbar-utility-menu-btn"
                aria-label="Утилиты и настройки"
                aria-haspopup="menu"
                aria-expanded={utilityOpen}
                title="Настройки, расширения, вынос модулей и плотность"
                onClick={() => setUtilityOpen((prev) => !prev)}
                className="h-7 w-7 rounded-md hover:bg-white/[0.06] flex items-center justify-center text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer transition-colors"
              >
                <Settings className="h-3.5 w-3.5" strokeWidth={1.5} />
              </button>

              {utilityOpen && (
                <div
                  role="menu"
                  data-testid="topbar-utility-menu"
                  className="absolute right-0 top-full mt-1.5 w-[250px] rounded-lg border border-[var(--border-strong)] bg-[var(--bg-elevated)] shadow-2xl shadow-black/80 p-1 z-[90] text-[11.5px]"
                >
                  {onOpenSettings && (
                    <button
                      type="button"
                      role="menuitem"
                      data-testid="settings-open-btn"
                      onClick={() => {
                        setUtilityOpen(false);
                        onOpenSettings();
                      }}
                      className="w-full px-2.5 py-1.5 rounded-md hover:bg-white/[0.06] flex items-center gap-2 text-left text-[var(--text-primary)] cursor-pointer"
                    >
                      <Settings className="h-3.5 w-3.5 text-[var(--text-muted)]" strokeWidth={1.5} />
                      <span>Настройки уведомлений и хоткеев</span>
                    </button>
                  )}
                  {onOpenExtensionsHub && (
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => {
                        setUtilityOpen(false);
                        onOpenExtensionsHub();
                      }}
                      className="w-full px-2.5 py-1.5 rounded-md hover:bg-white/[0.06] flex items-center gap-2 text-left text-[var(--text-primary)] cursor-pointer"
                    >
                      <Blocks className="h-3.5 w-3.5 text-[var(--text-muted)]" strokeWidth={1.5} />
                      <span>Расширения и MCP</span>
                    </button>
                  )}
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setDensity(toggleUiDensity());
                      setUtilityOpen(false);
                    }}
                    className="w-full px-2.5 py-1.5 rounded-md hover:bg-white/[0.06] flex items-center justify-between gap-2 text-left text-[var(--text-primary)] cursor-pointer"
                  >
                    <span className="inline-flex items-center gap-2">
                      <SlidersHorizontal
                        className="h-3.5 w-3.5 text-[var(--text-muted)]"
                        strokeWidth={1.5}
                      />
                      <span>Плотность</span>
                    </span>
                    <span className="text-[10px] text-[var(--text-muted)]">
                      {density === "compact" ? "Компактная" : "Комфортная"}
                    </span>
                  </button>

                  {copilotAllowed && (onToggleCopilot || onOpenCopilot) && (
                    <button
                      type="button"
                      role="menuitem"
                      data-testid="utility-toggle-copilot-btn"
                      onClick={() => {
                        setUtilityOpen(false);
                        (onToggleCopilot ?? onOpenCopilot)?.();
                      }}
                      className="w-full px-2.5 py-1.5 rounded-md hover:bg-white/[0.06] flex items-center gap-2 text-left text-[var(--text-primary)] cursor-pointer"
                    >
                      {copilotOpen ? (
                        <PanelRightClose
                          className="h-3.5 w-3.5 text-[var(--text-muted)]"
                          strokeWidth={1.5}
                        />
                      ) : (
                        <PanelRightOpen
                          className="h-3.5 w-3.5 text-[var(--text-muted)]"
                          strokeWidth={1.5}
                        />
                      )}
                      <span>{copilotOpen ? "Скрыть AI Copilot" : "Показать AI Copilot"}</span>
                    </button>
                  )}

                  {onDetachWindow && (
                    <>
                      <div className="my-1 border-t border-[var(--border-subtle)]" />
                      <button
                        type="button"
                        role="menuitem"
                        onClick={() => {
                          setUtilityOpen(false);
                          onDetachWindow("chart");
                        }}
                        className="w-full px-2.5 py-1.5 rounded-md hover:bg-white/[0.06] flex items-center gap-2 text-left text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
                      >
                        <ExternalLink
                          className="h-3.5 w-3.5 text-[var(--text-muted)]"
                          strokeWidth={1.5}
                        />
                        <span>Вынести график в окно</span>
                      </button>
                      <button
                        type="button"
                        role="menuitem"
                        onClick={() => {
                          setUtilityOpen(false);
                          onDetachWindow("dom");
                        }}
                        className="w-full px-2.5 py-1.5 rounded-md hover:bg-white/[0.06] flex items-center gap-2 text-left text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
                      >
                        <ExternalLink
                          className="h-3.5 w-3.5 text-[var(--text-muted)]"
                          strokeWidth={1.5}
                        />
                        <span>Вынести DOM в окно</span>
                      </button>
                    </>
                  )}

                  {onOpenConfigTransfer && (
                    <>
                      <div className="my-1 border-t border-[var(--border-subtle)]" />
                      <button
                        type="button"
                        role="menuitem"
                        onClick={() => {
                          setUtilityOpen(false);
                          onOpenConfigTransfer();
                        }}
                        className="w-full px-2.5 py-1.5 rounded-md hover:bg-white/[0.06] flex items-center gap-2 text-left text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
                      >
                        <Download
                          className="h-3.5 w-3.5 text-[var(--text-muted)]"
                          strokeWidth={1.5}
                        />
                        <span>Экспорт / Импорт конфига</span>
                      </button>
                    </>
                  )}
                </div>
              )}
            </div>
          )}

          {/* Native Frameless Tauri Window Controls */}
          {renderWindowControls && (
            <div
              data-testid="window-controls"
              className="flex items-center h-10 ml-0.5 border-l border-[var(--border-subtle)] shrink-0"
            >
              <button
                type="button"
                onClick={() => void minimizeWindow()}
                data-testid="btn-window-minimize"
                aria-label="Свернуть окно"
                title="Свернуть"
                className="h-10 w-9 flex items-center justify-center text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-white/[0.08] cursor-pointer"
              >
                <Minus className="h-3.5 w-3.5" strokeWidth={1.5} />
              </button>
              <button
                type="button"
                onClick={handleToggleMaximize}
                data-testid="btn-window-maximize"
                aria-label={maximized ? "Восстановить окно" : "Развернуть окно"}
                title={maximized ? "Восстановить" : "Развернуть"}
                className="h-10 w-9 flex items-center justify-center text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-white/[0.08] cursor-pointer"
              >
                <Square className="h-3 w-3" strokeWidth={1.5} />
              </button>
              <button
                type="button"
                onClick={() => void closeWindow()}
                data-testid="btn-window-close"
                aria-label="Закрыть окно"
                title="Закрыть"
                className="h-10 w-9 flex items-center justify-center text-[var(--text-secondary)] hover:bg-red-500/80 hover:text-white cursor-pointer"
              >
                <X className="h-3.5 w-3.5" strokeWidth={1.5} />
              </button>
            </div>
          )}
        </div>
      </header>

      {/* Anti-Tilt Cooldown Mini-Modal */}
      {cooldownModalOpen && cooldownActive && sessionStatus && (
        <div
          className="fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex items-center justify-center px-4"
          data-testid="cooldown-modal"
          onClick={(e) => {
            if (e.target === e.currentTarget) {
              setCooldownModalOpen(false);
            }
          }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-label="Анти-тильт охлаждение"
            className="w-full max-w-[400px] rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-strong)] shadow-2xl shadow-black/75 overflow-hidden"
          >
            <div className="px-4 py-3 border-b border-[var(--border-subtle)] flex items-center justify-between">
              <div className="flex items-center gap-2 text-[#FCA5A5]">
                <Flame className="h-4 w-4 shrink-0" strokeWidth={1.5} />
                <h2 className="text-[13px] font-semibold">Анти-тильт охлаждение</h2>
              </div>
              <button
                type="button"
                onClick={() => setCooldownModalOpen(false)}
                aria-label="Закрыть"
                className="h-6 w-6 rounded-md hover:bg-white/[0.06] flex items-center justify-center text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
              >
                <X className="h-3.5 w-3.5" strokeWidth={1.5} />
              </button>
            </div>

            <div className="p-4 space-y-3 text-[12px]">
              <div className="grid grid-cols-2 gap-2">
                <div className="rounded-md bg-[var(--bg-surface)] border border-[var(--border-subtle)] p-2.5">
                  <div className="text-[10px] text-[var(--text-muted)] uppercase">
                    Серия убытков
                  </div>
                  <div className="mt-0.5 text-[14px] font-num font-semibold text-[#FCA5A5]">
                    {sessionStatus.consecutive_losses} / {sessionStatus.cooldown_losses_trigger}
                  </div>
                </div>
                <div className="rounded-md bg-[var(--bg-surface)] border border-[var(--border-subtle)] p-2.5">
                  <div className="text-[10px] text-[var(--text-muted)] uppercase">Осталось</div>
                  <div className="mt-0.5 text-[14px] font-num font-semibold text-[#F59E0B]">
                    {formatCountdown(remainingSec)}
                  </div>
                </div>
              </div>

              {sessionStatus.overnight_cash_hint && (
                <div
                  data-testid="overnight-cash-hint"
                  className="rounded-md bg-[var(--color-warn-tint)] p-2.5 text-[11px] text-[#FCD34D] leading-relaxed"
                >
                  {sessionStatus.overnight_cash_hint}
                </div>
              )}

              <form onSubmit={(e) => void handleSubmitCooldownReset(e)} className="space-y-2">
                <label
                  htmlFor="cooldown-reason-input"
                  className="block text-[11px] text-[var(--text-secondary)]"
                >
                  Причина ручного сброса (минимум 3 символа, попадёт в аудит)
                </label>
                <input
                  id="cooldown-reason-input"
                  type="text"
                  value={cooldownReason}
                  onChange={(e) => setCooldownReason(e.target.value)}
                  placeholder="Например: пересмотрел план и лимиты"
                  data-testid="cooldown-reason-input"
                  className="w-full h-8 px-2.5 rounded-md bg-[var(--bg-surface)] border border-[var(--border-subtle)] focus:border-[var(--border-strong)] focus:outline-none text-[12px] text-[var(--text-primary)] placeholder:text-[var(--text-muted)]"
                />
                {cooldownError && (
                  <div className="text-[11px] text-[#FCA5A5]">{cooldownError}</div>
                )}
                <div className="flex items-center justify-end gap-2 pt-1">
                  <button
                    type="button"
                    onClick={() => setCooldownModalOpen(false)}
                    className="h-7 px-3 rounded-md hover:bg-white/[0.06] text-[11px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
                  >
                    Оставить паузу
                  </button>
                  <button
                    type="submit"
                    disabled={!canResetCooldown}
                    data-testid="cooldown-reset-submit"
                    className="h-7 px-3 rounded-md bg-[var(--color-down-tint)] hover:bg-[#EF4444]/25 text-[11px] font-semibold text-[#FCA5A5] cursor-pointer disabled:opacity-45 disabled:cursor-not-allowed"
                  >
                    {cooldownBusy ? "Сброс…" : "Сбросить охлаждение"}
                  </button>
                </div>
              </form>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
