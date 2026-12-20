import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertTriangle,
  Bot,
  CheckCircle2,
  Grid3x3,
  Loader2,
  Play,
  Search,
  ShieldAlert,
  Square,
} from "lucide-react";
import {
  adoptBotCandidate,
  fetchBotsAnalytics,
  fetchBotsTournament,
  fetchBotTrades,
  fetchLatestBotsSearch,
  runBotsReplay,
  runBotsSearch,
  setBotMode,
} from "../lib/api";
import { formatPercent, formatPrice, formatRub, formatSignedRub } from "../lib/format";
import type {
  BotAnalyticsResponse,
  BotDecision,
  BotDriftEvent,
  BotMode,
  BotReplayMetrics,
  BotSearchCandidate,
  BotSearchResponse,
  BotSearchRunResponse,
  BotSearchSummary,
  BotTournamentBot,
  BotTournamentResponse,
  BotTradeView,
} from "../types/api";

export interface BotsTournamentTabProps {
  ticker: string;
  onJournalEvent?: (level: "info" | "warn" | "ok", text: string) => void;
}

type BotsTab = "tournament" | "search";

const STRATEGY_FALLBACK_NAMES: Record<string, string> = {
  orb_rvol: "ORB + RVOL",
  vwap_pullback: "VWAP/EMA20 Pullback",
  mean_reversion_zscore: "Mean Reversion ±2σ",
  dip_buy_sweep: "Dip Buy Sweep",
};

const SEARCH_TIMEFRAMES: Array<{ id: string; label: string }> = [
  { id: "5m", label: "5m" },
  { id: "15m", label: "15m" },
  { id: "1h", label: "1h" },
];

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
    return "border-teal-500/40 bg-teal-500/12 text-teal-300";
  }
  if (mode === "PAPER") {
    return "border-sky-500/40 bg-sky-500/12 text-sky-300";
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
  return "border-[#2a384b] bg-[#141b24] text-[#8b9bb0]";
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
  return "text-[#8b9bb0]";
}

function correlationCellClass(value: string | null): string {
  if (value === null) {
    return "text-[#5d6d82]";
  }
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) {
    return "text-[#5d6d82]";
  }
  if (numeric >= 0.5) {
    return "text-rose-300";
  }
  if (numeric <= -0.3) {
    return "text-teal-300";
  }
  if (numeric > 0) {
    return "text-amber-200";
  }
  return "text-[#8b9bb0]";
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
  return "text-teal-200";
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
  };
  return {
    has_data: true,
    run_id: res.run_id,
    status: "COMPLETED",
    created_at: res.created_at,
    request: null,
    summary,
    candidates: res.candidates,
    trials: res.trials,
    total_trials: res.trials.length,
  };
}

