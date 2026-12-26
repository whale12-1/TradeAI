import { useMemo, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  ChevronDown,
  ChevronRight,
  LineChart,
  Loader2,
  X,
} from "lucide-react";
import { formatPercent, formatPrice, formatRub, formatTimeShort, toChartNumber } from "../lib/format";
import type { OrderDiffStatus, OrderDiffView, RiskCheckSeverity } from "../types/api";
import { PreTradeCoachBanner } from "./ai/PreTradeCoachBanner";

export interface OrderDiffCardProps {
  diff: OrderDiffView;
  tradingHalted?: boolean;
  busy?: boolean;
  onShowOnChart?: (diff: OrderDiffView) => void;
  onApprove?: (diffId: string) => Promise<void> | void;
  onReject?: (diffId: string) => Promise<void> | void;
}

const STATUS_META: Record<OrderDiffStatus, { label: string; className: string }> = {
  DRAFT: {
    label: "DRAFT",
    className: "bg-white/[0.06] text-[var(--text-secondary)]",
  },
  EXECUTING: {
    label: "ИСПОЛНЯЕТСЯ",
    className: "bg-[var(--color-accent-tint)] text-[#93C5FD]",
  },
  APPROVED_EXECUTED: {
    label: "ИСПОЛНЕНА",
    className: "bg-[var(--color-up-tint)] text-[#22C55E]",
  },
  REJECTED: {
    label: "ОТКЛОНЕНА",
    className: "bg-white/[0.04] text-[var(--text-muted)]",
  },
  EXPIRED: {
    label: "ИСТЁК",
    className: "bg-[var(--color-warn-tint)] text-[#F59E0B]",
  },
};

const VERDICT_META: Record<
  RiskCheckSeverity,
  { label: string; className: string; dotClass: string }
> = {
  OK: {
    label: "OK",
    className: "bg-[var(--color-up-tint)] text-[#22C55E]",
    dotClass: "bg-[#22C55E]",
  },
  WARN: {
    label: "WARN",
    className: "bg-[var(--color-warn-tint)] text-[#F59E0B]",
    dotClass: "bg-[#F59E0B]",
  },
  BLOCK: {
    label: "BLOCK",
    className: "bg-[var(--color-down-tint)] text-[#EF4444]",
    dotClass: "bg-[#EF4444]",
  },
};

