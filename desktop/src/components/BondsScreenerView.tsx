import { useCallback, useEffect, useMemo, useRef, useState, type JSX } from "react";
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  RefreshCw,
  Search,
  Sparkles,
} from "lucide-react";
import { calculateBondPurchase, fetchBonds, fetchBondsGCurve, refreshBonds } from "../lib/api";
import { formatPercent, formatRub, toChartNumber } from "../lib/format";
import type { WorkspaceAiSelection } from "../lib/aiContext";
import type {
  BondPurchaseCalc,
  BondSnapshot,
  BondType,
  CreditTier,
  GCurveResponse,
} from "../types/api";
import { BondCalculatorDrawer } from "./bonds/BondCalculatorDrawer";
import { BondGCurveChart } from "./bonds/BondGCurveChart";
import { Badge, Button, Input, SegmentedControl, type BadgeVariant } from "./ui";

export interface BondsScreenerViewProps {
  onAskCopilot: (prompt: string) => void;
  onAiSelectionChange?: (selection: WorkspaceAiSelection | null) => void;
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

export function BondsScreenerView({ onAskCopilot, onAiSelectionChange }: BondsScreenerViewProps): JSX.Element {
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
  const [pricePctInput, setPricePctInput] = useState("");
  const [commissionInput, setCommissionInput] = useState("0,05");
  const [calcResult, setCalcResult] = useState<BondPurchaseCalc | null>(null);
  const [calcLoading, setCalcLoading] = useState(false);
  const [calcError, setCalcError] = useState<string | null>(null);
  const [gcurve, setGcurve] = useState<GCurveResponse | null>(null);
  const [gcurveLoading, setGcurveLoading] = useState(false);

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
  const gcurveAbortRef = useRef<AbortController | null>(null);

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

  const loadGCurve = useCallback(async (forceRefresh = false) => {
    gcurveAbortRef.current?.abort();
    const controller = new AbortController();
    gcurveAbortRef.current = controller;
    setGcurveLoading(true);
    try {
      const res = await fetchBondsGCurve(forceRefresh, controller.signal);
      if (!controller.signal.aborted) {
        setGcurve(res);
      }
    } catch {
      // Safe silent fallback if gcurve endpoint unavailable in offline tests
    } finally {
      if (!controller.signal.aborted) {
        setGcurveLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    void loadBonds();
  }, [loadBonds]);

  useEffect(() => {
    void loadGCurve(false);
  }, [loadGCurve]);

  useEffect(() => {
    return () => {
      bondsAbortRef.current?.abort();
      calcAbortRef.current?.abort();
      gcurveAbortRef.current?.abort();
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

  useEffect(() => {
    const point = gcurve?.bonds.find((item) => item.secid === selectedBond?.secid);
    onAiSelectionChange?.(
      selectedBond && point
        ? {
            kind: "bond",
            secid: selectedBond.secid,
            short_name: selectedBond.short_name,
            ytm_pct: selectedBond.ytm_pct,
            g_spread_bps: point.g_spread_bps,
            duration_years: selectedBond.duration_years,
          }
        : null,
    );
    return () => onAiSelectionChange?.(null);
  }, [gcurve?.bonds, onAiSelectionChange, selectedBond]);

  useEffect(() => {
    if (selectedBond) {
      setPricePctInput(selectedBond.price_pct.replace(".", ","));
    } else {
      setPricePctInput("");
    }
    // Reset override only when selected issue changes
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedBond?.secid]);

  const selectedBondPricePct = selectedBond?.price_pct ?? null;

  const runCalculation = useCallback(
    async (secid: string, rawLots: string, rawComm: string, rawPricePct?: string) => {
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
        const priceOverride = rawPricePct ? normalizeDecimalParam(rawPricePct) : undefined;
        const selectedPriceNorm = selectedBondPricePct
          ? normalizeDecimalParam(selectedBondPricePct)
          : undefined;
        const includePriceOverride = Boolean(priceOverride && priceOverride !== selectedPriceNorm);
        const res = await calculateBondPurchase(
          {
            secid,
            lots: parsedLots,
            commission_pct: comm ?? null,
            ...(includePriceOverride ? { price_pct: priceOverride } : {}),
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
    [selectedBondPricePct],
  );

  useEffect(() => {
    if (!selectedSecid) {
      setCalcResult(null);
      setCalcError(null);
      return;
    }
    const timer = window.setTimeout(() => {
      void runCalculation(selectedSecid, lotsInput, commissionInput, pricePctInput);
    }, 100);
    return () => window.clearTimeout(timer);
  }, [selectedSecid, lotsInput, commissionInput, pricePctInput, runCalculation]);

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
        {/* Toolbar — clean 2-row aligned h-7 layout without ragged wrapping */}
        <div className="shrink-0 border-b border-[var(--border-subtle)] px-3 py-1.5 flex flex-col gap-1.5">
          <div className="flex items-center justify-between gap-2 min-w-0">
            <SegmentedControl
              value={bondType}
              options={BOND_TYPE_OPTIONS}
              onChange={setBondType}
              ariaLabel="Тип облигации"
            />

            <Button
              variant="secondary"
              size="sm"
              onClick={() => void handleRefreshFromMoex()}
              disabled={refreshing}
              data-testid="bonds-refresh-btn"
              className="h-7 whitespace-nowrap shrink-0"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`} strokeWidth={1.5} />
              <span>Обновить</span>
            </Button>
          </div>

          <div className="flex items-center gap-2 min-w-0">
            <label className="h-7 flex items-center gap-1.5 text-[10.5px] text-[var(--text-secondary)] whitespace-nowrap shrink-0">
              <span>YTM ≥</span>
              <Input
                type="text"
                uiSize="sm"
                inputMode="decimal"
                value={minYtmInput}
                onChange={(e) => setMinYtmInput(e.target.value)}
                placeholder="18%"
                data-testid="bonds-min-ytm-input"
                className="h-7 w-[52px] text-right font-num"
              />
            </label>

            <label className="h-7 flex items-center gap-1.5 text-[10.5px] text-[var(--text-secondary)] whitespace-nowrap shrink-0">
              <span>До, лет</span>
              <Input
                type="text"
                uiSize="sm"
                inputMode="decimal"
                value={maxYearsInput}
                onChange={(e) => setMaxYearsInput(e.target.value)}
                placeholder="5"
                data-testid="bonds-max-years-input"
                className="h-7 w-[46px] text-right font-num"
              />
            </label>

            <div className="relative flex items-center flex-1 min-w-[140px] max-w-[260px] ml-auto">
              <Search
                className="h-3.5 w-3.5 text-[var(--text-muted)] absolute left-2.5 pointer-events-none"
                strokeWidth={1.5}
              />
              <Input
                type="text"
                uiSize="sm"
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
                placeholder="ОФЗ, ISIN, эмитент…"
                data-testid="bonds-search-input"
                className="h-7 w-full pl-8"
              />
            </div>
          </div>
        </div>

        {/* Stage 19B: Interactive OFZ G-Curve Chart */}
        <BondGCurveChart
          data={gcurve}
          loading={gcurveLoading}
          selectedSecid={selectedSecid}
          onSelectBond={(secid) => setSelectedSecid(secid)}
          onRefresh={() => void loadGCurve(true)}
        />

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
                  <th className="h-8 px-2 text-right font-medium whitespace-nowrap hidden 2xl:table-cell">
                    G-spread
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
                  <th className="h-8 px-2 text-right font-medium whitespace-nowrap">ИИ</th>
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
                          <span className="font-medium text-[#FAFAFA] truncate max-w-[140px]">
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
                      <td
                        className={`px-2 text-right font-num tabular-nums whitespace-nowrap hidden 2xl:table-cell ${
                          (bond.g_spread_bps ?? bond.spread_to_key_rate_bps) > 0
                            ? "text-[#22C55E]"
                            : "text-[#71717A]"
                        }`}
                      >
                        {formatSpreadBps(bond.g_spread_bps ?? bond.spread_to_key_rate_bps)}
                      </td>
                      <td className="px-3 text-right font-num tabular-nums text-[#71717A] whitespace-nowrap">
                        {formatRub(bond.turnover_rub, 0)}
                      </td>
                      <td
                        className="px-2 text-right whitespace-nowrap"
                        onClick={(e) => e.stopPropagation()}
                      >
                        <button
                          type="button"
                          data-testid={`bond-action-copilot-${bond.secid}`}
                          title={`Спросить ИИ про ${bond.secid}`}
                          aria-label={`Спросить ИИ про ${bond.secid}`}
                          onClick={() =>
                            onAskCopilot(
                              `Разбери облигацию ${bond.secid} (${bond.short_name}): цена ${formatPercent(bond.price_pct, false, 2)}, YTM ${formatPercent(bond.ytm_pct, false, 2)}, купон ${formatPercent(bond.coupon_rate_pct, false, 2)}, НКД ${formatRub(bond.accrued_interest_rub, 2)}, срок ${formatDecimalNoPercent(bond.years_to_maturity, 2)} л., G-spread ${formatSpreadBps(bond.g_spread_bps ?? bond.spread_to_key_rate_bps)}. Какие ключевые риски?`,
                            )
                          }
                          className="h-6 w-6 rounded-md border border-transparent hover:bg-white/[0.08] text-[var(--text-muted)] hover:text-[var(--color-accent)] inline-flex items-center justify-center cursor-pointer transition-colors"
                        >
                          <Sparkles className="h-3.5 w-3.5" strokeWidth={1.5} />
                        </button>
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

      {/* Right: Interactive Bond Calculator Drawer (Stage 19B) */}
      <BondCalculatorDrawer
        bond={selectedBond}
        lotsInput={lotsInput}
        pricePctInput={pricePctInput}
        commissionInput={commissionInput}
        calcResult={calcResult}
        calcLoading={calcLoading}
        calcError={calcError}
        onChangeLots={setLotsInput}
        onChangePricePct={setPricePctInput}
        onChangeCommission={setCommissionInput}
        onRecalculate={() => {
          if (selectedBond) {
            void runCalculation(selectedBond.secid, lotsInput, commissionInput, pricePctInput);
          }
        }}
        onAskCopilot={onAskCopilot}
      />
    </section>
  );
}
