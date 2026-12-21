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
  calm_trend_down: "bg-red-400",
  choppy_range: "bg-amber-400",
  high_vol_stress: "bg-[#3B82F6]",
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
    return { label: "FORTS", cls: "bg-[var(--color-warn-tint)] text-[#F59E0B]" };
  }
  if (item.asset_class === "bond") {
    return {
      label: item.board === "TQOB" ? "ОФЗ" : "Облиг.",
      cls: "bg-[var(--color-accent-tint)] text-[#93C5FD]",
    };
  }
  return { label: item.board || "TQBR", cls: "bg-white/[0.06] text-[var(--text-secondary)]" };
}

function orbBadge(signal: OrbSignal): { label: string; className: string } {
  if (signal === "BREAKOUT_UP") {
    return {
      label: "↑ ORB",
      className: "bg-[var(--color-up-tint)] text-[#22C55E]",
    };
  }
  if (signal === "BREAKOUT_DOWN") {
    return {
      label: "↓ ORB",
      className: "bg-[var(--color-down-tint)] text-[#EF4444]",
    };
  }
  if (signal === "INSIDE") {
    return {
      label: "в диапазоне",
      className: "bg-white/[0.04] text-[var(--text-secondary)]",
    };
  }
  return {
    label: "—",
    className: "bg-white/[0.03] text-[var(--text-muted)]",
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
        ? "text-[#22C55E]"
        : chgSign === -1
          ? "text-[#EF4444]"
          : "text-[var(--text-secondary)]";
    return (
      <button
        key={q.ticker}
        type="button"
        onClick={() => onSelectTicker(q.ticker)}
        data-testid={`watchlist-row-${q.ticker}`}
        className={`relative w-full px-2.5 py-1.5 flex items-center justify-between text-left transition-colors cursor-pointer ${
          isSelected
            ? "bg-[var(--bg-elevated)]"
            : "hover:bg-[var(--bg-hover)]"
        }`}
      >
        {isSelected && (
          <span className="absolute left-0 top-0 bottom-0 w-[2px] bg-[var(--color-accent)]" />
        )}
        <div className="min-w-0 pr-2 pl-0.5">
          <div className="flex items-center gap-1.5">
            <span className="text-[12px] font-semibold text-[var(--text-primary)]">{q.ticker}</span>
            {regimes?.[q.ticker] && (() => {
              const regime = regimes[q.ticker]!;
              const dotClass = REGIME_DOT_COLORS[regime.regime] ?? "bg-[#71717A]";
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
                className="text-[9px] px-1 py-px rounded bg-[var(--color-warn-tint)] text-[#F59E0B] font-semibold"
              >
                FORTS
              </span>
            )}
            {q.is_index && (
              <span className="text-[9px] px-1 py-px rounded bg-white/[0.06] text-[var(--text-secondary)] font-medium">
                ИНД
              </span>
            )}
          </div>
          <div className="text-[11px] text-[var(--text-muted)] truncate">{q.name}</div>
        </div>
        <div className="text-right shrink-0">
          <div className="text-[12px] font-num tabular-nums font-medium text-[var(--text-primary)]">
            {formatPrice(q.last_price)}
          </div>
          <div className={`text-[10.5px] font-num tabular-nums font-medium ${chgClass}`}>
            {formatPercent(q.change_pct, true)}
          </div>
        </div>
      </button>
    );
  };

  return (
    <aside className="w-[258px] h-full shrink-0 bg-[var(--bg-surface)] flex flex-col min-h-0 overflow-hidden">
      {/* Flat Segmented Tabs */}
      <div className="px-2 pt-2 pb-1.5 shrink-0 border-b border-[var(--border-subtle)]">
        <div
          className={`rounded-md bg-white/[0.04] p-0.5 grid gap-0.5 text-[11px] font-medium ${
            intradayEnabled ? "grid-cols-3" : "grid-cols-2"
          }`}
        >
          <button
            type="button"
            onClick={() => setTab("portfolio")}
            className={`h-6 rounded transition-colors cursor-pointer whitespace-nowrap px-1 ${
              tab === "portfolio"
                ? "bg-[var(--bg-elevated)] text-[var(--text-primary)]"
                : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
            }`}
            data-testid="tab-portfolio"
          >
            Портфель
          </button>
          <button
            type="button"
            onClick={() => setTab("watchlist")}
            className={`h-6 rounded transition-colors cursor-pointer whitespace-nowrap px-1 ${
              tab === "watchlist"
                ? "bg-[var(--bg-elevated)] text-[var(--text-primary)]"
                : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
            }`}
            data-testid="tab-watchlist"
          >
            Watchlist
          </button>
          {intradayEnabled && (
            <button
              type="button"
              onClick={() => setTab("scanner")}
              className={`h-6 rounded transition-colors cursor-pointer whitespace-nowrap px-1 ${
                tab === "scanner"
                  ? "bg-[var(--bg-elevated)] text-[var(--text-primary)]"
                  : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
              }`}
              data-testid="sidebar-tab-scanner"
            >
              В игре
            </button>
          )}
        </div>
      </div>

      {/* Search */}
      <div className="px-2 py-2 shrink-0 border-b border-[var(--border-subtle)]">
        <div className="relative flex items-center">
          <Search
            className="h-3.5 w-3.5 text-[var(--text-muted)] absolute left-2.5 pointer-events-none"
            strokeWidth={1.5}
          />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Поиск по тикеру или MOEX..."
            aria-label="Поиск тикера"
            className="w-full h-7 pl-8 pr-2.5 rounded-md bg-[var(--bg-elevated)] border border-[var(--border-subtle)] focus:border-[var(--border-strong)] focus:outline-none text-[11.5px] text-[var(--text-primary)] placeholder:text-[var(--text-muted)] transition-colors"
          />
        </div>
      </div>

      {/* Content */}
      {tab === "watchlist" ? (
        <div className="flex-1 min-h-0 overflow-y-auto py-1 divide-y divide-white/[0.03]" data-testid="watchlist-list">
          {filteredQuotes.length === 0 && externalWideResults.length === 0 && !wideLoading ? (
            <div className="p-4 text-[12px] text-[var(--text-muted)] text-center">
              {quotes.length === 0 ? "Загрузка котировок MOEX…" : "Тикеры не найдены"}
            </div>
          ) : (
            <>
              <div>
                {stockQuotes.map((q) => renderQuoteRow(q, false))}
              </div>
              {fortsQuotes.length > 0 && (
                <div className="pt-1" data-testid="watchlist-forts-section">
                  <button
                    type="button"
                    onClick={() => setFortsExpanded((v) => !v)}
                    className="w-full h-7 px-2.5 hover:bg-[var(--bg-hover)] flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-[#F59E0B] cursor-pointer transition-colors"
                    data-testid="watchlist-forts-toggle"
                  >
                    {fortsExpanded ? (
                      <ChevronDown className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
                    ) : (
                      <ChevronRight className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
                    )}
                    <span className="truncate">Вечные фьючерсы FORTS</span>
                    <span className="ml-auto text-[10px] font-num tabular-nums text-[var(--text-muted)]">
                      {fortsQuotes.length}
                    </span>
                  </button>
                  {fortsExpanded && (
                    <div>
                      {fortsQuotes.map((q) => renderQuoteRow(q, true))}
                    </div>
                  )}
                </div>
              )}
              {(wideLoading || externalWideResults.length > 0) && search.trim().length >= 2 && (
                <div className="pt-1" data-testid="sidebar-wide-search-results">
                  <div className="px-2.5 py-1.5 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-[var(--text-secondary)]">
                    {wideLoading ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin shrink-0" strokeWidth={1.5} />
                    ) : (
                      <Globe className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} />
                    )}
                    <span className="truncate">+ Открыть из всего MOEX</span>
                    <span className="ml-auto text-[10px] font-num tabular-nums text-[var(--text-muted)]">
                      {externalWideResults.length}
                    </span>
                  </div>
                  {externalWideResults.length > 0 && (
                    <div>
                      {externalWideResults.map((item) => {
                        const badge = wideClassBadge(item);
                        const chgSign = decimalSign(item.change_pct);
                        const chgCls =
                          chgSign === 1
                            ? "text-[#22C55E]"
                            : chgSign === -1
                              ? "text-[#EF4444]"
                              : "text-[var(--text-secondary)]";
                        return (
                          <button
                            key={`wide-${item.ticker}`}
                            type="button"
                            data-testid={`sidebar-wide-row-${item.ticker}`}
                            onClick={() => {
                              onSelectInstrument?.(item);
                              onSelectTicker(item.ticker);
                            }}
                            className="w-full px-2.5 py-1.5 flex items-center justify-between text-left transition-colors hover:bg-[var(--bg-hover)] cursor-pointer"
                          >
                            <div className="min-w-0 pr-2">
                              <div className="flex items-center gap-1.5">
                                <span className="text-[12px] font-semibold text-[var(--text-primary)]">
                                  {item.ticker}
                                </span>
                                <span
                                  className={`text-[9px] px-1 py-px rounded font-medium ${badge.cls}`}
                                >
                                  {badge.label}
                                </span>
                              </div>
                              <div className="text-[11px] text-[var(--text-muted)] truncate">
                                {item.short_name || item.name}
                              </div>
                            </div>
                            <div className="text-right shrink-0">
                              <div className="text-[11.5px] font-num tabular-nums text-[var(--text-primary)]">
                                {formatPrice(item.last_price)}
                              </div>
                              <div className={`text-[10.5px] font-num tabular-nums ${chgCls}`}>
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
          <div className="px-2 py-2 shrink-0 space-y-1.5 border-b border-[var(--border-subtle)]">
            <div className="flex items-center justify-between gap-1.5 px-0.5">
              <span
                data-testid="scanner-coverage-badge"
                className="text-[10px] font-num tabular-nums text-[var(--text-secondary)] bg-white/[0.04] rounded px-1.5 py-0.5"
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
                  className="h-6 w-6 rounded-md border border-transparent hover:bg-white/[0.06] flex items-center justify-center text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer disabled:opacity-50"
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${scannerLoading ? "animate-spin" : ""}`} strokeWidth={1.5} />
                </button>
              )}
            </div>

            <div className="rounded-md bg-white/[0.04] p-0.5 grid grid-cols-3 gap-0.5">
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
                    className={`h-6 rounded text-[10.5px] font-medium transition-colors cursor-pointer whitespace-nowrap ${
                      active
                        ? "bg-[var(--bg-elevated)] text-[var(--text-primary)]"
                        : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                    }`}
                  >
                    {f.label}
                  </button>
                );
              })}
            </div>
          </div>

          {/* Ranked list */}
          <div className="flex-1 min-h-0 overflow-y-auto py-1" data-testid="scanner-list">
            {scannerLoading && filteredScannerRows.length === 0 ? (
              <div className="p-4 text-[11.5px] text-[var(--text-muted)] text-center">
                Расчёт сканера «В игре»…
              </div>
            ) : filteredScannerRows.length === 0 ? (
              <div className="p-4 text-[11.5px] text-[var(--text-muted)] text-center">
                Нет 1m данных для сканера «В игре». Обновите свечи MOEX.
              </div>
            ) : (
              filteredScannerRows.map((row) => {
                const isSelected = row.ticker === activeTicker;
                const isFutures = row.asset_class === "futures";
                const vwapDevSign = decimalSign(row.vwap_deviation_pct);
                const vwapDevClass =
                  vwapDevSign === 1
                    ? "text-[#22C55E]"
                    : vwapDevSign === -1
                      ? "text-[#EF4444]"
                      : "text-[var(--text-secondary)]";
                const orb = orbBadge(row.orb_signal);
                const turnoverShort = formatCompactRub(row.turnover_rub);
                return (
                  <button
                    key={row.ticker}
                    type="button"
                    onClick={() => onSelectTicker(row.ticker)}
                    data-testid={`scanner-row-${row.ticker}`}
                    className={`relative w-full px-2.5 py-2 text-left transition-colors cursor-pointer ${
                      isSelected
                        ? "bg-[var(--bg-elevated)]"
                        : "hover:bg-[var(--bg-hover)]"
                    }`}
                  >
                    {isSelected && (
                      <span className="absolute left-0 top-0 bottom-0 w-[2px] bg-[var(--color-accent)]" />
                    )}
                    <div className="flex items-center justify-between gap-1.5 pl-0.5">
                      <div className="flex items-center gap-1 min-w-0">
                        <span className="text-[12px] font-semibold text-[var(--text-primary)]">
                          {row.ticker}
                        </span>
                        {isFutures && (
                          <span className="text-[9px] px-1 py-px rounded bg-[var(--color-warn-tint)] text-[#F59E0B] font-semibold shrink-0">
                            FORTS
                          </span>
                        )}
                      </div>
                      <span
                        className="px-1.5 py-px rounded bg-white/[0.06] text-[var(--text-primary)] text-[10px] font-num tabular-nums font-semibold shrink-0"
                        title="In-Play Score"
                      >
                        {formatPrice(row.in_play_score, 1)}
                      </span>
                    </div>
                    <div className="mt-1 pl-0.5 flex items-center justify-between gap-1 text-[10.5px] font-num tabular-nums">
                      <span className="text-[var(--text-secondary)]">
                        RVOL <span className="text-[var(--text-primary)]">{formatRvol(row.rvol)}</span>
                      </span>
                      <span className={vwapDevClass} title="Отклонение от VWAP">
                        VWAP {formatPercent(row.vwap_deviation_pct, true, 2)}
                      </span>
                    </div>
                    <div className="mt-1 pl-0.5 flex items-center justify-between gap-1">
                      <span
                        className={`px-1.5 py-px rounded text-[9.5px] font-medium whitespace-nowrap ${orb.className}`}
                      >
                        {orb.label}
                      </span>
                      <div className="flex items-center gap-1.5 shrink-0 font-num tabular-nums">
                        {turnoverShort && (
                          <span className="text-[9.5px] text-[var(--text-muted)]">{turnoverShort}</span>
                        )}
                        <span className="text-[10.5px] text-[var(--text-secondary)]">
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
          <div className="p-2.5 border-b border-[var(--border-subtle)] space-y-1.5 shrink-0">
            <div className="flex items-center justify-between text-[11px]">
              <span className="text-[var(--text-secondary)]">Свободный кэш</span>
              <span className="font-num tabular-nums text-[var(--text-primary)]">
                {formatRub(portfolio?.cash_rub)}
              </span>
            </div>
            <div className="flex items-center justify-between text-[11px]">
              <span className="text-[var(--text-secondary)]">В бумагах</span>
              <span className="font-num tabular-nums text-[var(--text-primary)]">
                {formatRub(portfolio?.positions_value_rub)}
              </span>
            </div>
            <div className="flex items-center justify-between text-[11px]">
              <span className="text-[var(--text-secondary)]">Нереализ. P&L</span>
              <span
                className={`font-num tabular-nums font-medium ${
                  unrealizedSign === 1
                    ? "text-[#22C55E]"
                    : unrealizedSign === -1
                      ? "text-[#EF4444]"
                      : "text-[var(--text-secondary)]"
                }`}
              >
                {formatSignedRub(portfolio?.unrealized_pnl_rub)}
              </span>
            </div>
            {(portfolio?.free_margin_rub !== undefined ||
              portfolio?.starting_margin_rub !== undefined) && (
              <div
                className="pt-1.5 mt-1 border-t border-[var(--border-subtle)] space-y-1"
                data-testid="portfolio-margin-metrics"
              >
                <div className="flex items-center justify-between text-[10.5px]">
                  <span className="text-[var(--text-secondary)]">Свободное ГО</span>
                  <span
                    data-testid="portfolio-free-margin"
                    className="font-num tabular-nums text-[var(--text-primary)]"
                  >
                    {formatRub(portfolio?.free_margin_rub ?? portfolio?.cash_rub)}
                  </span>
                </div>
                <div className="flex items-center justify-between text-[10.5px]">
                  <span className="text-[var(--text-secondary)]">Плечо / ГО</span>
                  <span
                    data-testid="portfolio-leverage"
                    className="font-num tabular-nums text-[var(--text-secondary)]"
                  >
                    {formatPrice(portfolio?.leverage_ratio ?? "0", 2)}× ·{" "}
                    {formatRub(portfolio?.starting_margin_rub ?? "0")}
                  </span>
                </div>
                {portfolio?.variation_margin_rub &&
                  decimalSign(portfolio.variation_margin_rub) !== 0 && (
                    <div className="flex items-center justify-between text-[10.5px]">
                      <span className="text-[var(--text-secondary)]">Вар. маржа</span>
                      <span
                        data-testid="portfolio-variation-margin"
                        className={`font-num tabular-nums font-medium ${
                          decimalSign(portfolio.variation_margin_rub) === 1
                            ? "text-[#22C55E]"
                            : "text-[#EF4444]"
                        }`}
                      >
                        {formatSignedRub(portfolio.variation_margin_rub)}
                      </span>
                    </div>
                  )}
                {portfolio?.accrued_interest_rub &&
                  decimalSign(portfolio.accrued_interest_rub) !== 0 && (
                    <div className="flex items-center justify-between text-[10.5px]">
                      <span className="text-[var(--text-secondary)]">НКД (облигации)</span>
                      <span
                        data-testid="portfolio-nkd"
                        className="font-num tabular-nums text-[var(--text-primary)]"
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
                className="w-full mt-1 h-7 rounded-md bg-[var(--bg-elevated)] hover:bg-[var(--bg-hover)] text-[11px] font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)] flex items-center justify-center gap-1.5 transition-colors cursor-pointer disabled:opacity-50"
              >
                <RotateCcw className="h-3.5 w-3.5" strokeWidth={1.5} />
                {resetBusy ? "Сброс…" : "Сбросить Paper (1 млн ₽)"}
              </button>
            )}
          </div>

          {/* Positions */}
          <div className="flex-1 min-h-0 overflow-y-auto py-1">
            {filteredPositions.length === 0 ? (
              <div className="p-4 text-[12px] text-[var(--text-muted)] text-center">
                {portfolio ? "Позиций нет" : "Загрузка портфеля…"}
              </div>
            ) : (
              filteredPositions.map((pos) => {
                const isSelected = pos.ticker === activeTicker;
                const uSign = decimalSign(pos.unrealized_pnl);
                const uClass =
                  uSign === 1
                    ? "text-[#22C55E]"
                    : uSign === -1
                      ? "text-[#EF4444]"
                      : "text-[var(--text-secondary)]";
                return (
                  <button
                    key={pos.ticker}
                    type="button"
                    onClick={() => onSelectTicker(pos.ticker)}
                    className={`relative w-full px-2.5 py-1.5 text-left transition-colors cursor-pointer ${
                      isSelected
                        ? "bg-[var(--bg-elevated)]"
                        : "hover:bg-[var(--bg-hover)]"
                    }`}
                  >
                    {isSelected && (
                      <span className="absolute left-0 top-0 bottom-0 w-[2px] bg-[var(--color-accent)]" />
                    )}
                    <div className="flex items-center justify-between pl-0.5">
                      <span className="text-[12px] font-semibold text-[var(--text-primary)]">{pos.ticker}</span>
                      <span className="text-[12px] font-num tabular-nums text-[var(--text-primary)]">
                        {formatRub(pos.market_value)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between mt-0.5 pl-0.5 text-[10.5px] text-[var(--text-secondary)]">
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
      <div className="h-7 shrink-0 border-t border-white/[0.05] px-3 flex items-center justify-between text-[10px] text-[#71717A]">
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
