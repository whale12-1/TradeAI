import { useMemo, type ReactNode } from "react";
import {
  Blocks,
  Bot,
  Cpu,
  Keyboard,
  RefreshCw,
  Settings,
} from "lucide-react";
import {
  formatDateShort,
  formatGb,
  formatTimeShort,
} from "../lib/format";
import type {
  BrokerMode,
  HardwareTelemetry,
  MlDiagnosticsStatus,
  ModelHubMode,
  ModelHubStatus,
  MoexSessionCode,
  ProfilePreset,
  ReconciliationStatus,
  SessionGuardStatus,
} from "../types/api";

export interface StatusBarProps {
  brokerMode: BrokerMode;
  wsConnected: boolean;
  feedStatus?: string | null;
  simulatorEnabled?: boolean;
  sessionIsOpen?: boolean;
  sessionStatus?: SessionGuardStatus | null;
  lastBarTs?: string | null;
  refreshingMarket?: boolean;
  onRefreshMarket?: () => void;
  reconciliationStatus?: ReconciliationStatus | null;
  reconcileBusy?: boolean;
  onReconcile?: () => Promise<void> | void;
  wsPingMs?: number | null;
  quoteAgeSec?: number | null;
  isFeedStale?: boolean;
  clockDriftMs?: number | null;
  activeModulesCount?: number;
  totalModulesCount?: number;
  activeProfileId?: string | null;
  profiles?: ProfilePreset[];
  onOpenExtensionsHub?: () => void;
  onOpenHotkeysModal?: () => void;
  hardware?: HardwareTelemetry | null;
  modelHubStatus?: ModelHubStatus | null;
  mlStatus?: MlDiagnosticsStatus | null;
  onOpenModelHub?: () => void;
  onOpenConnectModal?: () => void;
  onOpenSettings?: () => void;
  autopilotActiveCount?: number;
  autopilotPaused?: boolean;
  onOpenAutopilot?: () => void;
  brokerConnected?: boolean;
  brokerAccountId?: string | null;
  brokerError?: string | null;
  transportSlot?: ReactNode;
  unreadNotifications?: number;
  onOpenNotifications?: () => void;
}

const MODE_LABELS: Record<BrokerMode, string> = {
  paper: "PAPER",
  tinvest_sandbox: "SANDBOX",
  tinvest_readonly: "READ-ONLY",
  tinvest_live: "LIVE (РЕАЛЬНЫЕ ДЕНЬГИ)",
};

const MODE_DOT_CLASSES: Record<BrokerMode, string> = {
  paper: "bg-[#22C55E]",
  tinvest_sandbox: "bg-[#F59E0B]",
  tinvest_readonly: "bg-[#3B82F6]",
  tinvest_live: "bg-[#EF4444] animate-pulse",
};

const SESSION_BADGE_META: Record<
  MoexSessionCode,
  { label: string; className: string; dotClassName: string }
> = {
  MAIN: {
    label: "Основная",
    className: "text-emerald-400",
    dotClassName: "bg-[#22C55E]",
  },
  MORNING: {
    label: "Утренняя · тонкий",
    className: "text-amber-400",
    dotClassName: "bg-[#F59E0B]",
  },
  CLOSING_AUCTION: {
    label: "Аукцион · тонкий",
    className: "text-amber-400",
    dotClassName: "bg-[#F59E0B]",
  },
  EVENING: {
    label: "Вечерняя · тонкий",
    className: "text-amber-400",
    dotClassName: "bg-[#F59E0B]",
  },
  WEEKEND: {
    label: "Выходной · тонкий",
    className: "text-amber-400",
    dotClassName: "bg-[#F59E0B]",
  },
  CLOSED: {
    label: "Закрыто",
    className: "text-[#A1A1AA]",
    dotClassName: "bg-[#71717A]",
  },
};

const SLOT_BADGE_MAP: Record<ModelHubMode, { label: string; dotClass: string }> = {
  fallback: { label: "Fallback", dotClass: "bg-[#71717A]" },
  local_gguf: { label: "Vulkan", dotClass: "bg-[#22C55E]" },
  ollama: { label: "Ollama", dotClass: "bg-[#3B82F6]" },
  cloud_byok: { label: "BYOK", dotClass: "bg-[#F59E0B]" },
};

