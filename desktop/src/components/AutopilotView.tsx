import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  Activity,
  Bot,
  Lock,
  Pause,
  Play,
  Plus,
  RefreshCw,
  Rocket,
  ShieldCheck,
  Trash2,
  X,
} from "lucide-react";
import {
  createAutopilotBot,
  deleteAutopilotBot,
  deploySandboxBondsPreset,
  deploySandboxCommoditiesPreset,
  deploySandboxEquitiesPreset,
  deploySandboxFortsPreset,
  deploySandboxNeoIntradayPreset,
  deploySandboxPairsPreset,
  deploySandboxPortableAlphaPreset,
  fetchAutopilotStatus,
  fetchBasisRadar,
  pauseAutopilot,
  resumeAutopilot,
  updateAutopilotBot,
  updateAutopilotPortfolioRisk,
} from "../lib/api";
import { formatPrice, formatTimeShort } from "../lib/format";
import type {
  AutopilotBasisRadarResponse,
  AutopilotBot,
  AutopilotExecutionMode,
  AutopilotMlMode,
  AutopilotStatus,
  BrokerMode,
  Timeframe,
} from "../types/api";
import { Badge, Button, type BadgeVariant } from "./ui";

const STRATEGY_OPTIONS = [
  { id: "forts_tsmom_continuous", label: "FORTS TSMOM Continuous (CTA, SHADOW)" },
  { id: "forts_carry_trend", label: "FORTS Carry-Trend (асимметр.)" },
  { id: "pairs_zscore_reversion", label: "Парный Z-Score (стат-арб)" },
  { id: "tqbr_cross_sectional_momentum", label: "TQBR Кросс-секционный моментум (1D)" },
  { id: "tqbr_ibs_mean_reversion", label: "TQBR IBS Выкуп паники (1D)" },
  { id: "bond_carry_rotation", label: "Ротация ОФЗ (Carry + Trend)" },
  { id: "passive_pullback_reversion", label: "Пассивный откат (Limit Pullback)" },
  { id: "adaptive_multi_layer_swing", label: "Adaptive Multi-Layer Swing (1D)" },
  { id: "volatility_squeeze", label: "Volatility Squeeze" },
  { id: "donchian_breakout", label: "Donchian Breakout" },
  { id: "neo_intraday_momentum", label: "Neo Intraday Momentum (SPB 15m/1h)" },
  { id: "composite_regime_orchestrator", label: "Composite Regime Orchestrator" },
  { id: "keltner_impulse", label: "Keltner Impulse" },
  { id: "breakout_retest", label: "Breakout Retest" },
  { id: "exhaustion_reversion", label: "Exhaustion Reversion" },
  { id: "regime_swing_pullback", label: "Regime Swing Pullback" },
  { id: "vwap_pullback", label: "VWAP Pullback" },
  { id: "mean_reversion_zscore", label: "Mean Reversion Z-Score" },
];

const DEFAULT_FORTS_TICKERS = "IMOEXF, CNYRUBF, USDRUBF, GLDRUBF, EURRUBF, SBERF, GAZPF";

export interface AutopilotViewProps {
  brokerMode: BrokerMode;
  killSwitchActive: boolean;
  onStatusChange?: (status: AutopilotStatus) => void;
  onEvent?: (kind: "ok" | "warn" | "info", message: string) => void;
}

function formatUptime(sec: number): string {
  const s = Math.max(0, Math.floor(sec));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (h > 0) return `${h}ч ${m}м`;
  if (m > 0) return `${m}м ${s % 60}с`;
  return `${s}с`;
}

