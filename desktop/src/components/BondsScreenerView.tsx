import { useCallback, useEffect, useMemo, useState, type JSX } from "react";
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Calculator,
  Landmark,
  RefreshCw,
  Search,
  Sparkles,
} from "lucide-react";
import { calculateBondPurchase, fetchBonds, refreshBonds } from "../lib/api";
import { formatDateShort, formatPercent, formatRub, toChartNumber } from "../lib/format";
import type { BondPurchaseCalc, BondSnapshot, BondType, CreditTier } from "../types/api";

export interface BondsScreenerViewProps {
  onAskCopilot: (prompt: string) => void;
}

type BondTypeFilter = "all" | BondType;
type SortDir = "asc" | "desc";

const BOND_TYPE_OPTIONS: Array<{ id: BondTypeFilter; label: string }> = [
  { id: "all", label: "Все" },
  { id: "OFZ", label: "ОФЗ" },
  { id: "CORP", label: "Корпоративные / ВДО" },
  { id: "FLOATER", label: "Флоатеры" },
];

function bondTypeLabel(type: BondType): string {
  if (type === "OFZ") return "ОФЗ";
  if (type === "FLOATER") return "Флоатер";
  return "Корп.";
}

function tierBadgeClass(tier: CreditTier): string {
  if (tier === "AAA") return "border-emerald-500/35 bg-emerald-500/12 text-emerald-300";
  if (tier === "AA") return "border-teal-500/35 bg-teal-500/12 text-teal-300";
  if (tier === "A") return "border-sky-500/35 bg-sky-500/12 text-sky-300";
  return "border-amber-500/40 bg-amber-500/14 text-amber-300";
}

function formatDecimalNoPercent(value: string | null | undefined, decimals = 2): string {
  const formatted = formatPercent(value, false, decimals);
  return formatted === "—" ? "—" : formatted.replace(/%$/, "");
}

function normalizeDecimalParam(raw: string): string | undefined {
  const cleaned = raw.trim().replace(/\s+/g, "").replace(",", ".");
  if (!/^\d+(?:\.\d+)?$/.test(cleaned)) {
    return undefined;
  }
  return cleaned;
}

function formatSpreadBps(bps: number | null | undefined): string {
  if (bps === null || bps === undefined || !Number.isFinite(bps)) {
    return "—";
  }
  if (bps > 0) {
    return `+${bps}\u00A0б.п.`;
  }
  if (bps < 0) {
    return `−${Math.abs(bps)}\u00A0б.п.`;
  }
  return "0\u00A0б.п.";
}

