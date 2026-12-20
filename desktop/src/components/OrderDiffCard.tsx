import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  LineChart,
  Loader2,
  ShieldAlert,
  ShieldCheck,
  X,
  XCircle,
} from "lucide-react";
import { formatPercent, formatPrice, formatRub, formatTimeShort, toChartNumber } from "../lib/format";
import type { OrderDiffStatus, OrderDiffView, RiskCheckSeverity } from "../types/api";

export interface OrderDiffCardProps {
  diff: OrderDiffView;
  tradingHalted?: boolean;
  busy?: boolean;
  onShowOnChart?: (diff: OrderDiffView) => void;
  onApprove?: (diffId: string) => Promise<void> | void;
  onReject?: (diffId: string) => Promise<void> | void;
}

const STATUS_META: Record<
  OrderDiffStatus,
  { label: string; className: string }
> = {
  DRAFT: {
    label: "DRAFT",
    className: "border-teal-500/40 bg-teal-500/10 text-teal-300",
  },
  EXECUTING: {
    label: "ИСПОЛНЯЕТСЯ",
    className: "border-sky-500/40 bg-sky-500/15 text-sky-300",
  },
  APPROVED_EXECUTED: {
    label: "ИСПОЛНЕНА",
    className: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
  },
  REJECTED: {
    label: "ОТКЛОНЕНА",
    className: "border-[#334155] bg-[#141b24] text-[#8b9bb0]",
  },
  EXPIRED: {
    label: "ИСТЁК",
    className: "border-amber-500/35 bg-amber-500/10 text-amber-300",
  },
};

const VERDICT_META: Record<
  RiskCheckSeverity,
  { label: string; className: string }
> = {
  OK: {
    label: "OK",
    className: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
  },
  WARN: {
    label: "WARN",
    className: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  },
  BLOCK: {
    label: "BLOCK",
    className: "border-rose-500/50 bg-rose-500/15 text-rose-300",
  },
};

const CHECK_CODE_LABELS: Record<string, { label: string; cls: string }> = {
  THIN_SESSION_MARKET: {
    label: "Тонкий рынок",
    cls: "border-amber-500/45 bg-amber-500/15 text-amber-200",
  },
  OVERNIGHT_GAP_RISK: {
    label: "Овернайт-риск",
    cls: "border-amber-500/45 bg-amber-500/15 text-amber-200",
  },
  HIGH_FRICTION_RATIO: {
    label: "Высокое трение",
    cls: "border-amber-500/50 bg-amber-500/18 text-amber-200",
  },
  ANTITILT_COOLDOWN: {
    label: "Анти-тильт пауза",
    cls: "border-rose-500/50 bg-rose-500/18 text-rose-200",
  },
  MAX_TRADES_PER_DAY: {
    label: "Лимит сделок/день",
    cls: "border-rose-500/50 bg-rose-500/18 text-rose-200",
  },
  LOW_PERSONAL_EDGE: {
    label: "Низкий личный edge",
    cls: "border-rose-500/45 bg-rose-500/15 text-rose-200",
  },
  ACTIVE_NEWS_SHOCK: {
    label: "Новостной шок",
    cls: "border-amber-500/50 bg-amber-500/18 text-amber-200",
  },
};

const SHOCK_SENTIMENT_LABELS: Record<string, string> = {
  POSITIVE: "Позитив",
  NEGATIVE: "Негатив",
  NEUTRAL: "Нейтрал",
};

function formatMetaEngine(engine: string | null | undefined): string {
  if (!engine) {
    return "ML";
  }
  const lower = engine.toLowerCase();
  if (lower.includes("catboost")) {
    return "CatBoost";
  }
  if (lower.includes("hgb") || lower.includes("hist")) {
    return "HGB";
  }
  return engine;
}

function formatMetaProb(probPct: number): string {
  if (!Number.isFinite(probPct)) {
    return "—";
  }
  return `${new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 }).format(probPct)}%`;
}

