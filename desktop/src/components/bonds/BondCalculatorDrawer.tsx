import { type JSX } from "react";
import { Calculator, Landmark, Sparkles } from "lucide-react";
import { formatDateShort, formatPercent, formatRub, formatSignedRub } from "../../lib/format";
import type { BondPurchaseCalc, BondSnapshot, CreditTier } from "../../types/api";
import { Badge, Button, Input, type BadgeVariant } from "../ui";

export interface BondCalculatorDrawerProps {
  bond: BondSnapshot | null;
  lotsInput: string;
  pricePctInput: string;
  commissionInput: string;
  calcResult: BondPurchaseCalc | null;
  calcLoading: boolean;
  calcError: string | null;
  onChangeLots: (val: string) => void;
  onChangePricePct: (val: string) => void;
  onChangeCommission: (val: string) => void;
  onRecalculate: () => void;
  onAskCopilot: (prompt: string) => void;
}

function tierVariant(tier: CreditTier): BadgeVariant {
  if (tier === "AAA") return "positive";
  if (tier === "AA") return "neutral";
  if (tier === "A") return "accent";
  return "warning";
}

function formatSpreadRu(bps: number | null | undefined): string {
  if (bps === null || bps === undefined || !Number.isFinite(bps)) return "—";
  if (bps > 0) return `+${bps}\u00A0б.п.`;
  if (bps < 0) return `−${Math.abs(bps)}\u00A0б.п.`;
  return "0\u00A0б.п.";
}

