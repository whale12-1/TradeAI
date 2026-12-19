import { useEffect, useMemo, useState } from "react";
import { ChevronDown, ChevronRight, RefreshCw, RotateCcw, Search } from "lucide-react";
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

function orbBadge(signal: OrbSignal): { label: string; className: string } {
  if (signal === "BREAKOUT_UP") {
    return {
      label: "↑ ORB",
      className: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
    };
  }
  if (signal === "BREAKOUT_DOWN") {
    return {
      label: "↓ ORB",
      className: "border-rose-500/40 bg-rose-500/15 text-rose-300",
    };
  }
  if (signal === "INSIDE") {
    return {
      label: "в диапазоне",
      className: "border-[#2a384b] bg-[#141b24] text-[#8b9bb0]",
    };
  }
  return {
    label: "—",
    className: "border-[#1e2937] bg-[#090c10] text-[#5d6d82]",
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

  const renderQuoteRow = (q: Quote, isForts: boolean) => {
    const isSelected = q.ticker === activeTicker;
    const chgSign = decimalSign(q.change_pct);
    const chgClass =
      chgSign === 1
        ? "text-emerald-400 bg-emerald-500/10"
        : chgSign === -1
          ? "text-red-400 bg-red-500/10"
          : "text-[#8b9bb0] bg-[#141b24]";
    return (
      <button
        key={q.ticker}
        type="button"
        onClick={() => onSelectTicker(q.ticker)}
        data-testid={`watchlist-row-${q.ticker}`}
        className={`w-full px-2.5 py-2 flex items-center justify-between text-left transition-colors cursor-pointer border-l-2 ${
          isSelected
            ? "bg-[#141b24] border-l-emerald-500"
            : "border-l-transparent hover:bg-[#141b24]/60"
        }`}
      >
        <div className="min-w-0 pr-2">
          <div className="flex items-center gap-1.5">
            <span className="text-[12px] font-semibold text-[#e6edf3]">
              {q.ticker}
            </span>
            {regimes?.[q.ticker] && (() => {
              const regime = regimes[q.ticker]!;
              const dotClass = REGIME_DOT_COLORS[regime.regime] ?? "bg-[#5d6d82]";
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
                className="text-[9px] px-1 py-0.5 rounded bg-amber-500/15 text-amber-300 border border-amber-500/30 font-semibold"
              >
                FORTS
              </span>
            )}
            {q.is_index && (
              <span className="text-[9px] px-1 py-0.5 rounded bg-teal-500/15 text-teal-300 font-medium">
                ИНД
              </span>
            )}
          </div>
          <div className="text-[11px] text-[#5d6d82] truncate">{q.name}</div>
        </div>
        <div className="text-right shrink-0">
          <div className="text-[12px] font-num font-medium text-[#e6edf3]">
            {formatPrice(q.last_price)}
          </div>
          <div className={`inline-block mt-0.5 px-1.5 py-0.2 rounded text-[10px] font-num font-medium ${chgClass}`}>
            {formatPercent(q.change_pct, true)}
          </div>
        </div>
      </button>
    );
  };

  return (
    <aside className="w-[250px] shrink-0 border-r border-[rgba(148,163,184,0.12)] bg-[#0e1319] flex flex-col min-h-0 overflow-hidden">
      {/* Tabs */}
      <div
        className={`h-[36px] shrink-0 border-b border-[rgba(148,163,184,0.12)] grid text-[11px] font-medium ${
          intradayEnabled ? "grid-cols-3" : "grid-cols-2"
        }`}
      >
        <button
          type="button"
          onClick={() => setTab("portfolio")}
          className={`transition-colors cursor-pointer border-b-2 whitespace-nowrap px-1 ${
            tab === "portfolio"
              ? "border-teal-400 text-[#f1f5f9] bg-[#131a22]"
              : "border-transparent text-[#8b9bb0] hover:text-[#f1f5f9]"
          }`}
          data-testid="tab-portfolio"
        >
          Портфель
        </button>
        <button
          type="button"
          onClick={() => setTab("watchlist")}
          className={`transition-colors cursor-pointer border-b-2 whitespace-nowrap px-1 ${
            tab === "watchlist"
              ? "border-teal-400 text-[#f1f5f9] bg-[#131a22]"
              : "border-transparent text-[#8b9bb0] hover:text-[#f1f5f9]"
          }`}
          data-testid="tab-watchlist"
        >
          Watchlist
        </button>
        {intradayEnabled && (
          <button
            type="button"
            onClick={() => setTab("scanner")}
            className={`transition-colors cursor-pointer border-b-2 whitespace-nowrap px-1 ${
              tab === "scanner"
                ? "border-teal-400 text-[#f1f5f9] bg-[#131a22]"
                : "border-transparent text-[#8b9bb0] hover:text-[#f1f5f9]"
            }`}
            data-testid="sidebar-tab-scanner"
          >
            В игре
          </button>
        )}
      </div>

      {/* Search */}
      <div className="p-2 shrink-0 border-b border-[#1e2937]">
        <div className="relative flex items-center">
          <Search className="h-3.5 w-3.5 text-[#5d6d82] absolute left-2 pointer-events-none" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Поиск тикера..."
            aria-label="Поиск тикера"
            className="w-full h-7 pl-7 pr-2 rounded bg-[#090c10] border border-[#1e2937] focus:border-teal-500/60 focus:outline-none text-[12px] text-[#e6edf3] placeholder:text-[#5d6d82]"
          />
        </div>
      </div>

      {/* Content */}
      {tab === "watchlist" ? (
        <div className="flex-1 min-h-0 overflow-y-auto" data-testid="watchlist-list">
          {filteredQuotes.length === 0 ? (
            <div className="p-4 text-[12px] text-[#5d6d82] text-center">
              {quotes.length === 0 ? "Загрузка котировок MOEX…" : "Тикеры не найдены"}
            </div>
          ) : (
            <>
              <div className="divide-y divide-[#1e2937]/60">
                {stockQuotes.map((q) => renderQuoteRow(q, false))}
              </div>
              {fortsQuotes.length > 0 && (
                <div className="border-t border-[#1e2937]" data-testid="watchlist-forts-section">
                  <button
                    type="button"
                    onClick={() => setFortsExpanded((v) => !v)}
                    className="w-full h-7 px-2.5 bg-[#0c1118] hover:bg-[#141b24] flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-amber-300/90 cursor-pointer border-b border-[#1e2937]/60"
                    data-testid="watchlist-forts-toggle"
                  >
                    {fortsExpanded ? (
                      <ChevronDown className="h-3 w-3 shrink-0" />
                    ) : (
                      <ChevronRight className="h-3 w-3 shrink-0" />
                    )}
                    <span className="truncate">Вечные фьючерсы FORTS</span>
                    <span className="ml-auto text-[9.5px] font-num text-[#5d6d82]">
                      {fortsQuotes.length}
                    </span>
                  </button>
                  {fortsExpanded && (
                    <div className="divide-y divide-[#1e2937]/60">
                      {fortsQuotes.map((q) => renderQuoteRow(q, true))}
                    </div>
                  )}
                </div>
              )}
            </>
          )}
        </div>
      ) : tab === "scanner" && intradayEnabled ? (
        <div className="flex-1 min-h-0 flex flex-col overflow-hidden" data-testid="scanner-view">
          {/* Filter Pills */}
          <div className="px-2 py-1.5 shrink-0 border-b border-[#1e2937] bg-[#0c1118] flex items-center gap-1">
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
                  className={`h-6 px-2 rounded text-[10.5px] font-medium border transition-colors cursor-pointer whitespace-nowrap ${
                    active
                      ? "border-emerald-500/50 bg-emerald-500/20 text-emerald-300"
                      : "border-[#1e2937] bg-[#090c10] text-[#8b9bb0] hover:text-[#e6edf3]"
                  }`}
                >
                  {f.label}
                </button>
              );
            })}
            {onRefreshScanner && (
              <button
                type="button"
                onClick={onRefreshScanner}
                disabled={scannerLoading}
                data-testid="scanner-refresh-btn"
                title="Обновить сканер «В игре»"
                aria-label="Обновить сканер"
                className="ml-auto h-6 w-6 rounded border border-[#1e2937] bg-[#090c10] hover:border-teal-500/40 flex items-center justify-center text-[#8b9bb0] hover:text-[#e6edf3] cursor-pointer disabled:opacity-50"
              >
                <RefreshCw className={`h-3 w-3 ${scannerLoading ? "animate-spin" : ""}`} />
              </button>
            )}
          </div>

          {/* Ranked list */}
          <div className="flex-1 min-h-0 overflow-y-auto divide-y divide-[#1e2937]/60" data-testid="scanner-list">
            {scannerLoading && filteredScannerRows.length === 0 ? (
              <div className="p-4 text-[11.5px] text-[#5d6d82] text-center">
                Расчёт сканера «В игре»…
              </div>
            ) : filteredScannerRows.length === 0 ? (
              <div className="p-4 text-[11.5px] text-[#5d6d82] text-center">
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
                return (
                  <button
                    key={row.ticker}
                    type="button"
                    onClick={() => onSelectTicker(row.ticker)}
                    data-testid={`scanner-row-${row.ticker}`}
                    className={`w-full px-2.5 py-2 text-left transition-colors cursor-pointer border-l-2 ${
                      isSelected
                        ? "bg-[#141b24] border-l-emerald-500"
                        : "border-l-transparent hover:bg-[#141b24]/60"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-1.5">
                      <div className="flex items-center gap-1 min-w-0">
                        <span className="text-[12px] font-semibold text-[#e6edf3]">
                          {row.ticker}
                        </span>
                        {isFutures && (
                          <span className="text-[8.5px] px-1 py-0.2 rounded bg-amber-500/15 text-amber-300 border border-amber-500/30 font-semibold shrink-0">
                            FORTS
                          </span>
                        )}
                      </div>
                      <span
                        className="px-1.5 py-0.2 rounded bg-cyan-500/15 border border-cyan-500/35 text-cyan-300 text-[10px] font-num font-semibold shrink-0"
                        title="In-Play Score"
                      >
                        {formatPrice(row.in_play_score, 1)}
                      </span>
                    </div>
                    <div className="mt-1 flex items-center justify-between gap-1 text-[10px] font-num">
                      <span className="text-[#8b9bb0]">
                        RVOL <span className="text-[#e6edf3]">{formatRvol(row.rvol)}</span>
                      </span>
                      <span className={vwapDevClass} title="Отклонение от VWAP">
                        VWAP {formatPercent(row.vwap_deviation_pct, true, 2)}
                      </span>
                    </div>
                    <div className="mt-1 flex items-center justify-between gap-1">
                      <span
                        className={`px-1.5 py-0.2 rounded border text-[9.5px] font-medium whitespace-nowrap ${orb.className}`}
                      >
                        {orb.label}
                      </span>
                      <span className="text-[10.5px] font-num text-[#c9d4e3]">
                        {formatPrice(row.last_price)}
                      </span>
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
          <div className="p-2.5 border-b border-[#1e2937] bg-[#090c10]/50 space-y-1.5 shrink-0">
            <div className="flex items-center justify-between text-[11px]">
              <span className="text-[#8b9bb0]">Свободный кэш</span>
              <span className="font-num text-[#e6edf3]">{formatRub(portfolio?.cash_rub)}</span>
            </div>
            <div className="flex items-center justify-between text-[11px]">
              <span className="text-[#8b9bb0]">В бумагах</span>
              <span className="font-num text-[#e6edf3]">{formatRub(portfolio?.positions_value_rub)}</span>
            </div>
            <div className="flex items-center justify-between text-[11px]">
              <span className="text-[#8b9bb0]">Нереализ. P&L</span>
              <span
                className={`font-num font-medium ${
                  unrealizedSign === 1
                    ? "text-emerald-400"
                    : unrealizedSign === -1
                      ? "text-red-400"
                      : "text-[#8b9bb0]"
                }`}
              >
                {formatSignedRub(portfolio?.unrealized_pnl_rub)}
              </span>
            </div>
            {brokerMode === "paper" && (
              <button
                type="button"
                onClick={onResetPaper}
                disabled={resetBusy}
                data-testid="reset-paper-btn"
                className="w-full mt-1 h-7 rounded border border-[#1e2937] bg-[#141b24] hover:border-amber-500/40 hover:text-amber-200 text-[11px] font-medium text-[#8b9bb0] flex items-center justify-center gap-1.5 transition-colors cursor-pointer disabled:opacity-50"
              >
                <RotateCcw className="h-3 w-3" />
                {resetBusy ? "Сброс…" : "Сбросить Paper (1 млн ₽)"}
              </button>
            )}
          </div>

          {/* Positions */}
          <div className="flex-1 min-h-0 overflow-y-auto divide-y divide-[#1e2937]/60">
            {filteredPositions.length === 0 ? (
              <div className="p-4 text-[12px] text-[#5d6d82] text-center">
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
                      ? "text-red-400"
                      : "text-[#8b9bb0]";
                return (
                  <button
                    key={pos.ticker}
                    type="button"
                    onClick={() => onSelectTicker(pos.ticker)}
                    className={`w-full px-2.5 py-2 text-left transition-colors cursor-pointer border-l-2 ${
                      isSelected
                        ? "bg-[#141b24] border-l-emerald-500"
                        : "border-l-transparent hover:bg-[#141b24]/60"
                    }`}
                  >
                    <div className="flex items-center justify-between">
                      <span className="text-[12px] font-semibold text-[#e6edf3]">{pos.ticker}</span>
                      <span className="text-[12px] font-num text-[#e6edf3]">
                        {formatRub(pos.market_value)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between mt-0.5 text-[10px] text-[#8b9bb0]">
                      <span className="font-num">
                        {pos.lots} лот · ср. {formatPrice(pos.avg_price)}
                      </span>
                      <span className={`font-num font-medium ${uClass}`}>
                        {formatSignedRub(pos.unrealized_pnl)} ({formatPercent(pos.unrealized_pnl_pct, true)})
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
      <div className="h-[26px] shrink-0 border-t border-[#1e2937] px-2.5 flex items-center justify-between text-[10px] text-[#5d6d82]">
        <span className="truncate">{portfolio?.account_name ?? "MOEX TQBR"}</span>
        <span className="font-num">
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
