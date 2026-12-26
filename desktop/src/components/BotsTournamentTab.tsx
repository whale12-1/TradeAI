import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  AlertTriangle,
  Bot,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Grid3x3,
  Loader2,
  Play,
  Search,
  ShieldAlert,
  Square,
  X,
} from "lucide-react";
import {
  adoptBotCandidate,
  createAutopilotBot,
  fetchBotsAnalytics,
  fetchBotsTournament,
  fetchBotTrades,
  fetchLatestBotsSearch,
  runBotsPortfolioSearch,
  runBotsReplay,
  runBotsSearch,
  setBotMode,
} from "../lib/api";
import {
  decimalCompare,
  decimalSign,
  formatPercent,
  formatPrice,
  formatRub,
  formatSignedRub,
} from "../lib/format";
import type {
  BotAnalyticsResponse,
  BotDecision,
  BotDriftEvent,
  BotFundingPreset,
  BotLiveSignal,
  BotMetaLabelMode,
  BotMode,
  BotReplayMetrics,
  BotSearchBreakdownRow,
  BotSearchCandidate,
  BotSearchFilterConfig,
  BotSearchPreset,
  BotSearchRequest,
  BotSearchResponse,
  BotSearchRunResponse,
  BotSearchSummary,
  BotTournamentBot,
  BotTournamentResponse,
  BotTradeView,
  PortfolioCandidateResult,
  PortfolioSearchReport,
} from "../types/api";

export interface BotsTournamentTabProps {
  ticker: string;
  onJournalEvent?: (level: "info" | "warn" | "ok", text: string) => void;
  liveSignals?: BotLiveSignal[];
  onAcceptBotSignal?: (signal: BotLiveSignal) => void;
}

type BotsTab = "tournament" | "search";

const STRATEGY_FALLBACK_NAMES: Record<string, string> = {
  orb_rvol: "ORB + RVOL",
  vwap_pullback: "VWAP/EMA20 Pullback",
  mean_reversion_zscore: "Mean Reversion ±2σ",
  dip_buy_sweep: "Dip Buy Sweep",
  donchian_breakout: "Trend Breakout (Donchian/ATR)",
  volatility_squeeze: "Volatility Squeeze (BB/KC)",
  regime_swing_pullback: "Regime Swing Pullback",
};

const DEFAULT_SEARCH_TIMEFRAMES: Array<{ id: string; label: string }> = [
  { id: "5m", label: "5m" },
  { id: "15m", label: "15m" },
  { id: "1h", label: "1h" },
  { id: "4h", label: "4h" },
  { id: "1d", label: "1d" },
];

const SEARCH_FILTER_DEFAULTS: BotSearchFilterConfig = {
  min_trades: 5,
  min_oos_trades: 4,
  min_distinct_days_oos: 2,
  min_folds_positive: 1,
  max_fees_to_gross_pct: "80.00",
  min_oos_is_ratio: "0.25",
  max_is_oos_delta: "0.60",
  exclude_cost_dominated: true,
  require_positive_stress_2x: false,
};

const SEARCH_PRESETS: Array<{
  id: BotSearchPreset;
  label: string;
  hint: string;
  filters: BotSearchFilterConfig;
}> = [
  {
    id: "conservative_shadow",
    label: "Консервативный SHADOW",
    hint: "Жёсткие фильтры: ≥12 IS / ≥10 OOS сделок, ≥5 дней, ≥2 прибыльных фолда, стресс 2× > 0",
    filters: {
      min_trades: 12,
      min_oos_trades: 10,
      min_distinct_days_oos: 5,
      min_folds_positive: 2,
      max_fees_to_gross_pct: "60.00",
      min_oos_is_ratio: "0.50",
      max_is_oos_delta: "0.30",
      exclude_cost_dominated: true,
      require_positive_stress_2x: true,
    },
  },
  {
    id: "watch_discovery",
    label: "Поиск WATCH",
    hint: "Сбалансированный поиск кандидатов для наблюдения",
    filters: SEARCH_FILTER_DEFAULTS,
  },
  {
    id: "diagnostics",
    label: "Диагностика",
    hint: "Все пороги выключены — видны все кандидаты и причины отбраковки",
    filters: {
      min_trades: 1,
      min_oos_trades: 0,
      min_distinct_days_oos: 0,
      min_folds_positive: 0,
      max_fees_to_gross_pct: "500.00",
      min_oos_is_ratio: "0.00",
      max_is_oos_delta: "100.00",
      exclude_cost_dominated: false,
      require_positive_stress_2x: false,
    },
  },
];

function FilterNumberField({
  label,
  testId,
  value,
  onChange,
}: {
  label: string;
  testId: string;
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <label className="flex flex-col gap-0.5 min-w-0">
      <span className="text-[9px] uppercase tracking-wider text-[#71717A] truncate" title={label}>
        {label}
      </span>
      <input
        data-testid={testId}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        inputMode="decimal"
        className="h-[24px] px-2 rounded-lg bg-[#09090B] border border-[#27272A] text-[11px] text-[#FAFAFA] font-num outline-none focus:border-white/[0.22] min-w-0"
      />
    </label>
  );
}

