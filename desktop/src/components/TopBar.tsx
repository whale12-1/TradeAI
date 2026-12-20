import { useEffect, useMemo, useState, type FormEvent } from "react";
import {
  Activity,
  Blocks,
  Cpu,
  Flame,
  Keyboard,
  Link2,
  PanelRightOpen,
  RefreshCw,
  Search,
  ShieldAlert,
  ShieldCheck,
  X,
} from "lucide-react";
import { fetchHardware, fetchModelHubStatus } from "../lib/api";
import {
  decimalSign,
  formatDateShort,
  formatGb,
  formatPercent,
  formatRub,
  formatSignedRub,
  formatTimeShort,
} from "../lib/format";
import type {
  BrokerMode,
  HardwareTelemetry,
  MoexSessionCode,
  PortfolioSummary,
  ProfilePreset,
  ReconciliationStatus,
  SessionGuardStatus,
  TerminalPresetId,
  UserWorkspace,
  WorkspaceViewType,
} from "../types/api";
import { WorkspaceBar } from "./WorkspaceBar";
import { TearOffControls } from "./TearOffControls";
import type { DetachKind } from "../lib/tearoff";

interface TopBarProps {
  brokerMode: BrokerMode;
  portfolio: PortfolioSummary | null;
  liveSummary: {
    total_equity_rub: string;
    daily_pnl_rub: string;
    daily_pnl_pct: string;
  } | null;
  hardware: HardwareTelemetry | null;
  tradingHalted: boolean;
  killSwitchBusy: boolean;
  wsConnected: boolean;
  copilotOpen: boolean;
  onOpenConnectModal: () => void;
  onToggleKillSwitch: () => void;
  onFocusModelHub: () => void;
  onOpenModelHub?: () => void;
  onOpenCopilot?: () => void;
  onRefreshMarket?: () => void;
  refreshingMarket?: boolean;
  lastBarTs?: string | null;
  sessionStatus?: SessionGuardStatus | null;
  onResetCooldown?: (reason: string) => Promise<void>;
  onOpenCommandPalette?: () => void;
  feedStatus?: string | null;
  wsPingMs?: number | null;
  quoteAgeSec?: number | null;
  isFeedStale?: boolean;
  clockDriftMs?: number | null;
  onOpenHotkeysModal?: () => void;
  onDetachWindow?: (kind: DetachKind) => void;
  reconciliationStatus?: ReconciliationStatus | null;
  onReconcile?: () => Promise<void> | void;
  reconcileBusy?: boolean;
  simulatorEnabled?: boolean;
  sessionIsOpen?: boolean;
  onToggleSimulator?: (enabled: boolean) => Promise<void> | void;
  activeModulesCount?: number;
  totalModulesCount?: number;
  onOpenExtensionsHub?: () => void;
  // Stage 9 unified header workspace props (all optional for legacy unit tests)
  workspaces?: UserWorkspace[];
  activeWorkspaceId?: string;
  enabledModules?: string[] | null;
  activeProfileId?: string | null;
  profiles?: ProfilePreset[];
  onSelectWorkspace?: (workspaceId: string) => void;
  onCreateWorkspace?: (payload: {
    name: string;
    view_type: WorkspaceViewType;
  }) => Promise<void> | void;
  onDeleteWorkspace?: (workspaceId: string) => Promise<void> | void;
  onOpenProfilesModal?: () => void;
  activePresetId?: string | null;
  onApplyPreset?: (presetId: TerminalPresetId) => Promise<void> | void;
  presetBusy?: boolean;
  copilotAllowed?: boolean;
}

const MODE_LABELS: Record<BrokerMode, string> = {
  paper: "Paper",
  tinvest_sandbox: "T-Invest Sandbox",
  tinvest_readonly: "Read-Only",
  tinvest_live: "LIVE (РЕАЛЬНЫЕ ДЕНЬГИ)",
};

const MODE_DOT_CLASSES: Record<BrokerMode, string> = {
  paper: "bg-emerald-400 shadow-[0_0_6px_rgba(16,185,129,0.6)]",
  tinvest_sandbox: "bg-amber-400 shadow-[0_0_6px_rgba(245,158,11,0.6)]",
  tinvest_readonly: "bg-sky-400 shadow-[0_0_6px_rgba(56,189,248,0.6)]",
  tinvest_live: "bg-rose-500 shadow-[0_0_8px_rgba(244,63,94,0.85)] animate-pulse",
};

