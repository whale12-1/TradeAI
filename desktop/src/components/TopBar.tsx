import { Activity, Cpu, Link2, PanelRightOpen, RefreshCw, ShieldAlert, ShieldCheck } from "lucide-react";
import {
  decimalSign,
  formatDateShort,
  formatGb,
  formatPercent,
  formatRub,
  formatSignedRub,
  formatTimeShort,
} from "../lib/format";
import type { BrokerMode, HardwareTelemetry, PortfolioSummary } from "../types/api";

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

function shortenGpuName(name: string): string {
  const cleaned = name
    .replace(/AMD\s+/gi, "")
    .replace(/NVIDIA\s+/gi, "")
    .replace(/Intel\(R\)\s+/gi, "")
    .replace(/\s+Graphics/gi, "")
    .replace(/\s+Radeon\s+/gi, " ")
    .trim();
  return cleaned.length > 14 ? `${cleaned.slice(0, 14).trim()}…` : cleaned;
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
}: TopBarProps) {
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

  const primaryGpu = hardware?.gpus[0] ?? null;
  const gpuLabel = primaryGpu ? shortenGpuName(primaryGpu.name) : "CPU";
  const lastBarTitle = lastBarTs
    ? `Обновить свечи MOEX (последний бар: ${formatDateShort(lastBarTs)} ${formatTimeShort(lastBarTs)})`
    : "Обновить свечи MOEX";

  return (
    <header className="h-[44px] shrink-0 border-b border-[#1e2937] bg-[#10151d] px-2.5 flex items-center gap-2 overflow-hidden select-none">
      {/* Brand */}
      <div className="flex items-center gap-2 shrink-0">
        <div className="h-6 w-6 rounded bg-emerald-500/15 border border-emerald-500/40 flex items-center justify-center text-emerald-400">
          <Activity className="h-3.5 w-3.5" />
        </div>
        <span className="text-[13px] font-semibold tracking-tight text-[#e6edf3] whitespace-nowrap">
          TradeCursor
        </span>
      </div>

      <div className="h-4 w-px bg-[#1e2937] shrink-0" />

      {/* Broker Mode & Connect */}
      <div className="flex items-center gap-2 shrink-0">
        <span
          className={`px-2 py-0.5 rounded text-[11px] font-medium border whitespace-nowrap ${MODE_BADGE_CLASSES[brokerMode]}`}
          data-testid="broker-mode-badge"
        >
          {MODE_LABELS[brokerMode]}
        </span>
        <button
          type="button"
          onClick={onOpenConnectModal}
          className="h-7 px-2.5 rounded border border-[#1e2937] bg-[#141b24] hover:bg-[#1a2430] hover:border-teal-500/40 text-[11px] font-medium text-[#e6edf3] flex items-center gap-1.5 transition-colors cursor-pointer whitespace-nowrap"
          data-testid="connect-broker-btn"
        >
          <Link2 className="h-3 w-3 text-teal-400 shrink-0" />
          Подключить Т-Инвестиции
        </button>
      </div>

      <div className="h-4 w-px bg-[#1e2937] shrink-0" />

      {/* Equity & Daily PnL */}
      <div className="flex items-center gap-3 shrink-0 min-w-0">
        <div className="flex items-baseline gap-1.5 whitespace-nowrap">
          <span className="text-[10px] uppercase tracking-wider text-[#5d6d82]">Капитал</span>
          <span className="text-[13px] font-semibold font-num text-[#e6edf3]" data-testid="topbar-equity">
            {formatRub(equity)}
          </span>
        </div>
        <div className="flex items-baseline gap-1.5 whitespace-nowrap">
          <span className="text-[10px] uppercase tracking-wider text-[#5d6d82]">День</span>
          <span className={`text-[12px] font-medium font-num ${pnlColor}`} data-testid="topbar-daily-pnl">
            {formatSignedRub(dailyPnl)}
            {dailyPct !== null ? ` (${formatPercent(dailyPct, true)})` : ""}
          </span>
        </div>
      </div>

      {/* Right controls */}
      <div className="ml-auto flex items-center gap-1.5 shrink-0">
        {/* Refresh MOEX button */}
        <button
          type="button"
          onClick={onRefreshMarket}
          disabled={refreshingMarket || !onRefreshMarket}
          title={lastBarTitle}
          aria-label="Обновить MOEX"
          data-testid="btn-refresh-moex"
          className="h-7 px-2 rounded border border-[#1e2937] bg-[#141b24] hover:bg-[#1a2430] hover:border-teal-500/40 text-[11px] font-medium text-[#e6edf3] flex items-center gap-1.5 transition-colors cursor-pointer whitespace-nowrap disabled:opacity-55 disabled:cursor-not-allowed"
        >
          <RefreshCw className={`h-3 w-3 text-teal-400 shrink-0 ${refreshingMarket ? "animate-spin" : ""}`} />
          <span>Обновить MOEX</span>
        </button>

        {/* WebSocket dot */}
        <div
          className="flex items-center gap-1.5 px-2 h-7 rounded border border-[#1e2937] bg-[#090c10] text-[10px] font-medium text-[#8b9bb0] whitespace-nowrap"
          title={wsConnected ? "WebSocket /ws/market подключён" : "WebSocket переподключается"}
        >
          <span
            className={`h-1.5 w-1.5 rounded-full ${
              wsConnected ? "bg-emerald-400 shadow-[0_0_6px_#10b981]" : "bg-amber-400 animate-pulse"
            }`}
          />
          <span>{wsConnected ? "LIVE" : "SYNC"}</span>
        </div>

        {/* RAM / GPU Pill & Model Hub Trigger */}
        <button
          type="button"
          onClick={handleModelHubClick}
          className="h-7 px-2 rounded border border-[#1e2937] bg-[#090c10] hover:border-teal-500/40 text-[11px] font-num text-[#8b9bb0] hover:text-[#e6edf3] flex items-center gap-1.5 transition-colors cursor-pointer whitespace-nowrap max-w-[165px] 2xl:max-w-[215px] overflow-hidden"
          title={
            hardware
              ? `${hardware.cpu_model} · RAM ${formatGb(hardware.ram_used_gb)} / ${formatGb(hardware.ram_total_gb)} · ${primaryGpu?.name ?? "CPU"} — открыть Model Hub`
              : "Открыть Model Hub"
          }
          data-testid="hardware-pill"
        >
          <Cpu className="h-3 w-3 text-teal-400 shrink-0" />
          {hardware ? (
            <span className="truncate">
              {formatGb(hardware.ram_used_gb).replace(/\u00A0ГБ$/, "")}/{formatGb(hardware.ram_total_gb)} · {gpuLabel}
            </span>
          ) : (
            <span>RAM — · GPU —</span>
          )}
        </button>

        <button
          type="button"
          onClick={handleModelHubClick}
          className="h-7 px-2 rounded border border-[#1e2937] bg-[#141b24] hover:border-teal-500/40 text-[11px] font-medium text-[#e6edf3] hidden 2xl:flex items-center gap-1 transition-colors cursor-pointer whitespace-nowrap"
          title="Открыть Model Hub (1 активный LLM-слот)"
          data-testid="topbar-models-btn"
        >
          Модели
        </button>

        {!copilotOpen && (
          <button
            type="button"
            onClick={handleCopilotOpen}
            className="h-7 w-7 rounded border border-[#1e2937] bg-[#141b24] hover:border-teal-500/40 flex items-center justify-center text-[#8b9bb0] hover:text-[#e6edf3] cursor-pointer"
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
          className={`h-7 px-2.5 rounded text-[11px] font-semibold flex items-center gap-1.5 border transition-colors cursor-pointer whitespace-nowrap disabled:opacity-60 ${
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
  );
}
