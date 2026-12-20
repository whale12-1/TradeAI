import { useEffect, useMemo, useState } from "react";
import { ChevronDown, ChevronRight, Globe, Loader2, RefreshCw, RotateCcw, Search } from "lucide-react";
import { searchMarketInstruments } from "../lib/api";
import {
  decimalSign,
  formatPercent,
  formatPrice,
  formatRub,
  formatSignedRub,
} from "../lib/format";
import type {
  BrokerMode,
  IntradayScannerRow,
  MarketRegimeView,
  OrbSignal,
  PortfolioSummary,
  Quote,
  RegimeId,
  UniverseCounts,
  WideInstrument,
} from "../types/api";

type SidebarTab = "portfolio" | "watchlist" | "scanner";
type ScannerAssetFilter = "all" | "stock" | "futures";

const FORTS_TICKERS = new Set(["IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF"]);

const REGIME_DOT_COLORS: Record<RegimeId, string> = {
  calm_trend_up: "bg-emerald-400",
  calm_trend_down: "bg-rose-400",
  choppy_range: "bg-amber-400",
  high_vol_stress: "bg-sky-400",
};

function isFuturesQuote(q: Quote): boolean {
  return q.asset_class === "futures" || q.board === "RFUD" || FORTS_TICKERS.has(q.ticker);
}

function formatRvol(raw: string | null | undefined): string {
  if (raw === null || raw === undefined || raw.trim() === "") {
    return "—";
  }
  const formatted = formatPrice(raw, 2);
  return formatted === "—" ? "—" : `${formatted}x`;
}

/** Pure string-slicing compact RUB formatter (zero JS financial math). */
function formatCompactRub(value: string | number | null | undefined): string | null {
  if (value === null || value === undefined) return null;
  const raw = String(value).trim();
  const match = raw.match(/^([+-]?)(\d+)(?:\.(\d+))?$/);
  if (!match) return null;
  const sign = match[1] === "-" ? "−" : "";
  const intPart = (match[2] ?? "0").replace(/^0+(?=\d)/, "");
  if (intPart === "0") {
    return "0\u00A0₽";
  }
  if (intPart.length >= 10) {
    const whole = intPart.slice(0, -9);
    const frac = intPart.slice(-9, -8);
    return frac && frac !== "0"
      ? `${sign}${whole},${frac}\u00A0млрд\u00A0₽`
      : `${sign}${whole}\u00A0млрд\u00A0₽`;
  }
  if (intPart.length >= 7) {
    const whole = intPart.slice(0, -6);
    const frac = intPart.slice(-6, -5);
    return frac && frac !== "0"
      ? `${sign}${whole},${frac}\u00A0млн\u00A0₽`
      : `${sign}${whole}\u00A0млн\u00A0₽`;
  }
  if (intPart.length >= 4) {
    const whole = intPart.slice(0, -3);
    return `${sign}${whole}\u00A0тыс.\u00A0₽`;
  }
  const formatted = formatRub(raw, 0);
  return formatted === "—" ? null : formatted;
}

function wideClassBadge(item: WideInstrument): { label: string; cls: string } {
  if (item.asset_class === "futures" || item.board === "RFUD") {
    return { label: "FORTS", cls: "bg-amber-500/15 text-amber-300 border-amber-500/25" };
  }
  if (item.asset_class === "bond") {
    return {
      label: item.board === "TQOB" ? "ОФЗ" : "Облиг.",
      cls: "bg-sky-500/15 text-sky-300 border-sky-500/25",
    };
  }
  return { label: item.board || "TQBR", cls: "bg-emerald-500/10 text-emerald-300 border-emerald-500/25" };
}

function orbBadge(signal: OrbSignal): { label: string; className: string } {
  if (signal === "BREAKOUT_UP") {
    return {
      label: "↑ ORB",
      className: "border-emerald-500/35 bg-emerald-500/12 text-emerald-300",
    };
  }
  if (signal === "BREAKOUT_DOWN") {
    return {
      label: "↓ ORB",
      className: "border-rose-500/35 bg-rose-500/12 text-rose-300",
    };
  }
  if (signal === "INSIDE") {
    return {
      label: "в диапазоне",
      className: "border-white/[0.08] bg-white/[0.04] text-[#8b9bb0]",
    };
  }
  return {
    label: "—",
    className: "border-white/[0.06] bg-white/[0.025] text-[#64748b]",
  };
}