const SESSION_BADGE_META: Record<
  MoexSessionCode,
  { label: string; className: string; dotClassName: string }
> = {
  MAIN: {
    label: "Основная",
    className: "text-emerald-300",
    dotClassName: "bg-emerald-400 shadow-[0_0_6px_rgba(16,185,129,0.65)]",
  },
  MORNING: {
    label: "Утренняя · тонкий",
    className: "text-amber-300",
    dotClassName: "bg-amber-400 shadow-[0_0_6px_rgba(245,158,11,0.65)]",
  },
  CLOSING_AUCTION: {
    label: "Аукцион · тонкий",
    className: "text-amber-300",
    dotClassName: "bg-amber-400 shadow-[0_0_6px_rgba(245,158,11,0.65)]",
  },
  EVENING: {
    label: "Вечерняя · тонкий",
    className: "text-amber-300",
    dotClassName: "bg-amber-400 shadow-[0_0_6px_rgba(245,158,11,0.65)]",
  },
  WEEKEND: {
    label: "Выходной · тонкий",
    className: "text-amber-300",
    dotClassName: "bg-amber-400 shadow-[0_0_6px_rgba(245,158,11,0.65)]",
  },
  CLOSED: {
    label: "Закрыто",
    className: "text-[#8b9bb0]",
    dotClassName: "bg-[#64748b]",
  },
};

function formatCountdown(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(totalSeconds));
  const mm = String(Math.floor(safe / 60)).padStart(2, "0");
  const ss = String(safe % 60).padStart(2, "0");
  return `${mm}:${ss}`;
}

function shortenGpuName(name: string): string {
  const cleaned = name
    .replace(/AMD\s+/gi, "")
    .replace(/NVIDIA\s+/gi, "")
    .replace(/Intel\(R\)\s+/gi, "")
    .replace(/\s+Graphics/gi, "")
    .replace(/\s+Radeon\s+/gi, " ")
    .trim();
  return cleaned.length > 12 ? `${cleaned.slice(0, 12).trim()}…` : cleaned;
}

