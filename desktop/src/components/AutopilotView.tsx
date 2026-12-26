import { lazy, Suspense, useCallback, useEffect, useRef, useState, type FormEvent } from "react";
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
  X,
} from "lucide-react";
import {
  createAutopilotBot,
  deleteAutopilotBot,
  deploySandboxBondsPreset,
  deploySandboxCommoditiesPreset,
  deploySandboxEquitiesPreset,
  deploySandboxFortsPreset,
  deploySandboxGlobalMacroPreset,
  deploySandboxNeoIntradayPreset,
  deploySandboxPairsPreset,
  deploySandboxPortableAlphaPreset,
  deploySandboxStructuralAlphaPreset,
  deploySandboxTacticalNearTermPreset,
  fetchAutopilotStatus,
  fetchBasisRadar,
  fetchOptionsIvRadar,
  pauseAutopilot,
  resumeAutopilot,
  updateAutopilotBot,
  updateAutopilotPortfolioRisk,
} from "../lib/api";
import { formatPrice, formatTimeShort } from "../lib/format";
import type { WorkspaceAiSelection } from "../lib/aiContext";
import type {
  AutopilotBasisRadarResponse,
  AutopilotBot,
  AutopilotExecutionMode,
  AutopilotMlMode,
  AutopilotStatus,
  BrokerMode,
  Timeframe,
} from "../types/api";
import type { OptionIvRadarResponse } from "../types/options";
import { Badge, Button, type BadgeVariant } from "./ui";
import { AutopilotBasisStrip } from "./autopilot/AutopilotBasisStrip";
import { AutopilotBotRow } from "./autopilot/AutopilotBotRow";
import { AutopilotRiskBar } from "./autopilot/AutopilotRiskBar";

const ForwardTestTelemetryCard = lazy(() =>
  import("./autopilot/ForwardTestTelemetryCard").then((m) => ({
    default: m.ForwardTestTelemetryCard,
  })),
);

