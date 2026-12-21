import { useCallback, useEffect, useMemo, useRef, useState, type JSX } from "react";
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
import { Badge, Button, Input, SegmentedControl, type BadgeVariant } from "./ui";

export interface BondsScreenerViewProps {
  onAskCopilot: (prompt: string) => void;
}

type BondTypeFilter = "all" | BondType;
type SortDir = "asc" | "desc";

const BOND_TYPE_OPTIONS: Array<{ value: BondTypeFilter; label: string; testId: string }> = [
  { value: "all", label: "Все", testId: "bonds-type-all" },
  { value: "OFZ", label: "ОФЗ", testId: "bonds-type-OFZ" },
  { value: "CORP", label: "Корп. / ВДО", testId: "bonds-type-CORP" },
  { value: "FLOATER", label: "Флоатеры", testId: "bonds-type-FLOATER" },
];

function bondTypeLabel(type: BondType): string {
  if (type === "OFZ") return "ОФЗ";
  if (type === "FLOATER") return "Флоатер";
  return "Корп.";
}

function tierBadgeVariant(tier: CreditTier): BadgeVariant {
  if (tier === "AAA") return "positive";
  if (tier === "AA") return "neutral";
  if (tier === "A") return "accent";
  return "warning";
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

  const bondsAbortRef = useRef<AbortController | null>(null);
  const bondsSeqRef = useRef(0);
  const calcAbortRef = useRef<AbortController | null>(null);
  const calcSeqRef = useRef(0);

  const isAborted = (err: unknown): boolean =>
    (err instanceof DOMException && err.name === "AbortError") ||
    (typeof err === "object" && err !== null && (err as { name?: string }).name === "AbortError");

  const loadBonds = useCallback(async () => {
    bondsAbortRef.current?.abort();
    const controller = new AbortController();
    bondsAbortRef.current = controller;
    const seq = ++bondsSeqRef.current;

    setLoading(true);
    setError(null);
    try {
      const res = await fetchBonds(
        {
          bond_type: bondType === "all" ? undefined : bondType,
          min_ytm: normalizeDecimalParam(minYtmInput),
          max_years: normalizeDecimalParam(maxYearsInput),
          search: debouncedSearch || undefined,
          sort_by: sortBy,
          sort_dir: sortDir,
        },
        controller.signal,
      );
      if (seq !== bondsSeqRef.current || controller.signal.aborted) return;
      const list = res?.bonds ?? [];
      setBonds(list);
      setSelectedSecid((prev) => {
        if (prev && list.some((b) => b.secid === prev)) {
          return prev;
        }
        return list[0]?.secid ?? null;
      });
    } catch (err) {
      if (seq !== bondsSeqRef.current || controller.signal.aborted || isAborted(err)) return;
      setError(err instanceof Error ? err.message : "Не удалось загрузить список облигаций");
    } finally {
      if (seq === bondsSeqRef.current && !controller.signal.aborted) {
        setLoading(false);
      }
    }
  }, [bondType, minYtmInput, maxYearsInput, debouncedSearch, sortBy, sortDir]);

  useEffect(() => {
    void loadBonds();
  }, [loadBonds]);

  useEffect(() => {
    return () => {
      bondsAbortRef.current?.abort();
      calcAbortRef.current?.abort();
    };
  }, []);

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
      calcAbortRef.current?.abort();
      const controller = new AbortController();
      calcAbortRef.current = controller;
      const seq = ++calcSeqRef.current;

      setCalcLoading(true);
      setCalcError(null);
      try {
        const comm = normalizeDecimalParam(rawComm);
        const res = await calculateBondPurchase(
          {
            secid,
            lots: parsedLots,
            commission_pct: comm ?? null,
          },
          controller.signal,
        );
        if (seq !== calcSeqRef.current || controller.signal.aborted) return;
        setCalcResult(res);
      } catch (err) {
        if (seq !== calcSeqRef.current || controller.signal.aborted || isAborted(err)) return;
        setCalcError(err instanceof Error ? err.message : "Ошибка расчёта покупки");
        setCalcResult(null);
      } finally {
        if (seq === calcSeqRef.current && !controller.signal.aborted) {
          setCalcLoading(false);
        }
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
      return <ArrowUpDown className="h-3 w-3 opacity-35 shrink-0" strokeWidth={1.5} />;
    }
    return sortDir === "desc" ? (
      <ArrowDown className="h-3 w-3 text-[#FAFAFA] shrink-0" strokeWidth={1.75} />
    ) : (
      <ArrowUp className="h-3 w-3 text-[#FAFAFA] shrink-0" strokeWidth={1.75} />
    );
  };

  return (
    <section
      data-testid="bonds-screener-view"
      className="flex-1 min-w-0 min-h-0 flex divide-x divide-white/[0.07] bg-[#111113] text-[#FAFAFA] overflow-hidden"
    >
      {/* Left: Bonds Table */}
      <div className="flex-1 min-w-0 min-h-0 flex flex-col overflow-hidden">
        {/* Toolbar */}
        <div className="shrink-0 border-b border-white/[0.07] px-3 py-2 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2 min-w-0">
            <SegmentedControl
              value={bondType}
              options={BOND_TYPE_OPTIONS}
              onChange={setBondType}
              ariaLabel="Тип облигации"
            />

            <label className="flex items-center gap-1.5 text-[10.5px] text-[#A1A1AA] whitespace-nowrap">
              <span>YTM от %</span>
              <Input
                type="text"
                uiSize="sm"
                inputMode="decimal"
                value={minYtmInput}
                onChange={(e) => setMinYtmInput(e.target.value)}
                placeholder="18"
                data-testid="bonds-min-ytm-input"
                className="w-[54px] text-right font-num"
              />
            </label>

            <label className="flex items-center gap-1.5 text-[10.5px] text-[#A1A1AA] whitespace-nowrap">
              <span>До (лет)</span>
              <Input
                type="text"
                uiSize="sm"
                inputMode="decimal"
                value={maxYearsInput}
                onChange={(e) => setMaxYearsInput(e.target.value)}
                placeholder="5"
                data-testid="bonds-max-years-input"
                className="w-[48px] text-right font-num"
              />
            </label>

            <div className="relative flex items-center">
              <Search
                className="h-3.5 w-3.5 text-[#71717A] absolute left-2.5 pointer-events-none"
                strokeWidth={1.5}
              />
              <Input
                type="text"
                uiSize="sm"
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
                placeholder="ОФЗ, ISIN, эмитент…"
                data-testid="bonds-search-input"
                className="w-[160px] xl:w-[190px] pl-8"
              />
            </div>
          </div>

          <Button
            variant="secondary"
            size="sm"
            onClick={() => void handleRefreshFromMoex()}
            disabled={refreshing}
            data-testid="bonds-refresh-btn"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`} strokeWidth={1.5} />
            <span>Обновить с MOEX</span>
          </Button>
        </div>

        {/* Table */}
        <div className="flex-1 min-h-0 overflow-auto">
          {error && (
            <div className="m-3 px-3 py-2 rounded-md border border-red-500/25 bg-red-500/10 text-[12px] text-red-300 flex items-center justify-between gap-2">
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
            <div className="p-10 text-center text-[12px] text-[#71717A]">
              Загрузка облигаций ОФЗ / ВДО…
            </div>
          ) : !error && bonds.length === 0 ? (
            <div
              data-testid="bonds-empty-state"
              className="p-10 text-center text-[12px] text-[#71717A]"
            >
              Выпуски по заданным фильтрам не найдены.
            </div>
          ) : (
            <table className="w-full border-collapse text-[11.5px]" data-testid="bonds-table">
              <thead className="sticky top-0 z-10 bg-[#111113] text-[10px] uppercase tracking-wider text-[#71717A]">
                <tr className="border-b border-white/[0.07]">
                  <th className="h-8 px-3 text-left font-medium whitespace-nowrap">
                    Выпуск / Тикер
                  </th>
                  <th className="h-8 px-2 text-center font-medium whitespace-nowrap">
                    Тип / Рейт.
                  </th>
                  <th className="h-8 px-2 text-right font-medium whitespace-nowrap">Цена %</th>
                  <th
                    onClick={() => handleSort("ytm_pct")}
                    className="h-8 px-2 text-right font-medium whitespace-nowrap cursor-pointer hover:text-[#FAFAFA]"
                  >
                    <span className="inline-flex items-center justify-end gap-1">
                      <span>YTM %</span>
                      {renderSortIcon("ytm_pct")}
                    </span>
                  </th>
                  <th
                    onClick={() => handleSort("coupon_rate_pct")}
                    className="h-8 px-2 text-right font-medium whitespace-nowrap cursor-pointer hover:text-[#FAFAFA]"
                  >
                    <span className="inline-flex items-center justify-end gap-1">
                      <span>Купон</span>
                      {renderSortIcon("coupon_rate_pct")}
                    </span>
                  </th>
                  <th className="h-8 px-2 text-right font-medium whitespace-nowrap">НКД ₽</th>
                  <th
                    onClick={() => handleSort("years_to_maturity")}
                    className="h-8 px-2 text-right font-medium whitespace-nowrap cursor-pointer hover:text-[#FAFAFA]"
                  >
                    <span className="inline-flex items-center justify-end gap-1">
                      <span>Срок</span>
                      {renderSortIcon("years_to_maturity")}
                    </span>
                  </th>
                  <th className="h-8 px-2 text-right font-medium whitespace-nowrap hidden xl:table-cell">
                    Спред КС
                  </th>
                  <th
                    onClick={() => handleSort("turnover_rub")}
                    className="h-8 px-3 text-right font-medium whitespace-nowrap cursor-pointer hover:text-[#FAFAFA]"
                  >
                    <span className="inline-flex items-center justify-end gap-1">
                      <span>Оборот</span>
                      {renderSortIcon("turnover_rub")}
                    </span>
                  </th>
                </tr>
              </thead>

              <tbody>
                {bonds.map((bond) => {
                  const isSelected = bond.secid === selectedSecid;
                  const ytmVisual = toChartNumber(bond.ytm_pct) ?? 0;
                  const ytmHighlightCls =
                    ytmVisual >= 24
                      ? "text-[#F59E0B] font-semibold"
                      : ytmVisual >= 19
                        ? "text-[#22C55E] font-semibold"
                        : "text-[#FAFAFA] font-medium";
                  return (
                    <tr
                      key={bond.secid}
                      data-testid={`bond-row-${bond.secid}`}
                      onClick={() => setSelectedSecid(bond.secid)}
                      className={`h-10 border-b border-white/[0.05] cursor-pointer transition-colors ${
                        isSelected
                          ? "bg-[#18181B] shadow-[inset_2px_0_0_#3B82F6]"
                          : "hover:bg-white/[0.03]"
                      }`}
                    >
                      <td className="px-3 whitespace-nowrap">
                        <div className="flex flex-col min-w-0">
                          <span className="font-medium text-[#FAFAFA] truncate max-w-[190px]">
                            {bond.short_name}
                          </span>
                          <span className="text-[10px] font-mono text-[#71717A]">
                            {bond.secid} · {bond.board}
                          </span>
                        </div>
                      </td>
                      <td className="px-2 text-center whitespace-nowrap">
                        <div className="inline-flex items-center gap-1">
                          <Badge variant="neutral">{bondTypeLabel(bond.bond_type)}</Badge>
                          <Badge variant={tierBadgeVariant(bond.credit_tier)}>
                            {bond.credit_tier}
                          </Badge>
                        </div>
                      </td>
                      <td className="px-2 text-right font-num tabular-nums text-[#A1A1AA] whitespace-nowrap">
                        {formatPercent(bond.price_pct, false, 2)}
                      </td>
                      <td
                        className={`px-2 text-right font-num tabular-nums whitespace-nowrap ${ytmHighlightCls}`}
                      >
                        {formatPercent(bond.ytm_pct, false, 2)}
                      </td>
                      <td className="px-2 text-right font-num tabular-nums text-[#A1A1AA] whitespace-nowrap">
                        {formatPercent(bond.coupon_rate_pct, false, 2)}
                      </td>
                      <td className="px-2 text-right font-num tabular-nums text-[#A1A1AA] whitespace-nowrap">
                        {formatRub(bond.accrued_interest_rub, 2)}
                      </td>
                      <td className="px-2 text-right font-num tabular-nums text-[#A1A1AA] whitespace-nowrap">
                        {formatDecimalNoPercent(bond.years_to_maturity, 2)}&nbsp;л.
                      </td>
                      <td className="px-2 text-right font-num tabular-nums text-[#71717A] whitespace-nowrap hidden xl:table-cell">
                        {formatSpreadBps(bond.spread_to_key_rate_bps)}
                      </td>
                      <td className="px-3 text-right font-num tabular-nums text-[#71717A] whitespace-nowrap">
                        {formatRub(bond.turnover_rub, 0)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>

        <div className="h-8 shrink-0 border-t border-white/[0.07] px-3 flex items-center justify-between text-[11px] text-[#71717A]">
          <span className="font-num tabular-nums">
            Выпусков: <span className="text-[#FAFAFA] font-medium">{bonds.length}</span>
          </span>
          <span className="hidden sm:inline">
            Все расчёты доходности, НКД и НДФЛ выполняются на бэкенде (Decimal)
          </span>
        </div>
      </div>

      {/* Right: Bond Purchase Calculator */}
      <aside
        data-testid="bond-calculator-panel"
        className="w-[264px] xl:w-[288px] shrink-0 bg-[#111113] flex flex-col min-h-0 overflow-hidden"
      >
        <div className="h-10 shrink-0 px-3 border-b border-white/[0.07] flex items-center gap-2">
          <Calculator className="h-3.5 w-3.5 text-[#A1A1AA] shrink-0" strokeWidth={1.5} />
          <span className="text-[12px] font-semibold text-[#FAFAFA] truncate">
            Калькулятор покупки
          </span>
        </div>

        <div className="flex-1 min-h-0 overflow-y-auto p-3 flex flex-col gap-3">
          {!selectedBond ? (
            <div className="py-8 text-center text-[11.5px] text-[#71717A] flex flex-col items-center gap-2">
              <Landmark className="h-6 w-6 text-[#71717A]" strokeWidth={1.5} />
              <span>Выберите облигацию в таблице слева</span>
            </div>
          ) : (
            <>
              {/* Selected bond meta card */}
              <div className="rounded-lg bg-[#18181B] border border-white/[0.07] p-3 space-y-2">
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="text-[12.5px] font-semibold text-[#FAFAFA] truncate">
                      {selectedBond.short_name}
                    </div>
                    <div className="text-[10px] font-mono text-[#71717A] truncate">
                      {selectedBond.secid} · {selectedBond.isin}
                    </div>
                  </div>
                  <Badge variant={tierBadgeVariant(selectedBond.credit_tier)}>
                    {selectedBond.credit_tier}
                  </Badge>
                </div>

                <div className="grid grid-cols-2 gap-x-2 gap-y-1 pt-2 border-t border-white/[0.07] text-[10.5px]">
                  <div className="text-[#71717A]">Номинал:</div>
                  <div className="text-right font-num tabular-nums text-[#FAFAFA]">
                    {formatRub(selectedBond.face_value_rub, 0)}
                  </div>
                  <div className="text-[#71717A]">След. купон:</div>
                  <div className="text-right font-num tabular-nums text-[#A1A1AA]">
                    {formatDateShort(selectedBond.next_coupon_date)}
                  </div>
                  <div className="text-[#71717A]">Погашение:</div>
                  <div className="text-right font-num tabular-nums text-[#A1A1AA]">
                    {formatDateShort(selectedBond.maturity_date)}
                  </div>
                  <div className="text-[#71717A]">Дюрация:</div>
                  <div className="text-right font-num tabular-nums text-[#A1A1AA]">
                    {formatDecimalNoPercent(selectedBond.duration_years, 2)}&nbsp;л.
                  </div>
                </div>
              </div>

              {/* Inputs */}
              <div className="grid grid-cols-2 gap-2">
                <label className="flex flex-col gap-1 text-[10.5px] text-[#A1A1AA]">
                  <span>Количество лотов</span>
                  <Input
                    type="text"
                    uiSize="md"
                    inputMode="numeric"
                    value={lotsInput}
                    onChange={(e) => setLotsInput(e.target.value)}
                    data-testid="bond-calc-lots-input"
                    className="text-right font-num"
                  />
                </label>

                <label className="flex flex-col gap-1 text-[10.5px] text-[#A1A1AA]">
                  <span>Комиссия, %</span>
                  <Input
                    type="text"
                    uiSize="md"
                    inputMode="decimal"
                    value={commissionInput}
                    onChange={(e) => setCommissionInput(e.target.value)}
                    placeholder="0,05"
                    data-testid="bond-calc-comm-input"
                    className="text-right font-num"
                  />
                </label>
              </div>

              <Button
                variant="secondary"
                size="md"
                disabled={calcLoading}
                onClick={() => void runCalculation(selectedBond.secid, lotsInput, commissionInput)}
                data-testid="bond-calc-submit-btn"
                className="w-full"
              >
                {calcLoading ? "Расчёт…" : "Пересчитать"}
              </Button>

              {calcError && (
                <div className="px-2.5 py-2 rounded-md border border-red-500/25 bg-red-500/10 text-[11px] text-red-300">
                  {calcError}
                </div>
              )}

              {/* Calc Results */}
              {calcResult && (
                <div data-testid="bond-calc-result" className="space-y-2.5">
                  <div className="rounded-lg border border-white/[0.08] bg-[#18181B] px-3 py-2.5">
                    <div className="text-[10px] uppercase tracking-wider text-[#71717A]">
                      Итого к списанию
                    </div>
                    <div
                      data-testid="bond-calc-total-debit"
                      className="text-[18px] font-semibold font-num tabular-nums text-[#FAFAFA] mt-0.5"
                    >
                      {formatRub(calcResult.total_debit_rub, 2)}
                    </div>
                  </div>

                  <div className="rounded-lg bg-[#18181B]/60 border border-white/[0.07] p-3 space-y-1.5 text-[11px]">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[#71717A]">Чистая цена</span>
                      <span className="font-num tabular-nums text-[#FAFAFA]">
                        {formatRub(calcResult.clean_cost_rub, 2)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[#71717A]">НКД</span>
                      <span className="font-num tabular-nums text-[#A1A1AA]">
                        {formatRub(calcResult.accrued_interest_total_rub, 2)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[#71717A]">
                        Комиссия ({formatPercent(calcResult.commission_pct, false, 2)})
                      </span>
                      <span className="font-num tabular-nums text-[#A1A1AA]">
                        {formatRub(calcResult.commission_rub, 2)}
                      </span>
                    </div>
                    <div className="border-t border-white/[0.07] pt-1.5 flex items-center justify-between gap-2">
                      <span className="text-[#71717A]">Годовой купон</span>
                      <span className="font-num tabular-nums text-[#FAFAFA]">
                        {formatRub(calcResult.annual_coupon_rub, 2)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[#71717A]">НДФЛ 13%</span>
                      <span className="font-num tabular-nums text-[#EF4444]">
                        {formatRub(calcResult.tax_13_rub, 2)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[#71717A]">Чистый купон / год</span>
                      <span className="font-num tabular-nums font-medium text-[#22C55E]">
                        {formatRub(calcResult.net_annual_coupon_rub, 2)}
                      </span>
                    </div>
                    <div className="border-t border-white/[0.07] pt-1.5 flex items-center justify-between gap-2">
                      <span className="text-[#71717A]">Текущая доходность</span>
                      <span className="font-num tabular-nums text-[#A1A1AA]">
                        {formatPercent(calcResult.current_yield_pct, false, 2)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[#71717A]">YTM к погашению</span>
                      <span className="font-num tabular-nums font-semibold text-[#FAFAFA]">
                        {formatPercent(calcResult.ytm_pct, false, 2)}
                      </span>
                    </div>
                  </div>
                </div>
              )}

              <Button
                variant="primary"
                size="md"
                onClick={() =>
                  onAskCopilot(
                    `Разбери выпуск облигации ${selectedBond.short_name} (${selectedBond.secid}, ISIN ${selectedBond.isin}): тип ${bondTypeLabel(selectedBond.bond_type)}, рейтинг ${selectedBond.credit_tier}, YTM ${formatPercent(selectedBond.ytm_pct, false, 2)}, купон ${formatPercent(selectedBond.coupon_rate_pct, false, 2)}, погашение через ${formatDecimalNoPercent(selectedBond.years_to_maturity, 2)} лет, спред к КС ${formatSpreadBps(selectedBond.spread_to_key_rate_bps)}. Стоит ли покупать на ${lotsInput} лотов?`,
                  )
                }
                data-testid="bond-ask-copilot-btn"
                className="mt-auto w-full"
              >
                <Sparkles className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
                <span>Разобрать выпуск в Copilot</span>
              </Button>
            </>
          )}
        </div>
      </aside>
    </section>
  );
}