function formatRatio(value: string | null | undefined): string {
  if (!value) {
    return "—";
  }
  const trimmed = value.trim();
  if (!trimmed) {
    return "—";
  }
  return `${formatPrice(trimmed, 2)}R`;
}

function CheckIcon({ severity }: { severity: RiskCheckSeverity }) {
  if (severity === "OK") {
    return <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />;
  }
  if (severity === "WARN") {
    return <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-400" />;
  }
  return <XCircle className="h-3.5 w-3.5 shrink-0 text-rose-400" />;
}

export function OrderDiffCard({
  diff,
  tradingHalted = false,
  busy = false,
  onShowOnChart,
  onApprove,
  onReject,
}: OrderDiffCardProps) {
  const isBuy = diff.side === "buy";
  const isShortEntry = !isBuy && Boolean(diff.is_short_entry);
  const orderType = diff.order_type ?? "MARKET";
  const isLimitOrder = orderType === "LIMIT";
  const statusMeta = STATUS_META[diff.status];
  const verdictMeta = VERDICT_META[diff.verdict];
  const isDraft = diff.status === "DRAFT";
  const isBlocked = diff.verdict === "BLOCK";
  const approveDisabled = isBlocked || tradingHalted || busy;

  const hasFriction =
    diff.round_trip_commission_rub !== undefined ||
    diff.estimated_spread_cost_rub !== undefined ||
    diff.total_friction_rub !== undefined;
  const frictionPctNum = toChartNumber(diff.friction_pct_of_target);
  const isHighFriction =
    diff.checks.some((c) => c.code === "HIGH_FRICTION_RATIO") ||
    (frictionPctNum !== undefined && frictionPctNum > 25);

  const newsShockCheck = diff.checks.find((c) => c.code === "ACTIVE_NEWS_SHOCK") ?? null;
  const newsShockDetails = newsShockCheck?.details ?? null;
  const resolvedNewsShock =
    diff.active_news_shock ??
    (newsShockCheck
      ? {
          id:
            typeof newsShockDetails?.news_id === "string"
              ? newsShockDetails.news_id
              : "check-active-news-shock",
          title:
            typeof newsShockDetails?.title === "string" && newsShockDetails.title.trim()
              ? newsShockDetails.title.trim()
              : newsShockCheck.message,
          sentiment:
            typeof newsShockDetails?.sentiment === "string"
              ? newsShockDetails.sentiment
              : "NEUTRAL",
          impact_score:
            typeof newsShockDetails?.impact_score === "number"
              ? newsShockDetails.impact_score
              : null,
          minutes_ago:
            typeof newsShockDetails?.minutes_ago === "number"
              ? newsShockDetails.minutes_ago
              : null,
        }
      : null);

  const approveTitle = tradingHalted
    ? "Kill Switch активен — исполнение заявок заблокировано."
    : isBlocked
      ? "Заявка заблокирована RiskEngine (BLOCK). Скорректируйте параметры."
      : busy
        ? "Выполняется отправка заявки…"
        : "Подтвердить и исполнить заявку в активном режиме брокера";

  const borderTone = isBlocked
    ? "border-rose-500/45"
    : diff.verdict === "WARN"
      ? "border-amber-500/35"
      : "border-[#1e2937]";

  return (
    <div
      className={`rounded-md border ${borderTone} bg-[#090c10] overflow-hidden text-[11px]`}
      data-testid={`order-diff-card-${diff.id}`}
      data-diff-status={diff.status}
    >
      {/* Header */}
      <div className="px-2.5 py-2 bg-[#141b24]/90 border-b border-[#1e2937] flex items-center justify-between gap-2 flex-wrap">
        <div className="flex items-center gap-1.5 min-w-0">
          <span
            className="text-[12px] font-semibold text-[#e6edf3] font-mono tracking-tight"
            title={diff.ticker_name}
          >
            {diff.ticker}
          </span>
          <span
            data-testid="order-side-badge"
            className={`px-1.5 py-0.5 rounded border text-[9px] font-semibold tracking-wide ${
              isBuy
                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                : "border-rose-500/40 bg-rose-500/15 text-rose-300"
            }`}
          >
            {isBuy ? "ПОКУПКА" : isShortEntry ? "ПРОДАЖА / ШОРТ" : "ПРОДАЖА"}
          </span>
          {isShortEntry && (
            <span
              data-testid="order-short-pill"
              className="px-1.5 py-0.5 rounded border border-purple-500/45 bg-purple-500/15 text-[9px] font-semibold font-mono tracking-wide text-purple-200 whitespace-nowrap"
            >
              FORTS/ШОРТ
            </span>
          )}
          <span
            data-testid="order-type-badge"
            className={`px-1.5 py-0.5 rounded border text-[9px] font-semibold font-mono tracking-wide whitespace-nowrap ${
              isLimitOrder
                ? "border-sky-500/45 bg-sky-500/15 text-sky-300"
                : "border-[#334155] bg-[#141b24] text-[#8b9bb0]"
            }`}
          >
            {isLimitOrder
              ? `LIMIT · ${formatPrice(diff.limit_price ?? diff.entry_price)} ₽`
              : "MARKET"}
          </span>
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          <span
            className={`px-1.5 py-0.5 rounded border text-[9px] font-semibold font-mono ${statusMeta.className}`}
          >
            {statusMeta.label}
          </span>
          <span
            className={`px-1.5 py-0.5 rounded border text-[9px] font-semibold font-mono flex items-center gap-1 ${verdictMeta.className}`}
          >
            {diff.verdict === "BLOCK" ? (
              <ShieldAlert className="h-2.5 w-2.5" />
            ) : (
              <ShieldCheck className="h-2.5 w-2.5" />
            )}
            {verdictMeta.label}
          </span>
        </div>
      </div>

      <div className="p-2.5 space-y-2.5">
        {resolvedNewsShock && (
          <div
            data-testid="active-news-shock-banner"
            role="note"
            className="rounded border border-amber-500/50 bg-amber-500/12 px-2 py-1.5 space-y-1 text-[10px] text-amber-100"
          >
            <div className="flex items-center justify-between gap-1.5 flex-wrap">
              <div className="flex items-center gap-1.5 font-semibold text-amber-200">
                <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-400" />
                <span>
                  Свежий новостной шок
                  {resolvedNewsShock.minutes_ago != null
                    ? ` · ${resolvedNewsShock.minutes_ago} мин назад`
                    : ""}
                </span>
              </div>
              <span className="px-1.5 py-px rounded border border-amber-400/45 bg-amber-500/20 text-[9px] font-num font-semibold text-amber-200 shrink-0">
                {SHOCK_SENTIMENT_LABELS[resolvedNewsShock.sentiment] ?? resolvedNewsShock.sentiment}
                {resolvedNewsShock.impact_score != null
                  ? ` · ${resolvedNewsShock.impact_score}/100`
                  : ""}
              </span>
            </div>
            {resolvedNewsShock.title && (
              <div className="text-[10.5px] font-medium text-amber-50 leading-snug break-words">
                «{resolvedNewsShock.title}»
              </div>
            )}
            <div className="text-[9.5px] text-amber-200/85 leading-snug">
              Повышенный риск проскальзывания и импульса против позиции
            </div>
          </div>
        )}

        {diff.reason && (
          <div className="text-[10px] text-[#8b9bb0] leading-snug">{diff.reason}</div>
        )}

        {/* Before -> After Table */}
        <div className="rounded border border-[#1e2937] bg-[#10151d] overflow-hidden">
          <div className="grid grid-cols-[1fr_auto_auto_auto] gap-x-2 px-2 py-1 border-b border-[#1e2937] bg-[#141b24]/60 text-[9px] uppercase tracking-wider text-[#5d6d82]">
            <span>Параметр</span>
            <span className="text-right">Было</span>
            <span className="w-3" />
            <span className="text-right">Станет</span>
          </div>
          <div className="divide-y divide-[#1e2937]/70 text-[10px]">
            <DiffRow
              label="Свободный кэш"
              before={formatRub(diff.before.cash_rub)}
              after={formatRub(diff.after.cash_rub)}
            />
            <DiffRow
              label="Позиция"
              before={`${diff.before.position_lots} лот.`}
              after={`${diff.after.position_lots} лот.`}
            />
            <DiffRow
              label="Доля тикера"
              before={formatPercent(diff.before.ticker_weight_pct)}
              after={formatPercent(diff.after.ticker_weight_pct)}
            />
            <DiffRow
              label="Доля сектора"
              before={formatPercent(diff.before.sector_weight_pct)}
              after={formatPercent(diff.after.sector_weight_pct)}
            />
          </div>
        </div>

        {/* Key Metrics */}
        <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-[10px] rounded border border-[#1e2937]/80 bg-[#10151d]/60 px-2 py-1.5">
          <MetricItem label="Лоты / акции" value={`${diff.lots} лот. / ${diff.quantity} шт.`} />
          <MetricItem label="Сумма" value={formatRub(diff.notional_rub)} />
          <MetricItem label="Комиссия" value={formatRub(diff.commission_rub)} />
          <MetricItem label="Вход" value={formatPrice(diff.entry_price)} />
          <MetricItem
            label="Стоп"
            value={
              diff.stop_loss
                ? `${formatPrice(diff.stop_loss)}${
                    diff.stop_distance_pct
                      ? ` (${formatPercent(diff.stop_distance_pct, true)})`
                      : ""
                  }`
                : "—"
            }
            valueClass={diff.stop_loss ? "text-rose-300" : undefined}
          />
          {diff.stop_noise_prob_pct != null && diff.stop_noise_prob_pct !== "" && (() => {
            const noiseNum = toChartNumber(diff.stop_noise_prob_pct);
            const isHighNoise = noiseNum !== undefined && noiseNum > 55;
            const noiseTitle = diff.safe_stop_price
              ? `Безопасный стоп: ${formatPrice(diff.safe_stop_price)}`
              : "Вероятность выбивания стопа рыночным шумом";
            return (
              <div className="col-span-2 flex items-center justify-end">
                <span
                  data-testid="diff-noise-badge"
                  title={noiseTitle}
                  className={`px-1.5 py-0.5 rounded border text-[9.5px] font-num font-medium inline-flex items-center gap-1 ${
                    isHighNoise
                      ? "border-amber-500/45 bg-amber-500/12 text-amber-300"
                      : "border-teal-500/35 bg-teal-500/10 text-teal-300"
                  }`}
                >
                  {isHighNoise && <AlertTriangle className="h-2.5 w-2.5 shrink-0" />}
                  Шум: {formatPercent(diff.stop_noise_prob_pct, false, 0)}
                </span>
              </div>
            );
          })()}
          <MetricItem
            label="Тейк"
            value={
              diff.take_profit
                ? `${formatPrice(diff.take_profit)}${
                    diff.take_distance_pct
                      ? ` (${formatPercent(diff.take_distance_pct, true)})`
                      : ""
                  }`
                : "—"
            }
            valueClass={diff.take_profit ? "text-emerald-300" : undefined}
          />
          <MetricItem
            label="Риск"
            value={
              diff.risk_rub
                ? `${formatRub(diff.risk_rub)}${
                    diff.risk_pct ? ` (${formatPercent(diff.risk_pct)})` : ""
                  }`
                : "—"
            }
          />
          <MetricItem label="R/R" value={formatRatio(diff.risk_reward_ratio)} />
        </div>

        {/* Round-Trip Friction Row */}
        {hasFriction && (
          <div
            data-testid="order-diff-friction"
            className={`rounded border px-2 py-1 text-[10px] leading-snug font-num ${
              isHighFriction
                ? "border-amber-500/45 bg-amber-500/12 text-amber-200"
                : "border-[#1e2937]/80 bg-[#10151d]/70 text-[#8b9bb0]"
            }`}
          >
            <span className="font-sans font-medium text-[#e6edf3]">Трение (круг): </span>
            <span>комиссия {formatRub(diff.round_trip_commission_rub)}</span>
            <span> + спред {formatRub(diff.estimated_spread_cost_rub)}</span>
            <span className={`font-semibold ${isHighFriction ? "text-amber-300" : "text-[#e6edf3]"}`}>
              {" "}= {formatRub(diff.total_friction_rub)}
            </span>
            {diff.friction_pct_of_target != null && diff.friction_pct_of_target !== "" && (
              <span className={isHighFriction ? "text-amber-300 font-medium" : "text-[#8b9bb0]"}>
                {" "}({formatPercent(diff.friction_pct_of_target, false, 1)} от цели)
              </span>
            )}
          </div>
        )}

        {/* Personal Meta-ML Score */}
        {diff.personal_meta && (() => {
          const pm = diff.personal_meta;
          const prob = pm.win_prob_pct;
          const isStrong = prob >= 58;
          const isWeak = prob < 42;
          const hasLowEdgeCheck = diff.checks.some((c) => c.code === "LOW_PERSONAL_EDGE");
          const toneBox = isStrong
            ? "border-emerald-500/35 bg-emerald-500/8"
            : isWeak
              ? "border-rose-500/40 bg-rose-500/10"
              : "border-amber-500/35 bg-amber-500/8";
          const toneScore = isStrong
            ? "text-emerald-300"
            : isWeak
              ? "text-rose-300"
              : "text-amber-300";
          const toneVerdict =
            pm.verdict === "STRONG"
              ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
              : pm.verdict === "WEAK"
                ? "border-rose-500/45 bg-rose-500/15 text-rose-300"
                : "border-amber-500/40 bg-amber-500/15 text-amber-300";
          const factors = pm.top_factors.slice(0, 3);
          return (
            <div
              data-testid="order-personal-meta"
              data-tone={isStrong ? "emerald" : isWeak ? "rose" : "amber"}
              className={`rounded border px-2 py-1.5 space-y-1.5 ${toneBox}`}
            >
              <div className="flex items-center justify-between gap-1.5 flex-wrap">
                <span className={`text-[10.5px] font-semibold font-num ${toneScore}`}>
                  Личный ML-скор: {formatMetaProb(prob)}
                </span>
                <div className="flex items-center gap-1 shrink-0">
                  <span className="px-1 py-px rounded border border-[#334155] bg-[#141b24] text-[#94a3b8] text-[8.5px] font-mono font-medium">
                    {formatMetaEngine(pm.engine)}
                  </span>
                  <span className={`px-1 py-px rounded border text-[8.5px] font-mono font-semibold ${toneVerdict}`}>
                    {pm.verdict}
                  </span>
                  {hasLowEdgeCheck && (
                    <span
                      data-testid="order-personal-meta-low-edge"
                      className="px-1 py-px rounded border border-rose-500/50 bg-rose-500/20 text-rose-200 text-[8.5px] font-mono font-semibold"
                    >
                      LOW_PERSONAL_EDGE
                    </span>
                  )}
                </div>
              </div>
              {factors.length > 0 && (
                <div className="flex flex-wrap gap-1">
                  {factors.map((factor, idx) => {
                    const isPos = factor.contribution_pp > 0;
                    const isNeg = factor.contribution_pp < 0;
                    const decimals = Number.isInteger(factor.contribution_pp) ? 0 : 1;
                    return (
                      <span
                        key={`${factor.key}-${idx}`}
                        data-testid="order-personal-meta-factor"
                        className={`px-1.5 py-0.5 rounded border text-[9px] font-num leading-tight ${
                          isPos
                            ? "border-emerald-500/35 bg-emerald-500/12 text-emerald-200"
                            : isNeg
                              ? "border-rose-500/35 bg-rose-500/12 text-rose-200"
                              : "border-[#334155] bg-[#141b24] text-[#8b9bb0]"
                        }`}
                      >
                        {formatPercent(factor.contribution_pp, true, decimals)} {factor.label}
                      </span>
                    );
                  })}
                </div>
              )}
            </div>
          );
        })()}

        {diff.pre_trade_checks && (
          <div
            data-testid="pre-trade-context"
            className="rounded border border-white/[0.07] bg-white/[0.025] px-2 py-1.5 space-y-0.5 text-[10px]"
          >
            <div className="font-semibold text-[#cbd5e1]">Пред-сделочный контекст</div>
            {diff.pre_trade_checks.spread && (
              <div data-testid="pre-trade-spread" className="flex justify-between gap-2">
                <span className="text-[#8b9bb0]">Спред</span>
                <span
                  className={`font-num tabular-nums ${
                    diff.pre_trade_checks.spread.status === "OK"
                      ? "text-[#e6edf3]"
                      : "text-amber-300 font-semibold"
                  }`}
                >
                  {diff.pre_trade_checks.spread.spread_bps ?? "—"} bps
                  {diff.pre_trade_checks.spread.spread_atr_pct
                    ? ` · ${diff.pre_trade_checks.spread.spread_atr_pct}% ATR`
                    : ""}
                </span>
              </div>
            )}
            {diff.pre_trade_checks.correlation && (
              <div data-testid="pre-trade-correlation" className="flex justify-between gap-2">
                <span className="text-[#8b9bb0]">Корреляция / макро</span>
                <span
                  className={`font-num tabular-nums ${
                    diff.pre_trade_checks.correlation.status === "OK"
                      ? "text-[#e6edf3]"
                      : "text-amber-300 font-semibold"
                  }`}
                >
                  {diff.pre_trade_checks.correlation.peers.length > 0
                    ? diff.pre_trade_checks.correlation.peers.map((p) => p.ticker).join(", ")
                    : "нет пересечений"}
                  {diff.pre_trade_checks.correlation.group
                    ? ` · ${diff.pre_trade_checks.correlation.group}`
                    : ""}
                </span>
              </div>
            )}
            {diff.pre_trade_checks.portfolio_heat && (
              <div data-testid="pre-trade-heat" className="flex justify-between gap-2">
                <span className="text-[#8b9bb0]">Portfolio heat</span>
                <span className="font-num tabular-nums text-[#e6edf3]">
                  {diff.pre_trade_checks.portfolio_heat.heat_pct}% (лимит{" "}
                  {diff.pre_trade_checks.portfolio_heat.max_pct}%)
                </span>
              </div>
            )}
            {diff.pre_trade_checks.news_shock && (
              <div data-testid="pre-trade-news" className="text-amber-300">
                Новостной шок: {diff.pre_trade_checks.news_shock.title}
              </div>
            )}
            {diff.pre_trade_checks.clearing?.in_window && (
              <div data-testid="pre-trade-clearing" className="text-amber-300">
                Клиринг FORTS: {diff.pre_trade_checks.clearing.window}
              </div>
            )}
          </div>
        )}

        {/* RiskEngine Checks */}
        {diff.checks.length > 0 && (
          <div className="space-y-1">
            {diff.checks.map((check, idx) => {
              const tone =
                check.severity === "OK"
                  ? "border-emerald-500/25 bg-emerald-500/8 text-emerald-200"
                  : check.severity === "WARN"
                    ? "border-amber-500/30 bg-amber-500/10 text-amber-200"
                    : "border-rose-500/35 bg-rose-500/12 text-rose-200";
              const codeMeta = CHECK_CODE_LABELS[check.code];
              return (
                <div
                  key={`${check.code}-${idx}`}
                  className={`flex items-start gap-1.5 px-2 py-1 rounded border text-[10px] leading-snug ${tone}`}
                >
                  <CheckIcon severity={check.severity} />
                  <div className="min-w-0 flex flex-wrap items-center gap-1">
                    {codeMeta && (
                      <span
                        data-testid={`risk-check-badge-${check.code}`}
                        className={`px-1 py-px rounded border text-[9px] font-semibold leading-tight shrink-0 ${codeMeta.cls}`}
                      >
                        {codeMeta.label}
                      </span>
                    )}
                    <span>{check.message}</span>
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {/* Execution Summary */}
        {diff.status === "APPROVED_EXECUTED" && diff.execution && (
          <div className="rounded border border-emerald-500/35 bg-emerald-500/10 px-2 py-1.5 text-[10px] text-emerald-200 space-y-0.5">
            <div className="flex items-center justify-between gap-2 font-semibold">
              <span>Исполнено</span>
              <span className="font-num text-[#e6edf3]">
                {formatTimeShort(diff.execution.executed_at)}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-emerald-300/80">Цена / комиссия</span>
              <span className="font-num">
                {formatPrice(diff.execution.price)} · {formatRub(diff.execution.commission_rub)}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-emerald-300/80">Order ID</span>
              <span className="font-mono text-[9px] truncate max-w-[165px]" title={diff.execution.order_id}>
                {diff.execution.order_id}
              </span>
            </div>
          </div>
        )}

        {/* Draft Actions */}
        {isDraft && (
          <div className="space-y-1.5 pt-0.5">
            {onShowOnChart && (
              <button
                type="button"
                onClick={() => onShowOnChart(diff)}
                data-testid="diff-show-chart-btn"
                className="w-full h-7 px-2 rounded border border-[#1e2937] bg-[#141b24] hover:border-teal-500/50 hover:text-teal-200 text-[#e6edf3] text-[11px] font-medium flex items-center justify-center gap-1.5 transition-colors cursor-pointer"
              >
                <LineChart className="h-3.5 w-3.5 text-teal-400" />
                Показать на графике
              </button>
            )}
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                disabled={approveDisabled}
                title={approveTitle}
                onClick={() => {
                  if (!approveDisabled) {
                    void onApprove?.(diff.id);
                  }
                }}
                data-testid="diff-approve-btn"
                className={`flex-1 h-7 px-2 rounded border text-[11px] font-semibold flex items-center justify-center gap-1.5 transition-colors ${
                  approveDisabled
                    ? "border-[#1e2937] bg-[#141b24] text-[#5d6d82] cursor-not-allowed"
                    : isBuy
                      ? "border-emerald-500/60 bg-emerald-600/85 hover:bg-emerald-500 text-white cursor-pointer"
                      : "border-rose-500/60 bg-rose-600/85 hover:bg-rose-500 text-white cursor-pointer"
                }`}
              >
                {busy && <Loader2 className="h-3 w-3 animate-spin" />}
                <span>Подтвердить и исполнить</span>
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => void onReject?.(diff.id)}
                data-testid="diff-reject-btn"
                className="h-7 px-2.5 rounded border border-[#1e2937] bg-[#10151d] hover:border-rose-500/40 hover:text-rose-300 text-[#8b9bb0] text-[11px] font-medium flex items-center gap-1 transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
              >
                <X className="h-3 w-3" />
                <span>Отклонить</span>
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

function DiffRow({
  label,
  before,
  after,
}: {
  label: string;
  before: string;
  after: string;
}) {
  return (
    <div className="grid grid-cols-[1fr_auto_auto_auto] gap-x-2 items-center px-2 py-1">
      <span className="text-[#8b9bb0] truncate">{label}</span>
      <span className="font-num text-[#8b9bb0] text-right">{before}</span>
      <ArrowRight className="h-2.5 w-2.5 text-[#5d6d82]" />
      <span className="font-num text-[#e6edf3] font-medium text-right">{after}</span>
    </div>
  );
}

function MetricItem({
  label,
  value,
  valueClass = "text-[#e6edf3]",
}: {
  label: string;
  value: string;
  valueClass?: string;
}) {
  return (
    <div className="flex items-center justify-between gap-1.5 min-w-0">
      <span className="text-[#5d6d82] shrink-0">{label}</span>
      <span className={`font-num truncate text-right ${valueClass}`}>{value}</span>
    </div>
  );
}