function BreakdownSection({
  title,
  testId,
  rows,
  labels,
}: {
  title: string;
  testId: string;
  rows: BotSearchBreakdownRow[];
  labels?: Record<string, string>;
}) {
  if (rows.length === 0) {
    return null;
  }
  return (
    <div data-testid={testId} className="mb-1.5">
      <div className="text-[9.5px] uppercase tracking-wider text-[#71717A] mb-0.5">{title}</div>
      <table className="w-full text-[10px] font-num border-collapse">
        <thead>
          <tr className="text-[9px] text-[#71717A]">
            <th className="text-left font-medium">Ключ</th>
            <th className="text-right font-medium">Проб</th>
            <th className="text-right font-medium">PROMOTED</th>
            <th className="text-right font-medium">WATCH</th>
            <th className="text-right font-medium">OOS Net ₽</th>
            <th className="text-right font-medium">Стресс 2× ₽</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key} className="border-t border-white/[0.04]">
              <td className="text-left text-[#E4E4E7] truncate max-w-[140px]" title={row.key}>
                {labels?.[row.key] ?? row.key}
              </td>
              <td className="text-right text-[#A1A1AA]">{row.trials}</td>
              <td className="text-right text-[#FAFAFA]">{row.promoted_shadow}</td>
              <td className="text-right text-amber-200">{row.candidate_watch}</td>
              <td className="text-right text-[#FAFAFA]">{formatSignedRub(row.oos_net_pnl_rub)}</td>
              <td
                className={`text-right ${
                  decimalSign(row.stress_2x_net_pnl_rub) === -1
                    ? "text-rose-300"
                    : "text-[#FAFAFA]"
                }`}
              >
                {formatSignedRub(row.stress_2x_net_pnl_rub)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const DRIFT_EVENT_LABELS: Record<string, string> = {
  DAILY_STOP_LIMIT: "Дневной стоп-лимит",
  LOSS_STREAK: "Серия стопов",
  EXPECTANCY_DROP: "Падение Expectancy",
  MAX_DD_BREACH: "Пробой Max DD",
  COST_DOMINATED: "COST_DOMINATED",
  ADOPTED: "Кандидат применён",
  AUTO_PROMOTED_SHADOW: "Авто-промоут SHADOW",
  KILL_SWITCH_BLOCK: "Kill Switch блок",
};

function formatDateTimeShort(iso: string | null | undefined): string {
  if (!iso) {
    return "—";
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  return date.toLocaleString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatR(value: string | null | undefined): string {
  if (value === null || value === undefined || value.trim() === "") {
    return "—";
  }
  return `${formatPrice(value, 2)}R`;
}

function formatSignedR(value: string | null | undefined): string {
  if (value === null || value === undefined || value.trim() === "") {
    return "—";
  }
  const formatted = formatPrice(value, 2);
  const isNegative = formatted.startsWith("−") || formatted.startsWith("-");
  return `${isNegative || formatted === "0,00" ? formatted : `+${formatted}`}R`;
}

function modeBadgeClass(mode: BotMode): string {
  if (mode === "SHADOW") {
    return "border-white/[0.12] bg-white/[0.08] text-[#FAFAFA]";
  }
  if (mode === "PAPER") {
    return "border-blue-500/25 bg-[#3B82F6]/[0.12] text-blue-400";
  }
  if (mode === "PAUSED") {
    return "border-amber-500/40 bg-amber-500/12 text-amber-300";
  }
  if (mode === "FROZEN") {
    return "border-orange-500/45 bg-orange-500/14 text-orange-200";
  }
  if (mode === "KILLED") {
    return "border-rose-500/45 bg-rose-500/15 text-rose-300";
  }
  return "border-[#27272A] bg-[#18181B] text-[#A1A1AA]";
}

function decisionBadgeClass(decision: BotDecision | null | undefined): string {
  if (decision === "SHADOW_READY") {
    return "border-emerald-500/40 bg-emerald-500/12 text-emerald-300";
  }
  if (decision === "FROZEN") {
    return "border-rose-500/40 bg-rose-500/12 text-rose-300";
  }
  return "border-amber-500/35 bg-amber-500/10 text-amber-300";
}

function decisionLabel(decision: BotDecision | null | undefined): string {
  if (decision === "SHADOW_READY") {
    return "SHADOW_READY";
  }
  if (decision === "FROZEN") {
    return "FROZEN";
  }
  if (decision === "HOLD") {
    return "HOLD";
  }
  return "—";
}

function exitReasonLabel(reason: BotTradeView["exit_reason"]): string {
  if (reason === "TP") {
    return "TP";
  }
  if (reason === "SL") {
    return "SL";
  }
  return "TIME_EXIT";
}

function exitReasonClass(reason: BotTradeView["exit_reason"]): string {
  if (reason === "TP") {
    return "text-emerald-400";
  }
  if (reason === "SL") {
    return "text-rose-400";
  }
  return "text-[#A1A1AA]";
}

function correlationCellClass(value: string | null): string {
  if (value === null) {
    return "text-[#71717A]";
  }
  const cmpHigh = decimalCompare(value, "0.5");
  if (cmpHigh === null) {
    return "text-[#71717A]";
  }
  if (cmpHigh >= 0) {
    return "text-rose-300";
  }
  const cmpLow = decimalCompare(value, "-0.3");
  if (cmpLow !== null && cmpLow <= 0) {
    return "text-[#FAFAFA]";
  }
  if (decimalSign(value) === 1) {
    return "text-amber-200";
  }
  return "text-[#A1A1AA]";
}

function verdictBadgeClass(verdict: BotSearchCandidate["verdict"]): string {
  if (verdict === "PROMOTED_SHADOW") {
    return "border-emerald-500/45 bg-emerald-500/14 text-emerald-300";
  }
  if (verdict === "REJECTED_COSTS") {
    return "border-orange-500/45 bg-orange-500/14 text-orange-200";
  }
  if (verdict === "REJECTED_OVERFIT") {
    return "border-rose-500/45 bg-rose-500/14 text-rose-300";
  }
  return "border-amber-500/40 bg-amber-500/12 text-amber-200";
}

function driftSeverityClass(severity: string): string {
  if (severity === "CRITICAL") {
    return "text-rose-300";
  }
  if (severity === "WARN") {
    return "text-amber-200";
  }
  return "text-[#FAFAFA]";
}

function driftEventLabel(eventType: string): string {
  return DRIFT_EVENT_LABELS[eventType] ?? eventType;
}

function pickMetrics(bot: BotTournamentBot, showGated: boolean): BotReplayMetrics | null {
  return showGated ? bot.gated : bot.raw;
}

function feesToGrossPct(metrics: BotReplayMetrics): string | null {
  return metrics.fees_to_gross_pct ?? metrics.cost_share_pct;
}

function isCostDominated(metrics: BotReplayMetrics): boolean {
  return Boolean(metrics.cost_dominated) || metrics.cost_flag === "COST_DOMINATED";
}

function toRunView(res: BotSearchResponse): BotSearchRunResponse {
  const summary: BotSearchSummary = res.summary ?? {
    run_id: res.run_id,
    created_at: res.created_at,
    tickers: res.tickers,
    timeframes: res.timeframes,
    folds_requested: res.folds_requested,
    embargo_bars: res.embargo_bars,
    trials_total: res.trials_total,
    trials_evaluated: res.trials_evaluated,
    trials_skipped: res.trials_skipped,
    skipped_datasets: res.skipped_datasets,
    promoted_shadow: res.promoted_shadow,
    candidate_watch: res.candidate_watch,
    rejected_overfit: res.rejected_overfit,
    rejected_costs: res.rejected_costs,
    cost_dominated_trials: res.cost_dominated_trials,
    cost_dominated_pairs: res.cost_dominated_pairs,
    oos_survivors: res.oos_survivors,
    duration_ms: res.duration_ms,
    preset: res.preset ?? null,
    filter_config: res.filter_config ?? null,
    funnel_summary: res.funnel_summary ?? null,
    breakdowns: res.breakdowns ?? null,
  };
  return {
    has_data: true,
    run_id: res.run_id,
    status: "COMPLETED",
    created_at: res.created_at,
    request: null,
    summary,
    preset: res.preset ?? null,
    filter_config: res.filter_config ?? null,
    funnel_summary: res.funnel_summary ?? null,
    breakdowns: res.breakdowns ?? null,
    candidates: res.candidates,
    trials: res.trials,
    total_trials: res.trials.length,
  };
}

export function BotsTournamentTab({
  ticker,
  onJournalEvent,
  liveSignals = [],
  onAcceptBotSignal,
}: BotsTournamentTabProps) {
  const [tab, setTab] = useState<BotsTab>("tournament");
  const [portfolioBusy, setPortfolioBusy] = useState(false);
  const [portfolioReport, setPortfolioReport] = useState<PortfolioSearchReport | null>(null);
  const [selectedPortfolioCand, setSelectedPortfolioCand] =
    useState<PortfolioCandidateResult | null>(null);
  const [fundingPreset, setFundingPreset] = useState<BotFundingPreset>("per_instrument_asymmetric");
  const [executionMode, setExecutionMode] = useState<"market_next_open" | "limit_pullback">(
    "market_next_open",
  );
  const [mlMetaMode, setMlMetaMode] = useState<BotMetaLabelMode>("off");
  const [tournament, setTournament] = useState<BotTournamentResponse | null>(null);
  const [analytics, setAnalytics] = useState<BotAnalyticsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [showGated, setShowGated] = useState(true);
  const [replayBusy, setReplayBusy] = useState(false);
  const [replayNote, setReplayNote] = useState<string | null>(null);
  const [actionBotId, setActionBotId] = useState<string | null>(null);
  const [selectedBotId, setSelectedBotId] = useState<string | null>(null);
  const [trades, setTrades] = useState<BotTradeView[]>([]);
  const [tradesLoading, setTradesLoading] = useState(false);
  const [tradesError, setTradesError] = useState<string | null>(null);
  // Stage 11: mass Walk-Forward search state.
  const [searchTickers, setSearchTickers] = useState("SBER, LKOH, T, GAZP");
  const [searchTimeframes, setSearchTimeframes] = useState<string[]>(["5m", "15m", "1h"]);
  const [searchTariff, setSearchTariff] = useState("0.05");
  const [searchMaxTrials, setSearchMaxTrials] = useState("96");
  const [searchBusy, setSearchBusy] = useState(false);
  const [searchNote, setSearchNote] = useState<string | null>(null);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [searchResult, setSearchResult] = useState<BotSearchRunResponse | null>(null);
  const [adoptingId, setAdoptingId] = useState<string | null>(null);
  // Stage 11.2: presets, tunable filters, funnel diagnostics and candidate drawer.
  const [searchPreset, setSearchPreset] = useState<BotSearchPreset | null>(null);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [filtersDirty, setFiltersDirty] = useState(false);
  const [filterMinTrades, setFilterMinTrades] = useState(String(SEARCH_FILTER_DEFAULTS.min_trades));
  const [filterMinOosTrades, setFilterMinOosTrades] = useState(
    String(SEARCH_FILTER_DEFAULTS.min_oos_trades),
  );
  const [filterMinDistinctDays, setFilterMinDistinctDays] = useState(
    String(SEARCH_FILTER_DEFAULTS.min_distinct_days_oos),
  );
  const [filterMaxFees, setFilterMaxFees] = useState(
    SEARCH_FILTER_DEFAULTS.max_fees_to_gross_pct,
  );
  const [filterMinOosIsRatio, setFilterMinOosIsRatio] = useState(
    SEARCH_FILTER_DEFAULTS.min_oos_is_ratio,
  );
  const [filterMaxIsOosDelta, setFilterMaxIsOosDelta] = useState(
    SEARCH_FILTER_DEFAULTS.max_is_oos_delta,
  );
  const [filterMinFoldsPositive, setFilterMinFoldsPositive] = useState(
    String(SEARCH_FILTER_DEFAULTS.min_folds_positive),
  );
  const [filterExcludeCost, setFilterExcludeCost] = useState(
    SEARCH_FILTER_DEFAULTS.exclude_cost_dominated,
  );
  const [filterStress2x, setFilterStress2x] = useState(
    SEARCH_FILTER_DEFAULTS.require_positive_stress_2x,
  );
  const [selectedCandidateId, setSelectedCandidateId] = useState<string | null>(null);

  const refreshAbortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      refreshAbortRef.current?.abort();
    };
  }, []);

  const refresh = useCallback(async () => {
    refreshAbortRef.current?.abort();
    const controller = new AbortController();
    refreshAbortRef.current = controller;
    try {
      const [tournamentRes, analyticsRes] = await Promise.all([
        fetchBotsTournament(controller.signal),
        fetchBotsAnalytics(controller.signal),
      ]);
      if (controller.signal.aborted || !mountedRef.current) return;
      setTournament(tournamentRes);
      setAnalytics(analyticsRes);
      setError(null);
    } catch (err) {
      if (!controller.signal.aborted && mountedRef.current) {
        setError(err instanceof Error ? err.message : "Не удалось загрузить турнир ботов");
      }
    } finally {
      if (!controller.signal.aborted && mountedRef.current) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    const controller = new AbortController();
    const restore = async () => {
      try {
        const latest = await fetchLatestBotsSearch(controller.signal);
        if (!controller.signal.aborted && mountedRef.current && latest.has_data && latest.summary) {
          setSearchResult((prev) => prev ?? latest);
        }
      } catch {
        // The last Wave-Forward run is optional context for the tab.
      }
    };
    void restore();
    return () => {
      controller.abort();
    };
  }, []);


  const loadTrades = useCallback(
    async (botId: string, gated: boolean) => {
      setTradesLoading(true);
      setTradesError(null);
      try {
        const res = await fetchBotTrades(botId, { limit: 60, gated });
        setTrades(res.trades ?? []);
      } catch (err) {
        setTrades([]);
        setTradesError(err instanceof Error ? err.message : "Не удалось загрузить сделки бота");
      } finally {
        setTradesLoading(false);
      }
    },
    [],
  );

  const handleReplay = useCallback(async () => {
    setReplayBusy(true);
    setReplayNote(null);
    setError(null);
    try {
      const res = await runBotsReplay({ ticker: ticker || "SBER" });
      setReplayNote(
        `Пробег: ${res.ticker} ${res.timeframe} · баров ${res.bars_count} · ` +
          `стратегий ${res.results.length}${res.news_gate_active ? "" : " · новостной гейт выкл."}`,
      );
      onJournalEvent?.(
        "ok",
        `Турнир ботов: ${res.ticker} ${res.timeframe} (${res.bars_count} баров)`,
      );
      await refresh();
      if (selectedBotId) {
        await loadTrades(selectedBotId, showGated);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось прогнать анализ");
    } finally {
      setReplayBusy(false);
    }
  }, [loadTrades, onJournalEvent, refresh, selectedBotId, showGated, ticker]);

  const handleMode = useCallback(
    async (botId: string, mode: BotMode) => {
      setActionBotId(botId);
      setError(null);
      try {
        await setBotMode(botId, mode);
        onJournalEvent?.("info", `Бот ${botId}: режим ${mode}`);
        await refresh();
      } catch (err) {
        setError(err instanceof Error ? err.message : "Не удалось изменить режим бота");
      } finally {
        setActionBotId(null);
      }
    },
    [onJournalEvent, refresh],
  );

  const handleToggleTrades = useCallback(
    async (botId: string) => {
      if (selectedBotId === botId) {
        setSelectedBotId(null);
        setTrades([]);
        return;
      }
      setSelectedBotId(botId);
      await loadTrades(botId, showGated);
    },
    [loadTrades, selectedBotId, showGated],
  );

  const handleToggleGated = useCallback(
    async (next: boolean) => {
      setShowGated(next);
      if (selectedBotId) {
        await loadTrades(selectedBotId, next);
      }
    },
    [loadTrades, selectedBotId],
  );


  const applyPreset = useCallback((preset: BotSearchPreset) => {
    const found = SEARCH_PRESETS.find((item) => item.id === preset);
    if (!found) {
      return;
    }
    setSearchPreset(preset);
    setFiltersDirty(false);
    setFilterMinTrades(String(found.filters.min_trades));
    setFilterMinOosTrades(String(found.filters.min_oos_trades));
    setFilterMinDistinctDays(String(found.filters.min_distinct_days_oos));
    setFilterMinFoldsPositive(String(found.filters.min_folds_positive));
    setFilterMaxFees(found.filters.max_fees_to_gross_pct);
    setFilterMinOosIsRatio(found.filters.min_oos_is_ratio);
    setFilterMaxIsOosDelta(found.filters.max_is_oos_delta);
    setFilterExcludeCost(found.filters.exclude_cost_dominated);
    setFilterStress2x(found.filters.require_positive_stress_2x);
  }, []);

  const markFiltersDirty = useCallback(() => {
    setFiltersDirty(true);
    setSearchPreset(null);
  }, []);

  const buildFilters = useCallback((): BotSearchFilterConfig | null => {
    const minTrades = Number.parseInt(filterMinTrades, 10);
    const minOosTrades = Number.parseInt(filterMinOosTrades, 10);
    const minDays = Number.parseInt(filterMinDistinctDays, 10);
    const minFolds = Number.parseInt(filterMinFoldsPositive, 10);
    if (
      !Number.isFinite(minTrades) ||
      !Number.isFinite(minOosTrades) ||
      !Number.isFinite(minDays) ||
      !Number.isFinite(minFolds) ||
      minTrades < 1 ||
      minOosTrades < 0 ||
      minDays < 0 ||
      minFolds < 0
    ) {
      setSearchError("Пороговые значения фильтров должны быть целыми числами (min_trades ≥ 1).");
      return null;
    }
    return {
      min_trades: minTrades,
      min_oos_trades: minOosTrades,
      min_distinct_days_oos: minDays,
      min_folds_positive: minFolds,
      max_fees_to_gross_pct: filterMaxFees.trim(),
      min_oos_is_ratio: filterMinOosIsRatio.trim(),
      max_is_oos_delta: filterMaxIsOosDelta.trim(),
      exclude_cost_dominated: filterExcludeCost,
      require_positive_stress_2x: filterStress2x,
    };
  }, [
    filterExcludeCost,
    filterMaxFees,
    filterMaxIsOosDelta,
    filterMinDistinctDays,
    filterMinFoldsPositive,
    filterMinOosIsRatio,
    filterMinOosTrades,
    filterMinTrades,
    filterStress2x,
  ]);

  const handleSearch = useCallback(async () => {
    const tickers = searchTickers
      .split(",")
      .map((item) => item.trim().toUpperCase())
      .filter(Boolean);
    if (tickers.length === 0) {
      setSearchError("Укажите хотя бы один тикер для поиска.");
      return;
    }
    if (searchTimeframes.length === 0) {
      setSearchError("Выберите хотя бы один таймфрейм.");
      return;
    }
    const maxTrials = Number.parseInt(searchMaxTrials, 10);
    if (!Number.isFinite(maxTrials) || maxTrials < 1) {
      setSearchError("Лимит комбинаций должен быть целым числом ≥ 1.");
      return;
    }
    const filtersActive = searchPreset !== null || filtersDirty;
    const filters = filtersActive ? buildFilters() : null;
    if (filtersActive && filters === null) {
      return;
    }
    setSearchBusy(true);
    setSearchNote(null);
    setSearchError(null);
    setError(null);
    try {
      const payload: BotSearchRequest = {
        tickers,
        timeframes: searchTimeframes,
        max_trials: Math.min(maxTrials, 2000),
        folds: 3,
        commission_pct_options: searchTariff === "both" ? ["0.05", "0.1"] : [searchTariff],
      };
      if (filtersActive && filters) {
        if (searchPreset) {
          payload.preset = searchPreset;
        }
        payload.filters = filters;
      }
      const res = await runBotsSearch(payload);
      setSearchResult(toRunView(res));
      setSelectedCandidateId(null);
      setSearchNote(
        `Прогон ${res.run_id}: проверено ${res.trials_evaluated} из ${res.trials_total} комбинаций · ` +
          `OOS пережили ${res.oos_survivors} · PROMOTED_SHADOW ${res.promoted_shadow} · ` +
          `REJECTED_COSTS ${res.rejected_costs}`,
      );
      onJournalEvent?.(
        "ok",
        `Walk-Forward поиск: ${res.tickers.join(", ")} · ${res.timeframes.join("/")} · ` +
          `проверено ${res.trials_evaluated} комбинаций`,
      );
      await refresh();
    } catch (err) {
      setSearchError(err instanceof Error ? err.message : "Не удалось выполнить массовый поиск");
    } finally {
      setSearchBusy(false);
    }
  }, [
    buildFilters,
    filtersDirty,
    onJournalEvent,
    refresh,
    searchMaxTrials,
    searchPreset,
    searchTariff,
    searchTickers,
    searchTimeframes,
  ]);

  const handlePortfolioSearch = useCallback(async () => {
    const tickers = searchTickers
      .split(",")
      .map((item) => item.trim().toUpperCase())
      .filter(Boolean);
    if (tickers.length === 0) {
      setSearchError("Укажите хотя бы один тикер для портфельного поиска.");
      return;
    }
    if (searchTimeframes.length === 0) {
      setSearchError("Выберите хотя бы один таймфрейм.");
      return;
    }
    const maxTrials = Number.parseInt(searchMaxTrials, 10);
    setPortfolioBusy(true);
    setSearchError(null);
    setSearchNote(null);
    try {
      const payload: BotSearchRequest = {
        tickers,
        timeframes: searchTimeframes,
        max_trials: Number.isFinite(maxTrials) && maxTrials > 0 ? Math.min(maxTrials, 2000) : 48,
        folds: 3,
        commission_pct_options: searchTariff === "both" ? ["0.05", "0.1"] : [searchTariff],
        funding_preset: fundingPreset,
        execution_mode: executionMode,
        enable_meta_labeling: mlMetaMode,
      };
      if (searchPreset) {
        payload.preset = searchPreset;
      }
      const res = await runBotsPortfolioSearch(payload);
      setPortfolioReport(res);
      setSelectedPortfolioCand(null);
      setSearchNote(
        `Портфельный прогон ${res.run_id}: проверено ${res.trials_evaluated} · ` +
          `PROMOTED_SHADOW ${res.promoted_shadow} · WATCH ${res.candidate_watch} · ` +
          `OVERFIT ${res.rejected_overfit} · COSTS ${res.rejected_costs}`,
      );
      onJournalEvent?.(
        "ok",
        `Портфельный поиск (${res.tickers.join(", ")}): ${res.trials_evaluated} комбинаций`,
      );
    } catch (err) {
      setSearchError(err instanceof Error ? err.message : "Не удалось выполнить портфельный поиск");
    } finally {
      setPortfolioBusy(false);
    }
  }, [
    executionMode,
    fundingPreset,
    mlMetaMode,
    onJournalEvent,
    searchMaxTrials,
    searchPreset,
    searchTariff,
    searchTickers,
    searchTimeframes,
  ]);

  const handleAdopt = useCallback(
    async (candidateId: string) => {
      setAdoptingId(candidateId);
      setSearchError(null);
      setError(null);
      try {
        const res = await adoptBotCandidate(candidateId, "Применено из вкладки Walk-Forward");
        setSearchResult((prev) =>
          prev
            ? {
                ...prev,
                candidates: prev.candidates.map((candidate) =>
                  candidate.candidate_id === candidateId
                    ? { ...candidate, adopted: true, adopted_bot_id: res.bot_id }
                    : candidate,
                ),
              }
            : prev,
        );
        setSearchNote(
          `Кандидат ${candidateId} применён: ${res.bot_id} → SHADOW · ` +
            `${res.config.ticker} ${res.config.timeframe}`,
        );
        onJournalEvent?.(
          "ok",
          `Кандидат ${candidateId} → ${res.bot_id} в SHADOW (${res.config.ticker} ${res.config.timeframe})`,
        );
        await refresh();
      } catch (err) {
        setSearchError(err instanceof Error ? err.message : "Не удалось применить кандидата");
      } finally {
        setAdoptingId(null);
      }
    },
    [onJournalEvent, refresh],
  );

  const handleToggleTimeframe = useCallback((id: string) => {
    setSearchTimeframes((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id],
    );
  }, []);

  const bots = useMemo(() => tournament?.bots ?? [], [tournament]);
  const selectedBot = useMemo(
    () => bots.find((bot) => bot.bot_id === selectedBotId) ?? null,
    [bots, selectedBotId],
  );
  const correlation = analytics?.correlation;
  const driftEvents = useMemo<BotDriftEvent[]>(
    () => tournament?.drift_events ?? [],
    [tournament],
  );
  const strategyNames = useMemo<Record<string, string>>(() => {
    const map: Record<string, string> = { ...STRATEGY_FALLBACK_NAMES };
    for (const meta of tournament?.strategies ?? []) {
      map[meta.id] = meta.name_ru;
    }
    return map;
  }, [tournament]);
  const availableTimeframes = useMemo<Array<{ id: string; label: string }>>(() => {
    const raw = tournament?.available_timeframes;
    if (!raw || raw.length === 0) {
      return DEFAULT_SEARCH_TIMEFRAMES;
    }
    return raw.map((id) => ({ id, label: id }));
  }, [tournament]);
  const killSwitchActive = Boolean(tournament?.global_kill_switch);
  const initials = useMemo(
    () => (correlation?.bot_names ?? []).map((name) => name.split(" ")[0] ?? name),
    [correlation],
  );
  const searchSummary = searchResult?.summary ?? null;
  const appliedFilters =
    searchResult?.filter_config ?? searchResult?.summary?.filter_config ?? null;
  const appliedPreset = searchResult?.preset ?? searchResult?.summary?.preset ?? null;
  const funnelSummary =
    searchResult?.funnel_summary ?? searchResult?.summary?.funnel_summary ?? null;
  const breakdowns = searchResult?.breakdowns ?? searchResult?.summary?.breakdowns ?? null;
  const searchCandidates = useMemo(() => searchResult?.candidates ?? [], [searchResult]);
  const visibleCandidates = useMemo(() => {
    if (!appliedFilters) {
      return searchCandidates;
    }
    return searchCandidates.filter((candidate) => {
      if (
        appliedFilters.exclude_cost_dominated &&
        (candidate.cost_dominated || candidate.verdict === "REJECTED_COSTS")
      ) {
        return false;
      }
      if (appliedFilters.require_positive_stress_2x && candidate.stress_2x_positive === false) {
        return false;
      }
      return true;
    });
  }, [appliedFilters, searchCandidates]);
  const selectedCandidate = useMemo(
    () =>
      visibleCandidates.find((candidate) => candidate.candidate_id === selectedCandidateId) ?? null,
    [selectedCandidateId, visibleCandidates],
  );
  const selectedCandidateFolds = useMemo(() => {
    if (!selectedCandidate) {
      return [] as Array<{
        fold: BotSearchCandidate["folds"][number];
        boundary: BotSearchCandidate["fold_boundaries"][number] | null;
      }>;
    }
    return selectedCandidate.folds.map((fold) => ({
      fold,
      boundary:
        selectedCandidate.fold_boundaries.find((item) => item.fold_index === fold.fold_index) ??
        null,
    }));
  }, [selectedCandidate]);


  return (
    <div
      className="flex-1 min-h-0 flex flex-col gap-2 p-2 overflow-hidden"
      data-testid="bots-tournament-tab"
    >
      {/* Live Bot Signals Scanner Strip */}
      {liveSignals.length > 0 && (
        <div
          data-testid="bots-live-signals-feed"
          className="shrink-0 rounded-md border border-white/[0.08] bg-[#18181B] px-2.5 py-1.5 flex items-center gap-2 overflow-x-auto whitespace-nowrap"
        >
          <span className="text-[10px] font-semibold text-emerald-300 shrink-0">
            Живые сигналы ({liveSignals.length}):
          </span>
          {liveSignals.slice(0, 8).map((sig) => {
            const isLong = sig.direction === "LONG";
            return (
              <div
                key={sig.id}
                data-testid={`live-signal-card-${sig.id}`}
                className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-lg border border-white/[0.10] bg-[#09090B] text-[10px] shrink-0"
              >
                <span
                  className={`font-semibold ${isLong ? "text-emerald-300" : "text-orange-300"}`}
                >
                  {sig.direction}
                </span>
                <span className="font-mono font-semibold text-[#FAFAFA]">{sig.ticker}</span>
                <span className="text-[#A1A1AA]">{sig.strategy_id}</span>
                <span className="font-num text-[#E4E4E7]">
                  {formatPrice(sig.entry_price)}
                </span>
                {sig.regime_label_ru && (
                  <span className="px-1 py-px rounded bg-[#3B82F6]/[0.12] text-[8.5px] text-blue-400">
                    {sig.regime_label_ru}
                  </span>
                )}
                {sig.ml_score && (
                  <span className="px-1 py-px rounded bg-violet-500/12 text-[8.5px] text-violet-200 font-num">
                    ML {formatPercent(sig.ml_score, false, 0)}
                  </span>
                )}
                {onAcceptBotSignal && (
                  <button
                    type="button"
                    data-testid={`accept-bot-signal-${sig.id}`}
                    onClick={() => onAcceptBotSignal(sig)}
                    className="h-[18px] px-1.5 rounded border border-white/[0.12] bg-white/[0.08] hover:bg-white/[0.08] text-[9.5px] font-medium text-[#FAFAFA] cursor-pointer"
                  >
                    Принять в OrderDiff
                  </button>
                )}
              </div>
            );
          })}
        </div>
      )}

      {/* Toolbar */}
      <div className="shrink-0 flex flex-wrap items-center justify-between gap-2 px-1">
        <div className="flex items-center gap-2 min-w-0">
          <Bot className="h-4 w-4 text-[#FAFAFA] shrink-0" />
          <span className="text-[12px] font-semibold text-[#FAFAFA] truncate">
            {bots.length > 0 ? `Турнир ботов (${bots.length})` : "Турнир стратегий"}
          </span>
          <div
            className="flex items-center gap-0.5 rounded-lg bg-white/[0.04] p-0.5"
            data-testid="bots-tabs"
          >
            <button
              type="button"
              data-testid="bots-tab-tournament"
              aria-pressed={tab === "tournament"}
              onClick={() => setTab("tournament")}
              className={`px-2 py-0.5 rounded-md text-[10.5px] font-medium cursor-pointer transition-colors whitespace-nowrap ${
                tab === "tournament"
                  ? "bg-white/[0.10] text-[#FAFAFA] border border-white/[0.14]"
                  : "text-[#A1A1AA] border border-transparent hover:text-[#FAFAFA]"
              }`}
            >
              Турнир
            </button>
            <button
              type="button"
              data-testid="bots-tab-search"
              aria-pressed={tab === "search"}
              onClick={() => setTab("search")}
              className={`px-2 py-0.5 rounded-md text-[10.5px] font-medium cursor-pointer transition-colors whitespace-nowrap inline-flex items-center gap-1 ${
                tab === "search"
                  ? "bg-white/[0.08] text-[#FAFAFA] border border-white/[0.12]"
                  : "text-[#A1A1AA] border border-transparent hover:text-[#FAFAFA]"
              }`}
            >
              <Search className="h-3 w-3" />
              Поиск и Walk-Forward
            </button>
          </div>
          {tab === "tournament" && (
            <div className="flex items-center gap-0.5 rounded-lg bg-white/[0.04] p-0.5">
              <button
                type="button"
                data-testid="bots-mode-gated"
                aria-pressed={showGated}
                onClick={() => void handleToggleGated(true)}
                className={`px-2 py-0.5 rounded-md text-[10.5px] font-medium cursor-pointer transition-colors ${
                  showGated
                    ? "bg-white/[0.08] text-[#FAFAFA] border border-white/[0.12]"
                    : "text-[#A1A1AA] border border-transparent hover:text-[#FAFAFA]"
                }`}
              >
                С гейтами
              </button>
              <button
                type="button"
                data-testid="bots-mode-raw"
                aria-pressed={!showGated}
                onClick={() => void handleToggleGated(false)}
                className={`px-2 py-0.5 rounded-md text-[10.5px] font-medium cursor-pointer transition-colors ${
                  !showGated
                    ? "bg-amber-500/20 text-amber-200 border border-amber-500/40"
                    : "text-[#A1A1AA] border border-transparent hover:text-[#FAFAFA]"
                }`}
              >
                Сырые
              </button>
            </div>
          )}
        </div>
        <div className="flex items-center gap-2 shrink-0">
          {tab === "tournament" && replayNote && (
            <span className="text-[10px] text-[#A1A1AA] truncate max-w-[280px]" title={replayNote}>
              {replayNote}
            </span>
          )}
          {tab === "tournament" && (
            <button
              type="button"
              data-testid="bots-replay-btn"
              onClick={() => void handleReplay()}
              disabled={replayBusy}
              className="h-[26px] px-2.5 rounded-md bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[11px] font-medium flex items-center gap-1.5 disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer transition-colors whitespace-nowrap"
              title="Офлайн-реплей 4 стратегий на реальных свечах (Triple-Barrier, Decimal)"
            >
              {replayBusy ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Play className="h-3.5 w-3.5" />
              )}
              Прогнать анализ (выходной)
            </button>
          )}
        </div>
      </div>

      {(error || tournament?.global_kill_switch) && (
        <div
          data-testid="bots-error"
          className="shrink-0 px-2.5 py-1 rounded-lg border border-rose-500/40 bg-rose-500/10 text-[11px] text-rose-200 flex items-center gap-1.5"
        >
          <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
          <span className="truncate">
            {tournament?.global_kill_switch
              ? "Глобальный Kill Switch активен — запуск SHADOW/PAPER запрещён."
              : error}
          </span>
        </div>
      )}


      {tab === "tournament" ? (
        <>
          {/* Tournament table — own horizontal scroll; action column is sticky so buttons never clip */}
          <div className="flex-1 min-h-0 min-w-0 flex flex-col rounded-xl bg-white/[0.02] overflow-hidden">
            <div
              className="flex-1 min-h-0 overflow-auto"
              data-testid="bots-table-scroll"
            >
              <table
                className="w-full min-w-[1180px] text-[11px] border-collapse"
                data-testid="bots-tournament-table"
              >
                <thead className="sticky top-0 z-10 bg-[#09090B]">
                  <tr className="text-[10px] uppercase tracking-wider text-[#71717A]">
                    <th className="text-left font-medium px-2.5 py-1.5">Бот · Статус</th>
                    <th className="text-right font-medium px-2 py-1.5">Сделок</th>
                    <th className="text-right font-medium px-2 py-1.5">Win Rate %</th>
                    <th className="text-right font-medium px-2 py-1.5">Expectancy (R)</th>
                    <th className="text-right font-medium px-2 py-1.5">Gross P&amp;L ₽</th>
                    <th className="text-right font-medium px-2 py-1.5">Комиссии/Спред ₽</th>
                    <th className="text-right font-medium px-2 py-1.5">Net P&amp;L ₽</th>
                    <th className="text-right font-medium px-2 py-1.5">Max DD %</th>
                    <th className="text-right font-medium px-2 py-1.5">Доля издержек %</th>
                    <th className="text-right font-medium px-2 py-1.5">Gated − Raw</th>
                    <th className="sticky right-0 z-20 text-right font-medium px-2.5 py-1.5 bg-[#09090B] border-l border-white/[0.06]">
                      Действия
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {loading && bots.length === 0 ? (
                    <tr>
                      <td colSpan={11} className="px-3 py-6 text-center text-[#A1A1AA]">
                        <span className="inline-flex items-center gap-2">
                          <Loader2 className="h-3.5 w-3.5 animate-spin text-[#FAFAFA]" />
                          Загрузка турнира ботов…
                        </span>
                      </td>
                    </tr>
                  ) : bots.length === 0 ? (
                    <tr>
                      <td colSpan={11} className="px-3 py-6 text-center text-[#A1A1AA]">
                        Боты ещё не загружены. Нажмите «Прогнать анализ (выходной)».
                      </td>
                    </tr>
                  ) : null}
                  {bots.map((bot) => {
                    const metrics = pickMetrics(bot, showGated);
                    const busy = actionBotId === bot.bot_id;
                    const isSelected = selectedBotId === bot.bot_id;
                    const delta = bot.delta;
                    const costDominated = metrics ? isCostDominated(metrics) : false;
                    return (
                      <tr
                        key={bot.bot_id}
                        data-testid={`bot-row-${bot.bot_id}`}
                        className={`border-t border-white/[0.04] hover:bg-white/[0.03] transition-colors ${
                          isSelected ? "bg-white/[0.08]/[0.06]" : ""
                        }`}
                      >
                        <td className="px-2.5 py-1.5 min-w-[200px]">
                          <div className="flex flex-col gap-0.5">
                            <span className="text-[11.5px] font-medium text-[#FAFAFA] truncate">
                              {bot.name_ru}
                            </span>
                            <div className="flex items-center gap-1 flex-wrap">
                              <span
                                data-testid={`bot-${bot.bot_id}-mode`}
                                className={`px-1.5 py-px rounded border text-[9px] font-semibold leading-none ${modeBadgeClass(
                                  bot.mode,
                                )}`}
                              >
                                {bot.mode}
                              </span>
                              <span
                                data-testid={`bot-${bot.bot_id}-decision`}
                                className={`px-1.5 py-px rounded border text-[9px] font-semibold leading-none ${decisionBadgeClass(
                                  bot.decision,
                                )}`}
                                title={bot.decision_reason_ru ?? undefined}
                              >
                                {decisionLabel(bot.decision)}
                              </span>
                              {costDominated && (
                                <span
                                  data-testid={`bot-${bot.bot_id}-costflag`}
                                  className="px-1.5 py-px rounded border border-orange-500/45 bg-orange-500/14 text-orange-200 text-[9px] font-semibold leading-none"
                                  title="Издержки съедают > 80% валового результата — тариф/ТФ душит стратегию"
                                >
                                  COST_DOMINATED
                                </span>
                              )}
                            </div>
                            {bot.config && (
                              <span
                                className="text-[9px] text-[#FAFAFA] truncate max-w-[220px]"
                                data-testid={`bot-${bot.bot_id}-config`}
                                title={`Кандидат ${bot.config.candidate_id ?? "—"} · ${bot.config.source}`}
                              >
                                WF-конфиг: {bot.config.ticker} {bot.config.timeframe} · TP{" "}
                                {formatPrice(bot.config.tp_atr_mult, 1)} / SL{" "}
                                {formatPrice(bot.config.sl_atr_mult, 1)} · TE{" "}
                                {bot.config.time_exit_bars}
                              </span>
                            )}
                            {bot.note && (
                              <span
                                className="text-[9.5px] text-[#71717A] truncate max-w-[220px]"
                                title={bot.note}
                              >
                                {bot.note}
                              </span>
                            )}
                            {bot.signal_funnel && (
                              <span
                                data-testid={`bot-${bot.bot_id}-funnel`}
                                className="text-[9px] text-[#71717A] font-num truncate max-w-[240px]"
                                title="Воронка сигналов: сырые сигналы → отрезано сессией/гейтами/риском → исполнено сделок"
                              >
                                Сигналы {bot.signal_funnel.raw_signals_count} → блок{" "}
                                {bot.signal_funnel.blocked_by_session +
                                  bot.signal_funnel.blocked_by_spread_atr +
                                  bot.signal_funnel.blocked_by_news_shock +
                                  bot.signal_funnel.blocked_by_ml_gate +
                                  bot.signal_funnel.blocked_by_risk_or_cooldown}{" "}
                                → сделок {bot.signal_funnel.executed_trades_count}
                              </span>
                            )}
                          </div>
                        </td>
                        <td
                          className="text-right font-num px-2 py-1.5 text-[#FAFAFA]"
                          data-testid={`bot-${bot.bot_id}-trades`}
                        >
                          {metrics ? metrics.trades_count : "—"}
                        </td>
                        <td
                          className="text-right font-num px-2 py-1.5 text-[#FAFAFA]"
                          data-testid={`bot-${bot.bot_id}-winrate`}
                        >
                          {metrics ? formatPercent(metrics.win_rate_pct, false, 1) : "—"}
                        </td>
                        <td
                          className="text-right font-num px-2 py-1.5 text-[#FAFAFA]"
                          data-testid={`bot-${bot.bot_id}-expectancy`}
                        >
                          {metrics ? formatR(metrics.expectancy_r) : "—"}
                        </td>
                        <td
                          className={`text-right font-num px-2 py-1.5 ${
                            metrics && decimalSign(metrics.gross_pnl_rub) === -1
                              ? "text-rose-300"
                              : "text-[#FAFAFA]"
                          }`}
                          data-testid={`bot-${bot.bot_id}-gross`}
                          title="P&L до комиссий и проскальзывания"
                        >
                          {metrics ? formatSignedRub(metrics.gross_pnl_rub) : "—"}
                        </td>
                        <td
                          className="text-right font-num px-2 py-1.5 text-[#FAFAFA]"
                          data-testid={`bot-${bot.bot_id}-fees`}
                          title={
                            metrics
                              ? `Комиссия ${formatRub(metrics.commission_rub, 2)} · Спред/слиппедж ${formatRub(metrics.slippage_cost_rub, 2)}`
                              : undefined
                          }
                        >
                          {metrics ? (
                            <div className="flex flex-col items-end leading-tight">
                              <span>{formatRub(metrics.total_costs_rub, 2)}</span>
                              <span className="text-[9px] text-[#71717A]">
                                {formatRub(metrics.commission_rub, 2)} /{" "}
                                {formatRub(metrics.slippage_cost_rub, 2)}
                              </span>
                            </div>
                          ) : (
                            "—"
                          )}
                        </td>
                        <td
                          className={`text-right font-num px-2 py-1.5 ${
                            metrics && decimalSign(metrics.net_pnl_rub) === -1
                              ? "text-rose-300"
                              : "text-[#FAFAFA]"
                          }`}
                          data-testid={`bot-${bot.bot_id}-net`}
                        >
                          {metrics ? formatSignedRub(metrics.net_pnl_rub) : "—"}
                        </td>
                        <td
                          className="text-right font-num px-2 py-1.5 text-[#FAFAFA]"
                          data-testid={`bot-${bot.bot_id}-dd`}
                        >
                          {metrics ? formatPercent(metrics.max_dd_pct, false, 2) : "—"}
                        </td>
                        <td
                          className={`text-right font-num px-2 py-1.5 ${
                            costDominated ? "text-orange-200" : "text-[#FAFAFA]"
                          }`}
                          data-testid={`bot-${bot.bot_id}-costs`}
                        >
                          {metrics ? formatPercent(feesToGrossPct(metrics), false, 1) : "—"}
                        </td>
                        <td
                          className="text-right font-num px-2 py-1.5"
                          data-testid={`bot-${bot.bot_id}-delta`}
                          title="Разница метрик Gated − Raw по Net P&L и Expectancy (R)"
                        >
                          {delta ? (
                            <div className="flex flex-col items-end leading-tight">
                              <span
                                className={
                                  (decimalSign(delta.net_pnl_rub) ?? 0) >= 0
                                    ? "text-emerald-300"
                                    : "text-rose-300"
                                }
                              >
                                {formatSignedRub(delta.net_pnl_rub)}
                              </span>
                              <span className="text-[9.5px] text-[#A1A1AA]">
                                {formatSignedR(delta.expectancy_r)}
                              </span>
                            </div>
                          ) : (
                            "—"
                          )}
                        </td>
                        <td className="sticky right-0 z-[1] px-2.5 py-1.5 bg-[#09090B]/95 backdrop-blur border-l border-white/[0.06]">
                          <div className="flex items-center justify-end gap-1 whitespace-nowrap">
                            <button
                              type="button"
                              data-testid={`bots-action-shadow-${bot.bot_id}`}
                              onClick={() => void handleMode(bot.bot_id, "SHADOW")}
                              disabled={busy || Boolean(tournament?.global_kill_switch)}
                              className="shrink-0 px-2 h-[22px] rounded-md border border-white/[0.08] bg-[#18181B] text-[#FAFAFA] text-[10px] font-medium hover:bg-[#222226] disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer transition-colors"
                              title="Перевести бота в SHADOW (наблюдение без LIVE-автотрейда)"
                            >
                              В SHADOW
                            </button>
                            <button
                              type="button"
                              data-testid={`bots-action-pause-${bot.bot_id}`}
                              onClick={() => void handleMode(bot.bot_id, "PAUSED")}
                              disabled={busy}
                              className="shrink-0 px-2 h-[22px] rounded-md border border-transparent bg-transparent text-[#A1A1AA] text-[10px] font-medium hover:bg-amber-500/12 hover:text-amber-300 disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer transition-colors"
                            >
                              Пауза
                            </button>
                            <button
                              type="button"
                              data-testid={`bots-action-kill-${bot.bot_id}`}
                              onClick={() => void handleMode(bot.bot_id, "KILLED")}
                              disabled={busy}
                              className="shrink-0 px-2 h-[22px] rounded-md border border-transparent bg-transparent text-red-400 text-[10px] font-medium hover:bg-red-500/15 hover:text-red-300 disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer transition-colors inline-flex items-center gap-1"
                            >
                              <Square className="h-2.5 w-2.5" strokeWidth={1.5} />
                              Kill
                            </button>
                            <button
                              type="button"
                              data-testid={`bots-action-trades-${bot.bot_id}`}
                              aria-pressed={isSelected}
                              onClick={() => void handleToggleTrades(bot.bot_id)}
                              className={`shrink-0 px-2 h-[22px] rounded-md border text-[10px] font-medium cursor-pointer transition-colors ${
                                isSelected
                                  ? "border-white/[0.14] bg-[#222226] text-[#FAFAFA]"
                                  : "border-transparent bg-transparent text-[#A1A1AA] hover:bg-white/[0.06] hover:text-[#FAFAFA]"
                              }`}
                            >
                              Сделки
                            </button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            {selectedBotId && (
              <div
                className="shrink-0 max-h-[34%] overflow-auto border-t border-white/[0.06] bg-[#09090B]/60"
                data-testid="bots-trades-feed"
              >
                <div className="sticky top-0 z-10 h-[26px] px-2.5 bg-[#09090B] border-b border-white/[0.05] flex items-center justify-between gap-2">
                  <span className="text-[10.5px] text-[#A1A1AA] truncate">
                    Лента сделок: {selectedBot?.name_ru ?? selectedBotId} ·{" "}
                    {showGated ? "с гейтами" : "сырые"}
                  </span>
                  <span className="text-[10px] text-[#71717A] font-num">
                    {trades.length} сделок
                  </span>
                </div>
                {tradesLoading ? (
                  <div className="px-3 py-4 text-center text-[11px] text-[#A1A1AA] inline-flex items-center gap-2 w-full justify-center">
                    <Loader2 className="h-3.5 w-3.5 animate-spin text-[#FAFAFA]" />
                    Загрузка сделок…
                  </div>
                ) : tradesError ? (
                  <div className="px-3 py-4 text-center text-[11px] text-rose-300">
                    {tradesError}
                  </div>
                ) : trades.length === 0 ? (
                  <div className="px-3 py-4 text-center text-[11px] text-[#71717A]">
                    У бота пока нет закрытых сделок в этом режиме.
                  </div>
                ) : (
                  <table className="w-full text-[10.5px] border-collapse">
                    <thead>
                      <tr className="text-[9.5px] uppercase tracking-wider text-[#71717A]">
                        <th className="text-left font-medium px-2.5 py-1">Вход</th>
                        <th className="text-left font-medium px-2 py-1">Напр.</th>
                        <th className="text-right font-medium px-2 py-1">Цена входа</th>
                        <th className="text-right font-medium px-2 py-1">Цена выхода</th>
                        <th className="text-right font-medium px-2 py-1">Причина</th>
                        <th className="text-right font-medium px-2 py-1">R</th>
                        <th className="text-right font-medium px-2 py-1">P&amp;L ₽</th>
                        <th className="text-right font-medium px-2.5 py-1">Сессия</th>
                      </tr>
                    </thead>
                    <tbody>
                      {trades.map((trade) => (
                        <tr
                          key={`${trade.id}-${trade.entry_ts}`}
                          data-testid="bot-trade-row"
                          className="border-t border-white/[0.04] font-num"
                        >
                          <td className="px-2.5 py-1 text-[#A1A1AA]">
                            {formatDateTimeShort(trade.entry_ts)}
                          </td>
                          <td
                            className={`px-2 py-1 font-semibold ${
                              trade.direction === "LONG" ? "text-emerald-400" : "text-rose-400"
                            }`}
                          >
                            {trade.direction}
                          </td>
                          <td className="text-right px-2 py-1 text-[#FAFAFA]">
                            {formatPrice(trade.entry_price, 2)}
                          </td>
                          <td className="text-right px-2 py-1 text-[#FAFAFA]">
                            {formatPrice(trade.exit_price, 2)}
                          </td>
                          <td className={`text-right px-2 py-1 ${exitReasonClass(trade.exit_reason)}`}>
                            {exitReasonLabel(trade.exit_reason)}
                          </td>
                          <td
                            className={`text-right px-2 py-1 ${
                              (decimalSign(trade.pnl_r) ?? 0) >= 0
                                ? "text-emerald-300"
                                : "text-rose-300"
                            }`}
                          >
                            {formatR(trade.pnl_r)}
                          </td>
                          <td
                            className={`text-right px-2 py-1 ${
                              (decimalSign(trade.pnl_rub) ?? 0) >= 0
                                ? "text-emerald-300"
                                : "text-rose-300"
                            }`}
                          >
                            {formatSignedRub(trade.pnl_rub)}
                          </td>
                          <td className="text-right px-2.5 py-1 text-[#A1A1AA]">{trade.session}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            )}
          </div>
          <div
            className="shrink-0 grid gap-2 lg:grid-cols-2 max-h-[220px] overflow-auto"
            data-testid="bots-insights-grid"
          >
            {/* Correlation & portfolio totals */}
            <div
              className="min-w-0 rounded-xl bg-white/[0.02] p-2 overflow-auto"
              data-testid="bots-correlation-panel"
            >
              <div className="flex items-center gap-1.5 mb-1.5">
                <Grid3x3 className="h-3.5 w-3.5 text-[#FAFAFA] shrink-0" />
                <span className="text-[11px] font-semibold text-[#FAFAFA]">Корреляция сделок</span>
              </div>
              {!analytics?.has_data || !correlation || correlation.bot_ids.length === 0 ? (
                <div className="text-[10.5px] text-[#71717A] leading-relaxed">
                  Пока нет данных. Прогоните анализ (выходной), чтобы увидеть корреляцию дневного
                  P&amp;L между ботами.
                </div>
              ) : (
                <>
                  <div className="text-[9.5px] text-[#71717A] mb-1.5">
                    Дневной P&amp;L · {correlation.dates.length} дн. · {analytics.ticker}{" "}
                    {analytics.timeframe}
                  </div>
                  <div
                    className="grid gap-1 text-[9.5px] font-num"
                    style={{
                      gridTemplateColumns: `minmax(0, 1fr) repeat(${correlation.bot_ids.length}, 40px)`,
                    }}
                  >
                    <span />
                    {initials.map((name, idx) => (
                      <span
                        key={`h-${correlation.bot_ids[idx] ?? idx}`}
                        className="text-center text-[#71717A] truncate"
                        title={correlation.bot_names[idx]}
                      >
                        {name}
                      </span>
                    ))}
                    {correlation.matrix.map((row, rowIdx) => (
                      <div
                        key={`row-${correlation.bot_ids[rowIdx] ?? rowIdx}`}
                        className="contents"
                      >
                        <span
                          className="text-[#A1A1AA] truncate pr-1"
                          title={correlation.bot_names[rowIdx]}
                        >
                          {initials[rowIdx] ?? correlation.bot_ids[rowIdx]}
                        </span>
                        {row.map((value, colIdx) => (
                          <span
                            key={`c-${rowIdx}-${colIdx}`}
                            data-testid={`bot-corr-${rowIdx}-${colIdx}`}
                            className={`text-center px-0.5 py-0.5 rounded bg-white/[0.03] ${correlationCellClass(
                              value,
                            )}`}
                          >
                            {value === null ? "—" : formatPrice(value, 2)}
                          </span>
                        ))}
                      </div>
                    ))}
                  </div>
                  <div className="mt-2 pt-2 border-t border-white/[0.05] grid grid-cols-2 gap-x-3 gap-y-0.5 text-[10px] text-[#A1A1AA]">
                    <div className="flex items-center justify-between">
                      <span>Gross P&amp;L</span>
                      <span className="font-num text-[#FAFAFA]">
                        {formatSignedRub(analytics.total_gross_pnl_rub ?? "0")}
                      </span>
                    </div>
                    <div className="flex items-center justify-between">
                      <span>Итого Net P&amp;L</span>
                      <span className="font-num text-[#FAFAFA]">
                        {formatSignedRub(analytics.total_net_pnl_rub)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between">
                      <span>Общие издержки</span>
                      <span className="font-num text-[#FAFAFA]">
                        {formatRub(analytics.total_costs_rub, 2)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between">
                      <span>Доля издержек</span>
                      <span
                        className={`font-num ${
                          analytics.cost_flag === "COST_DOMINATED"
                            ? "text-orange-200"
                            : "text-[#FAFAFA]"
                        }`}
                      >
                        {formatPercent(analytics.cost_share_pct, false, 1)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between">
                      <span>Max DD портфеля</span>
                      <span className="font-num text-[#FAFAFA]">
                        {formatPercent(analytics.combined_max_dd_pct, false, 2)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between">
                      <span>Max DD портфеля, ₽</span>
                      <span className="font-num text-[#FAFAFA]">
                        {formatRub(analytics.combined_max_dd_rub ?? "0.00", 2)}
                      </span>
                    </div>
                  </div>
                </>
              )}
              <div className="mt-2 flex items-center gap-1 text-[9px] text-[#71717A]">
                <Activity className="h-3 w-3 shrink-0" />
                <span>Decimal-математика на бэкенде · RiskEngine + Kill Switch</span>
              </div>
            </div>
            {/* Drift & Cost Guard journal */}
            <div
              className="min-w-0 rounded-xl bg-white/[0.02] p-2 overflow-auto"
              data-testid="bots-drift-panel"
            >
              <div className="flex items-center gap-1.5 mb-1.5">
                <ShieldAlert className="h-3.5 w-3.5 text-amber-300 shrink-0" />
                <span className="text-[11px] font-semibold text-[#FAFAFA]">
                  Drift Guard · авто-паузы и деградация
                </span>
              </div>
              {driftEvents.length === 0 ? (
                <div className="text-[10.5px] text-[#71717A] leading-relaxed">
                  Событий пока нет. Drift Guard переводит бота в PAUSED на дневном стоп-лимите или
                  серии стопов, в FROZEN — на падении Expectancy и пробое Max DD, и блокирует
                  авто-промоут при COST_DOMINATED.
                </div>
              ) : (
                <div className="flex flex-col gap-1">
                  {driftEvents.map((event) => (
                    <div
                      key={`${event.id}-${event.created_at}`}
                      data-testid="bot-drift-event"
                      className="flex items-start gap-2 rounded-lg bg-white/[0.03] px-2 py-1"
                    >
                      <AlertTriangle
                        className={`h-3 w-3 shrink-0 mt-[2px] ${driftSeverityClass(event.severity)}`}
                      />
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-1.5 flex-wrap">
                          <span
                            className={`text-[10px] font-semibold ${driftSeverityClass(event.severity)}`}
                          >
                            {driftEventLabel(event.event_type)}
                          </span>
                          <span className="text-[9.5px] text-[#A1A1AA]">
                            {strategyNames[event.bot_id] ?? event.bot_id}
                          </span>
                          {event.new_mode && (
                            <span className="text-[9px] px-1 py-px rounded border border-white/[0.10] text-[#E4E4E7]">
                              {event.previous_mode ?? "—"} → {event.new_mode}
                            </span>
                          )}
                          <span className="ml-auto text-[9px] text-[#71717A] font-num">
                            {formatDateTimeShort(event.created_at)}
                          </span>
                        </div>
                        <div
                          className="text-[9.5px] text-[#A1A1AA] leading-snug break-words"
                          title={event.reason_ru}
                        >
                          {event.reason_ru}
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </>
      ) : (
        <>
          {/* Mass Walk-Forward search controls */}
          <div className="shrink-0 rounded-xl bg-white/[0.02] p-2 flex flex-wrap items-end gap-2">
            <label className="flex flex-col gap-1 min-w-[200px] flex-1">
              <span className="text-[9.5px] uppercase tracking-wider text-[#71717A]">
                Тикеры (через запятую)
              </span>
              <input
                data-testid="bots-search-tickers"
                value={searchTickers}
                onChange={(event) => setSearchTickers(event.target.value)}
                className="h-[26px] px-2 rounded-lg bg-[#09090B] border border-[#27272A] text-[11px] text-[#FAFAFA] font-num outline-none focus:border-white/[0.22]"
                placeholder="SBER, LKOH, T, GAZP"
              />
            </label>
            <div className="flex flex-col gap-1">
              <span className="text-[9.5px] uppercase tracking-wider text-[#71717A]">
                Таймфреймы
              </span>
              <div className="flex items-center gap-1">
                {availableTimeframes.map((tf) => {
                  const active = searchTimeframes.includes(tf.id);
                  return (
                    <button
                      key={tf.id}
                      type="button"
                      data-testid={`bots-search-tf-${tf.id}`}
                      aria-pressed={active}
                      onClick={() => handleToggleTimeframe(tf.id)}
                      className={`h-[26px] px-2 rounded-lg border text-[10.5px] font-medium cursor-pointer transition-colors ${
                        active
                          ? "border-white/[0.12] bg-white/[0.08] text-[#FAFAFA]"
                          : "border-[#27272A] bg-[#09090B] text-[#A1A1AA] hover:text-[#FAFAFA]"
                      }`}
                    >
                      {tf.label}
                    </button>
                  );
                })}
              </div>
            </div>
            <label className="flex flex-col gap-1">
              <span className="text-[9.5px] uppercase tracking-wider text-[#71717A]">
                Тариф, %
              </span>
              <select
                data-testid="bots-search-tariff"
                value={searchTariff}
                onChange={(event) => setSearchTariff(event.target.value)}
                className="h-[26px] px-2 rounded-lg bg-[#09090B] border border-[#27272A] text-[11px] text-[#FAFAFA] outline-none focus:border-white/[0.22] cursor-pointer"
              >
                <option value="0.05">0,05%</option>
                <option value="0.1">0,10%</option>
                <option value="both">0,05% + 0,10%</option>
              </select>
            </label>
            <label className="flex flex-col gap-1 w-[120px]">
              <span className="text-[9.5px] uppercase tracking-wider text-[#71717A]">
                Макс. комбинаций
              </span>
              <input
                data-testid="bots-search-max-trials"
                value={searchMaxTrials}
                onChange={(event) => setSearchMaxTrials(event.target.value)}
                inputMode="numeric"
                className="h-[26px] px-2 rounded-lg bg-[#09090B] border border-[#27272A] text-[11px] text-[#FAFAFA] font-num outline-none focus:border-white/[0.22]"
              />
            </label>
            <button
              type="button"
              data-testid="bots-search-run-btn"
              onClick={() => void handleSearch()}
              disabled={searchBusy || portfolioBusy}
              className="h-[26px] px-2.5 rounded-md bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[11px] font-medium flex items-center gap-1.5 disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer transition-colors whitespace-nowrap"
              title="Grid/Random прогон с Walk-Forward IS/OOS, embargo и анти-переобучением"
            >
              {searchBusy ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Search className="h-3.5 w-3.5" />
              )}
              Запустить поиск (Walk-Forward)
            </button>
            <label className="flex flex-col gap-1">
              <span className="text-[9.5px] uppercase tracking-wider text-[#71717A]">
                Фандинг
              </span>
              <select
                data-testid="bots-portfolio-funding"
                value={fundingPreset}
                onChange={(event) => setFundingPreset(event.target.value as BotFundingPreset)}
                className="h-[26px] px-2 rounded-lg bg-[#09090B] border border-[#27272A] text-[10.5px] text-[#FAFAFA] outline-none cursor-pointer"
              >
                <option value="per_instrument_asymmetric">per_instrument_asymmetric</option>
                <option value="asymmetric">asymmetric</option>
                <option value="zero">zero</option>
                <option value="symmetric">symmetric</option>
              </select>
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-[9.5px] uppercase tracking-wider text-[#71717A]">
                ML Meta-Labeling
              </span>
              <select
                data-testid="bots-portfolio-ml-mode"
                value={mlMetaMode}
                onChange={(event) => setMlMetaMode(event.target.value as BotMetaLabelMode)}
                className="h-[26px] px-2 rounded-lg bg-[#09090B] border border-[#27272A] text-[10.5px] text-[#FAFAFA] outline-none cursor-pointer"
              >
                <option value="off">Выкл</option>
                <option value="meta_gate">Gate</option>
                <option value="meta_sizing">Sizing</option>
              </select>
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-[9.5px] uppercase tracking-wider text-[#71717A]">
                Исполнение
              </span>
              <select
                data-testid="bots-portfolio-exec-mode"
                value={executionMode}
                onChange={(event) =>
                  setExecutionMode(event.target.value as "market_next_open" | "limit_pullback")
                }
                className="h-[26px] px-2 rounded-lg bg-[#09090B] border border-[#27272A] text-[10.5px] text-[#FAFAFA] outline-none cursor-pointer"
              >
                <option value="market_next_open">market_next_open</option>
                <option value="limit_pullback">limit_pullback</option>
              </select>
            </label>
            <button
              type="button"
              data-testid="bots-portfolio-search-btn"
              onClick={() => void handlePortfolioSearch()}
              disabled={portfolioBusy || searchBusy}
              className="h-[26px] px-2.5 rounded-lg bg-indigo-500/15 border border-indigo-500/40 text-indigo-200 text-[11px] font-medium flex items-center gap-1.5 hover:bg-indigo-500/25 disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer transition-colors whitespace-nowrap"
              title="Shared-equity кросс-инструментальный портфельный Walk-Forward поиск"
            >
              {portfolioBusy ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Grid3x3 className="h-3.5 w-3.5" />
              )}
              Портфельный поиск
            </button>
          </div>

          {/* Stage 11.2: presets and tunable promotion filters */}
          <div
            className="shrink-0 rounded-xl bg-white/[0.02] px-2 py-1.5 flex flex-col gap-1.5"
            data-testid="bots-search-filters-bar"
          >
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[9.5px] uppercase tracking-wider text-[#71717A]">
                Пресеты
              </span>
              {SEARCH_PRESETS.map((preset) => {
                const active = searchPreset === preset.id;
                return (
                  <button
                    key={preset.id}
                    type="button"
                    data-testid={`bots-search-preset-${preset.id}`}
                    aria-pressed={active}
                    title={preset.hint}
                    onClick={() => applyPreset(preset.id)}
                    className={`h-[24px] px-2 rounded-lg border text-[10.5px] font-medium cursor-pointer transition-colors whitespace-nowrap ${
                      active
                        ? "border-white/[0.12] bg-white/[0.08] text-[#FAFAFA]"
                        : "border-[#27272A] bg-[#09090B] text-[#A1A1AA] hover:text-[#FAFAFA]"
                    }`}
                  >
                    {preset.label}
                  </button>
                );
              })}
              {appliedPreset && (
                <span
                  data-testid="bots-search-applied-preset"
                  className="text-[9.5px] text-[#71717A] font-num"
                >
                  применён: {appliedPreset}
                </span>
              )}
              <button
                type="button"
                data-testid="bots-search-filters-toggle"
                aria-expanded={filtersOpen}
                onClick={() => setFiltersOpen((prev) => !prev)}
                className="ml-auto h-[24px] px-2 rounded-lg border border-[#27272A] bg-[#09090B] text-[10.5px] text-[#A1A1AA] hover:text-[#FAFAFA] cursor-pointer transition-colors inline-flex items-center gap-1 whitespace-nowrap"
              >
                {filtersOpen ? (
                  <ChevronDown className="h-3 w-3" />
                ) : (
                  <ChevronRight className="h-3 w-3" />
                )}
                Расширенные фильтры
              </button>
            </div>
            {filtersOpen && (
              <div
                className="grid gap-2 sm:grid-cols-3 lg:grid-cols-6"
                data-testid="bots-search-filters"
              >
                <FilterNumberField
                  label="min_trades (IS)"
                  testId="bots-search-min-trades"
                  value={filterMinTrades}
                  onChange={(value) => {
                    markFiltersDirty();
                    setFilterMinTrades(value);
                  }}
                />
                <FilterNumberField
                  label="min_oos_trades"
                  testId="bots-search-min-oos-trades"
                  value={filterMinOosTrades}
                  onChange={(value) => {
                    markFiltersDirty();
                    setFilterMinOosTrades(value);
                  }}
                />
                <FilterNumberField
                  label="min_distinct_days_oos"
                  testId="bots-search-min-distinct-days-oos"
                  value={filterMinDistinctDays}
                  onChange={(value) => {
                    markFiltersDirty();
                    setFilterMinDistinctDays(value);
                  }}
                />
                <FilterNumberField
                  label="max_fees_to_gross_pct"
                  testId="bots-search-max-fees-pct"
                  value={filterMaxFees}
                  onChange={(value) => {
                    markFiltersDirty();
                    setFilterMaxFees(value);
                  }}
                />
                <FilterNumberField
                  label="min_oos_is_ratio"
                  testId="bots-search-min-oos-is-ratio"
                  value={filterMinOosIsRatio}
                  onChange={(value) => {
                    markFiltersDirty();
                    setFilterMinOosIsRatio(value);
                  }}
                />
                <FilterNumberField
                  label="max_is_oos_delta, R"
                  testId="bots-search-max-is-oos-delta"
                  value={filterMaxIsOosDelta}
                  onChange={(value) => {
                    markFiltersDirty();
                    setFilterMaxIsOosDelta(value);
                  }}
                />
                <label className="flex items-center gap-1.5 text-[10px] text-[#E4E4E7] cursor-pointer">
                  <input
                    type="checkbox"
                    data-testid="bots-search-exclude-cost-dominated"
                    checked={filterExcludeCost}
                    onChange={(event) => {
                      markFiltersDirty();
                      setFilterExcludeCost(event.target.checked);
                    }}
                    className="accent-[#3B82F6]"
                  />
                  Скрыть COST_DOMINATED
                </label>
                <label className="flex items-center gap-1.5 text-[10px] text-[#E4E4E7] cursor-pointer">
                  <input
                    type="checkbox"
                    data-testid="bots-search-require-stress-2x"
                    checked={filterStress2x}
                    onChange={(event) => {
                      markFiltersDirty();
                      setFilterStress2x(event.target.checked);
                    }}
                    className="accent-[#3B82F6]"
                  />
                  Стресс 2× издержек &gt; 0
                </label>
              </div>
            )}
          </div>

          {searchError && (
            <div
              data-testid="bots-search-error"
              className="shrink-0 px-2.5 py-1 rounded-lg border border-rose-500/40 bg-rose-500/10 text-[11px] text-rose-200 flex items-center gap-1.5"
            >
              <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
              <span className="truncate">{searchError}</span>
            </div>
          )}

          {searchNote && !searchError && (
            <div
              data-testid="bots-search-note"
              className="shrink-0 px-2.5 py-1 rounded-lg border border-white/[0.12] bg-white/[0.08] text-[10.5px] text-[#FAFAFA] truncate"
              title={searchNote}
            >
              {searchNote}
            </div>
          )}

          {portfolioReport && (
            <div
              data-testid="bots-portfolio-report"
              className="shrink-0 rounded-xl border border-indigo-500/25 bg-indigo-500/[0.04] px-2.5 py-2 flex flex-col gap-1.5"
            >
              <div className="flex items-center justify-between gap-2 text-[10.5px]">
                <span className="font-semibold text-indigo-200">
                  Портфельный поиск (shared-equity) · {portfolioReport.tickers.join(", ")}
                </span>
                <span className="text-[#A1A1AA] font-num">
                  проверено {portfolioReport.trials_evaluated} · {portfolioReport.duration_ms} мс
                </span>
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-[10px] border-collapse font-num">
                  <thead className="text-[9px] uppercase tracking-wider text-[#71717A] border-b border-white/[0.06]">
                    <tr>
                      <th className="py-1 pr-2 text-left">Стратегия / ТФ</th>
                      <th className="py-1 px-1.5 text-left">Вердикт</th>
                      <th className="py-1 px-1.5 text-right">daily t</th>
                      <th className="py-1 px-1.5 text-right">trade t</th>
                      <th className="py-1 px-1.5 text-right">Sharpe</th>
                      <th className="py-1 px-1.5 text-right">Corr</th>
                      <th className="py-1 px-1.5 text-right">Overlap %</th>
                      <th className="py-1 px-1.5 text-right">Heat rej.</th>
                      <th className="py-1 px-1.5 text-right">Max DD %</th>
                      <th className="py-1 px-1.5 text-right">ML A/B (Δ t)</th>
                      <th className="py-1 pl-1.5 text-right">Stress 2×</th>
                    </tr>
                  </thead>
                  <tbody>
                    {portfolioReport.candidates.slice(0, 12).map((cand) => {
                      const mlActive =
                        cand.meta_labeling_mode !== undefined &&
                        cand.meta_labeling_mode !== "off";
                      const deltaSign = decimalSign(cand.delta_daily_t_stat ?? null);
                      return (
                        <tr
                          key={cand.candidate_id}
                          data-testid={`portfolio-cand-${cand.candidate_id}`}
                          onClick={() =>
                            setSelectedPortfolioCand((prev) =>
                              prev?.candidate_id === cand.candidate_id ? null : cand,
                            )
                          }
                          className="border-t border-white/[0.04] hover:bg-white/[0.03] cursor-pointer"
                        >
                          <td className="py-1 pr-2 text-left font-sans text-[#FAFAFA]">
                            {cand.params.strategy_id} · {cand.timeframe}
                          </td>
                          <td className="py-1 px-1.5 text-left">
                            <span
                              className={`px-1 py-px rounded border text-[8.5px] font-semibold ${verdictBadgeClass(cand.verdict)}`}
                            >
                              {cand.verdict}
                            </span>
                          </td>
                          <td className="py-1 px-1.5 text-right text-[#FAFAFA]">
                            {cand.daily_t_stat ?? "—"}
                          </td>
                          <td className="py-1 px-1.5 text-right text-[#FAFAFA]">
                            {cand.oos_t_stat ?? "—"}
                          </td>
                          <td className="py-1 px-1.5 text-right text-[#FAFAFA]">
                            {cand.daily_sharpe ?? "—"}
                          </td>
                          <td className="py-1 px-1.5 text-right text-[#FAFAFA]">
                            {cand.avg_pairwise_corr ?? "—"}
                          </td>
                          <td className="py-1 px-1.5 text-right text-[#FAFAFA]">
                            {formatPercent(cand.concurrent_overlap_pct, false, 1)}
                          </td>
                          <td className="py-1 px-1.5 text-right text-amber-200">
                            {cand.rejected_portfolio_heat}
                          </td>
                          <td className="py-1 px-1.5 text-right text-rose-300">
                            {formatPercent(cand.portfolio_max_dd_pct, false, 2)}
                          </td>
                          <td className="py-1 px-1.5 text-right whitespace-nowrap">
                            {mlActive ? (
                              <span className="inline-flex items-center gap-1">
                                <span
                                  className={
                                    deltaSign === 1
                                      ? "text-emerald-300"
                                      : deltaSign === -1
                                        ? "text-rose-300"
                                        : "text-[#A1A1AA]"
                                  }
                                >
                                  {cand.delta_daily_t_stat ?? "—"}
                                </span>
                                <span
                                  className={`px-1 py-px rounded border text-[8px] font-sans ${
                                    cand.ml_improved_oos
                                      ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-200"
                                      : "border-white/15 bg-white/5 text-[#A1A1AA]"
                                  }`}
                                >
                                  {cand.ml_improved_oos ? "ML Улучшил" : "Без эффекта"}
                                </span>
                              </span>
                            ) : (
                              <span className="text-[#71717A]">—</span>
                            )}
                          </td>
                          <td
                            className={`py-1 pl-1.5 text-right ${
                              decimalSign(cand.stress_2x_net_pnl_rub) === -1
                                ? "text-rose-300"
                                : "text-emerald-300"
                            }`}
                          >
                            {formatSignedRub(cand.stress_2x_net_pnl_rub)}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              {selectedPortfolioCand && (
                <div
                  data-testid="portfolio-candidate-drawer"
                  className="mt-1 rounded-lg border border-indigo-400/25 bg-[#09090B]/90 px-2.5 py-2 text-[10px] text-[#E4E4E7] flex flex-col gap-1.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-[#FAFAFA]">
                      {selectedPortfolioCand.params.strategy_id} · {selectedPortfolioCand.timeframe}{" "}
                      ({selectedPortfolioCand.tickers.join(", ")})
                    </span>
                    <button
                      type="button"
                      onClick={() => setSelectedPortfolioCand(null)}
                      className="text-[#A1A1AA] hover:text-[#FAFAFA] cursor-pointer"
                    >
                      Закрыть
                    </button>
                  </div>
                  <div className="text-[9.5px] text-[#A1A1AA]">
                    {selectedPortfolioCand.verdict_reason_ru}
                  </div>
                  {selectedPortfolioCand.meta_labeling_mode &&
                    selectedPortfolioCand.meta_labeling_mode !== "off" && (
                      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 font-num text-[9.5px] text-indigo-200 border-t border-white/[0.06] pt-1">
                        <span>
                          ML: {selectedPortfolioCand.meta_labeling_mode} (
                          {selectedPortfolioCand.meta_model_kind ?? "—"})
                        </span>
                        <span>
                          daily t: {selectedPortfolioCand.baseline_daily_t_stat ?? "—"} →{" "}
                          {selectedPortfolioCand.ml_daily_t_stat ?? "—"} (Δ{" "}
                          {selectedPortfolioCand.delta_daily_t_stat ?? "—"})
                        </span>
                        <span>
                          Max DD:{" "}
                          {formatPercent(
                            selectedPortfolioCand.baseline_max_dd_pct ?? null,
                            false,
                            2,
                          )}{" "}
                          → {formatPercent(selectedPortfolioCand.ml_max_dd_pct ?? null, false, 2)}
                        </span>
                        <span>
                          Отфильтровано: {selectedPortfolioCand.ml_filtered_signals_count ?? 0}
                        </span>
                        <span>
                          Purged train: {selectedPortfolioCand.ml_purged_train_events ?? 0}
                        </span>
                      </div>
                    )}
                </div>
              )}
            </div>
          )}

          {searchSummary && (
            <div
              data-testid="bots-search-summary"
              className="shrink-0 rounded-xl bg-white/[0.02] px-2.5 py-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-[#A1A1AA]"
            >
              <span className="text-[#FAFAFA] font-medium font-num">{searchSummary.run_id}</span>
              <span>
                Проверено{" "}
                <span className="font-num text-[#FAFAFA]">{searchSummary.trials_evaluated}</span> из{" "}
                <span className="font-num">{searchSummary.trials_total}</span> комбинаций
              </span>
              <span>
                Walk-Forward: {searchSummary.folds_requested} фолд. · embargo{" "}
                {searchSummary.embargo_bars} бар.
              </span>
              <span className="text-[#FAFAFA]">
                PROMOTED_SHADOW: {searchSummary.promoted_shadow}
              </span>
              <span className="text-amber-200">
                CANDIDATE_WATCH: {searchSummary.candidate_watch}
              </span>
              <span className="text-rose-300">
                REJECTED_OVERFIT: {searchSummary.rejected_overfit}
              </span>
              <span className="text-orange-200">
                REJECTED_COSTS: {searchSummary.rejected_costs}
              </span>
              <span>OOS пережили: {searchSummary.oos_survivors}</span>
              {searchSummary.cost_dominated_pairs.length > 0 && (
                <span
                  className="text-orange-200/90 truncate max-w-[320px]"
                  title={searchSummary.cost_dominated_pairs.join(", ")}
                >
                  COST_DOMINATED: {searchSummary.cost_dominated_pairs.join(", ")}
                </span>
              )}
              <span className="text-[#71717A] font-num">{searchSummary.duration_ms} мс</span>
            </div>
          )}

          {/* Stage 11.2: signal funnel and strategy / timeframe / ticker breakdowns */}
          {(funnelSummary || breakdowns) && (
            <div
              className="shrink-0 grid gap-2 lg:grid-cols-2 max-h-[220px] overflow-auto"
              data-testid="bots-search-diagnostics"
            >
              {funnelSummary && (
                <div
                  className="min-w-0 rounded-xl bg-white/[0.02] p-2"
                  data-testid="bots-search-funnel"
                >
                  <div className="flex items-center gap-1.5 mb-1">
                    <Activity className="h-3.5 w-3.5 text-[#FAFAFA] shrink-0" />
                    <span className="text-[11px] font-semibold text-[#FAFAFA]">
                      Воронка сигналов (OOS · {funnelSummary.candidates} канд.)
                    </span>
                  </div>
                  <div className="text-[10px] text-[#A1A1AA] font-num mb-1.5 leading-snug">
                    Сигналы {funnelSummary.raw_signals_count} · сессия{" "}
                    {funnelSummary.blocked_by_session} · spread/ATR{" "}
                    {funnelSummary.blocked_by_spread_atr} · news {funnelSummary.blocked_by_news_shock}{" "}
                    · ML {funnelSummary.blocked_by_ml_gate} · risk{" "}
                    {funnelSummary.blocked_by_risk_or_cooldown} · сделок{" "}
                    {funnelSummary.executed_trades_count}
                  </div>
                  <div className="flex flex-col gap-1">
                    {Object.entries(funnelSummary.by_strategy).map(([strategyId, funnel]) => (
                      <div
                        key={strategyId}
                        data-testid={`bots-search-funnel-${strategyId}`}
                        className="rounded-lg bg-white/[0.03] px-2 py-1"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-[10px] text-[#E4E4E7] truncate">
                            {strategyNames[strategyId] ?? strategyId}
                          </span>
                          <span className="text-[9.5px] text-[#A1A1AA] font-num shrink-0">
                            {funnel.raw_signals_count} → {funnel.executed_trades_count}
                          </span>
                        </div>
                        <div className="text-[9px] text-[#71717A] font-num leading-snug">
                          session {funnel.blocked_by_session} · spread/ATR{" "}
                          {funnel.blocked_by_spread_atr} · news {funnel.blocked_by_news_shock} · ML{" "}
                          {funnel.blocked_by_ml_gate} · risk {funnel.blocked_by_risk_or_cooldown}
                        </div>
                        {funnel.raw_signals_count === 0 ? (
                          <div className="text-[9px] text-amber-200/90">
                            Сигналов не было — стратегия не дала ни одного сигнала на OOS-окнах.
                          </div>
                        ) : funnel.executed_trades_count === 0 ? (
                          <div className="text-[9px] text-amber-200/90">
                            Сигналы были, но все отрезаны сессией/гейтами/риском.
                          </div>
                        ) : null}
                      </div>
                    ))}
                  </div>
                  {funnelSummary.top_filter_reasons.length > 0 && (
                    <div
                      className="mt-1.5 flex flex-wrap gap-1"
                      data-testid="bots-search-top-reasons"
                    >
                      {funnelSummary.top_filter_reasons.map((reason) => (
                        <span
                          key={reason.code}
                          className="px-1.5 py-px rounded border border-white/[0.08] bg-white/[0.03] text-[9px] text-[#A1A1AA] font-num"
                          title={reason.label}
                        >
                          {reason.code} ×{reason.count}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              )}
              {breakdowns && (
                <div
                  className="min-w-0 rounded-xl bg-white/[0.02] p-2"
                  data-testid="bots-search-breakdowns"
                >
                  <div className="flex items-center gap-1.5 mb-1">
                    <Grid3x3 className="h-3.5 w-3.5 text-[#FAFAFA] shrink-0" />
                    <span className="text-[11px] font-semibold text-[#FAFAFA]">
                      Разрез поиска по стратегии / ТФ / тикеру
                    </span>
                  </div>
                  <BreakdownSection
                    title="По стратегиям"
                    testId="bots-breakdown-strategy"
                    rows={breakdowns.by_strategy}
                    labels={strategyNames}
                  />
                  <BreakdownSection
                    title="По таймфреймам"
                    testId="bots-breakdown-timeframe"
                    rows={breakdowns.by_timeframe}
                  />
                  <BreakdownSection
                    title="По тикерам"
                    testId="bots-breakdown-ticker"
                    rows={breakdowns.by_ticker}
                  />
                  {breakdowns.top_rejection_reasons.length > 0 && (
                    <div
                      className="mt-1 flex flex-wrap gap-1"
                      data-testid="bots-search-rejection-reasons"
                    >
                      <span className="text-[9px] uppercase tracking-wider text-[#71717A] self-center">
                        Топ причин отбраковки
                      </span>
                      {breakdowns.top_rejection_reasons.map((reason) => (
                        <span
                          key={reason.code}
                          className="px-1.5 py-px rounded border border-white/[0.08] bg-white/[0.03] text-[9px] text-[#A1A1AA] font-num"
                          title={reason.label}
                        >
                          {reason.code} ×{reason.count}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </div>
          )}

          {/* Candidates table — own horizontal scroll with sticky adopt column */}
          <div className="flex-1 min-h-0 min-w-0 rounded-xl bg-white/[0.02] overflow-hidden flex flex-col">
            <div className="flex-1 min-h-0 overflow-auto" data-testid="bots-search-scroll">
              <table
                className="w-full min-w-[1080px] text-[11px] border-collapse"
                data-testid="bots-search-table"
              >
                <thead className="sticky top-0 z-10 bg-[#09090B]">
                  <tr className="text-[10px] uppercase tracking-wider text-[#71717A]">
                    <th className="text-left font-medium px-2.5 py-1.5">Кандидат · параметры</th>
                    <th className="text-right font-medium px-2 py-1.5">IS R</th>
                    <th className="text-right font-medium px-2 py-1.5">OOS R</th>
                    <th className="text-right font-medium px-2 py-1.5">Стабильность %</th>
                    <th className="text-right font-medium px-2 py-1.5">OOS Gross ₽</th>
                    <th className="text-right font-medium px-2 py-1.5">Издержки %</th>
                    <th className="text-right font-medium px-2 py-1.5">Max DD OOS %</th>
                    <th className="text-left font-medium px-2 py-1.5">Вердикт</th>
                    <th className="sticky right-0 z-20 text-right font-medium px-2.5 py-1.5 bg-[#09090B] border-l border-white/[0.06]">
                      SHADOW
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {!searchResult || searchCandidates.length === 0 ? (
                    <tr>
                      <td colSpan={9} className="px-3 py-6 text-center text-[#A1A1AA]">
                        {searchBusy
                          ? "Идёт массовый Walk-Forward прогон…"
                          : "Запустите «Запустить поиск (Walk-Forward)» — движок переберёт TP/SL/Time-Exit, пороги RVOL/Z-score, фильтры сессии МСК и тарифы на IS/OOS фолдах с embargo."}
                      </td>
                    </tr>
                  ) : visibleCandidates.length === 0 ? (
                    <tr>
                      <td
                        colSpan={9}
                        data-testid="bots-search-all-hidden"
                        className="px-3 py-6 text-center text-[#A1A1AA]"
                      >
                        Все кандидаты скрыты активными фильтрами (COST_DOMINATED / стресс 2×).
                        Снимите фильтр, чтобы увидеть «почти дошедших».
                      </td>
                    </tr>
                  ) : (
                    visibleCandidates.map((candidate) => {
                      const params = candidate.params;
                      const rejected =
                        candidate.verdict.startsWith("REJECTED") || candidate.cost_dominated;
                      const busy = adoptingId === candidate.candidate_id;
                      const adopted = Boolean(candidate.adopted);
                      const filterReasons = candidate.filter_reasons ?? [];
                      const isSelected = selectedCandidateId === candidate.candidate_id;
                      return (
                        <tr
                          key={candidate.candidate_id}
                          data-testid={`bot-candidate-row-${candidate.candidate_id}`}
                          onClick={() => setSelectedCandidateId(candidate.candidate_id)}
                          className={`border-t border-white/[0.04] hover:bg-white/[0.03] transition-colors align-top cursor-pointer ${
                            isSelected ? "bg-white/[0.08]/[0.06]" : ""
                          }`}
                        >
                          <td className="px-2.5 py-1.5 min-w-[240px]">
                            <div className="flex flex-col gap-0.5">
                              <span className="text-[11.5px] font-medium text-[#FAFAFA] truncate">
                                {strategyNames[params.strategy_id] ?? params.strategy_id} ·{" "}
                                {candidate.ticker} {candidate.timeframe}
                              </span>
                              <span
                                className="text-[9.5px] text-[#A1A1AA] truncate max-w-[300px] font-num"
                                title={`TP ${params.tp_atr_mult} ATR · SL ${params.sl_atr_mult} ATR · Time-Exit ${params.time_exit_bars} бар. · сессия ${params.session_filter} · комиссия ${params.commission_pct}%`}
                              >
                                TP {formatPrice(params.tp_atr_mult, 1)} / SL{" "}
                                {formatPrice(params.sl_atr_mult, 1)} · TE {params.time_exit_bars} ·
                                сессия {params.session_filter}
                                {params.rvol_min
                                  ? ` · RVOL ${formatPrice(params.rvol_min, 1)}`
                                  : ""}
                                {params.zscore_threshold
                                  ? ` · z ${formatPrice(params.zscore_threshold, 1)}σ`
                                  : ""}{" "}
                                · тариф {formatPrice(params.commission_pct, 2)}%
                              </span>
                            </div>
                          </td>
                          <td
                            className={`text-right font-num px-2 py-1.5 ${
                              decimalSign(candidate.is_expectancy_r) === 1
                                ? "text-emerald-300"
                                : "text-rose-300"
                            }`}
                            data-testid={`bot-candidate-is-${candidate.candidate_id}`}
                          >
                            {formatSignedR(candidate.is_expectancy_r)}
                            <div className="text-[9px] text-[#71717A]">
                              N={candidate.is_trades}
                            </div>
                          </td>
                          <td
                            className={`text-right font-num px-2 py-1.5 ${
                              decimalSign(candidate.oos_expectancy_r) === 1
                                ? "text-emerald-300"
                                : "text-rose-300"
                            }`}
                            data-testid={`bot-candidate-oos-${candidate.candidate_id}`}
                          >
                            {formatSignedR(candidate.oos_expectancy_r)}
                            <div className="text-[9px] text-[#71717A]">
                              N={candidate.oos_trades}
                            </div>
                          </td>
                          <td
                            className="text-right font-num px-2 py-1.5 text-[#FAFAFA]"
                            data-testid={`bot-candidate-stability-${candidate.candidate_id}`}
                            title="Доля Walk-Forward фолдов с положительным OOS Expectancy"
                          >
                            {formatPercent(candidate.stability_pct, false, 0)}
                            {candidate.daily_win_pct && (
                              <div className="text-[9px] text-[#71717A]">
                                дней + {formatPercent(candidate.daily_win_pct, false, 0)}
                              </div>
                            )}
                          </td>
                          <td
                            className={`text-right font-num px-2 py-1.5 ${
                              decimalSign(candidate.oos_gross_pnl_rub) === -1
                                ? "text-rose-300"
                                : "text-[#FAFAFA]"
                            }`}
                            data-testid={`bot-candidate-gross-${candidate.candidate_id}`}
                          >
                            {formatSignedRub(candidate.oos_gross_pnl_rub)}
                          </td>
                          <td
                            className={`text-right font-num px-2 py-1.5 ${
                              candidate.cost_dominated ? "text-orange-200" : "text-[#FAFAFA]"
                            }`}
                            data-testid={`bot-candidate-fees-${candidate.candidate_id}`}
                          >
                            {formatPercent(candidate.oos_fees_to_gross_pct, false, 1)}
                            {candidate.cost_dominated && (
                              <div className="text-[9px] font-semibold">COST_DOMINATED</div>
                            )}
                          </td>
                          <td
                            className="text-right font-num px-2 py-1.5 text-[#FAFAFA]"
                            data-testid={`bot-candidate-dd-${candidate.candidate_id}`}
                          >
                            {formatPercent(candidate.oos_max_dd_pct, false, 2)}
                          </td>
                          <td
                            className="px-2 py-1.5 w-[320px] min-w-[280px] whitespace-normal align-top"
                            data-testid={`bot-candidate-verdict-${candidate.candidate_id}`}
                          >
                            <span
                              className={`inline-block px-1.5 py-px rounded border text-[9px] font-semibold leading-none ${verdictBadgeClass(
                                candidate.verdict,
                              )}`}
                            >
                              {candidate.verdict}
                            </span>
                            <div
                              className="mt-0.5 text-[9.5px] text-[#A1A1AA] leading-snug whitespace-normal break-words"
                              title={candidate.verdict_reason_ru}
                            >
                              {candidate.verdict_reason_ru}
                            </div>
                            {filterReasons.length > 0 && (
                              <div className="mt-1 flex flex-wrap gap-1">
                                {filterReasons.slice(0, 2).map((reason) => (
                                  <span
                                    key={reason}
                                    className="px-1 py-px rounded border border-white/[0.08] bg-white/[0.03] text-[8.5px] text-[#A1A1AA] font-num whitespace-nowrap"
                                    title={reason}
                                  >
                                    {reason.split(":")[0]}
                                  </span>
                                ))}
                                {filterReasons.length > 2 && (
                                  <span className="text-[8.5px] text-[#71717A] font-num">
                                    +{filterReasons.length - 2}
                                  </span>
                                )}
                              </div>
                            )}
                          </td>
                          <td className="sticky right-0 z-[1] px-2.5 py-1.5 bg-[#09090B]/95 backdrop-blur border-l border-white/[0.06] min-w-[150px] whitespace-nowrap">
                            <button
                              type="button"
                              data-testid={`bot-candidate-adopt-${candidate.candidate_id}`}
                              onClick={(event) => {
                                event.stopPropagation();
                                void handleAdopt(candidate.candidate_id);
                              }}
                              disabled={rejected || adopted || busy || killSwitchActive}
                              className="shrink-0 whitespace-nowrap px-1.5 h-[22px] rounded-md border border-white/[0.12] bg-white/[0.08] text-[#FAFAFA] text-[10px] font-medium hover:bg-white/[0.08] disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer transition-colors inline-flex items-center gap-1"
                              title={
                                rejected
                                  ? "Кандидат отклонён (REJECTED_*) — авто-промоут и применение заблокированы"
                                  : "Применить конфиг кандидата к боту в SHADOW (без LIVE)"
                              }
                            >
                              {adopted ? (
                                <CheckCircle2 className="h-3 w-3" />
                              ) : busy ? (
                                <Loader2 className="h-3 w-3 animate-spin" />
                              ) : null}
                              {adopted ? "Применён" : "Применить в SHADOW"}
                            </button>
                            <button
                              type="button"
                              data-testid={`bot-candidate-autopilot-${candidate.candidate_id}`}
                              onClick={(event) => {
                                event.stopPropagation();
                                void createAutopilotBot({
                                  strategy_id: candidate.params.strategy_id,
                                  timeframe: candidate.timeframe as "1d" | "4h" | "1h" | "15m",
                                  tickers: [candidate.ticker],
                                  execution_mode: "limit_pullback",
                                  risk_pct: "0.75",
                                  ml_mode: "off",
                                  mode: "SHADOW",
                                })
                                  .then(() => {
                                    onJournalEvent?.(
                                      "ok",
                                      `Кандидат ${candidate.params.strategy_id} (${candidate.ticker}) отправлен в Автопилот (SHADOW)`,
                                    );
                                  })
                                  .catch((err) => {
                                    setSearchError(
                                      err instanceof Error
                                        ? err.message
                                        : "Не удалось отправить кандидата в Автопилот",
                                    );
                                  });
                              }}
                              disabled={rejected || killSwitchActive}
                              className="ml-1 shrink-0 whitespace-nowrap px-1.5 h-[22px] rounded-md border border-transparent hover:bg-white/[0.08] text-[var(--text-secondary)] hover:text-[var(--text-primary)] text-[10px] font-medium disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer transition-colors"
                              title="Отправить кандидата в фоновый Автопилот (SHADOW)"
                            >
                              В Автопилот
                            </button>
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </div>
          {selectedCandidate && (
            <div
              className="shrink-0 max-h-[46%] overflow-auto rounded-xl bg-white/[0.02] p-2"
              data-testid="bot-candidate-drawer"
            >
              <div className="flex items-start justify-between gap-2 mb-1.5">
                <div className="min-w-0">
                  <div className="text-[11.5px] font-semibold text-[#FAFAFA] truncate">
                    {strategyNames[selectedCandidate.params.strategy_id] ??
                      selectedCandidate.params.strategy_id}{" "}
                    · {selectedCandidate.ticker} {selectedCandidate.timeframe} ·{" "}
                    <span className="font-num">{selectedCandidate.candidate_id}</span>
                  </div>
                  <div className="text-[10px] text-[#A1A1AA] leading-snug">
                    {selectedCandidate.verdict} · {selectedCandidate.verdict_reason_ru}
                  </div>
                </div>
                <button
                  type="button"
                  data-testid="bot-candidate-drawer-close"
                  onClick={() => setSelectedCandidateId(null)}
                  className="shrink-0 h-[22px] px-2 rounded-md border border-[#27272A] bg-[#18181B] text-[10px] text-[#A1A1AA] hover:text-[#FAFAFA] cursor-pointer inline-flex items-center gap-1 whitespace-nowrap"
                >
                  <X className="h-3 w-3" />
                  Закрыть
                </button>
              </div>
              <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-x-3 gap-y-1 text-[10px] text-[#A1A1AA] mb-2">
                <div data-testid="bot-candidate-drawer-distinct-days">
                  <span className="text-[#71717A]">Дней OOS / IS: </span>
                  <span className="font-num text-[#FAFAFA]">
                    {selectedCandidate.oos_distinct_trading_days ?? "—"} /{" "}
                    {selectedCandidate.is_distinct_trading_days ?? "—"}
                  </span>
                </div>
                <div data-testid="bot-candidate-drawer-folds">
                  <span className="text-[#71717A]">Фолды (сделки/+/доля): </span>
                  <span className="font-num text-[#FAFAFA]">
                    {selectedCandidate.folds_with_trades ?? "—"} /{" "}
                    {selectedCandidate.folds_positive_net ?? "—"} /{" "}
                    {formatPercent(selectedCandidate.max_single_fold_pnl_share_pct, false, 1)}
                  </span>
                </div>
                <div data-testid="bot-candidate-drawer-median-r">
                  <span className="text-[#71717A]">Median R (p25 / p75): </span>
                  <span className="font-num text-[#FAFAFA]">
                    {formatR(selectedCandidate.median_r)} ({formatR(selectedCandidate.p25_r)} /{" "}
                    {formatR(selectedCandidate.p75_r)})
                  </span>
                </div>
                <div data-testid="bot-candidate-drawer-streak">
                  <span className="text-[#71717A]">Серия стопов / профитов: </span>
                  <span className="font-num text-[#FAFAFA]">
                    {selectedCandidate.max_consecutive_losses ?? "—"} /{" "}
                    {selectedCandidate.max_consecutive_wins ?? "—"}
                  </span>
                </div>
                <div data-testid="bot-candidate-drawer-excursions">
                  <span className="text-[#71717A]">MAE / MFE: </span>
                  <span className="font-num text-[#FAFAFA]">
                    {formatR(selectedCandidate.avg_mae_r)} / {formatR(selectedCandidate.avg_mfe_r)}
                  </span>
                </div>
                <div data-testid="bot-candidate-drawer-stress">
                  <span className="text-[#71717A]">Net vs Stress 2×: </span>
                  <span className="font-num text-[#FAFAFA]">
                    {formatSignedRub(selectedCandidate.oos_net_pnl_rub)} /{" "}
                    <span
                      className={
                        selectedCandidate.stress_2x_positive === false
                          ? "text-rose-300"
                          : "text-emerald-300"
                      }
                    >
                      {formatSignedRub(selectedCandidate.stress_2x_net_pnl_rub ?? "0")}
                    </span>
                  </span>
                </div>
                <div data-testid="bot-candidate-drawer-stress-exp">
                  <span className="text-[#71717A]">Expectancy → 2× (R): </span>
                  <span className="font-num text-[#FAFAFA]">
                    {formatSignedR(selectedCandidate.oos_expectancy_r)} →{" "}
                    {formatSignedR(selectedCandidate.stress_2x_expectancy_r)}
                  </span>
                </div>
                <div data-testid="bot-candidate-drawer-funnel">
                  <span className="text-[#71717A]">Воронка OOS: </span>
                  <span className="font-num text-[#FAFAFA]">
                    {selectedCandidate.oos_funnel
                      ? `${selectedCandidate.oos_funnel.raw_signals_count} → ${selectedCandidate.oos_funnel.executed_trades_count}`
                      : "—"}
                  </span>
                </div>
                <div data-testid="bot-candidate-drawer-ex-top1">
                  <span className="text-[#71717A]">Net ex-Top1 (доля): </span>
                  <span
                    className={`font-num ${
                      selectedCandidate.outlier_dependent ? "text-rose-300" : "text-[#FAFAFA]"
                    }`}
                  >
                    {selectedCandidate.net_pnl_ex_top1_rub !== undefined
                      ? formatSignedRub(selectedCandidate.net_pnl_ex_top1_rub)
                      : "—"}{" "}
                    ({formatPercent(selectedCandidate.top1_trade_share_pct, false, 1)})
                  </span>
                </div>
                <div data-testid="bot-candidate-drawer-tstat">
                  <span className="text-[#71717A]">t-stat / DSR: </span>
                  <span
                    className={`font-num ${
                      selectedCandidate.stat_insignificant ? "text-amber-300" : "text-[#FAFAFA]"
                    }`}
                  >
                    {selectedCandidate.oos_t_stat
                      ? formatPrice(selectedCandidate.oos_t_stat, 2)
                      : "—"}{" "}
                    /{" "}
                    {selectedCandidate.oos_deflated_t_stat
                      ? formatPrice(selectedCandidate.oos_deflated_t_stat, 2)
                      : "—"}
                  </span>
                </div>
                <div data-testid="bot-candidate-drawer-worst-fold">
                  <span className="text-[#71717A]">Худший фолд OOS: </span>
                  <span
                    className={`font-num ${
                      selectedCandidate.fold_unstable ? "text-rose-300" : "text-[#FAFAFA]"
                    }`}
                  >
                    {selectedCandidate.worst_fold_net_rub != null
                      ? formatSignedRub(selectedCandidate.worst_fold_net_rub)
                      : "—"}
                  </span>
                </div>
                <div data-testid="bot-candidate-drawer-neighborhood">
                  <span className="text-[#71717A]">Окрестность (+): </span>
                  <span
                    className={`font-num ${
                      selectedCandidate.isolated_peak ? "text-rose-300" : "text-[#FAFAFA]"
                    }`}
                  >
                    {selectedCandidate.neighborhood_total
                      ? `${selectedCandidate.neighborhood_positive ?? 0}/${selectedCandidate.neighborhood_total} (${formatPercent(selectedCandidate.neighborhood_positive_pct, false, 0)})`
                      : "—"}
                  </span>
                </div>
              </div>
              {(selectedCandidate.outlier_dependent ||
                selectedCandidate.fold_unstable ||
                selectedCandidate.stat_insignificant ||
                selectedCandidate.isolated_peak) && (
                <div
                  className="flex flex-wrap gap-1 mb-2"
                  data-testid="bot-candidate-stat-flags"
                >
                  {selectedCandidate.outlier_dependent && (
                    <span className="px-1.5 py-0.5 rounded bg-rose-500/15 border border-rose-500/35 text-[9.5px] text-rose-300 font-medium">
                      OUTLIER_DEPENDENT
                    </span>
                  )}
                  {selectedCandidate.fold_unstable && (
                    <span className="px-1.5 py-0.5 rounded bg-rose-500/15 border border-rose-500/35 text-[9.5px] text-rose-300 font-medium">
                      FOLD_UNSTABLE
                    </span>
                  )}
                  {selectedCandidate.stat_insignificant && (
                    <span className="px-1.5 py-0.5 rounded bg-amber-500/15 border border-amber-500/35 text-[9.5px] text-amber-200 font-medium">
                      STAT_INSIGNIFICANT
                    </span>
                  )}
                  {selectedCandidate.isolated_peak && (
                    <span className="px-1.5 py-0.5 rounded bg-rose-500/15 border border-rose-500/35 text-[9.5px] text-rose-300 font-medium">
                      ISOLATED_PEAK
                    </span>
                  )}
                </div>
              )}
              <div className="mb-2" data-testid="bot-candidate-filter-reasons">
                <div className="text-[9.5px] uppercase tracking-wider text-[#71717A] mb-0.5">
                  Причины (filter_reasons)
                </div>
                {(selectedCandidate.filter_reasons ?? []).length === 0 ? (
                  <div className="text-[10px] text-[#71717A]">—</div>
                ) : (
                  <ul className="list-disc pl-4 text-[10px] text-[#E4E4E7] leading-snug">
                    {(selectedCandidate.filter_reasons ?? []).map((reason) => (
                      <li key={reason} className="break-words">
                        {reason}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
              {selectedCandidateFolds.length > 0 && (
                <div data-testid="bot-candidate-folds">
                  <div className="text-[9.5px] uppercase tracking-wider text-[#71717A] mb-0.5">
                    Walk-Forward фолды (train → embargo → test)
                  </div>
                  <div className="overflow-auto">
                    <table className="w-full min-w-[760px] text-[10px] font-num border-collapse">
                      <thead>
                        <tr className="text-[9px] text-[#71717A]">
                          <th className="text-left font-medium px-1.5 py-0.5">Фолд</th>
                          <th className="text-left font-medium px-1.5 py-0.5">
                            Train / Embargo / Test
                          </th>
                          <th className="text-right font-medium px-1.5 py-0.5">IS R</th>
                          <th className="text-right font-medium px-1.5 py-0.5">OOS R</th>
                          <th className="text-right font-medium px-1.5 py-0.5">OOS Net ₽</th>
                          <th className="text-right font-medium px-1.5 py-0.5">Издержки %</th>
                          <th className="text-right font-medium px-1.5 py-0.5">Max DD %</th>
                          <th className="text-right font-medium px-1.5 py-0.5">Дней OOS</th>
                          <th className="text-right font-medium px-1.5 py-0.5">
                            OOS Stress 2× ₽
                          </th>
                        </tr>
                      </thead>
                      <tbody>
                        {selectedCandidateFolds.map(({ fold, boundary }) => (
                          <tr
                            key={fold.fold_index}
                            data-testid={`bot-candidate-fold-${fold.fold_index}`}
                            className="border-t border-white/[0.04]"
                          >
                            <td className="px-1.5 py-0.5 text-[#E4E4E7]">#{fold.fold_index + 1}</td>
                            <td className="px-1.5 py-0.5 text-[9.5px] text-[#A1A1AA]">
                              {boundary
                                ? `${boundary.train_start}–${boundary.train_end} · emb ${boundary.embargo_bars} · ${boundary.test_start}–${boundary.test_end}`
                                : "—"}
                              {boundary?.train_start_ts && boundary?.test_start_ts && (
                                <span className="text-[#71717A]">
                                  {" "}
                                  ({formatDateTimeShort(boundary.train_start_ts)} →{" "}
                                  {formatDateTimeShort(boundary.test_start_ts)})
                                </span>
                              )}
                            </td>
                            <td className="text-right px-1.5 py-0.5 text-[#FAFAFA]">
                              {formatSignedR(fold.is_expectancy_r)}
                              <span className="text-[#71717A]"> N={fold.is_trades}</span>
                            </td>
                            <td className="text-right px-1.5 py-0.5 text-[#FAFAFA]">
                              {formatSignedR(fold.oos_expectancy_r)}
                              <span className="text-[#71717A]"> N={fold.oos_trades}</span>
                            </td>
                            <td
                              className={`text-right px-1.5 py-0.5 ${
                                decimalSign(fold.oos_net_pnl_rub) === -1
                                  ? "text-rose-300"
                                  : "text-emerald-300"
                              }`}
                            >
                              {formatSignedRub(fold.oos_net_pnl_rub)}
                            </td>
                            <td
                              className={`text-right px-1.5 py-0.5 ${
                                fold.oos_cost_dominated ? "text-orange-200" : "text-[#FAFAFA]"
                              }`}
                            >
                              {formatPercent(fold.oos_fees_to_gross_pct, false, 1)}
                            </td>
                            <td className="text-right px-1.5 py-0.5 text-[#FAFAFA]">
                              {formatPercent(fold.oos_max_dd_pct, false, 2)}
                            </td>
                            <td className="text-right px-1.5 py-0.5 text-[#FAFAFA]">
                              {fold.oos_distinct_days ?? fold.oos_days ?? "—"}
                            </td>
                            <td
                              className={`text-right px-1.5 py-0.5 ${
                                decimalSign(fold.oos_stress_2x_net_pnl_rub) === -1
                                  ? "text-rose-300"
                                  : "text-[#FAFAFA]"
                              }`}
                            >
                              {fold.oos_stress_2x_net_pnl_rub
                                ? formatSignedRub(fold.oos_stress_2x_net_pnl_rub)
                                : "—"}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}