interface LeftSidebarProps {
  quotes: Quote[];
  portfolio: PortfolioSummary | null;
  brokerMode: BrokerMode;
  activeTicker: string;
  resetBusy: boolean;
  regimes?: Record<string, MarketRegimeView>;
  onSelectTicker: (ticker: string) => void;
  onSelectInstrument?: (item: WideInstrument) => void;
  universeCounts?: UniverseCounts | null;
  onResetPaper: () => void;
  scannerRows?: IntradayScannerRow[];
  scannerLoading?: boolean;
  scannerFilter?: ScannerAssetFilter;
  onScannerFilterChange?: (f: ScannerAssetFilter) => void;
  onRefreshScanner?: () => void;
  intradayEnabled?: boolean;
}

export function LeftSidebar({
  quotes,
  portfolio,
  brokerMode,
  activeTicker,
  resetBusy,
  regimes,
  onSelectTicker,
  onSelectInstrument,
  universeCounts = null,
  onResetPaper,
  scannerRows = [],
  scannerLoading = false,
  scannerFilter,
  onScannerFilterChange,
  onRefreshScanner,
  intradayEnabled = true,
}: LeftSidebarProps) {
  const [tab, setTab] = useState<SidebarTab>("watchlist");
  const [search, setSearch] = useState("");
  const [fortsExpanded, setFortsExpanded] = useState(true);
  const [internalScannerFilter, setInternalScannerFilter] = useState<ScannerAssetFilter>("all");
  const [wideResults, setWideResults] = useState<WideInstrument[]>([]);
  const [wideLoading, setWideLoading] = useState(false);

  useEffect(() => {
    if (!intradayEnabled && tab === "scanner") {
      setTab("watchlist");
    }
  }, [intradayEnabled, tab]);

  const effectiveScannerFilter = scannerFilter ?? internalScannerFilter;
  const handleFilterChange = (f: ScannerAssetFilter) => {
    if (onScannerFilterChange) {
      onScannerFilterChange(f);
    } else {
      setInternalScannerFilter(f);
    }
  };

  const localTickerSet = useMemo(() => {
    const set = new Set<string>();
    for (const q of quotes) {
      set.add(q.ticker.toUpperCase());
    }
    return set;
  }, [quotes]);

  useEffect(() => {
    const trimmed = search.trim();
    if (tab !== "watchlist" || trimmed.length < 2) {
      setWideResults([]);
      setWideLoading(false);
      return;
    }
    let cancelled = false;
    setWideLoading(true);
    const timer = window.setTimeout(() => {
      Promise.resolve(searchMarketInstruments(trimmed, "all", 10))
        .then((res) => {
          if (cancelled) return;
          const items = Array.isArray(res?.items) ? res.items : [];
          setWideResults(items);
        })
        .catch(() => {
          if (cancelled) return;
          setWideResults([]);
        })
        .finally(() => {
          if (!cancelled) {
            setWideLoading(false);
          }
        });
    }, 180);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [tab, search]);

  const externalWideResults = useMemo(() => {
    return wideResults.filter((item) => !localTickerSet.has(item.ticker.toUpperCase()));
  }, [wideResults, localTickerSet]);

  const normalizedSearch = search.trim().toLowerCase();

  const filteredQuotes = useMemo(() => {
    if (!normalizedSearch) {
      return quotes;
    }
    return quotes.filter(
      (q) =>
        q.ticker.toLowerCase().includes(normalizedSearch) ||
        q.name.toLowerCase().includes(normalizedSearch) ||
        q.sector.toLowerCase().includes(normalizedSearch),
    );
  }, [quotes, normalizedSearch]);

  const { stockQuotes, fortsQuotes } = useMemo(() => {
    const stocks: Quote[] = [];
    const forts: Quote[] = [];
    for (const q of filteredQuotes) {
      if (isFuturesQuote(q)) {
        forts.push(q);
      } else {
        stocks.push(q);
      }
    }
    return { stockQuotes: stocks, fortsQuotes: forts };
  }, [filteredQuotes]);

  const filteredPositions = useMemo(() => {
    const positions = portfolio?.positions ?? [];
    if (!normalizedSearch) {
      return positions;
    }
    return positions.filter(
      (p) =>
        p.ticker.toLowerCase().includes(normalizedSearch) ||
        p.name.toLowerCase().includes(normalizedSearch),
    );
  }, [portfolio, normalizedSearch]);

  const filteredScannerRows = useMemo(() => {
    return scannerRows.filter((row) => {
      if (effectiveScannerFilter !== "all" && row.asset_class !== effectiveScannerFilter) {
        return false;
      }
      if (!normalizedSearch) {
        return true;
      }
      return (
        row.ticker.toLowerCase().includes(normalizedSearch) ||
        row.name.toLowerCase().includes(normalizedSearch)
      );
    });
  }, [scannerRows, effectiveScannerFilter, normalizedSearch]);

  const unrealizedSign = decimalSign(portfolio?.unrealized_pnl_rub);
  const coverageTotal = universeCounts
    ? universeCounts.stocks + universeCounts.futures + universeCounts.bonds
    : null;
  const coverageLabel =
    coverageTotal !== null && coverageTotal > 0 ? `Охват: ${coverageTotal} бумаг` : "Охват: 250+ бумаг";

  const renderQuoteRow = (q: Quote, isForts: boolean) => {
    const isSelected = q.ticker === activeTicker;
    const chgSign = decimalSign(q.change_pct);
    const chgClass =
      chgSign === 1
        ? "text-emerald-400 bg-emerald-500/10"
        : chgSign === -1
          ? "text-rose-400 bg-rose-500/10"
          : "text-[#8b9bb0] bg-white/[0.04]";
    return (
      <button
        key={q.ticker}
        type="button"
        onClick={() => onSelectTicker(q.ticker)}
        data-testid={`watchlist-row-${q.ticker}`}
        className={`relative w-full px-2.5 py-2 rounded-xl flex items-center justify-between text-left transition-all duration-200 ease-out cursor-pointer ${
          isSelected
            ? "bg-white/[0.06] shadow-[inset_0_1px_0_rgba(255,255,255,0.05)]"
            : "hover:bg-white/[0.04]"
        }`}
      >
        {isSelected && (
          <span className="absolute left-0 top-2 bottom-2 w-[2.5px] rounded-full bg-teal-400" />
        )}
        <div className="min-w-0 pr-2 pl-0.5">
          <div className="flex items-center gap-1.5">
            <span className="text-[12px] font-semibold text-[#f1f5f9]">{q.ticker}</span>
            {regimes?.[q.ticker] && (() => {
              const regime = regimes[q.ticker]!;
              const dotClass = REGIME_DOT_COLORS[regime.regime] ?? "bg-[#64748b]";
              return (
                <span
                  data-testid={`regime-dot-${q.ticker}`}
                  title={`${regime.label_ru} (${Math.round(regime.confidence_pct)}%)`}
                  className={`h-1.5 w-1.5 rounded-full shrink-0 ${dotClass}`}
                />
              );
            })()}
            {isForts && (
              <span
                data-testid={`forts-badge-${q.ticker}`}
                className="text-[9px] px-1.5 py-0.5 rounded-md bg-amber-500/15 text-amber-300 border border-amber-500/25 font-semibold"
              >
                FORTS
              </span>
            )}
            {q.is_index && (
              <span className="text-[9px] px-1.5 py-0.5 rounded-md bg-teal-500/15 text-teal-300 font-medium">
                ИНД
              </span>
            )}
          </div>
          <div className="text-[11px] text-[#64748b] truncate">{q.name}</div>
        </div>
        <div className="text-right shrink-0">
          <div className="text-[12px] font-num tabular-nums font-medium text-[#f1f5f9]">
            {formatPrice(q.last_price)}
          </div>
          <div
            className={`inline-block mt-0.5 px-1.5 py-0.5 rounded-md text-[10px] font-num tabular-nums font-medium ${chgClass}`}
          >
            {formatPercent(q.change_pct, true)}
          </div>
        </div>
      </button>
    );
  };

  return (
    <aside className="w-[258px] shrink-0 rounded-2xl bg-[#0d1117]/95 border border-white/[0.06] shadow-[inset_0_1px_0_rgba(255,255,255,0.05)] flex flex-col min-h-0 overflow-hidden">
      {/* Segmented Pill Switcher */}
      <div className="p-2 pb-1.5 shrink-0">
        <div
          className={`rounded-xl bg-white/[0.04] p-1 grid gap-1 text-[11px] font-medium ${
            intradayEnabled ? "grid-cols-3" : "grid-cols-2"
          }`}
        >
          <button
            type="button"
            onClick={() => setTab("portfolio")}
            className={`h-[26px] rounded-lg transition-all duration-200 ease-out cursor-pointer whitespace-nowrap px-1 ${
              tab === "portfolio"
                ? "bg-white/[0.09] text-[#f1f5f9] shadow-[inset_0_1px_0_rgba(255,255,255,0.06)]"
                : "text-[#8b9bb0] hover:text-[#f1f5f9]"
            }`}
            data-testid="tab-portfolio"
          >
            Портфель
          </button>
          <button
            type="button"
            onClick={() => setTab("watchlist")}
            className={`h-[26px] rounded-lg transition-all duration-200 ease-out cursor-pointer whitespace-nowrap px-1 ${
              tab === "watchlist"
                ? "bg-white/[0.09] text-[#f1f5f9] shadow-[inset_0_1px_0_rgba(255,255,255,0.06)]"
                : "text-[#8b9bb0] hover:text-[#f1f5f9]"
            }`}
            data-testid="tab-watchlist"
          >
            Watchlist
          </button>
          {intradayEnabled && (
            <button
              type="button"
              onClick={() => setTab("scanner")}
              className={`h-[26px] rounded-lg transition-all duration-200 ease-out cursor-pointer whitespace-nowrap px-1 ${
                tab === "scanner"
                  ? "bg-white/[0.09] text-[#f1f5f9] shadow-[inset_0_1px_0_rgba(255,255,255,0.06)]"
                  : "text-[#8b9bb0] hover:text-[#f1f5f9]"
              }`}
              data-testid="sidebar-tab-scanner"
            >
              В игре
            </button>
          )}
        </div>
      </div>

      {/* Search */}
      <div className="px-2 pb-2 shrink-0">
        <div className="relative flex items-center">
          <Search className="h-3.5 w-3.5 text-[#64748b] absolute left-2.5 pointer-events-none" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Поиск по тикеру или MOEX..."
            aria-label="Поиск тикера"
            className="w-full h-8 pl-8 pr-2.5 rounded-xl bg-white/[0.04] border border-white/[0.06] focus:border-teal-500/50 focus:bg-white/[0.06] focus:outline-none text-[12px] text-[#f1f5f9] placeholder:text-[#64748b] transition-all duration-200 ease-out"
          />
        </div>
      </div>

      {/* Content */}
      {tab === "watchlist" ? (
        <div className="flex-1 min-h-0 overflow-y-auto px-1.5 pb-1.5 space-y-1" data-testid="watchlist-list">
          {filteredQuotes.length === 0 && externalWideResults.length === 0 && !wideLoading ? (
            <div className="p-4 text-[12px] text-[#64748b] text-center">
              {quotes.length === 0 ? "Загрузка котировок MOEX…" : "Тикеры не найдены"}
            </div>
          ) : (
            <>
              <div className="space-y-0.5">
                {stockQuotes.map((q) => renderQuoteRow(q, false))}
              </div>
              {fortsQuotes.length > 0 && (
                <div className="pt-1.5" data-testid="watchlist-forts-section">
                  <button
                    type="button"
                    onClick={() => setFortsExpanded((v) => !v)}
                    className="w-full h-7 px-2.5 rounded-xl bg-white/[0.025] hover:bg-white/[0.05] flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-amber-300/90 cursor-pointer transition-all duration-200 ease-out"
                    data-testid="watchlist-forts-toggle"
                  >
                    {fortsExpanded ? (
                      <ChevronDown className="h-3 w-3 shrink-0" />
                    ) : (
                      <ChevronRight className="h-3 w-3 shrink-0" />
                    )}
                    <span className="truncate">Вечные фьючерсы FORTS</span>
                    <span className="ml-auto text-[9.5px] font-num tabular-nums text-[#64748b]">
                      {fortsQuotes.length}
                    </span>
                  </button>
                  {fortsExpanded && (
                    <div className="mt-1 space-y-0.5">
                      {fortsQuotes.map((q) => renderQuoteRow(q, true))}
                    </div>
                  )}
                </div>
              )}
              {(wideLoading || externalWideResults.length > 0) && search.trim().length >= 2 && (
                <div className="pt-2" data-testid="sidebar-wide-search-results">
                  <div className="px-2.5 py-1.5 rounded-xl bg-white/[0.025] flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-teal-300/90">
                    {wideLoading ? (
                      <Loader2 className="h-3 w-3 animate-spin shrink-0" />
                    ) : (
                      <Globe className="h-3 w-3 shrink-0" />
                    )}
                    <span className="truncate">+ Открыть из всего MOEX</span>
                    <span className="ml-auto text-[9.5px] font-num tabular-nums text-[#64748b]">
                      {externalWideResults.length}
                    </span>
                  </div>
                  {externalWideResults.length > 0 && (
                    <div className="mt-1 space-y-0.5">
                      {externalWideResults.map((item) => {
                        const badge = wideClassBadge(item);
                        const chgSign = decimalSign(item.change_pct);
                        const chgCls =
                          chgSign === 1
                            ? "text-emerald-400"
                            : chgSign === -1
                              ? "text-rose-400"
                              : "text-[#8b9bb0]";
                        return (
                          <button
                            key={`wide-${item.ticker}`}
                            type="button"
                            data-testid={`sidebar-wide-row-${item.ticker}`}
                            onClick={() => {
                              onSelectInstrument?.(item);
                              onSelectTicker(item.ticker);
                            }}
                            className="w-full px-2.5 py-2 rounded-xl flex items-center justify-between text-left transition-all duration-200 ease-out hover:bg-white/[0.05] cursor-pointer"
                          >
                            <div className="min-w-0 pr-2">
                              <div className="flex items-center gap-1.5">
                                <span className="text-[12px] font-semibold text-[#f1f5f9]">
                                  {item.ticker}
                                </span>
                                <span
                                  className={`text-[9px] px-1.5 py-0.5 rounded-md border font-medium ${badge.cls}`}
                                >
                                  {badge.label}
                                </span>
                              </div>
                              <div className="text-[11px] text-[#64748b] truncate">
                                {item.short_name || item.name}
                              </div>
                            </div>
                            <div className="text-right shrink-0">
                              <div className="text-[11.5px] font-num tabular-nums text-[#f1f5f9]">
                                {formatPrice(item.last_price)}
                              </div>
                              <div className={`text-[10px] font-num tabular-nums ${chgCls}`}>
                                {formatPercent(item.change_pct, true)}
                              </div>
                            </div>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>
              )}
            </>
          )}
        </div>
      ) : tab === "scanner" && intradayEnabled ? (
        <div className="flex-1 min-h-0 flex flex-col overflow-hidden" data-testid="scanner-view">
          {/* Coverage badge + Filter Pills */}
          <div className="px-2 pb-2 shrink-0 space-y-1.5">
            <div className="flex items-center justify-between gap-1.5 px-1">
              <span
                data-testid="scanner-coverage-badge"
                className="text-[10px] font-num tabular-nums text-teal-300/90 bg-teal-500/10 border border-teal-500/20 rounded-lg px-2 py-0.5"
              >
                {coverageLabel}
              </span>
              {onRefreshScanner && (
                <button
                  type="button"
                  onClick={onRefreshScanner}
                  disabled={scannerLoading}
                  data-testid="scanner-refresh-btn"
                  title="Обновить сканер «В игре»"
                  aria-label="Обновить сканер"
                  className="h-6 w-6 rounded-lg bg-white/[0.04] hover:bg-white/[0.08] flex items-center justify-center text-[#8b9bb0] hover:text-[#f1f5f9] cursor-pointer disabled:opacity-50 transition-all duration-200 ease-out"
                >
                  <RefreshCw className={`h-3 w-3 ${scannerLoading ? "animate-spin" : ""}`} />
                </button>
              )}
            </div>

            <div className="rounded-xl bg-white/[0.04] p-1 grid grid-cols-3 gap-1">
              {(
                [
                  { id: "all", label: "Все" },
                  { id: "stock", label: "Акции" },
                  { id: "futures", label: "FORTS" },
                ] as const
              ).map((f) => {
                const active = effectiveScannerFilter === f.id;
                return (
                  <button
                    key={f.id}
                    type="button"
                    onClick={() => handleFilterChange(f.id)}
                    data-testid={`scanner-filter-${f.id}`}
                    className={`h-6 rounded-lg text-[10.5px] font-medium transition-all duration-200 ease-out cursor-pointer whitespace-nowrap ${
                      active
                        ? "bg-white/[0.09] text-[#f1f5f9]"
                        : "text-[#8b9bb0] hover:text-[#f1f5f9]"
                    }`}
                  >
                    {f.label}
                  </button>
                );
              })}
            </div>
          </div>

          {/* Ranked list */}
          <div className="flex-1 min-h-0 overflow-y-auto px-1.5 pb-1.5 space-y-0.5" data-testid="scanner-list">
            {scannerLoading && filteredScannerRows.length === 0 ? (
              <div className="p-4 text-[11.5px] text-[#64748b] text-center">
                Расчёт сканера «В игре»…
              </div>
            ) : filteredScannerRows.length === 0 ? (
              <div className="p-4 text-[11.5px] text-[#64748b] text-center">
                Нет 1m данных для сканера «В игре». Обновите свечи MOEX.
              </div>
            ) : (
              filteredScannerRows.map((row) => {
                const isSelected = row.ticker === activeTicker;
                const isFutures = row.asset_class === "futures";
                const vwapDevSign = decimalSign(row.vwap_deviation_pct);
                const vwapDevClass =
                  vwapDevSign === 1
                    ? "text-emerald-400"
                    : vwapDevSign === -1
                      ? "text-rose-400"
                      : "text-[#8b9bb0]";
                const orb = orbBadge(row.orb_signal);
                const turnoverShort = formatCompactRub(row.turnover_rub);
                return (
                  <button
                    key={row.ticker}
                    type="button"
                    onClick={() => onSelectTicker(row.ticker)}
                    data-testid={`scanner-row-${row.ticker}`}
                    className={`relative w-full px-2.5 py-2 rounded-xl text-left transition-all duration-200 ease-out cursor-pointer ${
                      isSelected
                        ? "bg-white/[0.06] shadow-[inset_0_1px_0_rgba(255,255,255,0.05)]"
                        : "hover:bg-white/[0.04]"
                    }`}
                  >
                    {isSelected && (
                      <span className="absolute left-0 top-2 bottom-2 w-[2.5px] rounded-full bg-teal-400" />
                    )}
                    <div className="flex items-center justify-between gap-1.5 pl-0.5">
                      <div className="flex items-center gap-1 min-w-0">
                        <span className="text-[12px] font-semibold text-[#f1f5f9]">
                          {row.ticker}
                        </span>
                        {isFutures && (
                          <span className="text-[8.5px] px-1 py-0.5 rounded-md bg-amber-500/15 text-amber-300 border border-amber-500/25 font-semibold shrink-0">
                            FORTS
                          </span>
                        )}
                      </div>
                      <span
                        className="px-1.5 py-0.5 rounded-md bg-cyan-500/12 border border-cyan-500/25 text-cyan-300 text-[10px] font-num tabular-nums font-semibold shrink-0"
                        title="In-Play Score"
                      >
                        {formatPrice(row.in_play_score, 1)}
                      </span>
                    </div>
                    <div className="mt-1 pl-0.5 flex items-center justify-between gap-1 text-[10px] font-num tabular-nums">
                      <span className="text-[#8b9bb0]">
                        RVOL <span className="text-[#f1f5f9]">{formatRvol(row.rvol)}</span>
                      </span>
                      <span className={vwapDevClass} title="Отклонение от VWAP">
                        VWAP {formatPercent(row.vwap_deviation_pct, true, 2)}
                      </span>
                    </div>
                    <div className="mt-1 pl-0.5 flex items-center justify-between gap-1">
                      <span
                        className={`px-1.5 py-0.5 rounded-md border text-[9.5px] font-medium whitespace-nowrap ${orb.className}`}
                      >
                        {orb.label}
                      </span>
                      <div className="flex items-center gap-1.5 shrink-0 font-num tabular-nums">
                        {turnoverShort && (
                          <span className="text-[9.5px] text-[#64748b]">{turnoverShort}</span>
                        )}
                        <span className="text-[10.5px] text-[#cbd5e1]">
                          {formatPrice(row.last_price)}
                        </span>
                      </div>
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </div>
      ) : (
        <div className="flex-1 min-h-0 flex flex-col overflow-hidden" data-testid="portfolio-view">
          {/* Account Summary */}
          <div className="mx-2 mb-2 p-2.5 rounded-xl bg-white/[0.025] space-y-1.5 shrink-0">
            <div className="flex items-center justify-between text-[11px]">
              <span className="text-[#8b9bb0]">Свободный кэш</span>
              <span className="font-num tabular-nums text-[#f1f5f9]">
                {formatRub(portfolio?.cash_rub)}
              </span>
            </div>
            <div className="flex items-center justify-between text-[11px]">
              <span className="text-[#8b9bb0]">В бумагах</span>
              <span className="font-num tabular-nums text-[#f1f5f9]">
                {formatRub(portfolio?.positions_value_rub)}
              </span>
            </div>
            <div className="flex items-center justify-between text-[11px]">
              <span className="text-[#8b9bb0]">Нереализ. P&L</span>
              <span
                className={`font-num tabular-nums font-medium ${
                  unrealizedSign === 1
                    ? "text-emerald-400"
                    : unrealizedSign === -1
                      ? "text-rose-400"
                      : "text-[#8b9bb0]"
                }`}
              >
                {formatSignedRub(portfolio?.unrealized_pnl_rub)}
              </span>
            </div>
            {(portfolio?.free_margin_rub !== undefined ||
              portfolio?.starting_margin_rub !== undefined) && (
              <div
                className="pt-1.5 mt-1 border-t border-white/[0.06] space-y-1"
                data-testid="portfolio-margin-metrics"
              >
                <div className="flex items-center justify-between text-[10.5px]">
                  <span className="text-[#8b9bb0]">Свободное ГО</span>
                  <span
                    data-testid="portfolio-free-margin"
                    className="font-num tabular-nums text-[#e6edf3]"
                  >
                    {formatRub(portfolio?.free_margin_rub ?? portfolio?.cash_rub)}
                  </span>
                </div>
                <div className="flex items-center justify-between text-[10.5px]">
                  <span className="text-[#8b9bb0]">Плечо / ГО</span>
                  <span
                    data-testid="portfolio-leverage"
                    className="font-num tabular-nums text-[#cbd5e1]"
                  >
                    {formatPrice(portfolio?.leverage_ratio ?? "0", 2)}× ·{" "}
                    {formatRub(portfolio?.starting_margin_rub ?? "0")}
                  </span>
                </div>
                {portfolio?.variation_margin_rub &&
                  decimalSign(portfolio.variation_margin_rub) !== 0 && (
                    <div className="flex items-center justify-between text-[10.5px]">
                      <span className="text-[#8b9bb0]">Вар. маржа</span>
                      <span
                        data-testid="portfolio-variation-margin"
                        className={`font-num tabular-nums font-medium ${
                          decimalSign(portfolio.variation_margin_rub) === 1
                            ? "text-emerald-400"
                            : "text-rose-400"
                        }`}
                      >
                        {formatSignedRub(portfolio.variation_margin_rub)}
                      </span>
                    </div>
                  )}
                {portfolio?.accrued_interest_rub &&
                  decimalSign(portfolio.accrued_interest_rub) !== 0 && (
                    <div className="flex items-center justify-between text-[10.5px]">
                      <span className="text-[#8b9bb0]">НКД (облигации)</span>
                      <span
                        data-testid="portfolio-nkd"
                        className="font-num tabular-nums text-sky-300"
                      >
                        {formatRub(portfolio.accrued_interest_rub)}
                      </span>
                    </div>
                  )}
              </div>
            )}
            {brokerMode === "paper" && (
              <button
                type="button"
                onClick={onResetPaper}
                disabled={resetBusy}
                data-testid="reset-paper-btn"
                className="w-full mt-1 h-7 rounded-lg bg-white/[0.05] hover:bg-amber-500/15 hover:text-amber-200 text-[11px] font-medium text-[#8b9bb0] flex items-center justify-center gap-1.5 transition-all duration-200 ease-out cursor-pointer disabled:opacity-50"
              >
                <RotateCcw className="h-3 w-3" />
                {resetBusy ? "Сброс…" : "Сбросить Paper (1 млн ₽)"}
              </button>
            )}
          </div>

          {/* Positions */}
          <div className="flex-1 min-h-0 overflow-y-auto px-1.5 pb-1.5 space-y-0.5">
            {filteredPositions.length === 0 ? (
              <div className="p-4 text-[12px] text-[#64748b] text-center">
                {portfolio ? "Позиций нет" : "Загрузка портфеля…"}
              </div>
            ) : (
              filteredPositions.map((pos) => {
                const isSelected = pos.ticker === activeTicker;
                const uSign = decimalSign(pos.unrealized_pnl);
                const uClass =
                  uSign === 1
                    ? "text-emerald-400"
                    : uSign === -1
                      ? "text-rose-400"
                      : "text-[#8b9bb0]";
                return (
                  <button
                    key={pos.ticker}
                    type="button"
                    onClick={() => onSelectTicker(pos.ticker)}
                    className={`relative w-full px-2.5 py-2 rounded-xl text-left transition-all duration-200 ease-out cursor-pointer ${
                      isSelected
                        ? "bg-white/[0.06] shadow-[inset_0_1px_0_rgba(255,255,255,0.05)]"
                        : "hover:bg-white/[0.04]"
                    }`}
                  >
                    {isSelected && (
                      <span className="absolute left-0 top-2 bottom-2 w-[2.5px] rounded-full bg-teal-400" />
                    )}
                    <div className="flex items-center justify-between pl-0.5">
                      <span className="text-[12px] font-semibold text-[#f1f5f9]">{pos.ticker}</span>
                      <span className="text-[12px] font-num tabular-nums text-[#f1f5f9]">
                        {formatRub(pos.market_value)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between mt-0.5 pl-0.5 text-[10px] text-[#8b9bb0]">
                      <span className="font-num tabular-nums">
                        {pos.lots} лот · ср. {formatPrice(pos.avg_price)}
                      </span>
                      <span className={`font-num tabular-nums font-medium ${uClass}`}>
                        {formatSignedRub(pos.unrealized_pnl)} (
                        {formatPercent(pos.unrealized_pnl_pct, true)})
                      </span>
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </div>
      )}

      {/* Footer */}
      <div className="h-7 shrink-0 border-t border-white/[0.05] px-3 flex items-center justify-between text-[10px] text-[#64748b]">
        <span className="truncate">{portfolio?.account_name ?? "MOEX TQBR"}</span>
        <span className="font-num tabular-nums">
          {tab === "watchlist"
            ? `${filteredQuotes.length} тик.`
            : tab === "scanner"
              ? `${filteredScannerRows.length} в игре`
              : `${filteredPositions.length} поз.`}
        </span>
      </div>
    </aside>
  );
}