export function BondsScreenerView({ onAskCopilot }: BondsScreenerViewProps): JSX.Element {
  const [bonds, setBonds] = useState<BondSnapshot[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [bondType, setBondType] = useState<BondTypeFilter>("all");
  const [minYtmInput, setMinYtmInput] = useState("");
  const [maxYearsInput, setMaxYearsInput] = useState("");
  const [searchInput, setSearchInput] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [sortBy, setSortBy] = useState("ytm_pct");
  const [sortDir, setSortDir] = useState<SortDir>("desc");

  const [selectedSecid, setSelectedSecid] = useState<string | null>(null);
  const [lotsInput, setLotsInput] = useState("10");
  const [commissionInput, setCommissionInput] = useState("0,05");
  const [calcResult, setCalcResult] = useState<BondPurchaseCalc | null>(null);
  const [calcLoading, setCalcLoading] = useState(false);
  const [calcError, setCalcError] = useState<string | null>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedSearch(searchInput.trim());
    }, 150);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const loadBonds = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetchBonds({
        bond_type: bondType === "all" ? undefined : bondType,
        min_ytm: normalizeDecimalParam(minYtmInput),
        max_years: normalizeDecimalParam(maxYearsInput),
        search: debouncedSearch || undefined,
        sort_by: sortBy,
        sort_dir: sortDir,
      });
      const list = res?.bonds ?? [];
      setBonds(list);
      setSelectedSecid((prev) => {
        if (prev && list.some((b) => b.secid === prev)) {
          return prev;
        }
        return list[0]?.secid ?? null;
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось загрузить список облигаций");
    } finally {
      setLoading(false);
    }
  }, [bondType, minYtmInput, maxYearsInput, debouncedSearch, sortBy, sortDir]);

  useEffect(() => {
    void loadBonds();
  }, [loadBonds]);

  const handleRefreshFromMoex = async () => {
    setRefreshing(true);
    setError(null);
    try {
      const res = await refreshBonds();
      const list = res?.bonds ?? [];
      setBonds(list);
      setSelectedSecid((prev) => {
        if (prev && list.some((b) => b.secid === prev)) {
          return prev;
        }
        return list[0]?.secid ?? null;
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка обновления котировок с MOEX");
    } finally {
      setRefreshing(false);
    }
  };

  const selectedBond = useMemo(
    () => bonds.find((b) => b.secid === selectedSecid) ?? null,
    [bonds, selectedSecid],
  );

  const runCalculation = useCallback(
    async (secid: string, rawLots: string, rawComm: string) => {
      const parsedLots = Number.parseInt(rawLots.trim(), 10);
      if (!Number.isFinite(parsedLots) || parsedLots <= 0) {
        setCalcError("Укажите положительное количество лотов");
        setCalcResult(null);
        return;
      }
      setCalcLoading(true);
      setCalcError(null);
      try {
        const comm = normalizeDecimalParam(rawComm);
        const res = await calculateBondPurchase({
          secid,
          lots: parsedLots,
          commission_pct: comm ?? null,
        });
        setCalcResult(res);
      } catch (err) {
        setCalcError(err instanceof Error ? err.message : "Ошибка расчёта покупки");
        setCalcResult(null);
      } finally {
        setCalcLoading(false);
      }
    },
    [],
  );

  useEffect(() => {
    if (!selectedSecid) {
      setCalcResult(null);
      setCalcError(null);
      return;
    }
    const timer = window.setTimeout(() => {
      void runCalculation(selectedSecid, lotsInput, commissionInput);
    }, 100);
    return () => window.clearTimeout(timer);
  }, [selectedSecid, lotsInput, commissionInput, runCalculation]);

  const handleSort = (colKey: string) => {
    if (sortBy === colKey) {
      setSortDir((prev) => (prev === "desc" ? "asc" : "desc"));
    } else {
      setSortBy(colKey);
      setSortDir(colKey === "years_to_maturity" ? "asc" : "desc");
    }
  };

  const renderSortIcon = (colKey: string) => {
    if (sortBy !== colKey) {
      return <ArrowUpDown className="h-2.5 w-2.5 opacity-40 shrink-0" />;
    }
    return sortDir === "desc" ? (
      <ArrowDown className="h-2.5 w-2.5 text-teal-400 shrink-0" />
    ) : (
      <ArrowUp className="h-2.5 w-2.5 text-teal-400 shrink-0" />
    );
  };

  return (
    <section
      data-testid="bonds-screener-view"
      className="flex-1 min-w-0 min-h-0 flex bg-[#090c10] text-[#f1f5f9] overflow-hidden"
    >
      {/* Left: Bonds Table */}
      <div className="flex-1 min-w-0 min-h-0 flex flex-col overflow-hidden">
        {/* Toolbar */}
        <div className="shrink-0 border-b border-slate-400/12 bg-[#0e1319] px-3 py-2 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2 min-w-0">
            <div className="flex items-center gap-1" role="group" aria-label="Тип облигации">
              {BOND_TYPE_OPTIONS.map((opt) => (
                <button
                  key={opt.id}
                  type="button"
                  onClick={() => setBondType(opt.id)}
                  data-testid={`bonds-type-${opt.id}`}
                  className={`h-[24px] px-2 rounded-md border text-[11px] font-medium whitespace-nowrap cursor-pointer transition-colors ${
                    bondType === opt.id
                      ? "border-teal-500/50 bg-teal-500/15 text-teal-200"
                      : "border-slate-400/12 bg-[#131a22] text-[#8b9bb0] hover:text-[#f1f5f9] hover:border-slate-400/25"
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>

            <label className="flex items-center gap-1 text-[10.5px] text-[#8b9bb0] whitespace-nowrap">
              <span>YTM от %</span>
              <input
                type="text"
                inputMode="decimal"
                value={minYtmInput}
                onChange={(e) => setMinYtmInput(e.target.value)}
                placeholder="18"
                data-testid="bonds-min-ytm-input"
                className="w-[52px] h-[24px] px-1.5 rounded-md bg-[#090c10] border border-slate-400/15 focus:border-teal-500/60 focus:outline-none text-right font-num tabular-nums text-[11px] text-[#f1f5f9]"
              />
            </label>

            <label className="flex items-center gap-1 text-[10.5px] text-[#8b9bb0] whitespace-nowrap">
              <span>До (лет)</span>
              <input
                type="text"
                inputMode="decimal"
                value={maxYearsInput}
                onChange={(e) => setMaxYearsInput(e.target.value)}
                placeholder="5"
                data-testid="bonds-max-years-input"
                className="w-[46px] h-[24px] px-1.5 rounded-md bg-[#090c10] border border-slate-400/15 focus:border-teal-500/60 focus:outline-none text-right font-num tabular-nums text-[11px] text-[#f1f5f9]"
              />
            </label>

            <div className="relative flex items-center">
              <Search className="h-3 w-3 text-[#5d6d82] absolute left-2 pointer-events-none" />
              <input
                type="text"
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
                placeholder="ОФЗ, ISIN, эмитент…"
                data-testid="bonds-search-input"
                className="w-[140px] xl:w-[175px] h-[24px] pl-6 pr-2 rounded-md bg-[#090c10] border border-slate-400/15 focus:border-teal-500/60 focus:outline-none text-[11px] text-[#f1f5f9] placeholder:text-[#5d6d82]"
              />
            </div>
          </div>

          <button
            type="button"
            onClick={() => void handleRefreshFromMoex()}
            disabled={refreshing}
            data-testid="bonds-refresh-btn"
            className="h-[26px] px-2.5 rounded-md border border-teal-500/35 bg-teal-500/12 hover:bg-teal-500/20 text-[11px] font-medium text-teal-200 flex items-center gap-1.5 cursor-pointer disabled:opacity-50 transition-colors whitespace-nowrap shrink-0"
          >
            <RefreshCw className={`h-3 w-3 ${refreshing ? "animate-spin" : ""}`} />
            <span>Обновить с MOEX</span>
          </button>
        </div>

        {/* Table */}
        <div className="flex-1 min-h-0 overflow-auto">
          {error && (
            <div className="m-3 px-3 py-2 rounded-md border border-rose-500/35 bg-rose-500/10 text-[12px] text-rose-200 flex items-center justify-between gap-2">
              <span>{error}</span>
              <button
                type="button"
                onClick={() => void loadBonds()}
                className="text-[11px] underline hover:text-white cursor-pointer"
              >
                Повторить
              </button>
            </div>
          )}

          {!error && loading && bonds.length === 0 ? (
            <div className="p-8 text-center text-[12px] text-[#8b9bb0]">
              Загрузка облигаций ОФЗ / ВДО…
            </div>
          ) : !error && bonds.length === 0 ? (
            <div
              data-testid="bonds-empty-state"
              className="p-10 text-center text-[12px] text-[#8b9bb0]"
            >
              Выпуски по заданным фильтрам не найдены.
            </div>
          ) : (
            <table className="w-full border-collapse text-[11.5px]" data-testid="bonds-table">
              <thead className="sticky top-0 z-10 bg-[#0e1319] border-b border-slate-400/12 text-[10px] uppercase tracking-wider text-[#8b9bb0]">
                <tr>
                  <th className="py-2 px-1.5 text-left font-medium whitespace-nowrap">
                    Выпуск / Тикер
                  </th>
                  <th className="py-2 px-1.5 text-center font-medium whitespace-nowrap">
                    Тип / Рейт.
                  </th>
                  <th className="py-2 px-1.5 text-right font-medium whitespace-nowrap">Цена %</th>
                  <th
                    onClick={() => handleSort("ytm_pct")}
                    className="py-2 px-1.5 text-right font-medium whitespace-nowrap cursor-pointer hover:text-[#f1f5f9]"
                  >
                    <span className="inline-flex items-center justify-end gap-1">
                      <span>YTM %</span>
                      {renderSortIcon("ytm_pct")}
                    </span>
                  </th>
                  <th
                    onClick={() => handleSort("coupon_rate_pct")}
                    className="py-2 px-1.5 text-right font-medium whitespace-nowrap cursor-pointer hover:text-[#f1f5f9]"
                  >
                    <span className="inline-flex items-center justify-end gap-1">
                      <span>Купон</span>
                      {renderSortIcon("coupon_rate_pct")}
                    </span>
                  </th>
                  <th className="py-2 px-1.5 text-right font-medium whitespace-nowrap">НКД ₽</th>
                  <th
                    onClick={() => handleSort("years_to_maturity")}
                    className="py-2 px-1.5 text-right font-medium whitespace-nowrap cursor-pointer hover:text-[#f1f5f9]"
                  >
                    <span className="inline-flex items-center justify-end gap-1">
                      <span>Срок</span>
                      {renderSortIcon("years_to_maturity")}
                    </span>
                  </th>
                  <th className="py-2 px-1.5 text-right font-medium whitespace-nowrap hidden xl:table-cell">
                    Спред КС
                  </th>
                  <th
                    onClick={() => handleSort("turnover_rub")}
                    className="py-2 px-1.5 text-right font-medium whitespace-nowrap cursor-pointer hover:text-[#f1f5f9]"
                  >
                    <span className="inline-flex items-center justify-end gap-1">
                      <span>Оборот</span>
                      {renderSortIcon("turnover_rub")}
                    </span>
                  </th>
                </tr>
              </thead>

              <tbody className="divide-y divide-slate-400/8">
                {bonds.map((bond) => {
                  const isSelected = bond.secid === selectedSecid;
                  // Pure visual highlight class based on backend YTM string value.
                  const ytmVisual = toChartNumber(bond.ytm_pct) ?? 0;
                  const ytmHighlightCls =
                    ytmVisual >= 24
                      ? "text-amber-300 font-semibold"
                      : ytmVisual >= 19
                        ? "text-emerald-300 font-semibold"
                        : "text-[#f1f5f9] font-medium";
                  return (
                    <tr
                      key={bond.secid}
                      data-testid={`bond-row-${bond.secid}`}
                      onClick={() => setSelectedSecid(bond.secid)}
                      className={`cursor-pointer transition-colors ${
                        isSelected
                          ? "bg-teal-500/8 border-l-2 border-l-teal-400"
                          : "hover:bg-[#131a22]/85 border-l-2 border-l-transparent"
                      }`}
                    >
                      <td className="py-1.5 px-2.5 whitespace-nowrap">
                        <div className="flex flex-col min-w-0">
                          <span className="font-medium text-[#f1f5f9] truncate max-w-[180px]">
                            {bond.short_name}
                          </span>
                          <span className="text-[10px] font-mono text-[#8b9bb0]">
                            {bond.secid} · {bond.board}
                          </span>
                        </div>
                      </td>
                      <td className="py-1.5 px-2 text-center whitespace-nowrap">
                        <div className="inline-flex items-center gap-1">
                          <span className="px-1.5 py-px rounded border border-slate-400/18 bg-[#131a22] text-[9.5px] text-[#cbd5e1]">
                            {bondTypeLabel(bond.bond_type)}
                          </span>
                          <span
                            className={`px-1.5 py-px rounded border text-[9.5px] font-semibold ${tierBadgeClass(bond.credit_tier)}`}
                          >
                            {bond.credit_tier}
                          </span>
                        </div>
                      </td>
                      <td className="py-1.5 px-2 text-right font-num tabular-nums text-[#cbd5e1] whitespace-nowrap">
                        {formatPercent(bond.price_pct, false, 2)}
                      </td>
                      <td
                        className={`py-1.5 px-2 text-right font-num tabular-nums whitespace-nowrap ${ytmHighlightCls}`}
                      >
                        {formatPercent(bond.ytm_pct, false, 2)}
                      </td>
                      <td className="py-1.5 px-2 text-right font-num tabular-nums text-[#cbd5e1] whitespace-nowrap">
                        {formatPercent(bond.coupon_rate_pct, false, 2)}
                      </td>
                      <td className="py-1.5 px-2 text-right font-num tabular-nums text-sky-300 whitespace-nowrap">
                        {formatRub(bond.accrued_interest_rub, 2)}
                      </td>
                      <td className="py-1.5 px-2 text-right font-num tabular-nums text-[#cbd5e1] whitespace-nowrap">
                        {formatDecimalNoPercent(bond.years_to_maturity, 2)}&nbsp;л.
                      </td>
                      <td className="py-1.5 px-2 text-right font-num tabular-nums text-[#8b9bb0] whitespace-nowrap hidden xl:table-cell">
                        {formatSpreadBps(bond.spread_to_key_rate_bps)}
                      </td>
                      <td className="py-1.5 px-2.5 text-right font-num tabular-nums text-[#8b9bb0] whitespace-nowrap">
                        {formatRub(bond.turnover_rub, 0)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>

        <div className="h-[26px] shrink-0 border-t border-slate-400/12 bg-[#0e1319] px-3 flex items-center justify-between text-[10.5px] text-[#8b9bb0]">
          <span className="font-num tabular-nums">
            Выпусков: <span className="text-[#f1f5f9] font-medium">{bonds.length}</span>
          </span>
          <span className="text-[#5d6d82] hidden sm:inline">
            Все расчёты доходности, НКД и НДФЛ выполняются на бэкенде (Decimal)
          </span>
        </div>
      </div>

      {/* Right: Bond Purchase Calculator */}
      <aside
        data-testid="bond-calculator-panel"
        className="w-[248px] xl:w-[272px] shrink-0 border-l border-slate-400/12 bg-[#0e1319] flex flex-col min-h-0 overflow-hidden"
      >
        <div className="h-[38px] shrink-0 px-3 border-b border-slate-400/12 flex items-center gap-2">
          <Calculator className="h-3.5 w-3.5 text-teal-400 shrink-0" />
          <span className="text-[12px] font-semibold text-[#f1f5f9] truncate">
            Калькулятор покупки
          </span>
        </div>

        <div className="flex-1 min-h-0 overflow-y-auto p-3 flex flex-col gap-3">
          {!selectedBond ? (
            <div className="py-8 text-center text-[11.5px] text-[#8b9bb0] flex flex-col items-center gap-2">
              <Landmark className="h-6 w-6 text-[#5d6d82]" />
              <span>Выберите облигацию в таблице слева</span>
            </div>
          ) : (
            <>
              {/* Selected bond meta card */}
              <div className="rounded-lg border border-slate-400/12 bg-[#131a22] p-2.5 space-y-1.5">
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="text-[12px] font-semibold text-[#f1f5f9] truncate">
                      {selectedBond.short_name}
                    </div>
                    <div className="text-[10px] font-mono text-[#8b9bb0] truncate">
                      {selectedBond.secid} · {selectedBond.isin}
                    </div>
                  </div>
                  <span
                    className={`px-1.5 py-px rounded border text-[9.5px] font-semibold shrink-0 ${tierBadgeClass(selectedBond.credit_tier)}`}
                  >
                    {selectedBond.credit_tier}
                  </span>
                </div>

                <div className="grid grid-cols-2 gap-x-2 gap-y-1 pt-1.5 border-t border-slate-400/10 text-[10.5px]">
                  <div className="text-[#8b9bb0]">Номинал:</div>
                  <div className="text-right font-num tabular-nums text-[#f1f5f9]">
                    {formatRub(selectedBond.face_value_rub, 0)}
                  </div>
                  <div className="text-[#8b9bb0]">След. купон:</div>
                  <div className="text-right font-num tabular-nums text-[#cbd5e1]">
                    {formatDateShort(selectedBond.next_coupon_date)}
                  </div>
                  <div className="text-[#8b9bb0]">Погашение:</div>
                  <div className="text-right font-num tabular-nums text-[#cbd5e1]">
                    {formatDateShort(selectedBond.maturity_date)}
                  </div>
                  <div className="text-[#8b9bb0]">Дюрация:</div>
                  <div className="text-right font-num tabular-nums text-[#cbd5e1]">
                    {formatDecimalNoPercent(selectedBond.duration_years, 2)}&nbsp;л.
                  </div>
                </div>
              </div>

              {/* Inputs */}
              <div className="grid grid-cols-2 gap-2">
                <label className="flex flex-col gap-1 text-[10.5px] text-[#8b9bb0]">
                  <span>Количество лотов</span>
                  <input
                    type="text"
                    inputMode="numeric"
                    value={lotsInput}
                    onChange={(e) => setLotsInput(e.target.value)}
                    data-testid="bond-calc-lots-input"
                    className="h-[28px] px-2 rounded-md bg-[#090c10] border border-slate-400/15 focus:border-teal-500/60 focus:outline-none text-right font-num tabular-nums text-[12px] text-[#f1f5f9]"
                  />
                </label>

                <label className="flex flex-col gap-1 text-[10.5px] text-[#8b9bb0]">
                  <span>Комиссия, %</span>
                  <input
                    type="text"
                    inputMode="decimal"
                    value={commissionInput}
                    onChange={(e) => setCommissionInput(e.target.value)}
                    placeholder="0,05"
                    data-testid="bond-calc-comm-input"
                    className="h-[28px] px-2 rounded-md bg-[#090c10] border border-slate-400/15 focus:border-teal-500/60 focus:outline-none text-right font-num tabular-nums text-[12px] text-[#f1f5f9]"
                  />
                </label>
              </div>

              <button
                type="button"
                disabled={calcLoading}
                onClick={() => void runCalculation(selectedBond.secid, lotsInput, commissionInput)}
                data-testid="bond-calc-submit-btn"
                className="h-[28px] rounded-md border border-slate-400/15 bg-[#131a22] hover:border-teal-500/45 text-[11px] font-medium text-[#e2e8f0] hover:text-teal-200 cursor-pointer disabled:opacity-50 transition-colors"
              >
                {calcLoading ? "Расчёт…" : "Пересчитать"}
              </button>

              {calcError && (
                <div className="px-2.5 py-2 rounded-md border border-rose-500/35 bg-rose-500/10 text-[11px] text-rose-200">
                  {calcError}
                </div>
              )}

              {/* Calc Results */}
              {calcResult && (
                <div data-testid="bond-calc-result" className="space-y-2.5">
                  <div className="rounded-lg border border-teal-500/30 bg-teal-500/8 px-3 py-2.5">
                    <div className="text-[10px] uppercase tracking-wider text-teal-300/90">
                      Итого к списанию
                    </div>
                    <div
                      data-testid="bond-calc-total-debit"
                      className="text-[18px] font-semibold font-num tabular-nums text-[#f1f5f9] mt-0.5"
                    >
                      {formatRub(calcResult.total_debit_rub, 2)}
                    </div>
                  </div>

                  <div className="rounded-lg border border-slate-400/12 bg-[#090c10] p-2.5 space-y-1.5 text-[11px]">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[#8b9bb0]">Чистая цена</span>
                      <span className="font-num tabular-nums text-[#f1f5f9]">
                        {formatRub(calcResult.clean_cost_rub, 2)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[#8b9bb0]">НКД</span>
                      <span className="font-num tabular-nums text-sky-300">
                        {formatRub(calcResult.accrued_interest_total_rub, 2)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[#8b9bb0]">
                        Комиссия ({formatPercent(calcResult.commission_pct, false, 2)})
                      </span>
                      <span className="font-num tabular-nums text-[#cbd5e1]">
                        {formatRub(calcResult.commission_rub, 2)}
                      </span>
                    </div>
                    <div className="border-t border-slate-400/10 pt-1.5 flex items-center justify-between gap-2">
                      <span className="text-[#8b9bb0]">Годовой купон</span>
                      <span className="font-num tabular-nums text-[#f1f5f9]">
                        {formatRub(calcResult.annual_coupon_rub, 2)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[#8b9bb0]">НДФЛ 13%</span>
                      <span className="font-num tabular-nums text-rose-300">
                        {formatRub(calcResult.tax_13_rub, 2)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[#8b9bb0]">Чистый купон / год</span>
                      <span className="font-num tabular-nums font-medium text-emerald-300">
                        {formatRub(calcResult.net_annual_coupon_rub, 2)}
                      </span>
                    </div>
                    <div className="border-t border-slate-400/10 pt-1.5 flex items-center justify-between gap-2">
                      <span className="text-[#8b9bb0]">Текущая доходность</span>
                      <span className="font-num tabular-nums text-[#cbd5e1]">
                        {formatPercent(calcResult.current_yield_pct, false, 2)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[#8b9bb0]">YTM к погашению</span>
                      <span className="font-num tabular-nums font-semibold text-teal-300">
                        {formatPercent(calcResult.ytm_pct, false, 2)}
                      </span>
                    </div>
                  </div>
                </div>
              )}

              <button
                type="button"
                onClick={() =>
                  onAskCopilot(
                    `Разбери выпуск облигации ${selectedBond.short_name} (${selectedBond.secid}, ISIN ${selectedBond.isin}): тип ${bondTypeLabel(selectedBond.bond_type)}, рейтинг ${selectedBond.credit_tier}, YTM ${formatPercent(selectedBond.ytm_pct, false, 2)}, купон ${formatPercent(selectedBond.coupon_rate_pct, false, 2)}, погашение через ${formatDecimalNoPercent(selectedBond.years_to_maturity, 2)} лет, спред к КС ${formatSpreadBps(selectedBond.spread_to_key_rate_bps)}. Стоит ли покупать на ${lotsInput} лотов?`,
                  )
                }
                data-testid="bond-ask-copilot-btn"
                className="mt-auto h-[32px] px-3 rounded-md border border-sky-500/40 bg-sky-500/12 hover:bg-sky-500/20 text-[11.5px] font-medium text-sky-200 flex items-center justify-center gap-1.5 cursor-pointer transition-colors"
              >
                <Sparkles className="h-3.5 w-3.5 shrink-0" />
                <span>Разобрать выпуск в Copilot</span>
              </button>
            </>
          )}
        </div>
      </aside>
    </section>
  );
}
