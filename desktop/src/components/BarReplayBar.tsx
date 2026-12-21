import { useEffect, useState } from "react";
import {
  CheckCircle2,
  FastForward,
  Flag,
  Pause,
  Play,
  RotateCcw,
  StepForward,
  X,
} from "lucide-react";
import {
  createReplaySession,
  deleteReplaySession,
  finishReplaySession,
  flattenReplaySession,
  placeReplayOrder,
  stepReplaySession,
} from "../lib/api";
import {
  formatPercent,
  formatPrice,
  formatRub,
  formatSignedRub,
} from "../lib/format";
import type {
  OrderType,
  ReplayFinishReport,
  ReplaySessionState,
  RiskCheckItem,
  Timeframe,
} from "../types/api";

const REPLAY_TIMEFRAMES: Timeframe[] = ["1m", "5m", "15m", "1h", "4h", "1d"];
const SPEEDS: Array<1 | 2 | 5 | 10> = [1, 2, 5, 10];

export interface BarReplayBarProps {
  ticker: string;
  initialTimeframe: Timeframe;
  session: ReplaySessionState | null;
  report: ReplayFinishReport | null;
  onSessionChange: (session: ReplaySessionState | null) => void;
  onReportChange: (report: ReplayFinishReport | null) => void;
  onClose: () => void;
}

function formatMskTimestamp(iso: string | null | undefined): string {
  if (!iso) return "—";
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return "—";
  return (
    new Intl.DateTimeFormat("ru-RU", {
      timeZone: "Europe/Moscow",
      day: "2-digit",
      month: "2-digit",
      year: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    }).format(dt) + " МСК"
  );
}

function normalizeDecimalInput(raw: string): string | null {
  const cleaned = raw.trim().replace(/\s+/g, "").replace(",", ".");
  if (!cleaned) return null;
  if (!/^\d+(?:\.\d+)?$/.test(cleaned)) return null;
  return cleaned;
}

function extractApiError(err: unknown, fallback: string): {
  message: string;
  checks?: RiskCheckItem[];
} {
  if (err && typeof err === "object") {
    const maybeData = (err as { data?: unknown }).data;
    if (maybeData && typeof maybeData === "object") {
      const detail = (maybeData as { detail?: unknown }).detail;
      if (detail && typeof detail === "object") {
        const dObj = detail as { message?: unknown; checks?: unknown };
        return {
          message: typeof dObj.message === "string" ? dObj.message : fallback,
          checks: Array.isArray(dObj.checks) ? (dObj.checks as RiskCheckItem[]) : undefined,
        };
      }
      if (typeof detail === "string") {
        return { message: detail };
      }
    }
    if (err instanceof Error && err.message) {
      return { message: err.message };
    }
  }
  return { message: fallback };
}