export function AutopilotView({
  brokerMode,
  killSwitchActive,
  onStatusChange,
  onEvent,
}: AutopilotViewProps) {
  const [status, setStatus] = useState<AutopilotStatus | null>(null);
  const [basisRadar, setBasisRadar] = useState<AutopilotBasisRadarResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [addOpen, setAddOpen] = useState(false);

  // Form state for hot-adding a bot
  const [strategyId, setStrategyId] = useState("volatility_squeeze");
  const [timeframe, setTimeframe] = useState<Timeframe>("1d");
  const [tickersInput, setTickersInput] = useState(DEFAULT_FORTS_TICKERS);
  const [executionMode, setExecutionMode] = useState<AutopilotExecutionMode>("limit_pullback");
  const [riskPct, setRiskPct] = useState("0.75");
  const [mlMode, setMlMode] = useState<AutopilotMlMode>("off");
  const [mlMinProb, setMlMinProb] = useState("0.50");
  const [botMode, setBotMode] = useState<"SHADOW" | "PAPER">("SHADOW");

  const isLiveBlocked = brokerMode === "tinvest_live";

  const refresh = useCallback(async () => {
    try {
      const next = await fetchAutopilotStatus();
      setStatus(next);
      onStatusChange?.(next);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось загрузить статус автопилота");
    } finally {
      setLoading(false);
    }
    try {
      const radar = await fetchBasisRadar(12);
      setBasisRadar(radar);
    } catch {
      // Non-critical telemetry strip: keep UI responsive if basis radar is unavailable.
    }
  }, [onStatusChange]);

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => {
      void refresh();
    }, 10000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  const handleTogglePause = async () => {
    if (!status) return;
    setBusy(true);
    setError(null);
    try {
      const next = status.autopilot_paused ? await resumeAutopilot() : await pauseAutopilot();
      setStatus(next);
      onStatusChange?.(next);
      onEvent?.(
        next.autopilot_paused ? "warn" : "ok",
        next.autopilot_paused ? "Автопилот поставлен на паузу" : "Автопилот возобновлён",
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка переключения автопилота");
    } finally {
      setBusy(false);
    }
  };

  const handleDeployPreset = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await deploySandboxFortsPreset();
      onEvent?.(
        "ok",
        `Флот FORTS 1D развёрнут (добавлено ${res.created_count}, всего ${res.total_bots})`,
      );
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось развернуть пресет FORTS 1D");
    } finally {
      setBusy(false);
    }
  };

  const handleDeployNeoPreset = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await deploySandboxNeoIntradayPreset();
      onEvent?.(
        "info",
        `Пресет Neo Intraday (SHADOW) развёрнут (добавлено ${res.created_count}, всего ${res.total_bots})`,
      );
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось развернуть пресет Neo Intraday");
    } finally {
      setBusy(false);
    }
  };

  const handleDeployBondsPreset = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await deploySandboxBondsPreset();
      onEvent?.(
        "ok",
        `Пресет ОФЗ (Ротация) развёрнут (добавлено ${res.created_count}, всего ${res.total_bots})`,
      );
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось развернуть пресет ОФЗ");
    } finally {
      setBusy(false);
    }
  };

  const handleSetVolTarget = async (volPct: string) => {
    setBusy(true);
    setError(null);
    try {
      const enabled = volPct !== "0";
      const next = await updateAutopilotPortfolioRisk({
        vol_target_enabled: enabled,
        target_annual_vol_pct: volPct,
      });
      setStatus(next);
      onStatusChange?.(next);
      onEvent?.(
        "info",
        enabled ? `Vol-Targeting включён (${volPct}% годовых)` : "Vol-Targeting выключен",
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось обновить Vol-Targeting");
    } finally {
      setBusy(false);
    }
  };

  const handleSetAllocationMode = async (mode: "equal" | "risk_parity") => {
    setBusy(true);
    setError(null);
    try {
      const next = await updateAutopilotPortfolioRisk({ allocation_mode: mode });
      setStatus(next);
      onStatusChange?.(next);
      onEvent?.(
        "info",
        mode === "risk_parity"
          ? "Аллокация: Risk Parity (обратно пропорционально 60д волатильности)"
          : "Аллокация: Равные веса",
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось обновить режим аллокации");
    } finally {
      setBusy(false);
    }
  };

  const handleToggleCashOverlay = async () => {
    const current = status?.portfolio_risk?.cash_overlay_enabled ?? false;
    setBusy(true);
    setError(null);
    try {
      const next = await updateAutopilotPortfolioRisk({
        cash_overlay_enabled: !current,
      });
      setStatus(next);
      onStatusChange?.(next);
      onEvent?.(
        "info",
        !current ? "Cash-Overlay (LQDT 80%) включён" : "Cash-Overlay (LQDT 80%) выключен",
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось обновить Cash-Overlay");
    } finally {
      setBusy(false);
    }
  };

  const handleDeployEquitiesPreset = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await deploySandboxEquitiesPreset();
      onEvent?.(
        "ok",
        `Пресет Акции TQBR + Carry-Trend развёрнут (добавлено ${res.created_count}, всего ${res.total_bots})`,
      );
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось развернуть пресет Акции TQBR");
    } finally {
      setBusy(false);
    }
  };

  const handleDeployPairsPreset = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await deploySandboxPairsPreset();
      onEvent?.(
        "ok",
        `Пресет Пары развёрнут (добавлено ${res.created_count}, всего ${res.total_bots})`,
      );
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось развернуть пресет Пары");
    } finally {
      setBusy(false);
    }
  };

  const handleDeployCommoditiesPreset = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await deploySandboxCommoditiesPreset();
      onEvent?.(
        "ok",
        `Пресет Товары FORTS развёрнут в SHADOW (добавлено ${res.created_count}, всего ${res.total_bots})`,
      );
      await refresh();
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Не удалось развернуть пресет Товары FORTS",
      );
    } finally {
      setBusy(false);
    }
  };

  const handleDeployPortableAlphaPreset = async () => {
    if (isLiveBlocked) return;
    setBusy(true);
    setError(null);
    try {
      const res = await deploySandboxPortableAlphaPreset();
      onEvent?.(
        "ok",
        `Portable Alpha (4 ноги) развёрнут: Risk Parity, VT ${res.target_annual_vol_pct ?? "12"}% (добавлено ${res.created_count}, всего ${res.total_bots})`,
      );
      await refresh();
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Не удалось развернуть пресет Portable Alpha",
      );
    } finally {
      setBusy(false);
    }
  };

  const handleAddBot = async (e: FormEvent) => {
    e.preventDefault();
    const tickers = tickersInput
      .split(",")
      .map((s) => s.trim().toUpperCase())
      .filter(Boolean);
    if (tickers.length === 0) {
      setError("Укажите хотя бы один тикер.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const created = await createAutopilotBot({
        strategy_id: strategyId,
        timeframe,
        tickers,
        execution_mode: executionMode,
        risk_pct: riskPct,
        ml_mode: mlMode,
        ml_min_prob: mlMinProb,
        mode: isLiveBlocked ? "SHADOW" : botMode,
      });
      onEvent?.("ok", `Бот ${created.name_ru} добавлен без перезапуска`);
      setAddOpen(false);
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось добавить бота");
    } finally {
      setBusy(false);
    }
  };

  const handleToggleBotMode = async (bot: AutopilotBot) => {
    setBusy(true);
    setError(null);
    try {
      const nextMode = bot.mode === "PAUSED" || bot.mode === "STOPPED" ? "SHADOW" : "PAUSED";
      await updateAutopilotBot(bot.bot_id, { mode: nextMode });
      onEvent?.("info", `Бот ${bot.bot_id} переведён в ${nextMode}`);
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось обновить режим бота");
    } finally {
      setBusy(false);
    }
  };

  const handlePromoteSandbox = async (bot: AutopilotBot) => {
    if (isLiveBlocked) return;
    setBusy(true);
    setError(null);
    try {
      const nextMode = bot.mode === "PAPER" ? "SHADOW" : "PAPER";
      await updateAutopilotBot(bot.bot_id, { mode: nextMode });
      onEvent?.("ok", `Бот ${bot.bot_id}: режим ${nextMode}`);
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось сменить режим бота");
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteBot = async (botId: string) => {
    setBusy(true);
    setError(null);
    try {
      await deleteAutopilotBot(botId);
      onEvent?.("info", `Бот ${botId} удалён из автопилота`);
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось удалить бота");
    } finally {
      setBusy(false);
    }
  };

  const envLabel =
    brokerMode === "tinvest_live"
      ? "LIVE (ЗАБЛОКИРОВАНО)"
      : brokerMode === "tinvest_sandbox"
        ? "SANDBOX"
        : brokerMode === "tinvest_readonly"
          ? "READ-ONLY"
          : "PAPER";

  const envTone: BadgeVariant =
    brokerMode === "tinvest_live"
      ? "negative"
      : brokerMode === "tinvest_sandbox"
        ? "warning"
        : brokerMode === "tinvest_readonly"
          ? "accent"
          : "positive";

  return (
    <section
      data-testid="autopilot-view"
      className="flex-1 min-h-0 min-w-0 flex flex-col bg-[var(--bg-canvas)] text-[var(--text-primary)] overflow-hidden"
    >
      {/* Block 1: Fleet Header */}
      <div className="shrink-0 bg-[var(--bg-surface)] border-b border-[var(--border-subtle)] px-4 py-2.5 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0">
          <div className="flex items-center gap-2">
            <Bot className="h-4 w-4 text-[var(--text-secondary)]" strokeWidth={1.5} />
            <h1 className="text-[13px] font-semibold tracking-tight">Автопилот</h1>
          </div>

          <Badge variant={status?.autopilot_paused ? "warning" : "positive"}>
            <span
              className={`h-1.5 w-1.5 rounded-full ${
                status?.autopilot_paused ? "bg-[#F59E0B]" : "bg-[#22C55E]"
              }`}
            />
            {status?.autopilot_paused ? "На паузе" : "Активен"}
          </Badge>

          <Badge variant={envTone}>
            {isLiveBlocked && <Lock className="h-3 w-3 inline" strokeWidth={1.5} />}
            {envLabel}
          </Badge>

          {status && (
            <div className="hidden md:flex items-center gap-3 text-[11px] text-[var(--text-muted)] font-num">
              <span>Аптайм: {formatUptime(status.uptime_sec)}</span>
              <span>Циклы: {status.cycles_count}</span>
              <span>
                Активных: <strong className="text-[var(--text-primary)]">{status.active_bots_count}</strong>
              </span>
              {status.last_cycle_at && (
                <span>Обновлено: {formatTimeShort(status.last_cycle_at)}</span>
              )}
            </div>
          )}
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          <Button
            variant="ghost"
            size="sm"
            onClick={() => void refresh()}
            disabled={busy}
            title="Обновить статус автопилота"
          >
            <RefreshCw className="h-3.5 w-3.5" strokeWidth={1.5} />
          </Button>
          <Button
            variant="secondary"
            size="sm"
            data-testid="autopilot-toggle-btn"
            onClick={() => void handleTogglePause()}
            disabled={busy || (!status?.autopilot_paused && killSwitchActive)}
          >
            {status?.autopilot_paused ? (
              <>
                <Play className="h-3.5 w-3.5 text-[#22C55E]" strokeWidth={1.5} />
                <span>Старт автопилота</span>
              </>
            ) : (
              <>
                <Pause className="h-3.5 w-3.5 text-[#F59E0B]" strokeWidth={1.5} />
                <span>Пауза автопилота</span>
              </>
            )}
          </Button>
          <Button
            variant="secondary"
            size="sm"
            data-testid="autopilot-deploy-neo-preset-btn"
            onClick={() => void handleDeployNeoPreset()}
            disabled={busy}
            title="Развернуть Neo Intraday в безопасном режиме SHADOW"
          >
            <Bot className="h-3.5 w-3.5 text-[var(--text-secondary)]" strokeWidth={1.5} />
            <span>Neo (SHADOW)</span>
          </Button>
          <Button
            variant="secondary"
            size="sm"
            data-testid="autopilot-deploy-bonds-preset-btn"
            onClick={() => void handleDeployBondsPreset()}
            disabled={busy}
            title="Развернуть пресет ликвидных ОФЗ-ПД (bond_carry_rotation, SHADOW)"
          >
            <ShieldCheck className="h-3.5 w-3.5 text-[#22C55E]" strokeWidth={1.5} />
            <span>ОФЗ (Ротация)</span>
          </Button>
          <Button
            variant="secondary"
            size="sm"
            data-testid="autopilot-deploy-preset-btn"
            onClick={() => void handleDeployPreset()}
            disabled={busy}
          >
            <Rocket className="h-3.5 w-3.5 text-[#3B82F6]" strokeWidth={1.5} />
            <span>Флот FORTS 1D</span>
          </Button>
          <Button
            variant="primary"
            size="sm"
            data-testid="autopilot-add-bot-btn"
            onClick={() => setAddOpen(true)}
            disabled={busy}
          >
            <Plus className="h-3.5 w-3.5" strokeWidth={1.5} />
            <span>Добавить бота</span>
          </Button>
        </div>
      </div>

      {isLiveBlocked && (
        <div className="shrink-0 px-4 py-1.5 bg-[#EF4444]/10 border-b border-[var(--border-subtle)] text-[11px] text-[#FCA5A5] flex items-center gap-2">
          <Lock className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
          <span>
            Стена AI-to-Money: в режиме <strong>tinvest_live</strong> авто-исполнение ботов жёстко
            заблокировано. Доступны только paper и tinvest_sandbox.
          </span>
        </div>
      )}

      {error && (
        <div className="shrink-0 px-4 py-1.5 bg-[#EF4444]/10 border-b border-[var(--border-subtle)] text-[11px] text-[#FCA5A5]">
          {error}
        </div>
      )}

      {/* Stage 17C: Compact Portfolio Risk & Vol-Targeting Bar */}
      <div
        data-testid="autopilot-portfolio-risk-bar"
        className="shrink-0 bg-[var(--bg-surface)] border-b border-[var(--border-subtle)] px-4 py-1.5 flex flex-wrap items-center justify-between gap-2 text-[11px]"
      >
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          <span className="text-[var(--text-muted)] whitespace-nowrap">Vol-Target:</span>
          <div className="inline-flex items-center rounded-md bg-[var(--bg-canvas)] border border-[var(--border-subtle)] p-0.5">
            {(
              [
                { value: "0", label: "Выкл" },
                { value: "10", label: "10%" },
                { value: "12", label: "12%" },
                { value: "15", label: "15%" },
              ] as const
            ).map((opt) => {
              const pr = status?.portfolio_risk;
              const activeVal = pr?.vol_target_enabled
                ? String(Math.round(Number(pr.target_annual_vol_pct)))
                : "0";
              const isSelected = activeVal === opt.value;
              return (
                <button
                  key={opt.value}
                  type="button"
                  data-testid={`vol-target-btn-${opt.value}`}
                  disabled={busy}
                  onClick={() => void handleSetVolTarget(opt.value)}
                  className={`px-2 py-0.5 rounded text-[10.5px] font-medium font-num transition-colors ${
                    isSelected
                      ? "bg-[#3B82F6]/20 text-[#93C5FD]"
                      : "text-[var(--text-secondary)] hover:bg-white/[0.06]"
                  }`}
                >
                  {opt.label}
                </button>
              );
            })}
          </div>

          <span
            data-testid="vol-target-scale-badge"
            className="text-[var(--text-secondary)] font-num whitespace-nowrap"
          >
            Scale:{" "}
            <strong className="text-[var(--text-primary)]">
              {status?.portfolio_risk?.current_vol_scale
                ? `${formatPrice(status.portfolio_risk.current_vol_scale)}×`
                : "1,00×"}
            </strong>
          </span>

          <span className="text-[var(--text-secondary)] font-num whitespace-nowrap">
            Heat:{" "}
            <strong className="text-[var(--text-primary)]">
              {status?.portfolio_risk
                ? `${formatPrice(status.portfolio_risk.current_heat_pct)}% / ${formatPrice(status.portfolio_risk.max_portfolio_heat_pct)}%`
                : "—"}
            </strong>
          </span>

          <span className="text-[var(--text-muted)] whitespace-nowrap">Аллокация:</span>
          <div
            data-testid="allocation-mode-toggle"
            className="inline-flex items-center rounded-md bg-[var(--bg-canvas)] border border-[var(--border-subtle)] p-0.5"
          >
            {(
              [
                { value: "equal", label: "Равные" },
                { value: "risk_parity", label: "Risk Parity" },
              ] as const
            ).map((opt) => {
              const activeMode = status?.portfolio_risk?.allocation_mode ?? "equal";
              const isSelected = activeMode === opt.value;
              return (
                <button
                  key={opt.value}
                  type="button"
                  data-testid={`allocation-mode-btn-${opt.value}`}
                  disabled={busy}
                  onClick={() => void handleSetAllocationMode(opt.value)}
                  className={`px-2 py-0.5 rounded text-[10.5px] font-medium transition-colors whitespace-nowrap ${
                    isSelected
                      ? "bg-[#3B82F6]/20 text-[#93C5FD]"
                      : "text-[var(--text-secondary)] hover:bg-white/[0.06]"
                  }`}
                >
                  {opt.label}
                </button>
              );
            })}
          </div>

          <button
            type="button"
            data-testid="cash-overlay-toggle-btn"
            disabled={busy || isLiveBlocked}
            onClick={() => void handleToggleCashOverlay()}
            title={
              isLiveBlocked
                ? "Заблокировано в tinvest_live"
                : "Парковать до 80% свободного кэша в LQDT (20% буфер под ГО)"
            }
            className={`px-2 py-0.5 rounded-md border text-[10.5px] font-medium transition-colors whitespace-nowrap ${
              status?.portfolio_risk?.cash_overlay_enabled
                ? "border-[#22C55E]/40 bg-[#22C55E]/12 text-[#86EFAC]"
                : "border-[var(--border-subtle)] bg-transparent text-[var(--text-secondary)] hover:bg-white/[0.06]"
            } disabled:opacity-50`}
          >
            Cash-Overlay (LQDT 80%)
            {status?.portfolio_risk?.cash_overlay_enabled ? " • ВКЛ" : ""}
          </button>
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          <Button
            variant="secondary"
            size="sm"
            data-testid="autopilot-deploy-equities-preset-btn"
            onClick={() => void handleDeployEquitiesPreset()}
            disabled={busy}
            title="Развернуть пресет Акции TQBR + FORTS Carry-Trend"
          >
            <span>Акции TQBR</span>
          </Button>
          <Button
            variant="secondary"
            size="sm"
            data-testid="autopilot-deploy-pairs-preset-btn"
            onClick={() => void handleDeployPairsPreset()}
            disabled={busy}
            title="Развернуть пресет Пары (все в SHADOW после аудита беты SBER/SBERP)"
          >
            <span>Пары</span>
          </Button>
          <Button
            variant="secondary"
            size="sm"
            data-testid="autopilot-deploy-commodities-preset-btn"
            onClick={() => void handleDeployCommoditiesPreset()}
            disabled={busy}
            title="Развернуть срочные товарные фьючерсы FORTS BR/NG/SV/GD (все в SHADOW)"
          >
            <span>Товары (BR/NG/SV/GD)</span>
          </Button>
          <Button
            variant="secondary"
            size="sm"
            data-testid="autopilot-deploy-portable-alpha-btn"
            onClick={() => void handleDeployPortableAlphaPreset()}
            disabled={busy || isLiveBlocked}
            title={
              isLiveBlocked
                ? "Заблокировано в tinvest_live (стена AI-to-Money)"
                : "Развернуть проверенный 4-ногий Portable Alpha (Risk Parity, VT 12%, LQDT 80%)"
            }
          >
            <Rocket className="h-3.5 w-3.5 text-[#3B82F6]" strokeWidth={1.5} />
            <span>Portable Alpha (4 ноги)</span>
          </Button>
        </div>
      </div>

      {/* Stage 17D: Compact Perpetual-vs-Spot Basis Radar strip */}
      <div
        data-testid="autopilot-basis-radar"
        className="shrink-0 bg-[var(--bg-canvas)] border-b border-[var(--border-subtle)] px-4 py-1 flex flex-wrap items-center justify-between gap-2 text-[10.5px]"
      >
        <div className="flex flex-wrap items-center gap-3 min-w-0">
          <span className="text-[var(--text-muted)] uppercase tracking-wider font-medium whitespace-nowrap">
            Basis Radar
          </span>
          {!basisRadar || basisRadar.pairs.length === 0 ? (
            <span className="text-[var(--text-muted)]">Ожидание котировок…</span>
          ) : (
            basisRadar.pairs.map((pair) => {
              const liveVal = pair.latest_live?.basis_pct ?? null;
              const histVal = pair.historical_1d.last_basis_pct;
              const rawVal = liveVal ?? histVal;
              const numVal = rawVal != null ? Number(rawVal) : null;
              const colorClass =
                numVal == null
                  ? "text-[var(--text-muted)]"
                  : numVal > 0
                    ? "text-[#22C55E]"
                    : numVal < 0
                      ? "text-[#EF4444]"
                      : "text-[var(--text-secondary)]";
              return (
                <span
                  key={`${pair.perp_ticker}/${pair.spot_ticker}`}
                  data-testid={`basis-pair-${pair.perp_ticker}`}
                  className="inline-flex items-center gap-1 font-num whitespace-nowrap"
                  title={
                    pair.historical_1d.avg_30d_basis_pct
                      ? `30д средн.: ${formatPrice(pair.historical_1d.avg_30d_basis_pct)}%`
                      : "Нет 30д истории"
                  }
                >
                  <span className="text-[var(--text-secondary)]">
                    {pair.perp_ticker}/{pair.spot_ticker}:
                  </span>
                  <span className={colorClass}>
                    {rawVal != null ? `${numVal != null && numVal > 0 ? "+" : ""}${formatPrice(rawVal)}%` : "—"}
                  </span>
                </span>
              );
            })
          )}
        </div>
        <div className="flex items-center gap-3 shrink-0 font-num">
          {status?.forward_test && (
            <span
              data-testid="autopilot-forward-test-badge"
              className="inline-flex items-center gap-1.5 text-[10px] text-[var(--text-secondary)] whitespace-nowrap"
              title={
                status.forward_test.frozen_at
                  ? `Заморозка параметров: ${status.forward_test.frozen_at}`
                  : "Параметры ещё не заморожены"
              }
            >
              <Badge variant={status.forward_test.ready_for_review ? "positive" : "neutral"}>
                Форвард-тест: {status.forward_test.active_trading_days}/{status.forward_test.target_days} дн.
              </Badge>
              <span>
                Fill {status.forward_test.fill_rate_pct != null ? `${formatPrice(status.forward_test.fill_rate_pct)}%` : "—"}
                {" / "}
                Slip {status.forward_test.avg_slippage_bps != null ? `${formatPrice(status.forward_test.avg_slippage_bps)} б.п.` : "—"}
              </span>
              {status.forward_test.e2c_filtered_count > 0 && (
                <span className="text-[#F59E0B]">
                  E2C: {status.forward_test.e2c_filtered_count}
                </span>
              )}
            </span>
          )}
          <span className="text-[10px] font-num text-[var(--text-muted)] whitespace-nowrap">
            Снимков: {basisRadar?.snapshots_count ?? 0}
          </span>
        </div>
      </div>

      {/* Main content stacked: Full-width Running Bots Table + Event Feed below */}
      <div className="flex-1 min-h-0 flex flex-col overflow-hidden">
        {/* Block 2: Fleet Table */}
        <div className="flex-1 min-h-0 min-w-0 flex flex-col border-b border-[var(--border-subtle)] overflow-hidden">
          <div className="h-8 shrink-0 px-3 bg-[var(--bg-surface)] border-b border-[var(--border-subtle)] flex items-center gap-1.5 text-[11px] font-medium text-[var(--text-secondary)]">
            <Activity className="h-3.5 w-3.5" strokeWidth={1.5} />
            <span>Работающие боты ({status?.bots.length ?? 0})</span>
          </div>
          <div className="flex-1 min-h-0 overflow-auto">
            {loading && !status ? (
              <div className="p-6 text-[12px] text-[var(--text-muted)]">Загрузка флота…</div>
            ) : !status || status.bots.length === 0 ? (
              <div className="p-6 text-[12px] text-[var(--text-muted)] flex flex-col items-start gap-2">
                <span>Активных ботов автопилота пока нет.</span>
                <span className="text-[11px]">
                  Нажмите «Флот FORTS 1D» для проверенного портфеля (volatility_squeeze +
                  donchian_breakout, 1d, limit_pullback, ClusterCap 1.25%) или «+ Добавить бота».
                </span>
              </div>
            ) : (
              <table className="w-full text-left border-collapse text-[11px]">
                <thead className="sticky top-0 bg-[var(--bg-surface)] border-b border-[var(--border-subtle)] text-[10.5px] text-[var(--text-muted)] uppercase tracking-wider">
                  <tr>
                    <th className="py-2 px-3 font-medium">Стратегия</th>
                    <th className="py-2 px-2 font-medium whitespace-nowrap">ТФ</th>
                    <th className="py-2 px-2 font-medium">Тикеры</th>
                    <th className="py-2 px-2 font-medium whitespace-nowrap">Слои</th>
                    <th className="py-2 px-2 font-medium whitespace-nowrap">Режим</th>
                    <th className="py-2 px-2 font-medium whitespace-nowrap">Стоп</th>
                    <th className="py-2 px-2 font-medium text-right whitespace-nowrap">Weight %</th>
                    <th className="py-2 px-2 font-medium text-right whitespace-nowrap">Fill% / Slip</th>
                    <th className="py-2 px-2 font-medium text-right whitespace-nowrap">P&amp;L</th>
                    <th className="py-2 px-3 font-medium text-right whitespace-nowrap">Управление</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-subtle)]">
                  {status.bots.map((bot) => {
                    const isActive = bot.mode === "SHADOW" || bot.mode === "PAPER";
                    const isAuto = bot.mode === "PAPER";
                    const pnlNum = Number(bot.daily_pnl_rub || 0);
                    const rawLayers = bot.active_layers ?? [];
                    const hasE2cBadge = rawLayers.some((l) => l.startsWith("E2C"));
                    const layers =
                      !hasE2cBadge &&
                      bot.min_atr_to_cost_ratio != null &&
                      Number(bot.min_atr_to_cost_ratio) > 0
                        ? [...rawLayers, `E2C ≥ ${formatPrice(bot.min_atr_to_cost_ratio)}`]
                        : rawLayers;
                    return (
                      <tr
                        key={bot.bot_id}
                        data-testid={`autopilot-bot-row-${bot.bot_id}`}
                        className="hover:bg-[var(--bg-hover)]/50 transition-colors"
                      >
                        <td className="py-2 px-3">
                          <div className="font-medium text-[var(--text-primary)] whitespace-nowrap">
                            {bot.name_ru}
                          </div>
                          <div className="text-[10px] text-[var(--text-muted)] font-mono whitespace-nowrap">
                            {bot.strategy_id} · {bot.execution_mode}
                          </div>
                          {bot.last_error && (
                            <div className="text-[10px] text-[#FCA5A5] truncate max-w-[260px]">
                              {bot.last_error}
                            </div>
                          )}
                        </td>
                        <td className="py-2 px-2 font-mono text-[var(--text-secondary)] whitespace-nowrap">
                          {bot.timeframe}
                        </td>
                        <td className="py-2 px-2 text-[var(--text-secondary)] max-w-[200px]">
                          <div className="truncate">{bot.tickers.join(", ")}</div>
                          {bot.active_contracts &&
                            Object.keys(bot.active_contracts).length > 0 && (
                              <div
                                data-testid={`bot-active-contracts-${bot.bot_id}`}
                                className="text-[10px] text-[var(--text-muted)] font-mono truncate"
                                title={Object.entries(bot.active_contracts)
                                  .map(([sym, con]) => `${sym} → ${con}`)
                                  .join(", ")}
                              >
                                {Object.entries(bot.active_contracts)
                                  .map(([, con]) => con)
                                  .join(" · ")}
                              </div>
                            )}
                        </td>
                        <td className="py-2 px-2 whitespace-nowrap">
                          {layers.length > 0 ? (
                            <div className="flex flex-wrap gap-1" data-testid={`bot-layers-${bot.bot_id}`}>
                              {layers.map((lbl) => (
                                <Badge key={lbl} variant="neutral">
                                  {lbl}
                                </Badge>
                              ))}
                            </div>
                          ) : (
                            <span className="text-[var(--text-muted)]">—</span>
                          )}
                        </td>
                        <td className="py-2 px-2 whitespace-nowrap">
                          <Badge variant={isAuto ? "positive" : isActive ? "accent" : "neutral"}>
                            {isAuto
                              ? brokerMode === "tinvest_sandbox"
                                ? "SANDBOX AUTO"
                                : "PAPER AUTO"
                              : bot.mode}
                          </Badge>
                        </td>
                        <td className="py-2 px-2 whitespace-nowrap">
                          {bot.broker_stop_order_id || bot.server_stop_active ? (
                            <span
                              className="inline-flex items-center gap-1 text-[10.5px] text-[#22C55E]"
                              data-testid={`bot-stop-status-${bot.bot_id}`}
                            >
                              <ShieldCheck className="h-3 w-3" strokeWidth={1.5} />
                              {bot.open_position?.stop_loss
                                ? `Активен ${formatPrice(String(bot.open_position.stop_loss))}`
                                : "BROKER_SERVER"}
                            </span>
                          ) : (
                            <span className="text-[var(--text-muted)]">—</span>
                          )}
                        </td>
                        <td
                          className="py-2 px-2 text-right font-num text-[var(--text-secondary)] whitespace-nowrap"
                          data-testid={`bot-weight-${bot.bot_id}`}
                          title={
                            bot.risk_parity_multiplier
                              ? `Множитель риска: ${formatPrice(bot.risk_parity_multiplier)}×`
                              : undefined
                          }
                        >
                          {bot.allocation_weight_pct != null
                            ? `${formatPrice(bot.allocation_weight_pct)}%`
                            : "—"}
                        </td>
                        <td
                          className="py-2 px-2 text-right font-num text-[var(--text-secondary)] whitespace-nowrap"
                          data-testid={`bot-telemetry-${bot.bot_id}`}
                        >
                          {bot.fill_rate_pct != null ? `${bot.fill_rate_pct}%` : "—"}
                          {" / "}
                          {bot.avg_slippage_bps != null ? `${bot.avg_slippage_bps} б.п.` : "—"}
                        </td>
                        <td
                          className={`py-2 px-2 text-right font-num whitespace-nowrap ${
                            pnlNum > 0
                              ? "text-[#22C55E]"
                              : pnlNum < 0
                                ? "text-[#EF4444]"
                                : "text-[var(--text-secondary)]"
                          }`}
                        >
                          {formatPrice(bot.daily_pnl_rub)} ₽
                        </td>
                        <td className="py-2 px-3 whitespace-nowrap">
                          <div className="flex items-center justify-end gap-1">
                            <Button
                              variant="ghost"
                              size="sm"
                              disabled={busy || isLiveBlocked}
                              onClick={() => void handlePromoteSandbox(bot)}
                              title={
                                isLiveBlocked
                                  ? "Заблокировано в tinvest_live"
                                  : isAuto
                                    ? "Перевести в SHADOW"
                                    : "Активировать авто-исполнение"
                              }
                            >
                              {isAuto ? "SHADOW" : "AUTO"}
                            </Button>
                            <Button
                              variant="ghost"
                              size="sm"
                              disabled={busy}
                              onClick={() => void handleToggleBotMode(bot)}
                              title={isActive ? "Пауза бота" : "Активировать бота"}
                            >
                              {isActive ? (
                                <Pause className="h-3.5 w-3.5 text-[#F59E0B]" strokeWidth={1.5} />
                              ) : (
                                <Play className="h-3.5 w-3.5 text-[#22C55E]" strokeWidth={1.5} />
                              )}
                            </Button>
                            <Button
                              variant="ghost"
                              size="sm"
                              disabled={busy}
                              onClick={() => void handleDeleteBot(bot.bot_id)}
                              title="Удалить бота"
                            >
                              <Trash2 className="h-3.5 w-3.5 text-[var(--text-muted)] hover:text-[#EF4444]" strokeWidth={1.5} />
                            </Button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </div>
        </div>

        {/* Block 3: Event Feed (full-width below bots table) */}
        <div
          data-testid="autopilot-event-feed"
          className="h-[190px] w-full shrink-0 flex flex-col bg-[var(--bg-surface)] overflow-hidden"
        >
          <div className="h-8 shrink-0 px-3 bg-[var(--bg-surface)] border-b border-[var(--border-subtle)] flex items-center justify-between text-[11px] font-medium text-[var(--text-secondary)]">
            <span>Лента событий автопилота</span>
            <span className="text-[10px] font-num text-[var(--text-muted)]">
              {status?.recent_events.length ?? 0} событий
            </span>
          </div>
          <div className="flex-1 min-h-0 overflow-auto divide-y divide-[var(--border-subtle)]">
            {status?.pending_exit_retries && status.pending_exit_retries.length > 0 && (
              <div className="px-3 py-2 bg-[#F59E0B]/10 text-[11px] text-[#F59E0B]">
                Очередь ретраев выхода: {status.pending_exit_retries.length}
              </div>
            )}
            {!status || status.recent_events.length === 0 ? (
              <div className="p-4 text-[11px] text-[var(--text-muted)]">
                Сигналов и событий пока нет.
              </div>
            ) : (
              status.recent_events.map((ev) => (
                <div
                  key={ev.id}
                  className="px-3 py-1.5 text-[11px] flex items-center justify-between gap-3"
                >
                  <div className="flex items-center gap-2 min-w-0">
                    <span className="font-medium text-[var(--text-primary)] whitespace-nowrap">
                      {ev.ticker}{" "}
                      <span
                        className={
                          ev.direction === "LONG" ? "text-[#22C55E]" : "text-[#EF4444]"
                        }
                      >
                        {ev.direction}
                      </span>
                    </span>
                    <span className="text-[10px] text-[var(--text-muted)] font-num truncate">
                      {ev.strategy_id} ({ev.timeframe}) · {formatPrice(ev.entry_price)} ₽
                      {ev.execution_venue ? ` · ${ev.execution_venue}` : ""}
                    </span>
                  </div>
                  <span
                    data-testid={`event-status-${ev.id}`}
                    className={`text-[10px] font-mono whitespace-nowrap shrink-0 ${
                      ev.execution_status === "E2C_FILTERED"
                        ? "text-[#F59E0B]"
                        : "text-[var(--text-muted)]"
                    }`}
                  >
                    {ev.execution_status}
                  </span>
                </div>
              ))
            )}
          </div>
        </div>
      </div>

      {/* Hot-Add Bot Modal */}
      {addOpen && (
        <div
          className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4"
          data-testid="autopilot-add-modal"
        >
          <form
            onSubmit={handleAddBot}
            className="w-full max-w-md bg-[var(--bg-elevated)] border border-[var(--border-strong)] rounded-lg overflow-hidden"
          >
            <div className="flex items-center justify-between px-4 py-2.5 border-b border-[var(--border-subtle)]">
              <span className="text-[12.5px] font-semibold">Добавить бота в автопилот</span>
              <button
                type="button"
                onClick={() => setAddOpen(false)}
                className="p-1 rounded hover:bg-white/[0.06] text-[var(--text-muted)] cursor-pointer"
              >
                <X className="h-4 w-4" strokeWidth={1.5} />
              </button>
            </div>
            <div className="p-4 flex flex-col gap-3 text-[11.5px]">
              <label className="flex flex-col gap-1">
                <span className="text-[var(--text-muted)]">Стратегия</span>
                <select
                  value={strategyId}
                  onChange={(e) => setStrategyId(e.target.value)}
                  className="h-8 px-2 rounded bg-[var(--bg-surface)] border border-[var(--border-subtle)] text-[var(--text-primary)]"
                >
                  {STRATEGY_OPTIONS.map((opt) => (
                    <option key={opt.id} value={opt.id}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </label>

              <div className="grid grid-cols-2 gap-2.5">
                <label className="flex flex-col gap-1">
                  <span className="text-[var(--text-muted)]">Таймфрейм</span>
                  <select
                    value={timeframe}
                    onChange={(e) => setTimeframe(e.target.value as Timeframe)}
                    className="h-8 px-2 rounded bg-[var(--bg-surface)] border border-[var(--border-subtle)] text-[var(--text-primary)]"
                  >
                    <option value="1d">1d</option>
                    <option value="4h">4h</option>
                    <option value="1h">1h</option>
                    <option value="15m">15m</option>
                  </select>
                </label>
                <label className="flex flex-col gap-1">
                  <span className="text-[var(--text-muted)]">Исполнение</span>
                  <select
                    value={executionMode}
                    onChange={(e) => setExecutionMode(e.target.value as AutopilotExecutionMode)}
                    className="h-8 px-2 rounded bg-[var(--bg-surface)] border border-[var(--border-subtle)] text-[var(--text-primary)]"
                  >
                    <option value="limit_pullback">limit_pullback</option>
                    <option value="market_open">market_open</option>
                  </select>
                </label>
              </div>

              <label className="flex flex-col gap-1">
                <span className="text-[var(--text-muted)]">Тикеры (через запятую)</span>
                <input
                  value={tickersInput}
                  onChange={(e) => setTickersInput(e.target.value)}
                  className="h-8 px-2 rounded bg-[var(--bg-surface)] border border-[var(--border-subtle)] text-[var(--text-primary)] font-mono text-[11px]"
                />
              </label>

              <div className="grid grid-cols-3 gap-2.5">
                <label className="flex flex-col gap-1">
                  <span className="text-[var(--text-muted)]">Риск %</span>
                  <input
                    value={riskPct}
                    onChange={(e) => setRiskPct(e.target.value)}
                    className="h-8 px-2 rounded bg-[var(--bg-surface)] border border-[var(--border-subtle)] text-[var(--text-primary)] font-num"
                  />
                </label>
                <label className="flex flex-col gap-1">
                  <span className="text-[var(--text-muted)]">ML Gate</span>
                  <select
                    value={mlMode}
                    onChange={(e) => setMlMode(e.target.value as AutopilotMlMode)}
                    className="h-8 px-2 rounded bg-[var(--bg-surface)] border border-[var(--border-subtle)] text-[var(--text-primary)]"
                  >
                    <option value="off">off</option>
                    <option value="meta_gate">meta_gate</option>
                    <option value="meta_sizing">meta_sizing</option>
                  </select>
                </label>
                <label className="flex flex-col gap-1">
                  <span className="text-[var(--text-muted)]">Мин. prob</span>
                  <input
                    value={mlMinProb}
                    onChange={(e) => setMlMinProb(e.target.value)}
                    className="h-8 px-2 rounded bg-[var(--bg-surface)] border border-[var(--border-subtle)] text-[var(--text-primary)] font-num"
                  />
                </label>
              </div>

              <label className="flex flex-col gap-1">
                <span className="text-[var(--text-muted)]">Режим запуска</span>
                <select
                  value={isLiveBlocked ? "SHADOW" : botMode}
                  onChange={(e) => setBotMode(e.target.value as "SHADOW" | "PAPER")}
                  disabled={isLiveBlocked}
                  className="h-8 px-2 rounded bg-[var(--bg-surface)] border border-[var(--border-subtle)] text-[var(--text-primary)]"
                >
                  <option value="SHADOW">SHADOW (только сигналы)</option>
                  <option value="PAPER">PAPER / SANDBOX AUTO</option>
                </select>
              </label>
            </div>
            <div className="px-4 py-2.5 border-t border-[var(--border-subtle)] flex justify-end gap-2">
              <Button type="button" variant="ghost" size="sm" onClick={() => setAddOpen(false)}>
                Отмена
              </Button>
              <Button
                type="submit"
                variant="primary"
                size="sm"
                data-testid="autopilot-submit-bot-btn"
                disabled={busy}
              >
                Добавить
              </Button>
            </div>
          </form>
        </div>
      )}
    </section>
  );
}