const STRATEGY_OPTIONS = [
  { id: "structural_perp_short_carry_trend", label: "Structural Perp Short-Carry (1D, SHADOW)" },
  { id: "structural_ofz_curve_rotation", label: "Structural OFZ Curve Rotation (1D, long)" },
  { id: "structural_vdo_carry_shield", label: "Structural VDO Carry Shield (1D, long)" },
  { id: "structural_cross_asset_dispersion", label: "Structural Cross-Asset Dispersion (1D)" },
  { id: "tactical_dated_vol_breakout", label: "Tactical Dated Vol-Breakout (1D, анти-слив)" },
  { id: "tactical_asymmetric_carry_trend", label: "Tactical Asymmetric Carry-Trend (1D)" },
  { id: "tactical_intraday_e2c_impulse", label: "Tactical Intraday E2C Impulse (1h, EOD)" },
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
  onAiSelectionChange?: (selection: WorkspaceAiSelection | null) => void;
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
  onAiSelectionChange,
}: AutopilotViewProps) {
  const [status, setStatus] = useState<AutopilotStatus | null>(null);
  const [basisRadar, setBasisRadar] = useState<AutopilotBasisRadarResponse | null>(null);
  const [ivRadar, setIvRadar] = useState<OptionIvRadarResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [addOpen, setAddOpen] = useState(false);

  useEffect(() => {
    const forward = status?.forward_test;
    onAiSelectionChange?.(
      forward
        ? {
            kind: "forward_test",
            active_trading_days: forward.active_trading_days,
            target_days: forward.target_days,
            fill_rate_pct: forward.fill_rate_pct,
            avg_slippage_bps: forward.avg_slippage_bps,
            e2c_filtered_count: forward.e2c_filtered_count,
          }
        : null,
    );
    return () => onAiSelectionChange?.(null);
  }, [onAiSelectionChange, status?.forward_test]);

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
  const isReadOnlyBlocked = brokerMode === "tinvest_readonly";

  const refreshAbortRef = useRef<AbortController | null>(null);
  const tacticalAbortRef = useRef<AbortController | null>(null);
  const structuralAbortRef = useRef<AbortController | null>(null);
  const refreshSeqRef = useRef(0);

  const refresh = useCallback(async () => {
    refreshAbortRef.current?.abort();
    const controller = new AbortController();
    refreshAbortRef.current = controller;
    const seq = ++refreshSeqRef.current;

    const isAborted = (err: unknown): boolean =>
      (err instanceof DOMException && err.name === "AbortError") ||
      (typeof err === "object" &&
        err !== null &&
        (err as { name?: string }).name === "AbortError");

    try {
      const next = await fetchAutopilotStatus(controller.signal);
      if (seq !== refreshSeqRef.current || controller.signal.aborted) return;
      setStatus(next);
      onStatusChange?.(next);
      setError(null);
    } catch (err) {
      if (seq !== refreshSeqRef.current || controller.signal.aborted || isAborted(err)) return;
      setError(err instanceof Error ? err.message : "Не удалось загрузить статус автопилота");
    } finally {
      if (seq === refreshSeqRef.current && !controller.signal.aborted) {
        setLoading(false);
      }
    }
    try {
      const radar = await fetchBasisRadar(12, controller.signal);
      if (seq === refreshSeqRef.current && !controller.signal.aborted) {
        setBasisRadar(radar);
      }
    } catch {
      // Non-critical telemetry strip: keep UI responsive if basis radar is unavailable.
    }
    try {
      const iv = await fetchOptionsIvRadar(12, controller.signal);
      if (seq === refreshSeqRef.current && !controller.signal.aborted) {
        setIvRadar(iv);
      }
    } catch {
      // Non-critical telemetry strip: keep UI responsive if IV radar is unavailable.
    }
  }, [onStatusChange]);

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      void refresh();
    }, 10000);
    const onVisibility = () => {
      if (typeof document !== "undefined" && !document.hidden) {
        void refresh();
      }
    };
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", onVisibility);
    }
    return () => {
      window.clearInterval(timer);
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", onVisibility);
      }
      refreshAbortRef.current?.abort();
      tacticalAbortRef.current?.abort();
      structuralAbortRef.current?.abort();
    };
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

  const handleDeployGlobalMacroPreset = async () => {
    if (isLiveBlocked) return;
    setBusy(true);
    setError(null);
    try {
      const res = await deploySandboxGlobalMacroPreset();
      onEvent?.(
        "ok",
        `Пресет Глобал развёрнут в SHADOW (добавлено ${res.created_count}, всего ${res.total_bots})`,
      );
      await refresh();
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Не удалось развернуть пресет Глобал (SHADOW)",
      );
    } finally {
      setBusy(false);
    }
  };

  const handleDeployTacticalPreset = async () => {
    if (isLiveBlocked || isReadOnlyBlocked) return;
    tacticalAbortRef.current?.abort();
    const controller = new AbortController();
    tacticalAbortRef.current = controller;
    setBusy(true);
    setError(null);
    try {
      const res = await deploySandboxTacticalNearTermPreset(controller.signal);
      if (controller.signal.aborted) return;
      onEvent?.(
        "ok",
        `Тактика (SHADOW · Анти-слив) развёрнута (добавлено ${res.created_count}, всего ${res.total_bots})`,
      );
      await refresh();
    } catch (err) {
      if (controller.signal.aborted) return;
      if (
        (err instanceof DOMException && err.name === "AbortError") ||
        (typeof err === "object" && err !== null && (err as { name?: string }).name === "AbortError")
      ) {
        return;
      }
      setError(
        err instanceof Error ? err.message : "Не удалось развернуть пресет Тактика (SHADOW)",
      );
    } finally {
      if (!controller.signal.aborted) {
        setBusy(false);
      }
    }
  };

  const handleDeployStructuralPreset = async () => {
    if (isLiveBlocked || isReadOnlyBlocked) return;
    structuralAbortRef.current?.abort();
    const controller = new AbortController();
    structuralAbortRef.current = controller;
    setBusy(true);
    setError(null);
    try {
      const res = await deploySandboxStructuralAlphaPreset(controller.signal);
      if (controller.signal.aborted) return;
      onEvent?.(
        "ok",
        `Структура (SHADOW) развёрнута (добавлено ${res.created_count}, всего ${res.total_bots})`,
      );
      await refresh();
    } catch (err) {
      if (controller.signal.aborted) return;
      if (
        (err instanceof DOMException && err.name === "AbortError") ||
        (typeof err === "object" && err !== null && (err as { name?: string }).name === "AbortError")
      ) {
        return;
      }
      setError(
        err instanceof Error ? err.message : "Не удалось развернуть пресет Структура (SHADOW)",
      );
    } finally {
      if (!controller.signal.aborted) {
        setBusy(false);
      }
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
          <button
            type="button"
            data-testid="autopilot-quant-investigator-btn"
            onClick={() => window.dispatchEvent(new Event("tradecursor:open-quant-investigator"))}
            className="h-6 px-2 rounded-md bg-[var(--color-accent-tint)] hover:bg-[var(--color-accent)] text-[var(--color-accent)] hover:text-[var(--text-primary)] text-[10.5px] font-medium transition-colors cursor-pointer shrink-0"
          >
            Квант-исследователь
          </button>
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

      {/* Stage 17C/18A: Compact Portfolio Risk & Vol-Targeting Bar */}
      <AutopilotRiskBar
        status={status}
        busy={busy}
        isLiveBlocked={isLiveBlocked}
        isReadOnlyBlocked={isReadOnlyBlocked}
        onSetVolTarget={(v) => void handleSetVolTarget(v)}
        onSetAllocationMode={(m) => void handleSetAllocationMode(m)}
        onToggleCashOverlay={() => void handleToggleCashOverlay()}
        onDeployEquitiesPreset={() => void handleDeployEquitiesPreset()}
        onDeployPairsPreset={() => void handleDeployPairsPreset()}
        onDeployCommoditiesPreset={() => void handleDeployCommoditiesPreset()}
        onDeployPortableAlphaPreset={() => void handleDeployPortableAlphaPreset()}
        onDeployGlobalMacroPreset={() => void handleDeployGlobalMacroPreset()}
        onDeployTacticalPreset={() => void handleDeployTacticalPreset()}
        onDeployStructuralPreset={() => void handleDeployStructuralPreset()}
      />

      {/* Stage 17D/17G/18B: Compact Basis Radar & Options IV Radar strip */}
      <AutopilotBasisStrip basisRadar={basisRadar} ivRadar={ivRadar} status={status} />

      {/* Stage 28B/28C: Lazy Forward-Test vs Model Telemetry */}
      <Suspense fallback={null}>
        <ForwardTestTelemetryCard />
      </Suspense>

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
                  {status.bots.map((bot) => (
                    <AutopilotBotRow
                      key={bot.bot_id}
                      bot={bot}
                      brokerMode={brokerMode}
                      busy={busy}
                      isLiveBlocked={isLiveBlocked}
                      onPromoteSandbox={(b) => void handlePromoteSandbox(b)}
                      onToggleBotMode={(b) => void handleToggleBotMode(b)}
                      onDeleteBot={(id) => void handleDeleteBot(id)}
                    />
                  ))}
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