export function TopBar({
  brokerMode,
  portfolio,
  liveSummary,
  hardware,
  tradingHalted,
  killSwitchBusy,
  wsConnected,
  copilotOpen,
  onOpenConnectModal,
  onToggleKillSwitch,
  onFocusModelHub,
  onOpenModelHub,
  onOpenCopilot,
  onRefreshMarket,
  refreshingMarket = false,
  lastBarTs = null,
  sessionStatus = null,
  onResetCooldown,
  onOpenCommandPalette,
  feedStatus = null,
  wsPingMs = null,
  quoteAgeSec = null,
  isFeedStale = false,
  clockDriftMs = null,
  onOpenHotkeysModal,
  onDetachWindow,
  reconciliationStatus = null,
  onReconcile,
  reconcileBusy = false,
  activeModulesCount,
  totalModulesCount,
  onOpenExtensionsHub,
  workspaces,
  activeWorkspaceId,
  enabledModules = null,
  activeProfileId = null,
  profiles = [],
  onSelectWorkspace,
  onCreateWorkspace,
  onDeleteWorkspace,
  onOpenProfilesModal,
  activePresetId = null,
  onApplyPreset,
  presetBusy = false,
  copilotAllowed = true,
}: TopBarProps) {
  const [cooldownModalOpen, setCooldownModalOpen] = useState(false);
  const [cooldownReason, setCooldownReason] = useState("");
  const [cooldownBusy, setCooldownBusy] = useState(false);
  const [cooldownError, setCooldownError] = useState<string | null>(null);
  const [remainingSec, setRemainingSec] = useState(
    sessionStatus?.cooldown_remaining_seconds ?? 0,
  );
  const [fallbackHardware, setFallbackHardware] = useState<HardwareTelemetry | null>(null);
  const [telemetryFailed, setTelemetryFailed] = useState(false);

  const effectiveHardware = hardware ?? fallbackHardware;

  useEffect(() => {
    if (hardware) {
      setTelemetryFailed(false);
      return;
    }
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const delays = [800, 2000, 4000, 6000];

    const attemptFetch = async (attemptIdx: number) => {
      if (cancelled) return;
      try {
        const res = await fetchHardware();
        if (!cancelled && res?.hardware) {
          setFallbackHardware(res.hardware);
          setTelemetryFailed(false);
          return;
        }
      } catch {
        try {
          const status = await fetchModelHubStatus();
          if (!cancelled && status?.hardware) {
            setFallbackHardware(status.hardware);
            setTelemetryFailed(false);
            return;
          }
        } catch {
          // Retry below if attempts remain
        }
      }
      if (cancelled) return;
      const nextAttempt = attemptIdx + 1;
      if (nextAttempt < delays.length) {
        timer = setTimeout(() => {
          void attemptFetch(nextAttempt);
        }, delays[nextAttempt]);
      } else {
        setTelemetryFailed(true);
      }
    };

    timer = setTimeout(() => {
      void attemptFetch(0);
    }, delays[0]);

    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [hardware]);

  useEffect(() => {
    setRemainingSec(sessionStatus?.cooldown_remaining_seconds ?? 0);
  }, [sessionStatus?.cooldown_remaining_seconds, sessionStatus?.cooldown_until_utc]);

  useEffect(() => {
    if (!sessionStatus?.cooldown_active) {
      return;
    }
    const timer = window.setInterval(() => {
      setRemainingSec((prev) => (prev > 0 ? prev - 1 : 0));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [sessionStatus?.cooldown_active]);

  const activeProfile = useMemo(
    () => profiles.find((p) => p.id === activeProfileId) ?? null,
    [profiles, activeProfileId],
  );

  const handleModelHubClick = onOpenModelHub ?? onFocusModelHub;
  const handleCopilotOpen = onOpenCopilot ?? onFocusModelHub;
  const equity = liveSummary?.total_equity_rub ?? portfolio?.total_equity_rub ?? null;
  const dailyPnl = liveSummary?.daily_pnl_rub ?? portfolio?.daily_pnl_rub ?? null;
  const dailyPct = liveSummary?.daily_pnl_pct ?? portfolio?.daily_pnl_pct ?? null;
  const pnlSign = decimalSign(dailyPnl);

  const pnlColor =
    pnlSign === 1
      ? "text-emerald-400"
      : pnlSign === -1
        ? "text-red-400"
        : "text-[#8b9bb0]";

  const primaryGpu = effectiveHardware?.gpus[0] ?? null;
  const gpuLabel = primaryGpu ? shortenGpuName(primaryGpu.name) : "CPU";
  const lastBarTitle = lastBarTs
    ? `Обновить свечи MOEX (последний бар: ${formatDateShort(lastBarTs)} ${formatTimeShort(lastBarTs)})`
    : "Обновить свечи MOEX";

  const sessionMeta = sessionStatus ? SESSION_BADGE_META[sessionStatus.session] : null;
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

  const modulesButtonLabel = activeProfile?.name_ru
    ? activeProfile.name_ru
    : activeModulesCount !== undefined && totalModulesCount !== undefined
      ? `Модули ${activeModulesCount}/${totalModulesCount}`
      : "Модули";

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
      setCooldownReason("");
      setCooldownModalOpen(false);
    } catch (err) {
      setCooldownError(err instanceof Error ? err.message : "Не удалось сбросить охлаждение");
    } finally {
      setCooldownBusy(false);
    }
  };

  return (
    <>
      <header className="h-[46px] shrink-0 bg-transparent px-1.5 flex items-center gap-2 select-none relative z-30 min-w-0">
        {/* Left: Brand + Embedded Segmented WorkspaceBar */}
        <div className="flex items-center gap-2 shrink-0 min-w-0">
          <div className="flex items-center gap-1.5 shrink-0">
            <div className="h-7 w-7 rounded-xl bg-teal-500/12 border border-teal-400/25 flex items-center justify-center text-teal-300 shadow-[inset_0_1px_0_rgba(255,255,255,0.08)]">
              <Activity className="h-3.5 w-3.5" />
            </div>
            <span className="text-[13px] font-semibold tracking-tight text-[#f1f5f9] whitespace-nowrap hidden min-[1440px]:inline">
              TradeCursor
            </span>
          </div>

          {hasEmbeddedWorkspaces && (
            <WorkspaceBar
              embedded
              hideProfileBadge
              workspaces={workspaces!}
              activeWorkspaceId={activeWorkspaceId!}
              enabledModules={enabledModules}
              activeProfileId={activeProfileId}
              profiles={profiles}
              onSelectWorkspace={onSelectWorkspace!}
              onCreateWorkspace={onCreateWorkspace!}
              onDeleteWorkspace={onDeleteWorkspace!}
              onOpenProfilesModal={
                onOpenProfilesModal ?? onOpenExtensionsHub ?? (() => undefined)
              }
              activePresetId={activePresetId}
              onApplyPreset={onApplyPreset}
              presetBusy={presetBusy}
            />
          )}
        </div>

        {/* Center: Signature Cursor / Antigravity Command Bar */}
        <div className="flex-1 min-w-[80px] flex justify-center px-1">
          <button
            type="button"
            onClick={onOpenCommandPalette}
            data-testid="open-command-palette"
            title="Палитра команд и поиск MOEX (Ctrl+P)"
            aria-label="Открыть палитру команд"
            className="w-full max-w-[440px] h-8 px-3 rounded-xl bg-white/[0.04] hover:bg-white/[0.07] border border-white/[0.07] hover:border-white/[0.13] flex items-center gap-2 text-[#8b9bb0] hover:text-[#e2e8f0] cursor-pointer transition-all duration-200 min-w-0"
          >
            <Search className="h-3.5 w-3.5 text-[#8b9bb0] shrink-0" />
            <span className="text-[11.5px] truncate text-left flex-1">
              Поиск по рынку MOEX (400+ бумаг) или команда...
            </span>
            <kbd className="px-1.5 py-0.5 rounded-md bg-white/[0.06] text-[9.5px] font-mono text-[#94a3b8] shrink-0 whitespace-nowrap">
              Ctrl+P
            </kbd>
          </button>
        </div>

        {/* Right: Equity Capsule, Minimal Status Dots & 3 Clean Action Pills */}
        <div className="flex items-center gap-1.5 shrink-0">
          {/* Compact Equity Capsule */}
          <div className="h-8 px-2.5 rounded-xl bg-white/[0.03] flex items-center gap-1.5 shrink-0 whitespace-nowrap">
            <span
              className="text-[12px] font-semibold font-num text-[#f1f5f9]"
              data-testid="topbar-equity"
            >
              {formatRub(equity)}
            </span>
            <span
              className={`text-[11px] font-medium font-num ${pnlColor}`}
              data-testid="topbar-daily-pnl"
            >
              {formatSignedRub(dailyPnl)}
              {dailyPct !== null ? ` (${formatPercent(dailyPct, true)})` : ""}
            </span>
          </div>

          {/* Minimalist Session Guard Dot + Trades Counter + WS Dot */}
          <div className="flex items-center gap-1.5 px-1 shrink-0">
            {sessionStatus && sessionMeta && (
              <>
                <span
                  data-testid="session-guard-badge"
                  title={
                    sessionStatus.minutes_to_close !== null
                      ? `${sessionStatus.label_ru} · до закрытия ${sessionStatus.minutes_to_close} мин`
                      : sessionStatus.label_ru
                  }
                  className={`inline-flex items-center justify-center shrink-0 ${sessionMeta.className}`}
                >
                  <span className={`h-2 w-2 rounded-full ${sessionMeta.dotClassName}`} />
                  <span className="sr-only">{sessionMeta.label}</span>
                </span>
                <span
                  data-testid="trades-counter"
                  title={`Сделки за текущий торговый день: ${sessionStatus.trades_today}/${sessionStatus.max_trades_per_day}`}
                  className="text-[10.5px] font-num text-[#8b9bb0] whitespace-nowrap"
                >
                  <span className="sr-only">Сделок: </span>
                  {sessionStatus.trades_today}/{sessionStatus.max_trades_per_day}
                </span>
              </>
            )}

            <span
              data-testid="ws-status-dot"
              title={wsConnected ? "WebSocket подключён" : "WebSocket переподключается"}
              aria-label={wsConnected ? "WebSocket подключён" : "WebSocket переподключается"}
              className={`h-2 w-2 rounded-full shrink-0 ${
                wsConnected
                  ? "bg-emerald-400 shadow-[0_0_6px_rgba(16,185,129,0.65)]"
                  : "bg-amber-400 animate-pulse"
              }`}
            />
          </div>

          {/* Anti-tilt Cooldown Badge (only when active) */}
          {sessionStatus?.cooldown_active && (
            <button
              type="button"
              onClick={() => {
                setCooldownError(null);
                setCooldownModalOpen(true);
              }}
              data-testid="cooldown-badge"
              title="Анти-тильт охлаждение активно — нажмите для деталей или сброса"
              className="h-8 px-2.5 rounded-xl border border-rose-500/50 bg-rose-500/18 hover:bg-rose-500/28 text-rose-200 text-[11px] font-num font-semibold inline-flex items-center gap-1 whitespace-nowrap cursor-pointer shrink-0 animate-pulse"
            >
              <Flame className="h-3.5 w-3.5 shrink-0" />
              <span>Охлаждение {formatCountdown(remainingSec)}</span>
            </button>
          )}

          {/* Subtle Refresh MOEX icon button */}
          <button
            type="button"
            onClick={onRefreshMarket}
            disabled={refreshingMarket || !onRefreshMarket}
            title={lastBarTitle}
            aria-label="Обновить MOEX"
            data-testid="btn-refresh-moex"
            className="h-8 w-8 rounded-xl bg-white/[0.04] hover:bg-white/[0.08] border border-white/[0.07] text-[#94a3b8] hover:text-teal-300 flex items-center justify-center transition-all duration-200 cursor-pointer shrink-0 disabled:opacity-45 disabled:cursor-not-allowed"
          >
            <RefreshCw
              className={`h-3.5 w-3.5 shrink-0 ${refreshingMarket ? "animate-spin text-teal-400" : ""}`}
            />
            <span className="sr-only">Обновить MOEX</span>
          </button>

          {/* Hardware pill (only on ultra-wide >=1640px so 1280/1440 stay spacious) */}
          <button
            type="button"
            onClick={handleModelHubClick}
            className="hidden min-[1640px]:flex h-8 px-2.5 rounded-xl bg-white/[0.03] hover:bg-white/[0.07] border border-white/[0.06] text-[10.5px] font-num text-[#8b9bb0] hover:text-[#f1f5f9] items-center gap-1.5 transition-all duration-200 cursor-pointer whitespace-nowrap max-w-[190px] shrink-0 overflow-hidden"
            title={
              effectiveHardware
                ? `${effectiveHardware.cpu_model} · RAM ${formatGb(effectiveHardware.ram_used_gb)} / ${formatGb(effectiveHardware.ram_total_gb)} · ${primaryGpu?.name ?? "CPU"} — открыть Model Hub`
                : telemetryFailed
                  ? "Телеметрия оборудования недоступна — нажмите, чтобы открыть Model Hub"
                  : "Открыть Model Hub"
            }
            data-testid="hardware-pill"
          >
            <Cpu className="h-3.5 w-3.5 text-teal-400 shrink-0" />
            {effectiveHardware ? (
              <span className="truncate">
                {formatGb(effectiveHardware.ram_used_gb).replace(/\u00A0ГБ$/, "")}/
                {formatGb(effectiveHardware.ram_total_gb)} · {gpuLabel}
              </span>
            ) : (
              <span className="truncate">
                {telemetryFailed ? "RAM н/д · GPU н/д" : "RAM — · GPU —"}
              </span>
            )}
          </button>

          {/* Health Telemetry Pill (ping, STALE feed, clock drift) */}
          {(wsPingMs !== null || isFeedStale || feedStatus === "STALE" || (clockDriftMs !== null && Math.abs(clockDriftMs) > 2000)) && (
            <span
              data-testid="health-telemetry-pill"
              title={`WS ping: ${wsPingMs ?? "—"} мс · Возраст тика: ${quoteAgeSec ?? "—"} с · Дрейф часов: ${clockDriftMs ?? "—"} мс`}
              className={`hidden min-[1280px]:inline-flex h-8 px-2 rounded-xl border text-[10px] font-num items-center gap-1.5 whitespace-nowrap shrink-0 ${
                isFeedStale || feedStatus === "STALE"
                  ? "border-rose-500/45 bg-rose-500/15 text-rose-200"
                  : clockDriftMs !== null && Math.abs(clockDriftMs) > 2000
                    ? "border-amber-500/45 bg-amber-500/15 text-amber-200"
                    : "border-white/[0.06] bg-white/[0.03] text-[#8b9bb0]"
              }`}
            >
              {(isFeedStale || feedStatus === "STALE") && (
                <span data-testid="feed-stale-badge" className="font-semibold text-rose-300">
                  STALE
                </span>
              )}
              {wsPingMs !== null && (
                <span data-testid="ws-ping-badge">{Math.round(wsPingMs)} мс</span>
              )}
              {clockDriftMs !== null && Math.abs(clockDriftMs) > 2000 && (
                <span data-testid="clock-drift-badge" className="text-amber-300 font-semibold">
                  Δ{Math.round(clockDriftMs / 1000)}с
                </span>
              )}
            </span>
          )}

          {/* Tear-off windows (second monitor) */}
          {onDetachWindow && <TearOffControls onDetach={onDetachWindow} />}

          {/* Hotkeys Settings Button */}
          {onOpenHotkeysModal && (
            <button
              type="button"
              onClick={onOpenHotkeysModal}
              aria-label="Горячие клавиши"
              title="Настройка горячих клавиш"
              data-testid="topbar-hotkeys-btn"
              className="h-8 w-8 rounded-xl bg-white/[0.04] hover:bg-white/[0.08] border border-white/[0.07] text-[#cbd5e1] hover:text-[#f1f5f9] flex items-center justify-center transition-all cursor-pointer shrink-0"
            >
              <Keyboard className="h-3.5 w-3.5 text-teal-400" />
            </button>
          )}

          {/* Compact Models Button (always visible & shrink-0) */}
          <button
            type="button"
            onClick={handleModelHubClick}
            className="h-8 px-2 rounded-xl bg-white/[0.04] hover:bg-white/[0.08] border border-white/[0.07] text-[11px] font-medium text-[#cbd5e1] hover:text-[#f1f5f9] flex items-center gap-1.5 transition-all duration-200 cursor-pointer whitespace-nowrap shrink-0"
            title={
              effectiveHardware
                ? `Model Hub · RAM ${formatGb(effectiveHardware.ram_used_gb)} / ${formatGb(effectiveHardware.ram_total_gb)} · ${gpuLabel}`
                : "Открыть Model Hub (1 активный LLM-слот)"
            }
            aria-label="Модели"
            data-testid="topbar-models-btn"
          >
            <Cpu className="h-3.5 w-3.5 text-teal-400 shrink-0" />
            <span className="hidden 2xl:inline">Модели</span>
          </button>

          {/* Profile / Modules Pill */}
          <button
            type="button"
            onClick={onOpenExtensionsHub}
            className="h-8 px-2.5 rounded-xl bg-white/[0.04] hover:bg-white/[0.08] border border-white/[0.07] text-[11px] font-medium text-[#cbd5e1] hover:text-[#f1f5f9] flex items-center gap-1.5 transition-all duration-200 cursor-pointer whitespace-nowrap shrink-0 max-w-[132px]"
            title={
              activeModulesCount !== undefined && totalModulesCount !== undefined
                ? `Профиль и модули (${activeModulesCount}/${totalModulesCount})`
                : "Управление модулями, профилями, хранилищем и Python SDK"
            }
            data-testid="topbar-modules-btn"
          >
            <Blocks className="h-3.5 w-3.5 text-teal-400 shrink-0" />
            <span className="truncate">{modulesButtonLabel}</span>
          </button>

          {/* Reconciliation Status & Manual Reconcile */}
          {reconciliationStatus && (
            <button
              type="button"
              onClick={() => void onReconcile?.()}
              disabled={reconcileBusy}
              data-testid="reconcile-status-btn"
              title={
                reconciliationStatus.status === "DRIFT_DETECTED"
                  ? `Обнаружены расхождения с брокером (${reconciliationStatus.discrepancies_count}) — нажмите для пересверки`
                  : reconciliationStatus.status === "ERROR"
                    ? `Ошибка сверки: ${reconciliationStatus.error_message ?? "неизвестно"} — нажмите для повтора`
                    : "Состояние синхронизировано с брокером — нажмите для ручной сверки"
              }
              className={`h-8 px-2 rounded-xl border text-[10.5px] font-medium flex items-center gap-1 transition-all cursor-pointer whitespace-nowrap shrink-0 disabled:opacity-50 ${
                reconciliationStatus.status === "DRIFT_DETECTED"
                  ? "border-amber-500/45 bg-amber-500/15 text-amber-200 hover:bg-amber-500/25"
                  : reconciliationStatus.status === "ERROR"
                    ? "border-rose-500/45 bg-rose-500/15 text-rose-200 hover:bg-rose-500/25"
                    : "border-emerald-500/25 bg-emerald-500/10 text-emerald-300 hover:bg-emerald-500/20"
              }`}
            >
              <span data-testid="reconcile-status-label">
                {reconcileBusy
                  ? "Сверка…"
                  : reconciliationStatus.status === "DRIFT_DETECTED"
                    ? `Сверка: ${reconciliationStatus.discrepancies_count}`
                    : reconciliationStatus.status === "ERROR"
                      ? "Сверка !"
                      : "Сверка OK"}
              </span>
              <span className="hidden 2xl:inline opacity-75">· Сверить</span>
            </button>
          )}

          {/* Broker Mode & Connect */}
          <button
            type="button"
            onClick={onOpenConnectModal}
            title={`Брокер: ${MODE_LABELS[brokerMode]} — нажмите для настройки`}
            className={`h-8 px-2.5 rounded-xl border text-[11px] font-medium flex items-center gap-1.5 transition-all duration-200 cursor-pointer whitespace-nowrap shrink-0 ${
              brokerMode === "tinvest_live"
                ? "bg-rose-500/20 hover:bg-rose-500/30 border-rose-500/60 text-rose-100 font-semibold shadow-[0_0_12px_rgba(244,63,94,0.3)]"
                : "bg-white/[0.04] hover:bg-white/[0.08] border-white/[0.07] text-[#cbd5e1] hover:text-[#f1f5f9]"
            }`}
            data-testid="connect-broker-btn"
          >
            <span
              data-testid="broker-mode-badge"
              className={`h-2 w-2 rounded-full shrink-0 ${MODE_DOT_CLASSES[brokerMode]}`}
            >
              <span className="sr-only">{MODE_LABELS[brokerMode]}</span>
            </span>
            <Link2 className="h-3 w-3 text-[#8b9bb0] shrink-0 hidden min-[1360px]:inline" />
            <span>
              {brokerMode === "tinvest_live" ? "LIVE (РЕАЛЬНЫЕ ДЕНЬГИ)" : "Брокер"}
            </span>
          </button>

          {!copilotOpen && copilotAllowed && (
            <button
              type="button"
              onClick={handleCopilotOpen}
              className="h-8 w-8 rounded-xl bg-white/[0.04] hover:bg-white/[0.08] border border-white/[0.07] flex items-center justify-center text-[#94a3b8] hover:text-[#f1f5f9] cursor-pointer shrink-0 transition-all duration-200"
              title="Открыть AI Copilot (Ctrl+K)"
              aria-label="Открыть AI Copilot"
            >
              <PanelRightOpen className="h-3.5 w-3.5" />
            </button>
          )}

          {/* Restrained Kill Switch */}
          <button
            type="button"
            onClick={onToggleKillSwitch}
            disabled={killSwitchBusy}
            aria-pressed={tradingHalted}
            data-testid="kill-switch-btn"
            className={`h-8 px-2.5 rounded-xl text-[11px] font-semibold flex items-center gap-1.5 border transition-all duration-200 cursor-pointer whitespace-nowrap shrink-0 disabled:opacity-60 ${
              tradingHalted
                ? "bg-red-600 border-red-400 text-white shadow-[0_0_16px_rgba(239,68,68,0.45)] hover:bg-red-500"
                : "bg-white/[0.04] hover:bg-white/[0.08] border-white/[0.08] text-[#cbd5e1] hover:text-[#f1f5f9]"
            }`}
          >
            {tradingHalted ? (
              <>
                <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
                <span>Стоп · Kill Switch</span>
              </>
            ) : (
              <>
                <ShieldCheck className="h-3.5 w-3.5 shrink-0 text-[#8b9bb0]" />
                <span>Kill Switch</span>
              </>
            )}
          </button>
        </div>
      </header>

      {/* Anti-Tilt Cooldown Mini-Modal */}
      {cooldownModalOpen && sessionStatus && (
        <div
          className="fixed inset-0 z-50 bg-black/65 backdrop-blur-sm flex items-center justify-center px-4"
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
            className="w-full max-w-[400px] rounded-2xl tc-glass border border-rose-500/35 shadow-2xl shadow-black/75 overflow-hidden"
          >
            <div className="px-4 py-3 border-b border-white/[0.06] flex items-center justify-between">
              <div className="flex items-center gap-2 text-rose-300">
                <Flame className="h-4 w-4 shrink-0" />
                <h2 className="text-[13px] font-semibold">Анти-тильт охлаждение</h2>
              </div>
              <button
                type="button"
                onClick={() => setCooldownModalOpen(false)}
                aria-label="Закрыть"
                className="h-6 w-6 rounded-lg hover:bg-white/[0.06] flex items-center justify-center text-[#8b9bb0] hover:text-[#f1f5f9] cursor-pointer"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="p-4 space-y-3 text-[12px]">
              <div className="grid grid-cols-2 gap-2">
                <div className="rounded-xl tc-subtle-surface p-2.5">
                  <div className="text-[10px] text-[#5d6d82] uppercase">Серия убытков</div>
                  <div className="mt-0.5 text-[14px] font-num font-semibold text-rose-300">
                    {sessionStatus.consecutive_losses} / {sessionStatus.cooldown_losses_trigger}
                  </div>
                </div>
                <div className="rounded-xl tc-subtle-surface p-2.5">
                  <div className="text-[10px] text-[#5d6d82] uppercase">Осталось</div>
                  <div className="mt-0.5 text-[14px] font-num font-semibold text-amber-300">
                    {formatCountdown(remainingSec)}
                  </div>
                </div>
              </div>

              {sessionStatus.overnight_cash_hint && (
                <div
                  data-testid="overnight-cash-hint"
                  className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-2.5 text-[11px] text-amber-200 leading-relaxed"
                >
                  {sessionStatus.overnight_cash_hint}
                </div>
              )}

              <form onSubmit={(e) => void handleSubmitCooldownReset(e)} className="space-y-2">
                <label
                  htmlFor="cooldown-reason-input"
                  className="block text-[11px] text-[#8b9bb0]"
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
                  className="w-full h-8 px-2.5 rounded-xl bg-black/30 border border-white/[0.09] focus:border-rose-500/60 focus:outline-none text-[12px] text-[#f1f5f9] placeholder:text-[#5d6d82]"
                />
                {cooldownError && (
                  <div className="text-[11px] text-rose-300">{cooldownError}</div>
                )}
                <div className="flex items-center justify-end gap-2 pt-1">
                  <button
                    type="button"
                    onClick={() => setCooldownModalOpen(false)}
                    className="h-7 px-3 rounded-xl bg-white/[0.05] hover:bg-white/[0.09] text-[11px] text-[#8b9bb0] hover:text-[#f1f5f9] cursor-pointer"
                  >
                    Оставить паузу
                  </button>
                  <button
                    type="submit"
                    disabled={!canResetCooldown}
                    data-testid="cooldown-reset-submit"
                    className="h-7 px-3 rounded-xl border border-rose-500/45 bg-rose-500/20 hover:bg-rose-500/30 text-[11px] font-semibold text-rose-200 cursor-pointer disabled:opacity-45 disabled:cursor-not-allowed"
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
