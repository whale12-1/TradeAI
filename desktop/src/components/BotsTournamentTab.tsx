import { useCallback, useEffect, useMemo, useState } from "react";
import { Activity, Bot, Grid3x3, Loader2, Play, ShieldAlert, Square } from "lucide-react";
import {
  fetchBotsAnalytics,
  fetchBotsTournament,
  fetchBotTrades,
  runBotsReplay,
  setBotMode,
} from "../lib/api";
import { formatPercent, formatPrice, formatRub, formatSignedRub } from "../lib/format";
import type {
  BotAnalyticsResponse,
  BotDecision,
  BotMode,
  BotReplayMetrics,
  BotTournamentBot,
  BotTournamentResponse,
  BotTradeView,
} from "../types/api";

export interface BotsTournamentTabProps {
  ticker: string;
  onJournalEvent?: (level: "info" | "warn" | "ok", text: string) => void;
}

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

function pickMetrics(
  bot: BotTournamentBot,
  showGated: boolean,
): BotReplayMetrics | null {
  return showGated ? bot.gated : bot.raw;
}

export function BotsTournamentTab({ ticker, onJournalEvent }: BotsTournamentTabProps) {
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

  const bots = useMemo(() => tournament?.bots ?? [], [tournament]);
  const selectedBot = useMemo(
    () => bots.find((bot) => bot.bot_id === selectedBotId) ?? null,
    [bots, selectedBotId],
  );
  const correlation = analytics?.correlation;
  const initials = useMemo(
    () => (correlation?.bot_names ?? []).map((name) => name.split(" ")[0] ?? name),
    [correlation],
  );

  return (
    <div
      className="flex-1 min-h-0 flex flex-col gap-2 p-2 overflow-hidden"
      data-testid="bots-tournament-tab"
    >
      {/* Toolbar */}
      <div className="shrink-0 flex items-center justify-between gap-2 px-1">
        <div className="flex items-center gap-2 min-w-0">
          <Bot className="h-4 w-4 text-teal-400 shrink-0" />
          <span className="text-[12px] font-semibold text-[#f1f5f9] truncate">
            Турнир 4 стратегий
          </span>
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
        </div>
        <div className="flex items-center gap-2 shrink-0">
          {replayNote && (
            <span className="text-[10px] text-[#8b9bb0] truncate max-w-[280px]" title={replayNote}>
              {replayNote}
            </span>
          )}
          <button
            type="button"
            data-testid="bots-replay-btn"
            onClick={() => void handleReplay()}
            disabled={replayBusy}
            className="h-[26px] px-2.5 rounded-lg bg-teal-500/15 border border-teal-500/40 text-teal-200 text-[11px] font-medium flex items-center gap-1.5 hover:bg-teal-500/25 disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer transition-colors"
            title="Офлайн-реплей 4 стратегий на реальных свечах (Triple-Barrier, Decimal)"
          >
            {replayBusy ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Play className="h-3.5 w-3.5" />
            )}
            Прогнать анализ (выходной)
          </button>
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

      {/* Tournament table */}
      <div className="flex-1 min-h-0 flex gap-2 overflow-hidden">
        <div className="flex-1 min-w-0 min-h-0 flex flex-col rounded-xl bg-white/[0.02] overflow-hidden">
          <div className="flex-1 min-h-0 overflow-auto">
            <table
              className="w-full text-[11px] border-collapse"
              data-testid="bots-tournament-table"
            >
              <thead className="sticky top-0 z-10 bg-[#0b1017]">
                <tr className="text-[10px] uppercase tracking-wider text-[#64748b]">
                  <th className="text-left font-medium px-2.5 py-1.5">Бот · Статус</th>
                  <th className="text-right font-medium px-2 py-1.5">Сделок</th>
                  <th className="text-right font-medium px-2 py-1.5">Win Rate %</th>
                  <th className="text-right font-medium px-2 py-1.5">Expectancy (R)</th>
                  <th className="text-right font-medium px-2 py-1.5">Net P&amp;L ₽</th>
                  <th className="text-right font-medium px-2 py-1.5">Max DD %</th>
                  <th className="text-right font-medium px-2 py-1.5">Доля издержек %</th>
                  <th className="text-right font-medium px-2 py-1.5">Gated − Raw</th>
                  <th className="text-right font-medium px-2.5 py-1.5">Действия</th>
                </tr>
              </thead>
              <tbody>
                {loading && bots.length === 0 ? (
                  <tr>
                    <td colSpan={9} className="px-3 py-6 text-center text-[#8b9bb0]">
                      <span className="inline-flex items-center gap-2">
                        <Loader2 className="h-3.5 w-3.5 animate-spin text-teal-400" />
                        Загрузка турнира ботов…
                      </span>
                    </td>
                  </tr>
                ) : bots.length === 0 ? (
                  <tr>
                    <td colSpan={9} className="px-3 py-6 text-center text-[#8b9bb0]">
                      Боты ещё не загружены. Нажмите «Прогнать анализ (выходной)».
                    </td>
                  </tr>
                ) : (
                  bots.map((bot) => {
                    const metrics = pickMetrics(bot, showGated);
                    const busy = actionBotId === bot.bot_id;
                    const isSelected = selectedBotId === bot.bot_id;
                    const delta = bot.delta;
                    return (
                      <tr
                        key={bot.bot_id}
                        data-testid={`bot-row-${bot.bot_id}`}
                        className={`border-t border-white/[0.04] hover:bg-white/[0.03] transition-colors ${
                          isSelected ? "bg-teal-500/[0.06]" : ""
                        }`}
                      >
                        <td className="px-2.5 py-1.5 min-w-[190px]">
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
                            </div>
                            {bot.note && (
                              <span className="text-[9.5px] text-[#5d6d82] truncate max-w-[210px]" title={bot.note}>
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
                          className="text-right font-num px-2 py-1.5 text-[#e6edf3]"
                          data-testid={`bot-${bot.bot_id}-costs`}
                        >
                          {metrics ? formatPercent(metrics.cost_share_pct, false, 1) : "—"}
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
                                  Number(delta.net_pnl_rub) >= 0 ? "text-emerald-300" : "text-rose-300"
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
                        <td className="px-2.5 py-1.5">
                          <div className="flex items-center justify-end gap-1">
                            <button
                              type="button"
                              data-testid={`bots-action-shadow-${bot.bot_id}`}
                              onClick={() => void handleMode(bot.bot_id, "SHADOW")}
                              disabled={busy || Boolean(tournament?.global_kill_switch)}
                              className="px-1.5 h-[22px] rounded-md border border-teal-500/40 bg-teal-500/12 text-teal-200 text-[10px] font-medium hover:bg-teal-500/22 disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer transition-colors"
                              title="Перевести бота в SHADOW (наблюдение без LIVE-автотрейда)"
                            >
                              В SHADOW
                            </button>
                            <button
                              type="button"
                              data-testid={`bots-action-pause-${bot.bot_id}`}
                              onClick={() => void handleMode(bot.bot_id, "PAUSED")}
                              disabled={busy}
                              className="px-1.5 h-[22px] rounded-md border border-amber-500/40 bg-amber-500/10 text-amber-200 text-[10px] font-medium hover:bg-amber-500/20 disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer transition-colors"
                            >
                              Пауза
                            </button>
                            <button
                              type="button"
                              data-testid={`bots-action-kill-${bot.bot_id}`}
                              onClick={() => void handleMode(bot.bot_id, "KILLED")}
                              disabled={busy}
                              className="px-1.5 h-[22px] rounded-md border border-rose-500/45 bg-rose-500/12 text-rose-200 text-[10px] font-medium hover:bg-rose-500/22 disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer transition-colors inline-flex items-center gap-1"
                            >
                              <Square className="h-2.5 w-2.5" />
                              Kill
                            </button>
                            <button
                              type="button"
                              data-testid={`bots-action-trades-${bot.bot_id}`}
                              aria-pressed={isSelected}
                              onClick={() => void handleToggleTrades(bot.bot_id)}
                              className={`px-1.5 h-[22px] rounded-md border text-[10px] font-medium cursor-pointer transition-colors ${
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
                  })
                )}
              </tbody>
            </table>
          </div>

          {/* Expandable trade feed of the selected bot */}
          {selectedBotId && (
            <div
              className="shrink-0 max-h-[38%] overflow-auto border-t border-white/[0.06] bg-[#090c10]/60"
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
                <div className="px-3 py-4 text-center text-[11px] text-rose-300">{tradesError}</div>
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

        {/* Correlation panel */}
        <div
          className="w-[250px] shrink-0 min-h-0 flex flex-col rounded-xl bg-white/[0.02] p-2 overflow-auto"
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
                Дневной P&amp;L · {correlation.dates.length} дн. ·{" "}
                {analytics.ticker} {analytics.timeframe}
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
                  <div key={`row-${correlation.bot_ids[rowIdx] ?? rowIdx}`} className="contents">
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
              <div className="mt-2 pt-2 border-t border-white/[0.05] flex flex-col gap-0.5 text-[10px] text-[#8b9bb0]">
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
                  <span className="font-num text-[#e6edf3]">
                    {formatPercent(analytics.cost_share_pct, false, 1)}
                  </span>
                </div>
                <div className="flex items-center justify-between">
                  <span>Max DD портфеля</span>
                  <span className="font-num text-[#e6edf3]">
                    {formatPercent(analytics.combined_max_dd_pct, false, 2)}
                  </span>
                </div>
              </div>
            </>
          )}
          <div className="mt-auto pt-2 flex items-center gap-1 text-[9px] text-[#5d6d82]">
            <Activity className="h-3 w-3 shrink-0" />
            <span>Decimal-математика на бэкенде · RiskEngine + Kill Switch</span>
          </div>
        </div>
      </div>
    </div>
  );
}