export function BotsTournamentTab({ ticker, onJournalEvent }: BotsTournamentTabProps) {
  const [tab, setTab] = useState<BotsTab>("tournament");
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

  const refresh = useCallback(async () => {
    try {
      const [tournamentRes, analyticsRes] = await Promise.all([
        fetchBotsTournament(),
        fetchBotsAnalytics(),
      ]);
      setTournament(tournamentRes);
      setAnalytics(analyticsRes);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось загрузить турнир ботов");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    let cancelled = false;
    const restore = async () => {
      try {
        const latest = await fetchLatestBotsSearch();
        if (!cancelled && latest.has_data && latest.summary) {
          setSearchResult((prev) => prev ?? latest);
        }
      } catch {
        // The last Wave-Forward run is optional context for the tab.
      }
    };
    void restore();
    return () => {
      cancelled = true;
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
    setSearchBusy(true);
    setSearchNote(null);
    setSearchError(null);
    setError(null);
    try {
      const res = await runBotsSearch({
        tickers,
        timeframes: searchTimeframes,
        max_trials: Math.min(maxTrials, 2000),
        folds: 3,
        embargo_bars: 20,
        commission_pct_options: searchTariff === "both" ? ["0.05", "0.1"] : [searchTariff],
      });
      setSearchResult(toRunView(res));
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
  }, [onJournalEvent, refresh, searchMaxTrials, searchTariff, searchTickers, searchTimeframes]);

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
  const killSwitchActive = Boolean(tournament?.global_kill_switch);
  const initials = useMemo(
    () => (correlation?.bot_names ?? []).map((name) => name.split(" ")[0] ?? name),
    [correlation],
  );
  const searchSummary = searchResult?.summary ?? null;


  return (
    <div
      className="flex-1 min-h-0 flex flex-col gap-2 p-2 overflow-hidden"
      data-testid="bots-tournament-tab"
    >
      {/* Toolbar */}
      <div className="shrink-0 flex flex-wrap items-center justify-between gap-2 px-1">
        <div className="flex items-center gap-2 min-w-0">
          <Bot className="h-4 w-4 text-teal-400 shrink-0" />
          <span className="text-[12px] font-semibold text-[#f1f5f9] truncate">
            Турнир 4 стратегий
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
                  ? "bg-white/[0.10] text-[#f1f5f9] border border-white/[0.14]"
                  : "text-[#8b9bb0] border border-transparent hover:text-[#e6edf3]"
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
                  ? "bg-teal-500/20 text-teal-200 border border-teal-500/40"
                  : "text-[#8b9bb0] border border-transparent hover:text-[#e6edf3]"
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
                    ? "bg-teal-500/20 text-teal-200 border border-teal-500/40"
                    : "text-[#8b9bb0] border border-transparent hover:text-[#e6edf3]"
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
                    : "text-[#8b9bb0] border border-transparent hover:text-[#e6edf3]"
                }`}
              >
                Сырые
              </button>
            </div>
          )}
        </div>
        <div className="flex items-center gap-2 shrink-0">
          {tab === "tournament" && replayNote && (
            <span className="text-[10px] text-[#8b9bb0] truncate max-w-[280px]" title={replayNote}>
              {replayNote}
            </span>
          )}
          {tab === "tournament" && (
            <button
              type="button"
              data-testid="bots-replay-btn"
              onClick={() => void handleReplay()}
              disabled={replayBusy}
              className="h-[26px] px-2.5 rounded-lg bg-teal-500/15 border border-teal-500/40 text-teal-200 text-[11px] font-medium flex items-center gap-1.5 hover:bg-teal-500/25 disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer transition-colors whitespace-nowrap"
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
                <thead className="sticky top-0 z-10 bg-[#0b1017]">
                  <tr className="text-[10px] uppercase tracking-wider text-[#64748b]">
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
                    <th className="sticky right-0 z-20 text-right font-medium px-2.5 py-1.5 bg-[#0b1017] border-l border-white/[0.06]">
                      Действия
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {loading && bots.length === 0 ? (
                    <tr>
                      <td colSpan={11} className="px-3 py-6 text-center text-[#8b9bb0]">
                        <span className="inline-flex items-center gap-2">
                          <Loader2 className="h-3.5 w-3.5 animate-spin text-teal-400" />
                          Загрузка турнира ботов…
                        </span>
                      </td>
                    </tr>
                  ) : bots.length === 0 ? (
                    <tr>
                      <td colSpan={11} className="px-3 py-6 text-center text-[#8b9bb0]">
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
                          isSelected ? "bg-teal-500/[0.06]" : ""
                        }`}
                      >
                        <td className="px-2.5 py-1.5 min-w-[200px]">
                          <div className="flex flex-col gap-0.5">
                            <span className="text-[11.5px] font-medium text-[#f1f5f9] truncate">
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
                                className="text-[9px] text-teal-300/80 truncate max-w-[220px]"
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
                                className="text-[9.5px] text-[#5d6d82] truncate max-w-[220px]"
                                title={bot.note}
                              >
                                {bot.note}
                              </span>
                            )}
                          </div>
                        </td>
                        <td
                          className="text-right font-num px-2 py-1.5 text-[#e6edf3]"
                          data-testid={`bot-${bot.bot_id}-trades`}
                        >
                          {metrics ? metrics.trades_count : "—"}
                        </td>
                        <td
                          className="text-right font-num px-2 py-1.5 text-[#e6edf3]"
                          data-testid={`bot-${bot.bot_id}-winrate`}
                        >
                          {metrics ? formatPercent(metrics.win_rate_pct, false, 1) : "—"}
                        </td>
                        <td
                          className="text-right font-num px-2 py-1.5 text-[#e6edf3]"
                          data-testid={`bot-${bot.bot_id}-expectancy`}
                        >
                          {metrics ? formatR(metrics.expectancy_r) : "—"}
                        </td>
                        <td
                          className={`text-right font-num px-2 py-1.5 ${
                            metrics && Number(metrics.gross_pnl_rub) < 0
                              ? "text-rose-300"
                              : "text-[#e6edf3]"
                          }`}
                          data-testid={`bot-${bot.bot_id}-gross`}
                          title="P&L до комиссий и проскальзывания"
                        >
                          {metrics ? formatSignedRub(metrics.gross_pnl_rub) : "—"}
                        </td>
                        <td
                          className="text-right font-num px-2 py-1.5 text-[#e6edf3]"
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
                              <span className="text-[9px] text-[#5d6d82]">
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
                            metrics && Number(metrics.net_pnl_rub) < 0
                              ? "text-rose-300"
                              : "text-[#e6edf3]"
                          }`}
                          data-testid={`bot-${bot.bot_id}-net`}
                        >
                          {metrics ? formatSignedRub(metrics.net_pnl_rub) : "—"}
                        </td>
                        <td
                          className="text-right font-num px-2 py-1.5 text-[#e6edf3]"
                          data-testid={`bot-${bot.bot_id}-dd`}
                        >
                          {metrics ? formatPercent(metrics.max_dd_pct, false, 2) : "—"}
                        </td>
                        <td
                          className={`text-right font-num px-2 py-1.5 ${
                            costDominated ? "text-orange-200" : "text-[#e6edf3]"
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
                                  Number(delta.net_pnl_rub) >= 0
                                    ? "text-emerald-300"
                                    : "text-rose-300"
                                }
                              >
                                {formatSignedRub(delta.net_pnl_rub)}
                              </span>
                              <span className="text-[9.5px] text-[#8b9bb0]">
                                {formatSignedR(delta.expectancy_r)}
                              </span>
                            </div>
                          ) : (
                            "—"
                          )}
                        </td>
                        <td className="sticky right-0 z-[1] px-2.5 py-1.5 bg-[#0c1117]/95 backdrop-blur border-l border-white/[0.06]">
                          <div className="flex items-center justify-end gap-1 whitespace-nowrap">
                            <button
                              type="button"
                              data-testid={`bots-action-shadow-${bot.bot_id}`}
                              onClick={() => void handleMode(bot.bot_id, "SHADOW")}
                              disabled={busy || Boolean(tournament?.global_kill_switch)}
                              className="shrink-0 px-1.5 h-[22px] rounded-md border border-teal-500/40 bg-teal-500/12 text-teal-200 text-[10px] font-medium hover:bg-teal-500/22 disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer transition-colors"
                              title="Перевести бота в SHADOW (наблюдение без LIVE-автотрейда)"
                            >
                              В SHADOW
                            </button>
                            <button
                              type="button"
                              data-testid={`bots-action-pause-${bot.bot_id}`}
                              onClick={() => void handleMode(bot.bot_id, "PAUSED")}
                              disabled={busy}
                              className="shrink-0 px-1.5 h-[22px] rounded-md border border-amber-500/40 bg-amber-500/10 text-amber-200 text-[10px] font-medium hover:bg-amber-500/20 disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer transition-colors"
                            >
                              Пауза
                            </button>
                            <button
                              type="button"
                              data-testid={`bots-action-kill-${bot.bot_id}`}
                              onClick={() => void handleMode(bot.bot_id, "KILLED")}
                              disabled={busy}
                              className="shrink-0 px-1.5 h-[22px] rounded-md border border-rose-500/45 bg-rose-500/12 text-rose-200 text-[10px] font-medium hover:bg-rose-500/22 disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer transition-colors inline-flex items-center gap-1"
                            >
                              <Square className="h-2.5 w-2.5" />
                              Kill
                            </button>
                            <button
                              type="button"
                              data-testid={`bots-action-trades-${bot.bot_id}`}
                              aria-pressed={isSelected}
                              onClick={() => void handleToggleTrades(bot.bot_id)}
                              className={`shrink-0 px-1.5 h-[22px] rounded-md border text-[10px] font-medium cursor-pointer transition-colors ${
                                isSelected
                                  ? "border-sky-500/50 bg-sky-500/18 text-sky-200"
                                  : "border-[#2a384b] bg-[#141b24] text-[#8b9bb0] hover:text-[#e6edf3]"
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
                className="shrink-0 max-h-[34%] overflow-auto border-t border-white/[0.06] bg-[#090c10]/60"
                data-testid="bots-trades-feed"
              >
                <div className="sticky top-0 z-10 h-[26px] px-2.5 bg-[#0b1017] border-b border-white/[0.05] flex items-center justify-between gap-2">
                  <span className="text-[10.5px] text-[#8b9bb0] truncate">
                    Лента сделок: {selectedBot?.name_ru ?? selectedBotId} ·{" "}
                    {showGated ? "с гейтами" : "сырые"}
                  </span>
                  <span className="text-[10px] text-[#5d6d82] font-num">
                    {trades.length} сделок
                  </span>
                </div>
                {tradesLoading ? (
                  <div className="px-3 py-4 text-center text-[11px] text-[#8b9bb0] inline-flex items-center gap-2 w-full justify-center">
                    <Loader2 className="h-3.5 w-3.5 animate-spin text-teal-400" />
                    Загрузка сделок…
                  </div>
                ) : tradesError ? (
                  <div className="px-3 py-4 text-center text-[11px] text-rose-300">
                    {tradesError}
                  </div>
                ) : trades.length === 0 ? (
                  <div className="px-3 py-4 text-center text-[11px] text-[#5d6d82]">
                    У бота пока нет закрытых сделок в этом режиме.
                  </div>
                ) : (
                  <table className="w-full text-[10.5px] border-collapse">
                    <thead>
                      <tr className="text-[9.5px] uppercase tracking-wider text-[#64748b]">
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
                          <td className="px-2.5 py-1 text-[#8b9bb0]">
                            {formatDateTimeShort(trade.entry_ts)}
                          </td>
                          <td
                            className={`px-2 py-1 font-semibold ${
                              trade.direction === "LONG" ? "text-emerald-400" : "text-rose-400"
                            }`}
                          >
                            {trade.direction}
                          </td>
                          <td className="text-right px-2 py-1 text-[#e6edf3]">
                            {formatPrice(trade.entry_price, 2)}
                          </td>
                          <td className="text-right px-2 py-1 text-[#e6edf3]">
                            {formatPrice(trade.exit_price, 2)}
                          </td>
                          <td className={`text-right px-2 py-1 ${exitReasonClass(trade.exit_reason)}`}>
                            {exitReasonLabel(trade.exit_reason)}
                          </td>
                          <td
                            className={`text-right px-2 py-1 ${
                              Number(trade.pnl_r) >= 0 ? "text-emerald-300" : "text-rose-300"
                            }`}
                          >
                            {formatR(trade.pnl_r)}
                          </td>
                          <td
                            className={`text-right px-2 py-1 ${
                              Number(trade.pnl_rub) >= 0 ? "text-emerald-300" : "text-rose-300"
                            }`}
                          >
                            {formatSignedRub(trade.pnl_rub)}
                          </td>
                          <td className="text-right px-2.5 py-1 text-[#8b9bb0]">{trade.session}</td>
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
                <Grid3x3 className="h-3.5 w-3.5 text-teal-400 shrink-0" />
                <span className="text-[11px] font-semibold text-[#f1f5f9]">Корреляция сделок</span>
              </div>
              {!analytics?.has_data || !correlation || correlation.bot_ids.length === 0 ? (
                <div className="text-[10.5px] text-[#5d6d82] leading-relaxed">
                  Пока нет данных. Прогоните анализ (выходной), чтобы увидеть корреляцию дневного
                  P&amp;L между ботами.
                </div>
              ) : (
                <>
                  <div className="text-[9.5px] text-[#5d6d82] mb-1.5">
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
                        className="text-center text-[#64748b] truncate"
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
                          className="text-[#8b9bb0] truncate pr-1"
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
                  <div className="mt-2 pt-2 border-t border-white/[0.05] grid grid-cols-2 gap-x-3 gap-y-0.5 text-[10px] text-[#8b9bb0]">
                    <div className="flex items-center justify-between">
                      <span>Gross P&amp;L</span>
                      <span className="font-num text-[#e6edf3]">
                        {formatSignedRub(analytics.total_gross_pnl_rub ?? "0")}
                      </span>
                    </div>
                    <div className="flex items-center justify-between">
                      <span>Итого Net P&amp;L</span>
                      <span className="font-num text-[#e6edf3]">
                        {formatSignedRub(analytics.total_net_pnl_rub)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between">
                      <span>Общие издержки</span>
                      <span className="font-num text-[#e6edf3]">
                        {formatRub(analytics.total_costs_rub, 2)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between">
                      <span>Доля издержек</span>
                      <span
                        className={`font-num ${
                          analytics.cost_flag === "COST_DOMINATED"
                            ? "text-orange-200"
                            : "text-[#e6edf3]"
                        }`}
                      >
                        {formatPercent(analytics.cost_share_pct, false, 1)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between">
                      <span>Max DD портфеля</span>
                      <span className="font-num text-[#e6edf3]">
                        {formatPercent(analytics.combined_max_dd_pct, false, 2)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between">
                      <span>Max DD портфеля, ₽</span>
                      <span className="font-num text-[#e6edf3]">
                        {formatRub(analytics.combined_max_dd_rub ?? "0.00", 2)}
                      </span>
                    </div>
                  </div>
                </>
              )}
              <div className="mt-2 flex items-center gap-1 text-[9px] text-[#5d6d82]">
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
                <span className="text-[11px] font-semibold text-[#f1f5f9]">
                  Drift Guard · авто-паузы и деградация
                </span>
              </div>
              {driftEvents.length === 0 ? (
                <div className="text-[10.5px] text-[#5d6d82] leading-relaxed">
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
                          <span className="text-[9.5px] text-[#8b9bb0]">
                            {strategyNames[event.bot_id] ?? event.bot_id}
                          </span>
                          {event.new_mode && (
                            <span className="text-[9px] px-1 py-px rounded border border-white/[0.10] text-[#cbd5e1]">
                              {event.previous_mode ?? "—"} → {event.new_mode}
                            </span>
                          )}
                          <span className="ml-auto text-[9px] text-[#5d6d82] font-num">
                            {formatDateTimeShort(event.created_at)}
                          </span>
                        </div>
                        <div
                          className="text-[9.5px] text-[#8b9bb0] leading-snug break-words"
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
              <span className="text-[9.5px] uppercase tracking-wider text-[#64748b]">
                Тикеры (через запятую)
              </span>
              <input
                data-testid="bots-search-tickers"
                value={searchTickers}
                onChange={(event) => setSearchTickers(event.target.value)}
                className="h-[26px] px-2 rounded-lg bg-[#0c1117] border border-[#22303f] text-[11px] text-[#e6edf3] font-num outline-none focus:border-teal-500/50"
                placeholder="SBER, LKOH, T, GAZP"
              />
            </label>
            <div className="flex flex-col gap-1">
              <span className="text-[9.5px] uppercase tracking-wider text-[#64748b]">
                Таймфреймы
              </span>
              <div className="flex items-center gap-1">
                {SEARCH_TIMEFRAMES.map((tf) => {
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
                          ? "border-teal-500/45 bg-teal-500/16 text-teal-200"
                          : "border-[#22303f] bg-[#0c1117] text-[#8b9bb0] hover:text-[#e6edf3]"
                      }`}
                    >
                      {tf.label}
                    </button>
                  );
                })}
              </div>
            </div>
            <label className="flex flex-col gap-1">
              <span className="text-[9.5px] uppercase tracking-wider text-[#64748b]">
                Тариф, %
              </span>
              <select
                data-testid="bots-search-tariff"
                value={searchTariff}
                onChange={(event) => setSearchTariff(event.target.value)}
                className="h-[26px] px-2 rounded-lg bg-[#0c1117] border border-[#22303f] text-[11px] text-[#e6edf3] outline-none focus:border-teal-500/50 cursor-pointer"
              >
                <option value="0.05">0,05%</option>
                <option value="0.1">0,10%</option>
                <option value="both">0,05% + 0,10%</option>
              </select>
            </label>
            <label className="flex flex-col gap-1 w-[120px]">
              <span className="text-[9.5px] uppercase tracking-wider text-[#64748b]">
                Макс. комбинаций
              </span>
              <input
                data-testid="bots-search-max-trials"
                value={searchMaxTrials}
                onChange={(event) => setSearchMaxTrials(event.target.value)}
                inputMode="numeric"
                className="h-[26px] px-2 rounded-lg bg-[#0c1117] border border-[#22303f] text-[11px] text-[#e6edf3] font-num outline-none focus:border-teal-500/50"
              />
            </label>
            <button
              type="button"
              data-testid="bots-search-run-btn"
              onClick={() => void handleSearch()}
              disabled={searchBusy}
              className="h-[26px] px-2.5 rounded-lg bg-teal-500/15 border border-teal-500/40 text-teal-200 text-[11px] font-medium flex items-center gap-1.5 hover:bg-teal-500/25 disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer transition-colors whitespace-nowrap"
              title="Grid/Random прогон с Walk-Forward IS/OOS, embargo и анти-переобучением"
            >
              {searchBusy ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Search className="h-3.5 w-3.5" />
              )}
              Запустить поиск (Walk-Forward)
            </button>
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
              className="shrink-0 px-2.5 py-1 rounded-lg border border-teal-500/30 bg-teal-500/10 text-[10.5px] text-teal-200 truncate"
              title={searchNote}
            >
              {searchNote}
            </div>
          )}

          {searchSummary && (
            <div
              data-testid="bots-search-summary"
              className="shrink-0 rounded-xl bg-white/[0.02] px-2.5 py-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-[#8b9bb0]"
            >
              <span className="text-[#e6edf3] font-medium font-num">{searchSummary.run_id}</span>
              <span>
                Проверено{" "}
                <span className="font-num text-[#e6edf3]">{searchSummary.trials_evaluated}</span> из{" "}
                <span className="font-num">{searchSummary.trials_total}</span> комбинаций
              </span>
              <span>
                Walk-Forward: {searchSummary.folds_requested} фолд. · embargo{" "}
                {searchSummary.embargo_bars} бар.
              </span>
              <span className="text-teal-300">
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
              <span className="text-[#5d6d82] font-num">{searchSummary.duration_ms} мс</span>
            </div>
          )}

          {/* Candidates table — own horizontal scroll with sticky adopt column */}
          <div className="flex-1 min-h-0 min-w-0 rounded-xl bg-white/[0.02] overflow-hidden flex flex-col">
            <div className="flex-1 min-h-0 overflow-auto" data-testid="bots-search-scroll">
              <table
                className="w-full min-w-[1080px] text-[11px] border-collapse"
                data-testid="bots-search-table"
              >
                <thead className="sticky top-0 z-10 bg-[#0b1017]">
                  <tr className="text-[10px] uppercase tracking-wider text-[#64748b]">
                    <th className="text-left font-medium px-2.5 py-1.5">Кандидат · параметры</th>
                    <th className="text-right font-medium px-2 py-1.5">IS R</th>
                    <th className="text-right font-medium px-2 py-1.5">OOS R</th>
                    <th className="text-right font-medium px-2 py-1.5">Стабильность %</th>
                    <th className="text-right font-medium px-2 py-1.5">OOS Gross ₽</th>
                    <th className="text-right font-medium px-2 py-1.5">Издержки %</th>
                    <th className="text-right font-medium px-2 py-1.5">Max DD OOS %</th>
                    <th className="text-left font-medium px-2 py-1.5">Вердикт</th>
                    <th className="sticky right-0 z-20 text-right font-medium px-2.5 py-1.5 bg-[#0b1017] border-l border-white/[0.06]">
                      SHADOW
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {!searchResult || searchResult.candidates.length === 0 ? (
                    <tr>
                      <td colSpan={9} className="px-3 py-6 text-center text-[#8b9bb0]">
                        {searchBusy
                          ? "Идёт массовый Walk-Forward прогон…"
                          : "Запустите «Запустить поиск (Walk-Forward)» — движок переберёт TP/SL/Time-Exit, пороги RVOL/Z-score, фильтры сессии МСК и тарифы на IS/OOS фолдах с embargo."}
                      </td>
                    </tr>
                  ) : (
                    searchResult.candidates.map((candidate) => {
                      const params = candidate.params;
                      const rejected =
                        candidate.verdict.startsWith("REJECTED") || candidate.cost_dominated;
                      const busy = adoptingId === candidate.candidate_id;
                      const adopted = Boolean(candidate.adopted);
                      return (
                        <tr
                          key={candidate.candidate_id}
                          data-testid={`bot-candidate-row-${candidate.candidate_id}`}
                          className="border-t border-white/[0.04] hover:bg-white/[0.03] transition-colors align-top"
                        >
                          <td className="px-2.5 py-1.5 min-w-[240px]">
                            <div className="flex flex-col gap-0.5">
                              <span className="text-[11.5px] font-medium text-[#f1f5f9] truncate">
                                {strategyNames[params.strategy_id] ?? params.strategy_id} ·{" "}
                                {candidate.ticker} {candidate.timeframe}
                              </span>
                              <span
                                className="text-[9.5px] text-[#8b9bb0] truncate max-w-[300px] font-num"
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
                              candidate.is_expectancy_r && Number(candidate.is_expectancy_r) > 0
                                ? "text-emerald-300"
                                : "text-rose-300"
                            }`}
                            data-testid={`bot-candidate-is-${candidate.candidate_id}`}
                          >
                            {formatSignedR(candidate.is_expectancy_r)}
                            <div className="text-[9px] text-[#5d6d82]">
                              N={candidate.is_trades}
                            </div>
                          </td>
                          <td
                            className={`text-right font-num px-2 py-1.5 ${
                              candidate.oos_expectancy_r &&
                              Number(candidate.oos_expectancy_r) > 0
                                ? "text-emerald-300"
                                : "text-rose-300"
                            }`}
                            data-testid={`bot-candidate-oos-${candidate.candidate_id}`}
                          >
                            {formatSignedR(candidate.oos_expectancy_r)}
                            <div className="text-[9px] text-[#5d6d82]">
                              N={candidate.oos_trades}
                            </div>
                          </td>
                          <td
                            className="text-right font-num px-2 py-1.5 text-[#e6edf3]"
                            data-testid={`bot-candidate-stability-${candidate.candidate_id}`}
                            title="Доля Walk-Forward фолдов с положительным OOS Expectancy"
                          >
                            {formatPercent(candidate.stability_pct, false, 0)}
                            {candidate.daily_win_pct && (
                              <div className="text-[9px] text-[#5d6d82]">
                                дней + {formatPercent(candidate.daily_win_pct, false, 0)}
                              </div>
                            )}
                          </td>
                          <td
                            className={`text-right font-num px-2 py-1.5 ${
                              Number(candidate.oos_gross_pnl_rub) < 0
                                ? "text-rose-300"
                                : "text-[#e6edf3]"
                            }`}
                            data-testid={`bot-candidate-gross-${candidate.candidate_id}`}
                          >
                            {formatSignedRub(candidate.oos_gross_pnl_rub)}
                          </td>
                          <td
                            className={`text-right font-num px-2 py-1.5 ${
                              candidate.cost_dominated ? "text-orange-200" : "text-[#e6edf3]"
                            }`}
                            data-testid={`bot-candidate-fees-${candidate.candidate_id}`}
                          >
                            {formatPercent(candidate.oos_fees_to_gross_pct, false, 1)}
                            {candidate.cost_dominated && (
                              <div className="text-[9px] font-semibold">COST_DOMINATED</div>
                            )}
                          </td>
                          <td
                            className="text-right font-num px-2 py-1.5 text-[#e6edf3]"
                            data-testid={`bot-candidate-dd-${candidate.candidate_id}`}
                          >
                            {formatPercent(candidate.oos_max_dd_pct, false, 2)}
                          </td>
                          <td
                            className="px-2 py-1.5 max-w-[320px]"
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
                              className="mt-0.5 text-[9.5px] text-[#8b9bb0] leading-snug break-words"
                              title={candidate.verdict_reason_ru}
                            >
                              {candidate.verdict_reason_ru}
                            </div>
                          </td>
                          <td className="sticky right-0 z-[1] px-2.5 py-1.5 bg-[#0c1117]/95 backdrop-blur border-l border-white/[0.06]">
                            <button
                              type="button"
                              data-testid={`bot-candidate-adopt-${candidate.candidate_id}`}
                              onClick={() => void handleAdopt(candidate.candidate_id)}
                              disabled={rejected || adopted || busy || killSwitchActive}
                              className="shrink-0 whitespace-nowrap px-1.5 h-[22px] rounded-md border border-teal-500/40 bg-teal-500/12 text-teal-200 text-[10px] font-medium hover:bg-teal-500/22 disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer transition-colors inline-flex items-center gap-1"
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
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </div>
  );
}