const CHECK_CODE_LABELS: Record<string, { label: string; textCls: string }> = {
  THIN_SESSION_MARKET: { label: "Тонкий рынок", textCls: "text-[#F59E0B]" },
  OVERNIGHT_GAP_RISK: { label: "Овернайт-риск", textCls: "text-[#F59E0B]" },
  HIGH_FRICTION_RATIO: { label: "Высокое трение", textCls: "text-[#F59E0B]" },
  ANTITILT_COOLDOWN: { label: "Анти-тильт пауза", textCls: "text-[#EF4444]" },
  MAX_TRADES_PER_DAY: { label: "Лимит сделок/день", textCls: "text-[#EF4444]" },
  LOW_PERSONAL_EDGE: { label: "Низкий личный edge", textCls: "text-[#EF4444]" },
  ACTIVE_NEWS_SHOCK: { label: "Новостной шок", textCls: "text-[#F59E0B]" },
  PRICE_LIMIT_BREACH: { label: "Цена вне планок MOEX", textCls: "text-[#EF4444]" },
  DISCRETE_AUCTION: { label: "Дискретный аукцион", textCls: "text-[#F59E0B]" },
  UNSUPPORTED_TIF: { label: "TIF не поддерживается", textCls: "text-[#EF4444]" },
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

function severityDotClass(severity: RiskCheckSeverity): string {
  if (severity === "OK") return "bg-[#22C55E]";
  if (severity === "WARN") return "bg-[#F59E0B]";
  return "bg-[#EF4444]";
}

export function OrderDiffCard({
  diff,
  tradingHalted = false,
  busy = false,
  onShowOnChart,
  onApprove,
  onReject,
}: OrderDiffCardProps) {
  const [expandedChecks, setExpandedChecks] = useState<Record<number, boolean>>({});
  const isBuy = diff.side === "buy";
  const isShortEntry = !isBuy && Boolean(diff.is_short_entry);
  const orderType = diff.order_type ?? "MARKET";
  const isLimitOrder = orderType === "LIMIT";
  const statusMeta = STATUS_META[diff.status];
  const verdictMeta = VERDICT_META[diff.verdict];
  const coachRequest = useMemo(
    () =>
      diff.status === "DRAFT"
        ? {
            ticker: diff.ticker,
            side: diff.side,
            quantity: String(diff.quantity),
            entry_price: diff.entry_price,
            stop_price: diff.stop_loss,
            take_profit: diff.take_profit,
            workspace: "trading" as const,
          }
        : null,
    [
      diff.status,
      diff.ticker,
      diff.side,
      diff.quantity,
      diff.entry_price,
      diff.stop_loss,
      diff.take_profit,
    ],
  );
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

  return (
    <div
      className="rounded-lg bg-[#111113] border border-white/[0.07] overflow-hidden text-[11px]"
      data-testid={`order-diff-card-${diff.id}`}
      data-diff-status={diff.status}
    >
      {/* Compact Header: Ticker, Side, Type + Verdict Summary */}
      <div className="px-2.5 py-2 border-b border-white/[0.07] flex items-center justify-between gap-2 flex-wrap">
        <div className="flex items-center gap-1.5 min-w-0">
          <span
            className="text-[12px] font-semibold text-[var(--text-primary)] tracking-tight"
            title={diff.ticker_name}
          >
            {diff.ticker}
          </span>
          <span
            data-testid="order-side-badge"
            className={`px-1.5 py-0.5 rounded text-[9.5px] font-semibold ${
              isBuy
                ? "bg-[var(--color-up-tint)] text-[#22C55E]"
                : "bg-[var(--color-down-tint)] text-[#EF4444]"
            }`}
          >
            {isBuy ? "ПОКУПКА" : isShortEntry ? "ПРОДАЖА / ШОРТ" : "ПРОДАЖА"}
          </span>
          {isShortEntry && (
            <span
              data-testid="order-short-pill"
              className="px-1.5 py-0.5 rounded bg-white/[0.06] text-[9.5px] font-medium text-[var(--text-secondary)] whitespace-nowrap"
            >
              FORTS/ШОРТ
            </span>
          )}
          <span
            data-testid="order-type-badge"
            className="px-1.5 py-0.5 rounded bg-white/[0.05] text-[9.5px] font-num text-[var(--text-secondary)] whitespace-nowrap"
          >
            {isLimitOrder
              ? `LIMIT · ${formatPrice(diff.limit_price ?? diff.entry_price)} ₽`
              : "MARKET"}
          </span>
          <span
            data-testid="order-tif-badge"
            className="px-1.5 py-0.5 rounded bg-white/[0.05] text-[9.5px] font-num text-[var(--text-secondary)] whitespace-nowrap"
          >
            TIF {diff.time_in_force ?? "DAY"}
          </span>
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          <span className={`px-1.5 py-0.5 rounded text-[9.5px] font-medium ${statusMeta.className}`}>
            {statusMeta.label}
          </span>
          <span
            className={`px-1.5 py-0.5 rounded text-[9.5px] font-semibold inline-flex items-center gap-1 ${verdictMeta.className}`}
          >
            <span className={`h-1.5 w-1.5 rounded-full ${verdictMeta.dotClass}`} />
            {verdictMeta.label}
          </span>
        </div>
      </div>

      <div className="p-2.5 space-y-2">
        {coachRequest && <PreTradeCoachBanner request={coachRequest} />}
        {/* Fresh News Shock Notice (muted inline strip) */}
        {resolvedNewsShock && (
          <div
            data-testid="active-news-shock-banner"
            role="note"
            className="rounded-md bg-[var(--color-warn-tint)] px-2 py-1.5 space-y-0.5 text-[10px] text-[#FCD34D]"
          >
            <div className="flex items-center justify-between gap-1.5 flex-wrap">
              <div className="flex items-center gap-1 font-semibold text-[#F59E0B]">
                <AlertTriangle className="h-3 w-3 shrink-0" strokeWidth={1.5} />
                <span>
                  Свежий новостной шок
                  {resolvedNewsShock.minutes_ago != null
                    ? ` · ${resolvedNewsShock.minutes_ago} мин назад`
                    : ""}
                </span>
              </div>
              <span className="text-[9.5px] font-num font-medium shrink-0">
                {SHOCK_SENTIMENT_LABELS[resolvedNewsShock.sentiment] ?? resolvedNewsShock.sentiment}
                {resolvedNewsShock.impact_score != null
                  ? ` · ${resolvedNewsShock.impact_score}/100`
                  : ""}
              </span>
            </div>
            {resolvedNewsShock.title && (
              <div className="text-[10.5px] text-[var(--text-primary)] leading-snug break-words">
                «{resolvedNewsShock.title}»
              </div>
            )}
            <div className="text-[9.5px] text-[#FCD34D]/80 leading-snug">
              Повышенный риск проскальзывания и импульса против позиции
            </div>
          </div>
        )}

        {diff.reason && (
          <div className="text-[10.5px] text-[var(--text-secondary)] leading-snug">{diff.reason}</div>
        )}

        {/* Order Parameters (2 columns, tabular-nums) */}
        <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-[10.5px]">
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
            valueClass={diff.stop_loss ? "text-[#EF4444]" : undefined}
          />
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
            valueClass={diff.take_profit ? "text-[#22C55E]" : undefined}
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
                  data-high-noise={isHighNoise ? "true" : "false"}
                  title={noiseTitle}
                  className={`text-[10px] font-num font-medium inline-flex items-center gap-1 ${
                    isHighNoise ? "text-[#F59E0B]" : "text-[var(--text-secondary)]"
                  }`}
                >
                  <span
                    className={`h-1.5 w-1.5 rounded-full ${isHighNoise ? "bg-[#F59E0B]" : "bg-[#71717A]"}`}
                  />
                  Шум: {formatPercent(diff.stop_noise_prob_pct, false, 0)}
                </span>
              </div>
            );
          })()}
        </div>

        {/* Before -> After Hairline Table */}
        <div className="pt-2 border-t border-white/[0.07] space-y-0.5 text-[10px]">
          <div className="grid grid-cols-[1fr_auto_auto_auto] gap-x-2 pb-0.5 text-[9.5px] uppercase tracking-wider text-[var(--text-muted)]">
            <span>Параметр</span>
            <span className="text-right">Было</span>
            <span className="w-3" />
            <span className="text-right">Станет</span>
          </div>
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

        {/* Friction Row */}
        {hasFriction && (
          <div
            data-testid="order-diff-friction"
            data-high-friction={isHighFriction ? "true" : "false"}
            className="pt-2 border-t border-white/[0.07] text-[10px] leading-snug font-num text-[var(--text-secondary)]"
          >
            <span className="font-sans font-medium text-[var(--text-primary)]">Трение (круг): </span>
            <span>комиссия {formatRub(diff.round_trip_commission_rub)}</span>
            <span> + спред {formatRub(diff.estimated_spread_cost_rub)}</span>
            <span className={`font-semibold ${isHighFriction ? "text-[#F59E0B]" : "text-[var(--text-primary)]"}`}>
              {" "}= {formatRub(diff.total_friction_rub)}
            </span>
            {diff.friction_pct_of_target != null && diff.friction_pct_of_target !== "" && (
              <span className={isHighFriction ? "text-[#F59E0B] font-medium" : "text-[var(--text-muted)]"}>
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
          const toneScore = isStrong
            ? "text-[#22C55E]"
            : isWeak
              ? "text-[#EF4444]"
              : "text-[#F59E0B]";
          const factors = pm.top_factors.slice(0, 3);
          return (
            <div
              data-testid="order-personal-meta"
              data-tone={isStrong ? "emerald" : isWeak ? "rose" : "amber"}
              className="pt-2 border-t border-white/[0.07] space-y-1"
            >
              <div className="flex items-center justify-between gap-1.5 flex-wrap">
                <span className={`text-[10.5px] font-semibold font-num ${toneScore}`}>
                  Личный ML-скор: {formatMetaProb(prob)}
                </span>
                <div className="flex items-center gap-1.5 shrink-0 text-[9.5px]">
                  <span className="text-[var(--text-muted)]">{formatMetaEngine(pm.engine)}</span>
                  <span className={`font-semibold ${toneScore}`}>{pm.verdict}</span>
                  {hasLowEdgeCheck && (
                    <span
                      data-testid="order-personal-meta-low-edge"
                      className="px-1 py-px rounded bg-[var(--color-down-tint)] text-[#EF4444] text-[9px] font-semibold"
                    >
                      LOW_PERSONAL_EDGE
                    </span>
                  )}
                </div>
              </div>
              {factors.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {factors.map((factor, idx) => {
                    const isPos = factor.contribution_pp > 0;
                    const isNeg = factor.contribution_pp < 0;
                    const decimals = Number.isInteger(factor.contribution_pp) ? 0 : 1;
                    return (
                      <span
                        key={`${factor.key}-${idx}`}
                        data-testid="order-personal-meta-factor"
                        className={`text-[9.5px] font-num leading-tight ${
                          isPos
                            ? "text-[#22C55E]"
                            : isNeg
                              ? "text-[#EF4444]"
                              : "text-[var(--text-secondary)]"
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

        {/* Pre-Trade Context (flat rows inside the same card) */}
        {diff.pre_trade_checks && (
          <div
            data-testid="pre-trade-context"
            className="pt-2 border-t border-white/[0.07] space-y-0.5 text-[10px]"
          >
            <div className="text-[9.5px] uppercase tracking-wider text-[var(--text-muted)] mb-1">
              Пред-сделочный контекст
            </div>
            {diff.pre_trade_checks.spread && (
              <div data-testid="pre-trade-spread" className="flex justify-between gap-2">
                <span className="text-[var(--text-secondary)]">Спред</span>
                <span
                  className={`font-num tabular-nums ${
                    diff.pre_trade_checks.spread.status === "OK"
                      ? "text-[var(--text-primary)]"
                      : "text-[#F59E0B] font-semibold"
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
                <span className="text-[var(--text-secondary)]">Корреляция / макро</span>
                <span
                  className={`font-num tabular-nums ${
                    diff.pre_trade_checks.correlation.status === "OK"
                      ? "text-[var(--text-primary)]"
                      : "text-[#F59E0B] font-semibold"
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
                <span className="text-[var(--text-secondary)]">Portfolio heat</span>
                <span className="font-num tabular-nums text-[var(--text-primary)]">
                  {diff.pre_trade_checks.portfolio_heat.heat_pct}% (лимит{" "}
                  {diff.pre_trade_checks.portfolio_heat.max_pct}%)
                </span>
              </div>
            )}
            {diff.pre_trade_checks.news_shock && (
              <div data-testid="pre-trade-news" className="text-[#F59E0B]">
                Новостной шок: {diff.pre_trade_checks.news_shock.title}
              </div>
            )}
            {diff.pre_trade_checks.clearing?.in_window && (
              <div data-testid="pre-trade-clearing" className="text-[#F59E0B]">
                Клиринг FORTS: {diff.pre_trade_checks.clearing.window}
              </div>
            )}
          </div>
        )}

        {/* Unified Compact RiskEngine Checks List (dot indicators, zero individual boxes) */}
        {diff.checks.length > 0 && (
          <div
            data-testid="order-diff-checks-list"
            className="pt-2 border-t border-white/[0.07] space-y-1"
          >
            {diff.checks.map((check, idx) => {
              const codeMeta = CHECK_CODE_LABELS[check.code];
              const isLong = check.message.length > 72;
              const isExpanded = Boolean(expandedChecks[idx]);
              return (
                <div
                  key={`${check.code}-${idx}`}
                  data-testid="order-diff-check-row"
                  className="flex items-start gap-2 text-[10.5px] leading-snug text-[var(--text-secondary)]"
                >
                  <span
                    className={`mt-1.5 h-1.5 w-1.5 rounded-full shrink-0 ${severityDotClass(check.severity)}`}
                    aria-hidden="true"
                  />
                  <div className="min-w-0 flex-1 flex items-start gap-1">
                    <div className={`min-w-0 flex-1 ${isLong && !isExpanded ? "truncate" : "break-words"}`}>
                      {codeMeta && (
                        <span
                          data-testid={`risk-check-badge-${check.code}`}
                          className={`font-semibold mr-1.5 ${codeMeta.textCls}`}
                        >
                          {codeMeta.label}
                        </span>
                      )}
                      <span className={check.severity === "BLOCK" ? "text-[#FCA5A5]" : undefined}>
                        {check.message}
                      </span>
                    </div>
                    {isLong && (
                      <button
                        type="button"
                        onClick={() =>
                          setExpandedChecks((prev) => ({ ...prev, [idx]: !prev[idx] }))
                        }
                        aria-label={isExpanded ? "Свернуть детали проверки" : "Развернуть детали проверки"}
                        className="mt-0.5 h-3.5 w-3.5 shrink-0 flex items-center justify-center text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
                      >
                        {isExpanded ? (
                          <ChevronDown className="h-3 w-3" strokeWidth={1.5} />
                        ) : (
                          <ChevronRight className="h-3 w-3" strokeWidth={1.5} />
                        )}
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {/* Execution Summary */}
        {diff.status === "APPROVED_EXECUTED" && diff.execution && (
          <div className="pt-2 border-t border-white/[0.07] text-[10px] text-[#22C55E] space-y-0.5">
            <div className="flex items-center justify-between gap-2 font-semibold">
              <span>Исполнено</span>
              <span className="font-num text-[var(--text-primary)]">
                {formatTimeShort(diff.execution.executed_at)}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-[var(--text-secondary)]">Цена / комиссия</span>
              <span className="font-num text-[var(--text-primary)]">
                {formatPrice(diff.execution.price)} · {formatRub(diff.execution.commission_rub)}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-[var(--text-secondary)]">Order ID</span>
              <span
                className="font-mono text-[9.5px] text-[var(--text-muted)] truncate max-w-[165px]"
                title={diff.execution.order_id}
              >
                {diff.execution.order_id}
              </span>
            </div>
          </div>
        )}

        {/* Draft Actions */}
        {isDraft && (
          <div className="pt-2 border-t border-white/[0.07] space-y-1.5">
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
                className={`flex-1 h-7 px-2.5 rounded-md text-[11px] font-semibold inline-flex items-center justify-center gap-1.5 transition-colors ${
                  approveDisabled
                    ? "bg-white/[0.05] text-[var(--text-muted)] cursor-not-allowed"
                    : isBuy
                      ? "bg-[#22C55E] hover:bg-[#16A34A] text-[#09090B] cursor-pointer"
                      : "bg-[#EF4444] hover:bg-[#DC2626] text-white cursor-pointer"
                }`}
              >
                {busy && <Loader2 className="h-3 w-3 animate-spin" strokeWidth={1.5} />}
                <span>Подтвердить</span>
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => void onReject?.(diff.id)}
                data-testid="diff-reject-btn"
                className="h-7 px-2.5 rounded-md bg-[var(--bg-elevated)] hover:bg-[var(--bg-hover)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] text-[11px] font-medium inline-flex items-center gap-1 transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
              >
                <X className="h-3 w-3" strokeWidth={1.5} />
                <span>Отклонить</span>
              </button>
            </div>
            {onShowOnChart && (
              <button
                type="button"
                onClick={() => onShowOnChart(diff)}
                data-testid="diff-show-chart-btn"
                className="w-full h-6 px-2 rounded-md border border-transparent hover:bg-white/[0.06] text-[var(--text-secondary)] hover:text-[var(--text-primary)] text-[10.5px] font-medium inline-flex items-center justify-center gap-1.5 transition-colors cursor-pointer"
              >
                <LineChart className="h-3.5 w-3.5" strokeWidth={1.5} />
                <span>Показать на графике</span>
              </button>
            )}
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
    <div className="grid grid-cols-[1fr_auto_auto_auto] gap-x-2 items-center py-0.5">
      <span className="text-[var(--text-secondary)] truncate">{label}</span>
      <span className="font-num text-[var(--text-muted)] text-right">{before}</span>
      <ArrowRight className="h-2.5 w-2.5 text-[var(--text-muted)]" strokeWidth={1.5} />
      <span className="font-num text-[var(--text-primary)] font-medium text-right">{after}</span>
    </div>
  );
}

function MetricItem({
  label,
  value,
  valueClass = "text-[var(--text-primary)]",
}: {
  label: string;
  value: string;
  valueClass?: string;
}) {
  return (
    <div className="flex items-center justify-between gap-1.5 min-w-0">
      <span className="text-[var(--text-muted)] shrink-0">{label}</span>
      <span className={`font-num truncate text-right ${valueClass}`}>{value}</span>
    </div>
  );
}