export function BondCalculatorDrawer({
  bond,
  lotsInput,
  pricePctInput,
  commissionInput,
  calcResult,
  calcLoading,
  calcError,
  onChangeLots,
  onChangePricePct,
  onChangeCommission,
  onRecalculate,
  onAskCopilot,
}: BondCalculatorDrawerProps): JSX.Element {
  return (
    <aside
      data-testid="bond-calculator-panel"
      className="w-[290px] xl:w-[320px] shrink-0 bg-[#111113] flex flex-col min-h-0 overflow-hidden"
    >
      <div className="h-10 shrink-0 px-3 border-b border-white/[0.07] flex items-center gap-2">
        <Calculator className="h-3.5 w-3.5 text-[#A1A1AA] shrink-0" strokeWidth={1.5} />
        <span className="text-[12px] font-semibold text-[#FAFAFA] truncate">
          Калькулятор облигации
        </span>
      </div>

      <div className="flex-1 min-h-0 overflow-y-auto p-3 flex flex-col gap-3">
        {!bond ? (
          <div className="py-8 text-center text-[11.5px] text-[#71717A] flex flex-col items-center gap-2">
            <Landmark className="h-6 w-6 text-[#71717A]" strokeWidth={1.5} />
            <span>Выберите выпуск в таблице или на G-Curve</span>
          </div>
        ) : (
          <>
            <div className="rounded-lg bg-[#18181B] border border-white/[0.07] p-3 space-y-1.5">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="text-[12.5px] font-semibold text-[#FAFAFA] truncate">
                    {bond.short_name}
                  </div>
                  <div className="text-[10px] font-mono text-[#71717A] truncate">
                    {bond.secid} · {bond.isin}
                  </div>
                </div>
                <Badge variant={tierVariant(bond.credit_tier)}>{bond.credit_tier}</Badge>
              </div>
              <div className="grid grid-cols-2 gap-x-2 gap-y-1 pt-1.5 border-t border-white/[0.07] text-[10.5px]">
                <span className="text-[#71717A]">Номинал:</span>
                <span className="text-right font-num text-[#FAFAFA]">
                  {formatRub(bond.face_value_rub, 0)}
                </span>
                <span className="text-[#71717A]">Погашение:</span>
                <span className="text-right font-num text-[#A1A1AA]">
                  {formatDateShort(bond.maturity_date)}
                </span>
                <span className="text-[#71717A]">G-spread:</span>
                <span
                  className={`text-right font-num font-medium ${
                    (calcResult?.g_spread_bps ?? bond.g_spread_bps ?? 0) >= 0
                      ? "text-[#22C55E]"
                      : "text-[#EF4444]"
                  }`}
                >
                  {formatSpreadRu(calcResult?.g_spread_bps ?? bond.g_spread_bps)}
                </span>
              </div>
            </div>

            {/* Interactive inputs: Цена %, Лоты, Комиссия % */}
            <div className="grid grid-cols-3 gap-1.5">
              <label className="flex flex-col gap-1 text-[10px] text-[#A1A1AA]">
                <span>Цена %</span>
                <Input
                  type="text"
                  uiSize="sm"
                  inputMode="decimal"
                  value={pricePctInput}
                  onChange={(e) => onChangePricePct(e.target.value)}
                  data-testid="bond-calc-price-input"
                  className="text-right font-num"
                />
              </label>
              <label className="flex flex-col gap-1 text-[10px] text-[#A1A1AA]">
                <span>Лоты</span>
                <Input
                  type="text"
                  uiSize="sm"
                  inputMode="numeric"
                  value={lotsInput}
                  onChange={(e) => onChangeLots(e.target.value)}
                  data-testid="bond-calc-lots-input"
                  className="text-right font-num"
                />
              </label>
              <label className="flex flex-col gap-1 text-[10px] text-[#A1A1AA]">
                <span>Комис. %</span>
                <Input
                  type="text"
                  uiSize="sm"
                  inputMode="decimal"
                  value={commissionInput}
                  onChange={(e) => onChangeCommission(e.target.value)}
                  data-testid="bond-calc-comm-input"
                  className="text-right font-num"
                />
              </label>
            </div>

            <Button
              variant="secondary"
              size="sm"
              disabled={calcLoading}
              onClick={onRecalculate}
              data-testid="bond-calc-submit-btn"
              className="w-full"
            >
              {calcLoading ? "Расчёт…" : "Пересчитать"}
            </Button>

            {calcError && (
              <div className="px-2.5 py-1.5 rounded-md border border-red-500/25 bg-red-500/10 text-[10.5px] text-red-300">
                {calcError}
              </div>
            )}

            {calcResult && (
              <div data-testid="bond-calc-result" className="space-y-2.5">
                <div className="rounded-lg border border-white/[0.08] bg-[#18181B] px-3 py-2 flex items-center justify-between gap-2">
                  <div>
                    <div className="text-[9.5px] uppercase tracking-wider text-[#71717A]">
                      Итого (грязная + комис.)
                    </div>
                    <div
                      data-testid="bond-calc-total-debit"
                      className="text-[16px] font-semibold font-num text-[#FAFAFA]"
                    >
                      {formatRub(calcResult.total_debit_rub, 2)}
                    </div>
                  </div>
                  <div className="text-right">
                    <div className="text-[9.5px] uppercase tracking-wider text-[#71717A]">YTM</div>
                    <div
                      data-testid="bond-calc-ytm"
                      className="text-[16px] font-semibold font-num text-[#22C55E]"
                    >
                      {formatPercent(calcResult.ytm_pct, false, 2)}
                    </div>
                  </div>
                </div>

                <div className="rounded-lg bg-[#18181B]/60 border border-white/[0.07] p-2.5 space-y-1 text-[10.5px]">
                  <div className="flex justify-between">
                    <span className="text-[#71717A]">Чистая сумма</span>
                    <span className="font-num text-[#FAFAFA]">
                      {formatRub(calcResult.clean_cost_rub, 2)}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-[#71717A]">НКД</span>
                    <span className="font-num text-[#A1A1AA]">
                      {formatRub(calcResult.accrued_interest_total_rub, 2)}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-[#71717A]">Тек. доходность</span>
                    <span className="font-num text-[#A1A1AA]">
                      {formatPercent(calcResult.current_yield_pct, false, 2)}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-[#71717A]">Мод. дюрация</span>
                    <span className="font-num text-[#FAFAFA]">
                      {calcResult.modified_duration_years
                        ? `${calcResult.modified_duration_years.replace(".", ",")}\u00A0л.`
                        : "—"}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-[#71717A]">Выпуклость</span>
                    <span className="font-num text-[#A1A1AA]">
                      {calcResult.convexity ? calcResult.convexity.replace(".", ",") : "—"}
                    </span>
                  </div>
                  <div className="flex justify-between border-t border-white/[0.07] pt-1">
                    <span className="text-[#71717A]">НДФЛ 13%</span>
                    <span className="font-num text-[#EF4444]">
                      {formatRub(calcResult.tax_13_rub, 2)}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-[#71717A]">Чистый купон / год</span>
                    <span className="font-num text-[#22C55E]">
                      {formatRub(calcResult.net_annual_coupon_rub, 2)}
                    </span>
                  </div>
                </div>

                {/* CBR Key-Rate Sensitivity Shocks */}
                {calcResult.rate_shocks && calcResult.rate_shocks.length > 0 && (
                  <div
                    data-testid="bond-rate-shocks"
                    className="rounded-lg bg-[#18181B]/60 border border-white/[0.07] p-2.5"
                  >
                    <div className="text-[10px] font-semibold text-[#A1A1AA] mb-1.5">
                      Шок ключевой ставки ЦБ
                    </div>
                    <div className="space-y-1 text-[10.5px] font-num">
                      {calcResult.rate_shocks.map((shock) => {
                        const pos = !shock.pnl_rub.startsWith("-");
                        return (
                          <div key={shock.shift_bps} className="flex items-center justify-between">
                            <span className="text-[#A1A1AA] w-12">{shock.shift_label}</span>
                            <span className="text-[#71717A]">
                              {formatPercent(shock.new_price_pct, false, 2)}
                            </span>
                            <span className={pos ? "text-[#22C55E]" : "text-[#EF4444]"}>
                              {formatSignedRub(shock.pnl_rub)}
                            </span>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}

                {/* Upcoming Coupons */}
                {calcResult.upcoming_coupons && calcResult.upcoming_coupons.length > 0 && (
                  <div
                    data-testid="bond-upcoming-coupons"
                    className="rounded-lg bg-[#18181B]/60 border border-white/[0.07] p-2.5"
                  >
                    <div className="text-[10px] font-semibold text-[#A1A1AA] mb-1.5">
                      Ближайшие купоны (после НДФЛ)
                    </div>
                    <div className="space-y-1 text-[10px] font-num">
                      {calcResult.upcoming_coupons.slice(0, 4).map((cpn) => (
                        <div key={cpn.payment_date} className="flex items-center justify-between">
                          <span className="text-[#71717A]">
                            {formatDateShort(cpn.payment_date)}
                          </span>
                          <span className="text-[#FAFAFA]">
                            {formatRub(cpn.net_coupon_rub, 2)}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}

            <Button
              variant="primary"
              size="sm"
              onClick={() =>
                onAskCopilot(
                  `Разбери выпуск облигации ${bond.short_name} (${bond.secid}, ISIN ${bond.isin}): YTM ${formatPercent(calcResult?.ytm_pct ?? bond.ytm_pct, false, 2)}, G-spread ${formatSpreadRu(calcResult?.g_spread_bps ?? bond.g_spread_bps)}, дюрация ${calcResult?.modified_duration_years ?? bond.duration_years} л., купон ${formatPercent(bond.coupon_rate_pct, false, 2)}. Сравни с G-Curve и оцени риск роста ставки на +2% для ${lotsInput} лотов.`,
                )
              }
              data-testid="bond-ask-copilot-btn"
              className="mt-auto w-full"
            >
              <Sparkles className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
              <span>Разобрать в AI Copilot</span>
            </Button>
          </>
        )}
      </div>
    </aside>
  );
}