export function StatusBar({
  brokerMode,
  wsConnected,
  feedStatus = null,
  simulatorEnabled = false,
  sessionIsOpen,
  sessionStatus = null,
  lastBarTs = null,
  refreshingMarket = false,
  onRefreshMarket,
  reconciliationStatus = null,
  reconcileBusy = false,
  onReconcile,
  wsPingMs = null,
  quoteAgeSec = null,
  isFeedStale = false,
  clockDriftMs = null,
  activeModulesCount,
  totalModulesCount,
  activeProfileId = null,
  profiles = [],
  onOpenExtensionsHub,
  onOpenHotkeysModal,
  hardware = null,
  modelHubStatus = null,
  mlStatus = null,
  onOpenModelHub,
  onOpenConnectModal,
  onOpenSettings,
  autopilotActiveCount = 0,
  autopilotPaused = false,
  onOpenAutopilot,
  brokerConnected,
  brokerAccountId = null,
  brokerError = null,
  transportSlot,
  unreadNotifications = 0,
  onOpenNotifications,
}: StatusBarProps) {
  const activeProfile = useMemo(
    () => profiles.find((p) => p.id === activeProfileId) ?? null,
    [profiles, activeProfileId],
  );

  const sessionMeta = sessionStatus ? SESSION_BADGE_META[sessionStatus.session] : null;
  const effectiveHardware = modelHubStatus?.hardware ?? hardware;
  const activeMode: ModelHubMode = modelHubStatus?.active_mode ?? "fallback";
  const slotBadge = SLOT_BADGE_MAP[activeMode];

  const lastBarTitle = lastBarTs
    ? `Обновить свечи MOEX (последний бар: ${formatDateShort(lastBarTs)} ${formatTimeShort(lastBarTs)})`
    : "Обновить свечи MOEX";

  const stale = isFeedStale || feedStatus === "STALE";
  const hasDrift = clockDriftMs !== null && Math.abs(clockDriftMs) > 2000;
  const showTelemetry = wsPingMs !== null || stale || hasDrift;

  const feedLabel = stale
    ? "STALE"
    : simulatorEnabled || feedStatus === "simulator"
      ? "Симулятор"
      : feedStatus === "broker_degraded"
        ? "Брокер недоступен"
        : feedStatus === "market_closed" || sessionIsOpen === false
          ? "Биржа закрыта"
          : wsConnected
            ? "MOEX Live"
            : "Офлайн";

  const feedTextClass = stale
    ? "text-[#EF4444] font-semibold"
    : feedStatus === "broker_degraded"
      ? "text-[#EF4444]"
      : simulatorEnabled || feedStatus === "simulator"
        ? "text-[#F59E0B]"
        : feedStatus === "market_closed" || sessionIsOpen === false
          ? "text-[var(--text-muted)]"
          : wsConnected
            ? "text-[var(--text-secondary)]"
            : "text-[#F59E0B]";

  const modulesLabel = activeProfile?.name_ru
    ? activeProfile.name_ru
    : activeModulesCount !== undefined && totalModulesCount !== undefined
      ? `Модули ${activeModulesCount}/${totalModulesCount}`
      : "Модули";

  const modelTitle =
    activeMode === "fallback"
      ? "Сейчас базовый анализатор — нажмите, чтобы подключить Ollama / GGUF"
      : modelHubStatus?.active_model_name
        ? `Model Hub · ${modelHubStatus.active_model_name}`
        : `Открыть Model Hub (1 активный слот${mlStatus?.torch_version ? ` · PyTorch ${mlStatus.torch_version}` : ""})`;

  const ramTooltip = effectiveHardware
    ? effectiveHardware.process_rss_mb !== null && effectiveHardware.process_rss_mb !== undefined
      ? `Процесс: ${Math.round(effectiveHardware.process_rss_mb)} МБ · Система: ${formatGb(effectiveHardware.ram_used_gb)} / ${formatGb(effectiveHardware.ram_total_gb)}`
      : `Система: ${formatGb(effectiveHardware.ram_used_gb)} / ${formatGb(effectiveHardware.ram_total_gb)}`
    : modelTitle;

  const handleSettingsClick = onOpenSettings ?? onOpenConnectModal;

  return (
    <footer
      data-testid="status-bar"
      className="h-6 max-h-6 shrink-0 bg-[var(--bg-surface)] border-t border-[var(--border-subtle)] px-2 flex items-center justify-between gap-2 text-[11px] text-[var(--text-secondary)] select-none overflow-hidden min-w-0"
    >
      {/* Left: Broker, Feed, Session, Refresh, Reconciliation, Telemetry */}
      <div className="flex items-center gap-1.5 min-w-0 overflow-hidden">
        {(() => {
          const isSandbox = brokerMode === "tinvest_sandbox";
          const dotClass = brokerError
            ? "bg-[#EF4444]"
            : isSandbox
              ? brokerConnected
                ? "bg-[#22C55E]"
                : "bg-[#F59E0B] animate-pulse"
              : MODE_DOT_CLASSES[brokerMode];
          const textClass = brokerError
            ? "text-[#FCA5A5]"
            : isSandbox && brokerConnected
              ? "text-emerald-400"
              : "";
          const badgeTitle = brokerError
            ? `Ошибка брокера: ${brokerError}`
            : isSandbox
              ? brokerConnected
                ? `Подключено к песочнице Т-Банка${brokerAccountId ? ` (счёт ${brokerAccountId})` : ""}`
                : "Режим SANDBOX выбран, но токен не подключён — нажмите для настройки"
              : `Брокер: ${MODE_LABELS[brokerMode]} — нажмите для настройки`;
          return (
            <button
              type="button"
              onClick={onOpenConnectModal}
              data-testid="connect-broker-btn"
              title={badgeTitle}
              className={`h-5 px-1.5 rounded inline-flex items-center gap-1.5 whitespace-nowrap shrink-0 cursor-pointer border border-transparent transition-colors ${
                brokerMode === "tinvest_live"
                  ? "bg-[#EF4444]/15 text-[#FCA5A5] font-semibold hover:bg-[#EF4444]/25"
                  : "hover:bg-white/[0.06] hover:text-[var(--text-primary)]"
              }`}
            >
              <span
                data-testid="broker-mode-badge"
                className={`h-1.5 w-1.5 rounded-full shrink-0 ${dotClass}`}
              />
              <span className={`text-[10.5px] font-medium tracking-wide ${textClass}`}>
                {MODE_LABELS[brokerMode]}
              </span>
            </button>
          );
        })()}

        <span className="h-3 w-px bg-[var(--border-subtle)] shrink-0" aria-hidden="true" />

        {transportSlot}

        {/* Feed & WS status */}
        <span className="inline-flex items-center gap-1.5 px-1 shrink-0 whitespace-nowrap">
          <span
            data-testid="ws-status-dot"
            title={wsConnected ? "WebSocket подключён" : "WebSocket переподключается"}
            aria-label={wsConnected ? "WebSocket подключён" : "WebSocket переподключается"}
            className={`h-1.5 w-1.5 rounded-full shrink-0 ${
              wsConnected ? "bg-[#22C55E]" : "bg-[#F59E0B] animate-pulse"
            }`}
          />
          <span
            data-testid={stale ? "feed-stale-badge" : "statusbar-feed-label"}
            className={`text-[10.5px] ${feedTextClass}`}
          >
            {feedLabel}
          </span>
        </span>

        {/* Session Guard & Trades counter */}
        {sessionStatus && sessionMeta && (
          <>
            <span className="h-3 w-px bg-[var(--border-subtle)] shrink-0" aria-hidden="true" />
            <span
              data-testid="session-guard-badge"
              title={
                sessionStatus.minutes_to_close !== null
                  ? `${sessionStatus.label_ru} · до закрытия ${sessionStatus.minutes_to_close} мин`
                  : sessionStatus.label_ru
              }
              className={`inline-flex items-center gap-1 text-[10.5px] shrink-0 whitespace-nowrap ${sessionMeta.className}`}
            >
              <span className={`h-1.5 w-1.5 rounded-full ${sessionMeta.dotClassName}`} />
              <span>{sessionMeta.label}</span>
            </span>
            <span
              data-testid="trades-counter"
              title={`Сделки за текущий торговый день: ${sessionStatus.trades_today}/${sessionStatus.max_trades_per_day}`}
              className="text-[10.5px] font-num text-[var(--text-muted)] shrink-0 whitespace-nowrap"
            >
              <span className="sr-only">Сделок: </span>
              {sessionStatus.trades_today}/{sessionStatus.max_trades_per_day}
            </span>
          </>
        )}

        {/* Subtle Refresh MOEX ghost button */}
        {onRefreshMarket && (
          <button
            type="button"
            onClick={onRefreshMarket}
            disabled={refreshingMarket}
            title={lastBarTitle}
            aria-label="Обновить MOEX"
            data-testid="btn-refresh-moex"
            className="h-5 w-5 rounded border border-transparent hover:bg-white/[0.06] text-[var(--text-muted)] hover:text-[var(--text-primary)] inline-flex items-center justify-center shrink-0 cursor-pointer disabled:opacity-40"
          >
            <RefreshCw
              className={`h-3 w-3 shrink-0 ${refreshingMarket ? "animate-spin text-[var(--text-primary)]" : ""}`}
              strokeWidth={1.5}
            />
            <span className="sr-only">Обновить MOEX</span>
          </button>
        )}

        {/* Reconciliation status */}
        {reconciliationStatus && (
          <>
            <span className="h-3 w-px bg-[var(--border-subtle)] shrink-0" aria-hidden="true" />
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
              className={`h-5 px-1.5 rounded border border-transparent text-[10.5px] font-medium inline-flex items-center gap-1 whitespace-nowrap shrink-0 cursor-pointer disabled:opacity-50 hover:bg-white/[0.06] ${
                reconciliationStatus.status === "DRIFT_DETECTED"
                  ? "text-[#F59E0B]"
                  : reconciliationStatus.status === "ERROR"
                    ? "text-[#EF4444]"
                    : "text-[#22C55E]"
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
            </button>
          </>
        )}

        {/* Ping & clock drift telemetry */}
        {showTelemetry && (
          <>
            <span className="h-3 w-px bg-[var(--border-subtle)] shrink-0" aria-hidden="true" />
            <span
              data-testid="health-telemetry-pill"
              title={`WS ping: ${wsPingMs ?? "—"} мс · Возраст тика: ${quoteAgeSec ?? "—"} с · Дрейф часов: ${clockDriftMs ?? "—"} мс`}
              className="inline-flex items-center gap-1.5 text-[10px] font-mono tabular-nums text-[var(--text-muted)] whitespace-nowrap shrink-0"
            >
              {wsPingMs !== null && (
                <span data-testid="ws-ping-badge">{Math.round(wsPingMs)} мс</span>
              )}
              {hasDrift && (
                <span data-testid="clock-drift-badge" className="text-[#F59E0B] font-semibold">
                  Δ{Math.round((clockDriftMs ?? 0) / 1000)}с
                </span>
              )}
            </span>
          </>
        )}
      </div>

      {/* Right: Autopilot, Modules, Hotkeys, Local LLM/RAM, Settings */}
      <div className="flex items-center gap-1 shrink-0">
        {onOpenNotifications && <button type="button" data-testid="statusbar-notifications" onClick={onOpenNotifications} className="h-5 px-1.5 rounded hover:bg-white/[0.06] font-num">События{unreadNotifications > 0 ? ` · ${unreadNotifications}` : ""}</button>}
        {onOpenAutopilot && (
          <button
            type="button"
            onClick={onOpenAutopilot}
            data-testid="statusbar-autopilot-btn"
            title={
              autopilotPaused
                ? `Автопилот на паузе (${autopilotActiveCount} ботов) — нажмите для открытия`
                : `Автопилот: ${autopilotActiveCount} активных — нажмите для открытия`
            }
            className="h-5 px-1.5 rounded border border-transparent hover:bg-white/[0.06] text-[10.5px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] inline-flex items-center gap-1.5 whitespace-nowrap cursor-pointer shrink-0"
          >
            <Bot className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
            <span
              className={`h-1.5 w-1.5 rounded-full shrink-0 ${
                autopilotPaused
                  ? "bg-[#F59E0B]"
                  : autopilotActiveCount > 0
                    ? "bg-[#22C55E]"
                    : "bg-[#71717A]"
              }`}
            />
            <span className="font-num">Автопилот: {autopilotActiveCount} акт.</span>
          </button>
        )}

        {(onOpenExtensionsHub || activeModulesCount !== undefined || activeProfile) && (
          <button
            type="button"
            onClick={onOpenExtensionsHub}
            data-testid="topbar-modules-btn"
            data-status-modules="true"
            title={
              activeModulesCount !== undefined && totalModulesCount !== undefined
                ? `Профиль и модули (${activeModulesCount}/${totalModulesCount})`
                : "Управление модулями, профилями, хранилищем и Python SDK"
            }
            className="h-5 px-1.5 rounded border border-transparent hover:bg-white/[0.06] text-[10.5px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] inline-flex items-center gap-1 whitespace-nowrap cursor-pointer shrink-0 max-w-[160px]"
          >
            <Blocks className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
            <span className="truncate">{modulesLabel}</span>
          </button>
        )}

        {(onOpenModelHub || effectiveHardware || modelHubStatus) && (
          <button
            type="button"
            onClick={onOpenModelHub}
            data-testid="model-hub-card"
            title={effectiveHardware ? `${modelTitle} · ${ramTooltip}` : modelTitle}
            className="h-5 px-1.5 rounded border border-transparent hover:bg-white/[0.06] text-[10.5px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] inline-flex items-center gap-1.5 whitespace-nowrap cursor-pointer shrink-0 max-w-[260px]"
          >
            <Cpu className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
            <span className={`h-1.5 w-1.5 rounded-full shrink-0 ${slotBadge.dotClass}`} />
            <span
              data-testid="copilot-provider-badge"
              title={modelTitle}
              className="truncate"
            >
              {modelHubStatus?.active_model_name ?? slotBadge.label}
            </span>
            {effectiveHardware && (
              <span
                data-testid="statusbar-ram-indicator"
                title={ramTooltip}
                className="text-[var(--text-muted)] font-num shrink-0"
              >
                ·{" "}
                {effectiveHardware.process_rss_mb !== null &&
                effectiveHardware.process_rss_mb !== undefined
                  ? `${Math.round(effectiveHardware.process_rss_mb)} МБ`
                  : `RAM ${formatGb(effectiveHardware.ram_used_gb)}`}
              </span>
            )}
          </button>
        )}

        {onOpenHotkeysModal && (
          <button
            type="button"
            onClick={onOpenHotkeysModal}
            aria-label="Горячие клавиши"
            title="Настройка горячих клавиш"
            data-testid="topbar-hotkeys-btn"
            className="h-5 w-5 rounded border border-transparent hover:bg-white/[0.06] text-[var(--text-secondary)] hover:text-[var(--text-primary)] inline-flex items-center justify-center cursor-pointer shrink-0"
          >
            <Keyboard className="h-3.5 w-3.5" strokeWidth={1.5} />
          </button>
        )}

        {handleSettingsClick && (
          <button
            type="button"
            onClick={handleSettingsClick}
            aria-label="Настройки"
            title="Настройки терминала и подключения"
            data-testid="statusbar-settings-btn"
            className="h-5 w-5 rounded border border-transparent hover:bg-white/[0.06] text-[var(--text-secondary)] hover:text-[var(--text-primary)] inline-flex items-center justify-center cursor-pointer shrink-0"
          >
            <Settings className="h-3.5 w-3.5" strokeWidth={1.5} />
          </button>
        )}
      </div>
    </footer>
  );
}