export function BarReplayBar({
  ticker,
  initialTimeframe,
  session,
  report,
  onSessionChange,
  onReportChange,
  onClose,
}: BarReplayBarProps) {
  const [timeframe, setTimeframe] = useState<Timeframe>(initialTimeframe);
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [capital, setCapital] = useState("1000000");
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState<1 | 2 | 5 | 10>(1);
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [riskChecks, setRiskChecks] = useState<RiskCheckItem[]>([]);

  // Order entry fields
  const [orderType, setOrderType] = useState<OrderType>("MARKET");
  const [lots, setLots] = useState("1");
  const [limitPrice, setLimitPrice] = useState("");
  const [stopLoss, setStopLoss] = useState("");
  const [takeProfit, setTakeProfit] = useState("");

  useEffect(() => {
    if (!playing || !session || session.finished || busy) {
      return;
    }
    const intervalMs = Math.max(120, Math.round(1000 / speed));
    const timer = window.setInterval(() => {
      void stepReplaySession(session.session_id, 1)
        .then((next) => {
          onSessionChange(next);
          if (next.finished) {
            setPlaying(false);
          }
        })
        .catch((err) => {
          setPlaying(false);
          const parsed = extractApiError(err, "Ошибка шага реплея");
          setErrorMsg(parsed.message);
        });
    }, intervalMs);
    return () => window.clearInterval(timer);
  }, [playing, session, speed, busy, onSessionChange]);

  const handleStart = async () => {
    const capNorm = normalizeDecimalInput(capital);
    if (!capNorm) {
      setErrorMsg("Укажите корректный стартовый капитал (> 0).");
      return;
    }
    setBusy(true);
    setErrorMsg(null);
    setRiskChecks([]);
    onReportChange(null);
    try {
      const next = await createReplaySession({
        ticker,
        timeframe,
        start_date: startDate.trim() || null,
        end_date: endDate.trim() || null,
        initial_capital_rub: capNorm,
        warmup_bars: 20,
      });
      onSessionChange(next);
      setPlaying(false);
    } catch (err) {
      const parsed = extractApiError(err, "Не удалось запустить сессию Bar Replay");
      setErrorMsg(parsed.message);
    } finally {
      setBusy(false);
    }
  };

  const handleStep = async (steps = 1) => {
    if (!session || busy) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const next = await stepReplaySession(session.session_id, steps);
      onSessionChange(next);
      if (next.finished) {
        setPlaying(false);
      }
    } catch (err) {
      const parsed = extractApiError(err, "Не удалось продвинуть бар реплея");
      setErrorMsg(parsed.message);
    } finally {
      setBusy(false);
    }
  };

  const handleOrder = async (side: "buy" | "sell") => {
    if (!session || busy) return;
    const lotsInt = Number.parseInt(lots.trim(), 10);
    if (!Number.isSafeInteger(lotsInt) || lotsInt < 1) {
      setErrorMsg("Количество лотов должно быть целым числом >= 1.");
      return;
    }
    const limNorm = orderType === "LIMIT" ? normalizeDecimalInput(limitPrice) : null;
    if (orderType === "LIMIT" && !limNorm) {
      setErrorMsg("Для LIMIT-заявки укажите положительную цену.");
      return;
    }
    const slNorm = stopLoss.trim() ? normalizeDecimalInput(stopLoss) : null;
    const tpNorm = takeProfit.trim() ? normalizeDecimalInput(takeProfit) : null;

    setBusy(true);
    setErrorMsg(null);
    setRiskChecks([]);
    try {
      const res = await placeReplayOrder(session.session_id, {
        side,
        order_type: orderType,
        lots: lotsInt,
        limit_price: limNorm,
        stop_loss: slNorm,
        take_profit: tpNorm,
      });
      onSessionChange(res.session);
      setRiskChecks(res.risk_checks.filter((c) => c.severity !== "OK"));
    } catch (err) {
      const parsed = extractApiError(err, "Виртуальная заявка отклонена");
      setErrorMsg(parsed.message);
      if (parsed.checks) {
        setRiskChecks(parsed.checks.filter((c) => c.severity !== "OK"));
      }
    } finally {
      setBusy(false);
    }
  };

  const handleFlatten = async () => {
    if (!session || busy) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const next = await flattenReplaySession(session.session_id);
      onSessionChange(next);
    } catch (err) {
      const parsed = extractApiError(err, "Не удалось выполнить Flatten в реплее");
      setErrorMsg(parsed.message);
    } finally {
      setBusy(false);
    }
  };

  const handleFinish = async () => {
    if (!session || busy) return;
    setPlaying(false);
    setBusy(true);
    setErrorMsg(null);
    try {
      const rep = await finishReplaySession(session.session_id);
      onReportChange(rep);
    } catch (err) {
      const parsed = extractApiError(err, "Не удалось завершить и разобрать сессию");
      setErrorMsg(parsed.message);
    } finally {
      setBusy(false);
    }
  };

  const handleResetAndClose = async () => {
    setPlaying(false);
    if (session) {
      try {
        await deleteReplaySession(session.session_id);
      } catch {
        // Ignore already finished/removed session
      }
    }
    onSessionChange(null);
    onReportChange(null);
    onClose();
  };

  const activePos = session?.positions.find((p) => p.quantity !== 0) ?? null;

  return (
    <div
      data-testid="bar-replay-bar"
      className="shrink-0 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-1.5 flex flex-col gap-1.5 text-[11px]"
    >
      {/* Top row: badge + setup or playback controls */}
      <div className="flex flex-wrap items-center gap-2">
        <span
          data-testid="replay-sim-badge"
          className="h-5 px-2 rounded bg-[var(--color-warn-tint)] text-[#F59E0B] font-semibold text-[10px] tracking-wider uppercase inline-flex items-center gap-1 shrink-0"
        >
          SIMULATION / BAR REPLAY
        </span>

        {!session ? (
          <>
            <span className="text-[#A1A1AA] font-medium">{ticker}</span>
            <select
              aria-label="Таймфрейм реплея"
              data-testid="replay-tf-select"
              value={timeframe}
              onChange={(e) => setTimeframe(e.target.value as Timeframe)}
              className="h-6 px-1.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-primary)] text-[10.5px]"
            >
              {REPLAY_TIMEFRAMES.map((tf) => (
                <option key={tf} value={tf}>
                  {tf.toUpperCase()}
                </option>
              ))}
            </select>
            <input
              type="date"
              aria-label="Дата начала"
              data-testid="replay-start-date"
              value={startDate}
              onChange={(e) => setStartDate(e.target.value)}
              className="h-6 px-1.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-primary)] text-[10.5px]"
            />
            <input
              type="date"
              aria-label="Дата окончания"
              data-testid="replay-end-date"
              value={endDate}
              onChange={(e) => setEndDate(e.target.value)}
              className="h-6 px-1.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-primary)] text-[10.5px]"
            />
            <label className="inline-flex items-center gap-1 text-[#A1A1AA]">
              <span>Капитал</span>
              <input
                type="text"
                data-testid="replay-capital-input"
                value={capital}
                onChange={(e) => setCapital(e.target.value)}
              className="w-24 h-6 px-1.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-primary)] font-num text-[10.5px]"
              />
            </label>
            <button
              type="button"
              disabled={busy}
              data-testid="replay-start-btn"
              onClick={() => void handleStart()}
              className="h-6 px-3 rounded-lg bg-amber-500 hover:bg-amber-400 text-[#09090B] font-semibold text-[10.5px] inline-flex items-center gap-1 cursor-pointer disabled:opacity-50"
            >
              <Play className="h-3 w-3" />
              <span>Старт</span>
            </button>
          </>
        ) : (
          <>
            <span className="font-num text-[#FAFAFA]" data-testid="replay-bar-counter">
              {session.cursor_idx + 1}/{session.total_bars}
            </span>
            <span className="text-[#A1A1AA] font-num" data-testid="replay-virtual-time">
              {formatMskTimestamp(session.virtual_now_utc)}
            </span>
            {session.regime && (
              <span className="h-5 px-2 rounded-full border border-white/[0.12] bg-white/[0.08] text-[#FAFAFA] text-[9.5px] inline-flex items-center">
                {session.regime.label_ru}
              </span>
            )}
            <span className="h-5 px-2 rounded-lg bg-white/[0.05] text-[#E4E4E7] font-num text-[10.5px] inline-flex items-center gap-1">
              <span>Equity:</span>
              <strong data-testid="replay-equity">{formatRub(session.portfolio.total_equity_rub)}</strong>
            </span>
            {activePos && (
              <span className="h-5 px-2 rounded-lg bg-white/[0.05] text-[#E4E4E7] font-num text-[10px] inline-flex items-center">
                Поз: {activePos.lots} лот. @ {formatPrice(activePos.avg_price)}
              </span>
            )}

            <div className="ml-auto flex items-center gap-1">
              <button
                type="button"
                disabled={busy || session.finished || Boolean(report)}
                data-testid="replay-play-btn"
                onClick={() => setPlaying((v) => !v)}
                className="h-6 px-2 rounded-lg border border-amber-400/40 bg-amber-500/15 hover:bg-amber-500/25 text-amber-200 inline-flex items-center gap-1 cursor-pointer disabled:opacity-45"
              >
                {playing ? <Pause className="h-3 w-3" /> : <Play className="h-3 w-3" />}
                <span>{playing ? "Пауза" : "Play"}</span>
              </button>
              <button
                type="button"
                disabled={busy || session.finished || Boolean(report)}
                data-testid="replay-step-btn"
                onClick={() => void handleStep(1)}
                className="h-6 px-2 rounded-lg border border-white/[0.1] bg-white/[0.05] hover:bg-white/[0.1] text-[#FAFAFA] inline-flex items-center gap-1 cursor-pointer disabled:opacity-45"
              >
                <StepForward className="h-3 w-3" />
                <span>Step (+1)</span>
              </button>
              <div className="flex items-center rounded-lg bg-white/[0.04] p-0.5 gap-0.5">
                {SPEEDS.map((spd) => (
                  <button
                    key={spd}
                    type="button"
                    data-testid={`replay-speed-${spd}x`}
                    onClick={() => setSpeed(spd)}
                    className={`h-5 px-1.5 rounded text-[10px] font-mono cursor-pointer ${
                      speed === spd
                        ? "bg-amber-500/30 text-amber-100"
                        : "text-[#A1A1AA] hover:text-[#FAFAFA]"
                    }`}
                  >
                    {spd}x
                  </button>
                ))}
              </div>
              <button
                type="button"
                disabled={busy || Boolean(report)}
                data-testid="replay-flatten-btn"
                onClick={() => void handleFlatten()}
                className="h-6 px-2 rounded-lg border border-rose-500/35 bg-rose-500/12 hover:bg-rose-500/25 text-rose-200 inline-flex items-center gap-1 cursor-pointer disabled:opacity-45"
              >
                <FastForward className="h-3 w-3" />
                <span>Flatten</span>
              </button>
              <button
                type="button"
                disabled={busy || Boolean(report)}
                data-testid="replay-finish-btn"
                onClick={() => void handleFinish()}
                className="h-6 px-2.5 rounded-lg border border-emerald-500/40 bg-emerald-500/15 hover:bg-emerald-500/25 text-emerald-200 font-medium inline-flex items-center gap-1 cursor-pointer disabled:opacity-45"
              >
                <Flag className="h-3 w-3" />
                <span>Завершить и разобрать</span>
              </button>
            </div>
          </>
        )}

        <button
          type="button"
          aria-label="Закрыть Bar Replay"
          data-testid="replay-close-btn"
          onClick={() => void handleResetAndClose()}
          className={`${session ? "" : "ml-auto "}h-6 w-6 rounded-lg hover:bg-white/[0.08] flex items-center justify-center text-[#A1A1AA] hover:text-[#FAFAFA] cursor-pointer`}
        >
          <X className="h-3.5 w-3.5" />
        </button>
      </div>

      {/* Virtual Order Entry Row */}
      {session && !report && (
        <div className="flex flex-wrap items-center gap-1.5 border-t border-white/[0.06] pt-1.5">
          <div className="flex items-center rounded-lg bg-white/[0.04] p-0.5 gap-0.5">
            {(["MARKET", "LIMIT"] as const).map((ot) => (
              <button
                key={ot}
                type="button"
                data-testid={`replay-ordertype-${ot.toLowerCase()}`}
                onClick={() => setOrderType(ot)}
                className={`h-5 px-2 rounded text-[10px] font-mono cursor-pointer ${
                  orderType === ot
                    ? "bg-white/[0.12] text-[#FAFAFA]"
                    : "text-[#A1A1AA] hover:text-[#FAFAFA]"
                }`}
              >
                {ot}
              </button>
            ))}
          </div>

          <label className="inline-flex items-center gap-1 text-[#A1A1AA]">
            <span>Лоты</span>
            <input
              type="text"
              data-testid="replay-lots-input"
              value={lots}
              onChange={(e) => setLots(e.target.value)}
              className="w-12 h-6 px-1.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-primary)] font-num text-[10.5px]"
            />
          </label>

          {orderType === "LIMIT" && (
            <label className="inline-flex items-center gap-1 text-[#A1A1AA]">
              <span>Цена</span>
              <input
                type="text"
                data-testid="replay-limit-price-input"
                value={limitPrice}
                onChange={(e) => setLimitPrice(e.target.value)}
                placeholder={session.current_bar.close}
                className="w-20 h-6 px-1.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-primary)] font-num text-[10.5px]"
              />
            </label>
          )}

          <label className="inline-flex items-center gap-1 text-[#A1A1AA]">
            <span>SL</span>
            <input
              type="text"
              data-testid="replay-sl-input"
              value={stopLoss}
              onChange={(e) => setStopLoss(e.target.value)}
              placeholder="опц."
              className="w-20 h-6 px-1.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-primary)] font-num text-[10.5px]"
            />
          </label>

          <label className="inline-flex items-center gap-1 text-[#A1A1AA]">
            <span>TP</span>
            <input
              type="text"
              data-testid="replay-tp-input"
              value={takeProfit}
              onChange={(e) => setTakeProfit(e.target.value)}
              placeholder="опц."
              className="w-20 h-6 px-1.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-primary)] font-num text-[10.5px]"
            />
          </label>

          <button
            type="button"
            disabled={busy}
            data-testid="replay-buy-btn"
            onClick={() => void handleOrder("buy")}
            className="h-6 px-3 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-semibold text-[10.5px] cursor-pointer disabled:opacity-50"
          >
            BUY
          </button>
          <button
            type="button"
            disabled={busy}
            data-testid="replay-sell-btn"
            onClick={() => void handleOrder("sell")}
            className="h-6 px-3 rounded-lg bg-rose-600 hover:bg-rose-500 text-white font-semibold text-[10.5px] cursor-pointer disabled:opacity-50"
          >
            SELL
          </button>

          {session.last_events.length > 0 && (
            <span className="ml-auto text-[10px] text-[#A1A1AA] truncate max-w-[340px]">
              {session.last_events[session.last_events.length - 1]}
            </span>
          )}
        </div>
      )}

      {/* RiskEngine messages / error */}
      {errorMsg && (
        <div
          data-testid="replay-error-banner"
          className="rounded-lg border border-rose-500/40 bg-rose-500/15 px-2.5 py-1 text-[10.5px] text-rose-200"
        >
          {errorMsg}
        </div>
      )}
      {!errorMsg && riskChecks.length > 0 && (
        <div
          data-testid="replay-risk-warnings"
          className="rounded-lg border border-amber-500/35 bg-amber-500/12 px-2.5 py-1 text-[10.5px] text-amber-200 flex flex-wrap gap-x-3 gap-y-0.5"
        >
          {riskChecks.map((c, idx) => (
            <span key={`${c.code}-${idx}`}>
              [{c.code}] {c.message}
            </span>
          ))}
        </div>
      )}

      {/* Post-Trade Finish Report */}
      {report && (
        <div
          data-testid="replay-finish-report"
          className="border-t border-white/[0.08] pt-2 space-y-2"
        >
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-1.5 text-emerald-300 font-semibold">
              <CheckCircle2 className="h-3.5 w-3.5" />
              <span>Итоговый Post-Trade разбор ({report.ticker}, {report.timeframe.toUpperCase()})</span>
            </div>
            <button
              type="button"
              onClick={() => {
                onSessionChange(null);
                onReportChange(null);
              }}
              className="h-6 px-2 rounded-lg bg-white/[0.06] hover:bg-white/[0.1] text-[#E4E4E7] inline-flex items-center gap-1 cursor-pointer text-[10.5px]"
            >
              <RotateCcw className="h-3 w-3" />
              <span>Новая сессия</span>
            </button>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7 gap-2 text-[10.5px]">
            <div className="rounded-lg bg-white/[0.04] p-2">
              <div className="text-[#71717A]">Gross</div>
              <div className="font-num font-semibold text-[#FAFAFA]">
                {formatSignedRub(report.gross_pnl_rub)}
              </div>
            </div>
            <div className="rounded-lg bg-white/[0.04] p-2">
              <div className="text-[#71717A]">Fees</div>
              <div className="font-num font-semibold text-amber-300">
                {formatRub(report.fees_rub)}
              </div>
            </div>
            <div className="rounded-lg bg-white/[0.04] p-2">
              <div className="text-[#71717A]">Net</div>
              <div className="font-num font-semibold text-emerald-300" data-testid="replay-report-net">
                {formatSignedRub(report.net_pnl_rub)}
              </div>
            </div>
            <div className="rounded-lg bg-white/[0.04] p-2">
              <div className="text-[#71717A]">Max DD</div>
              <div className="font-num font-semibold text-rose-300" data-testid="replay-report-dd">
                {formatRub(report.max_dd_rub)} ({formatPercent(report.max_dd_pct)})
              </div>
            </div>
            <div className="rounded-lg bg-white/[0.04] p-2">
              <div className="text-[#71717A]">Win Rate</div>
              <div className="font-num font-semibold text-[#FAFAFA]">
                {formatPercent(report.win_rate_pct)} ({report.wins_count}/{report.trades_count})
              </div>
            </div>
            <div className="rounded-lg bg-white/[0.04] p-2">
              <div className="text-[#71717A]">Avg MAE / MFE</div>
              <div className="font-num font-semibold text-[#FAFAFA]">
                {formatPrice(report.avg_mae_r)}R / {formatPrice(report.avg_mfe_r)}R
              </div>
            </div>
            <div className="rounded-lg bg-white/[0.04] p-2">
              <div className="text-[#71717A]">Avg R</div>
              <div className="font-num font-semibold text-[#FAFAFA]">
                {formatPrice(report.avg_realized_r)}R
              </div>
            </div>
          </div>

          <pre className="whitespace-pre-wrap rounded-lg bg-black/30 border border-white/[0.06] p-2 text-[10.5px] text-[#E4E4E7] max-h-32 overflow-y-auto font-sans">
            {report.coach_markdown}
          </pre>
        </div>
      )}
    </div>
  );
}
