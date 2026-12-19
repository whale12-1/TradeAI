import { useEffect, useState, type FormEvent } from "react";
import {
  Activity,
  Blocks,
  Command,
  Cpu,
  Flame,
  Link2,
  PanelRightOpen,
  RefreshCw,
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
  SessionGuardStatus,
} from "../types/api";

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
  simulatorEnabled?: boolean;
  sessionIsOpen?: boolean;
  onToggleSimulator?: (enabled: boolean) => Promise<void> | void;
  activeModulesCount?: number;
  totalModulesCount?: number;
  onOpenExtensionsHub?: () => void;
}

const MODE_LABELS: Record<BrokerMode, string> = {
  paper: "Paper",
  tinvest_sandbox: "T-Invest Sandbox",
  tinvest_readonly: "Read-Only",
};

const MODE_BADGE_CLASSES: Record<BrokerMode, string> = {
  paper: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  tinvest_sandbox: "border-amber-500/30 bg-amber-500/10 text-amber-300",
  tinvest_readonly: "border-sky-500/30 bg-sky-500/10 text-sky-300",
};

const SESSION_BADGE_META: Record<MoexSessionCode, { label: string; className: string }> = {
  MAIN: {
    label: "Основная",
    className: "border-emerald-500/35 bg-emerald-500/10 text-emerald-300",
  },
  MORNING: {
    label: "Утренняя · тонкий",
    className: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  },
  CLOSING_AUCTION: {
    label: "Аукцион · тонкий",
    className: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  },
  EVENING: {
    label: "Вечерняя · тонкий",
    className: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  },
  WEEKEND: {
    label: "Выходной · тонкий",
    className: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  },
  CLOSED: {
    label: "Закрыто",
    className: "border-[#2a384b] bg-[#141b24] text-[#8b9bb0]",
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
  activeModulesCount,
  totalModulesCount,
  onOpenExtensionsHub,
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
        // Fallback to /api/v1/models/status which also returns hardware telemetry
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
      <header className="h-[44px] shrink-0 border-b border-[rgba(148,163,184,0.12)] bg-[#0e1319] px-2 flex items-center gap-1.5 overflow-hidden select-none">
        {/* Brand */}
        <div className="flex items-center gap-1.5 shrink-0">
          <div className="h-6 w-6 rounded bg-emerald-500/15 border border-emerald-500/40 flex items-center justify-center text-emerald-400">
            <Activity className="h-3.5 w-3.5" />
          </div>
          <span className="text-[12.5px] font-semibold tracking-tight text-[#e6edf3] whitespace-nowrap hidden min-[1360px]:inline">
            TradeCursor
          </span>
        </div>

        <div className="h-4 w-px bg-[#1e2937] shrink-0" />

        {/* Broker Mode & Connect */}
        <div className="flex items-center gap-1.5 shrink-0">
          <span
            className={`px-1.5 py-0.5 rounded text-[10.5px] font-medium border whitespace-nowrap ${MODE_BADGE_CLASSES[brokerMode]}`}
            data-testid="broker-mode-badge"
          >
            {MODE_LABELS[brokerMode]}
          </span>
          <button
            type="button"
            onClick={onOpenConnectModal}
            title="Подключить Т-Инвестиции"
            className="h-7 px-2 rounded border border-[#1e2937] bg-[#141b24] hover:bg-[#1a2430] hover:border-teal-500/40 text-[11px] font-medium text-[#e6edf3] flex items-center gap-1 transition-colors cursor-pointer whitespace-nowrap"
            data-testid="connect-broker-btn"
          >
            <Link2 className="h-3 w-3 text-teal-400 shrink-0" />
            <span className="hidden 2xl:inline">Подключить Т-Инвестиции</span>
            <span className="2xl:hidden">Брокер</span>
          </button>
        </div>

        <div className="h-4 w-px bg-[#1e2937] shrink-0" />

        {/* Equity & Daily PnL */}
        <div className="flex items-center gap-2 shrink-0 min-w-0">
          <div className="flex items-baseline gap-1 whitespace-nowrap">
            <span className="text-[9.5px] uppercase tracking-wider text-[#5d6d82] hidden 2xl:inline">
              Капитал
            </span>
            <span className="text-[12.5px] font-semibold font-num text-[#e6edf3]" data-testid="topbar-equity">
              {formatRub(equity)}
            </span>
          </div>
          <div className="flex items-baseline gap-1 whitespace-nowrap">
            <span className="text-[9.5px] uppercase tracking-wider text-[#5d6d82] hidden 2xl:inline">
              День
            </span>
            <span className={`text-[11.5px] font-medium font-num ${pnlColor}`} data-testid="topbar-daily-pnl">
              {formatSignedRub(dailyPnl)}
              {dailyPct !== null ? ` (${formatPercent(dailyPct, true)})` : ""}
            </span>
          </div>
        </div>

        {/* Session Guard HUD & Anti-Tilt Cooldown */}
        {sessionStatus && sessionMeta && (
          <>
            <div className="h-4 w-px bg-[#1e2937] shrink-0" />
            <div className="flex items-center gap-1.5 shrink-0">
              <span
                data-testid="session-guard-badge"
                title={
                  sessionStatus.minutes_to_close !== null
                    ? `${sessionStatus.label_ru} · до закрытия ${sessionStatus.minutes_to_close} мин`
                    : sessionStatus.label_ru
                }
                className={`h-6 px-1.5 rounded border text-[10px] font-medium inline-flex items-center gap-1 whitespace-nowrap ${sessionMeta.className}`}
              >
                {sessionMeta.label}
              </span>
              <span
                data-testid="trades-counter"
                title="Сделки за текущий торговый день"
                className="text-[10.5px] font-num text-[#8b9bb0] whitespace-nowrap"
              >
                Сделок: {sessionStatus.trades_today}/{sessionStatus.max_trades_per_day}
              </span>
              {sessionStatus.cooldown_active && (
                <button
                  type="button"
                  onClick={() => {
                    setCooldownError(null);
                    setCooldownModalOpen(true);
                  }}
                  data-testid="cooldown-badge"
                  title="Анти-тильт охлаждение активно — нажмите для деталей или сброса"
                  className="h-6 px-2 rounded border border-rose-500/60 bg-rose-500/20 hover:bg-rose-500/30 text-rose-200 text-[10.5px] font-num font-semibold inline-flex items-center gap-1 whitespace-nowrap cursor-pointer animate-pulse"
                >
                  <Flame className="h-3 w-3 shrink-0" />
                  <span>Охлаждение {formatCountdown(remainingSec)}</span>
                </button>
              )}
            </div>
          </>
        )}

        {/* Right controls */}
        <div className="ml-auto flex items-center gap-1 min-w-0 shrink-0">
          {/* Compact WS connection indicator dot */}
          <span
            data-testid="ws-status-dot"
            title={wsConnected ? "WebSocket подключён" : "WebSocket переподключается"}
            aria-label={wsConnected ? "WebSocket подключён" : "WebSocket переподключается"}
            className={`h-2 w-2 rounded-full shrink-0 mx-0.5 ${
              wsConnected ? "bg-emerald-400 shadow-[0_0_5px_#10b981]" : "bg-amber-400 animate-pulse"
            }`}
          />

          {/* Command Palette hint button */}
          <button
            type="button"
            onClick={onOpenCommandPalette}
            data-testid="open-command-palette"
            title="Палитра команд (Ctrl+P)"
            aria-label="Открыть палитру команд"
            className="h-7 px-1.5 rounded border border-[#1e2937] bg-[#090c10] hover:bg-[#1a2430] hover:border-teal-500/40 text-[10.5px] font-mono text-[#8b9bb0] hover:text-[#e6edf3] flex items-center gap-1 transition-colors cursor-pointer whitespace-nowrap shrink-0"
          >
            <Command className="h-3 w-3 text-teal-400 shrink-0" />
            <span className="hidden min-[1360px]:inline">Ctrl+P</span>
          </button>

          {/* Refresh MOEX button */}
          <button
            type="button"
            onClick={onRefreshMarket}
            disabled={refreshingMarket || !onRefreshMarket}
            title={lastBarTitle}
            aria-label="Обновить MOEX"
            data-testid="btn-refresh-moex"
            className="h-7 px-1.5 min-[1360px]:px-2 rounded border border-[#1e2937] bg-[#141b24] hover:bg-[#1a2430] hover:border-teal-500/40 text-[11px] font-medium text-[#e6edf3] flex items-center gap-1 transition-colors cursor-pointer whitespace-nowrap shrink-0 disabled:opacity-55 disabled:cursor-not-allowed"
          >
            <RefreshCw className={`h-3 w-3 text-teal-400 shrink-0 ${refreshingMarket ? "animate-spin" : ""}`} />
            <span className="hidden 2xl:inline">Обновить MOEX</span>
            <span className="hidden min-[1360px]:inline 2xl:hidden">MOEX</span>
          </button>

          {/* RAM / GPU Pill & Model Hub Trigger */}
          <button
            type="button"
            onClick={handleModelHubClick}
            className="h-7 px-1.5 rounded border border-[rgba(148,163,184,0.12)] bg-[#090c10] hover:border-teal-500/40 text-[10.5px] font-num text-[#8b9bb0] hover:text-[#f1f5f9] flex items-center gap-1 transition-colors cursor-pointer whitespace-nowrap max-w-[108px] min-[1360px]:max-w-[138px] min-[1440px]:max-w-[180px] 2xl:max-w-[215px] min-w-0 shrink overflow-hidden"
            title={
              effectiveHardware
                ? `${effectiveHardware.cpu_model} · RAM ${formatGb(effectiveHardware.ram_used_gb)} / ${formatGb(effectiveHardware.ram_total_gb)} · ${primaryGpu?.name ?? "CPU"} — открыть Model Hub`
                : telemetryFailed
                  ? "Телеметрия оборудования недоступна — нажмите, чтобы открыть Model Hub"
                  : "Открыть Model Hub"
            }
            data-testid="hardware-pill"
          >
            <Cpu className="h-3 w-3 text-teal-400 shrink-0" />
            {effectiveHardware ? (
              <span className="truncate">
                {formatGb(effectiveHardware.ram_used_gb).replace(/\u00A0ГБ$/, "")}/{formatGb(effectiveHardware.ram_total_gb)} · {gpuLabel}
              </span>
            ) : (
              <span className="truncate">{telemetryFailed ? "RAM н/д · GPU н/д" : "RAM — · GPU —"}</span>
            )}
          </button>

          <button
            type="button"
            onClick={handleModelHubClick}
            className="h-7 px-1.5 min-[1360px]:px-2 rounded border border-[rgba(148,163,184,0.14)] bg-[#131a22] hover:border-teal-500/40 text-[11px] font-medium text-[#f1f5f9] flex items-center gap-1 transition-colors cursor-pointer whitespace-nowrap shrink-0"
            title="Открыть Model Hub (1 активный LLM-слот)"
            data-testid="topbar-models-btn"
          >
            Модели
          </button>

          <button
            type="button"
            onClick={onOpenExtensionsHub}
            className="h-7 px-1.5 min-[1360px]:px-2 rounded border border-[rgba(148,163,184,0.14)] bg-[#131a22] hover:border-teal-500/40 text-[11px] font-medium text-[#f1f5f9] flex items-center gap-1 transition-colors cursor-pointer whitespace-nowrap shrink-0"
            title="Управление модулями, профилями, хранилищем и Python SDK"
            data-testid="topbar-modules-btn"
          >
            <Blocks className="h-3 w-3 text-teal-400 shrink-0" />
            <span>
              {activeModulesCount !== undefined && totalModulesCount !== undefined
                ? `Модули ${activeModulesCount}/${totalModulesCount}`
                : "Модули"}
            </span>
          </button>

          {!copilotOpen && (
            <button
              type="button"
              onClick={handleCopilotOpen}
              className="h-7 w-7 rounded border border-[#1e2937] bg-[#141b24] hover:border-teal-500/40 flex items-center justify-center text-[#8b9bb0] hover:text-[#e6edf3] cursor-pointer shrink-0"
              title="Открыть AI Copilot (Ctrl+K)"
              aria-label="Открыть AI Copilot"
            >
              <PanelRightOpen className="h-3.5 w-3.5" />
            </button>
          )}

          {/* Kill Switch */}
          <button
            type="button"
            onClick={onToggleKillSwitch}
            disabled={killSwitchBusy}
            aria-pressed={tradingHalted}
            data-testid="kill-switch-btn"
            className={`h-7 px-2 rounded text-[11px] font-semibold flex items-center gap-1 border transition-colors cursor-pointer whitespace-nowrap shrink-0 disabled:opacity-60 ${
              tradingHalted
                ? "bg-red-600 border-red-400 text-white shadow-[0_0_12px_rgba(239,68,68,0.4)] hover:bg-red-500"
                : "bg-red-500/15 border-red-500/40 text-red-300 hover:bg-red-500/25"
            }`}
          >
            {tradingHalted ? (
              <>
                <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
                <span>Kill Switch · Стоп</span>
              </>
            ) : (
              <>
                <ShieldCheck className="h-3.5 w-3.5 shrink-0" />
                <span>Kill Switch</span>
              </>
            )}
          </button>
        </div>
      </header>

      {/* Anti-Tilt Cooldown Mini-Modal */}
      {cooldownModalOpen && sessionStatus && (
        <div
          className="fixed inset-0 z-50 bg-black/65 backdrop-blur-[1px] flex items-center justify-center px-4"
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
            className="w-full max-w-[400px] rounded-lg border border-rose-500/40 bg-[#0e141c] shadow-2xl shadow-black/70 overflow-hidden"
          >
            <div className="px-4 py-3 border-b border-[#1e2937] bg-[#141b24] flex items-center justify-between">
              <div className="flex items-center gap-2 text-rose-300">
                <Flame className="h-4 w-4 shrink-0" />
                <h2 className="text-[13px] font-semibold">Анти-тильт охлаждение</h2>
              </div>
              <button
                type="button"
                onClick={() => setCooldownModalOpen(false)}
                aria-label="Закрыть"
                className="text-[#8b9bb0] hover:text-[#e6edf3] cursor-pointer"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="p-4 space-y-3 text-[12px]">
              <div className="grid grid-cols-2 gap-2">
                <div className="rounded border border-[#1e2937] bg-[#090c10] p-2.5">
                  <div className="text-[10px] text-[#5d6d82] uppercase">Серия убытков</div>
                  <div className="mt-0.5 text-[14px] font-num font-semibold text-rose-300">
                    {sessionStatus.consecutive_losses} / {sessionStatus.cooldown_losses_trigger}
                  </div>
                </div>
                <div className="rounded border border-[#1e2937] bg-[#090c10] p-2.5">
                  <div className="text-[10px] text-[#5d6d82] uppercase">Осталось</div>
                  <div className="mt-0.5 text-[14px] font-num font-semibold text-amber-300">
                    {formatCountdown(remainingSec)}
                  </div>
                </div>
              </div>

              {sessionStatus.overnight_cash_hint && (
                <div
                  data-testid="overnight-cash-hint"
                  className="rounded border border-amber-500/35 bg-amber-500/10 p-2.5 text-[11px] text-amber-200 leading-relaxed"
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
                  className="w-full h-8 px-2.5 rounded bg-[#090c10] border border-[#2a384b] focus:border-rose-500/60 focus:outline-none text-[12px] text-[#e6edf3] placeholder:text-[#5d6d82]"
                />
                {cooldownError && (
                  <div className="text-[11px] text-rose-300">{cooldownError}</div>
                )}
                <div className="flex items-center justify-end gap-2 pt-1">
                  <button
                    type="button"
                    onClick={() => setCooldownModalOpen(false)}
                    className="h-7 px-3 rounded border border-[#1e2937] bg-[#141b24] text-[11px] text-[#8b9bb0] hover:text-[#e6edf3] cursor-pointer"
                  >
                    Оставить паузу
                  </button>
                  <button
                    type="submit"
                    disabled={!canResetCooldown}
                    data-testid="cooldown-reset-submit"
                    className="h-7 px-3 rounded border border-rose-500/50 bg-rose-500/20 hover:bg-rose-500/30 text-[11px] font-semibold text-rose-200 cursor-pointer disabled:opacity-45 disabled:cursor-not-allowed"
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
