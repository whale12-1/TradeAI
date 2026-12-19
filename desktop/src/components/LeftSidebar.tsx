import { useMemo, useState } from "react";
import { RotateCcw, Search } from "lucide-react";
import {
  decimalSign,
  formatPercent,
  formatPrice,
  formatRub,
  formatSignedRub,
} from "../lib/format";
import type { BrokerMode, MarketRegimeView, PortfolioSummary, Quote, RegimeId } from "../types/api";

type SidebarTab = "portfolio" | "watchlist";

const REGIME_DOT_COLORS: Record<RegimeId, string> = {
  calm_trend_up: "bg-emerald-400",
  calm_trend_down: "bg-rose-400",
  choppy_range: "bg-amber-400",
  high_vol_stress: "bg-sky-400",
};

interface LeftSidebarProps {
  quotes: Quote[];
  portfolio: PortfolioSummary | null;
  brokerMode: BrokerMode;
  activeTicker: string;
  resetBusy: boolean;
  regimes?: Record<string, MarketRegimeView>;
  onSelectTicker: (ticker: string) => void;
  onResetPaper: () => void;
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
}: LeftSidebarProps) {
  const [tab, setTab] = useState<SidebarTab>("watchlist");
  const [search, setSearch] = useState("");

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

  const unrealizedSign = decimalSign(portfolio?.unrealized_pnl_rub);

  return (
    <aside className="w-[250px] shrink-0 border-r border-[#1e2937] bg-[#10151d] flex flex-col min-h-0 overflow-hidden">
      {/* Tabs */}
      <div className="h-[36px] shrink-0 border-b border-[#1e2937] grid grid-cols-2 text-[12px] font-medium">
        <button
          type="button"
          onClick={() => setTab("portfolio")}
          className={`transition-colors cursor-pointer border-b-2 ${
            tab === "portfolio"
              ? "border-emerald-500 text-[#e6edf3] bg-[#141b24]"
              : "border-transparent text-[#8b9bb0] hover:text-[#e6edf3]"
          }`}
          data-testid="tab-portfolio"
        >
          Портфель
        </button>
        <button
          type="button"
          onClick={() => setTab("watchlist")}
          className={`transition-colors cursor-pointer border-b-2 ${
            tab === "watchlist"
              ? "border-emerald-500 text-[#e6edf3] bg-[#141b24]"
              : "border-transparent text-[#8b9bb0] hover:text-[#e6edf3]"
          }`}
          data-testid="tab-watchlist"
        >
          Watchlist
        </button>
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
        <div className="flex-1 min-h-0 overflow-y-auto divide-y divide-[#1e2937]/60" data-testid="watchlist-list">
          {filteredQuotes.length === 0 ? (
            <div className="p-4 text-[12px] text-[#5d6d82] text-center">
              {quotes.length === 0 ? "Загрузка котировок MOEX…" : "Тикеры не найдены"}
            </div>
          ) : (
            filteredQuotes.map((q) => {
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
            })
          )}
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
        <span className="font-num">{tab === "watchlist" ? filteredQuotes.length : filteredPositions.length} поз.</span>
      </div>
    </aside>
  );
}
