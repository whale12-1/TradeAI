import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Columns2 } from "lucide-react";
import { fetchCandles } from "../lib/api";
import { formatPrice } from "../lib/format";
import type { Candle, LinkGroup, Timeframe } from "../types/api";
import { CandleChart } from "./CandleChart";

const DEFAULT_COMPANION_TICKERS: readonly string[] = ["IMOEXF", "CNY"];

export interface MultiChartViewProps {
  ticker: string;
  timeframe: Timeframe;
  mainChart: ReactNode;
  companionTicker?: string;
  companionOptions?: readonly string[];
  onChangeCompanionTicker?: (ticker: string) => void;
  onSelectTicker?: (ticker: string) => void;
  linkGroup?: LinkGroup;
  onChangeLinkGroup?: (group: LinkGroup) => void;
}

/**
 * Stage 10 QUIK-style "multi-chart" container: the working ticker plus a compact
 * companion chart (IMOEXF / CNY) sharing the same timeframe. Mounted only when
 * the `multi_chart` module is enabled.
 */
export function MultiChartView({
  ticker,
  timeframe,
  mainChart,
  companionTicker = "IMOEXF",
  companionOptions = DEFAULT_COMPANION_TICKERS,
  onChangeCompanionTicker,
  onSelectTicker,
  linkGroup = "none",
  onChangeLinkGroup,
}: MultiChartViewProps) {
  const [split, setSplit] = useState(false);
  const [companion, setCompanion] = useState(companionTicker);
  const [companionCandles, setCompanionCandles] = useState<Candle[]>([]);
  const [companionLoading, setCompanionLoading] = useState(false);
  const [companionError, setCompanionError] = useState<string | null>(null);

  useEffect(() => {
    setCompanion(companionTicker);
  }, [companionTicker]);

  const loadCompanion = useCallback(
    async (symbol: string) => {
      if (!symbol) {
        return;
      }
      setCompanionLoading(true);
      setCompanionError(null);
      try {
        const res = await fetchCandles(symbol, timeframe, 240);
        setCompanionCandles(res ?? []);
      } catch (err) {
        setCompanionCandles([]);
        setCompanionError(
          err instanceof Error ? err.message : `Не удалось загрузить ${symbol}`,
        );
      } finally {
        setCompanionLoading(false);
      }
    },
    [timeframe],
  );

  useEffect(() => {
    if (!split) {
      return;
    }
    void loadCompanion(companion);
  }, [companion, loadCompanion, split]);

  const handleCompanionChange = (next: string) => {
    setCompanion(next);
    onChangeCompanionTicker?.(next);
  };

  const options = companionOptions.includes(companion)
    ? companionOptions
    : [companion, ...companionOptions];
  const companionLast =
    companionCandles.length > 0 ? companionCandles[companionCandles.length - 1]?.close : null;

  return (
    <div
      className="flex-1 min-h-0 min-w-0 flex flex-col gap-1.5"
      data-testid="multichart-view"
    >
      <div className="h-[26px] shrink-0 px-2 rounded-xl bg-white/[0.03] border border-white/[0.05] flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 min-w-0">
          <Columns2 className="h-3.5 w-3.5 text-teal-400 shrink-0" />
          <span className="text-[11px] font-medium text-[#f1f5f9] truncate">Мульти-график</span>
          <span className="text-[10px] text-[#5d6d82] truncate">
            синхронный ТФ {timeframe} · {ticker}
          </span>
        </div>
        <div className="flex items-center gap-1.5 shrink-0">
          {onChangeLinkGroup && (
            <select
              aria-label="Цветовая группа мульти-графика"
              data-testid="multichart-link-group"
              value={linkGroup}
              onChange={(e) => onChangeLinkGroup(e.target.value as LinkGroup)}
              className="h-[20px] rounded-md bg-[#0b1017] border border-[#2a384b] text-[10px] text-[#e6edf3] px-1 cursor-pointer"
            >
              <option value="none">Без группы</option>
              <option value="blue">Синий</option>
              <option value="green">Зелёный</option>
              <option value="amber">Янтар.</option>
            </select>
          )}
          <label className="text-[10px] text-[#64748b]" htmlFor="multichart-companion-select">
            Поводырь
          </label>
          <select
            id="multichart-companion-select"
            data-testid="multichart-companion-select"
            value={companion}
            onChange={(e) => handleCompanionChange(e.target.value)}
            className="h-[20px] rounded-md bg-[#0b1017] border border-[#2a384b] text-[10.5px] text-[#e6edf3] px-1.5 cursor-pointer"
          >
            {options.map((option) => (
              <option key={option} value={option}>
                {option}
              </option>
            ))}
          </select>
          <button
            type="button"
            data-testid="multichart-toggle"
            aria-pressed={split}
            onClick={() => setSplit((value) => !value)}
            className={`h-[20px] px-2 rounded-md border text-[10px] font-medium cursor-pointer transition-colors ${
              split
                ? "border-teal-500/45 bg-teal-500/18 text-teal-200"
                : "border-[#2a384b] bg-[#141b24] text-[#8b9bb0] hover:text-[#e6edf3]"
            }`}
            title="Показать второй график-поводырь рядом с рабочим тикером"
          >
            {split ? "1 график" : "2 графика"}
          </button>
        </div>
      </div>

      <div
        className={
          split ? "flex-1 min-h-0 grid grid-cols-2 gap-1.5" : "flex-1 min-h-0 flex"
        }
        data-testid="multichart-grid"
        data-split={split ? "true" : "false"}
      >
        <div className="min-w-0 min-h-0 flex flex-col overflow-hidden rounded-2xl">
          {mainChart}
        </div>
        {split && (
          <div
            className="min-w-0 min-h-0 flex flex-col overflow-hidden rounded-2xl"
            data-testid="multichart-companion"
          >
            <div className="h-[22px] shrink-0 px-2 flex items-center justify-between bg-white/[0.03] border-b border-white/[0.05]">
              <button
                type="button"
                data-testid="multichart-companion-ticker"
                onClick={() => onSelectTicker?.(companion)}
                className="text-[11px] font-semibold text-[#e6edf3] hover:text-teal-300 cursor-pointer"
                title="Открыть тикер-поводырь как рабочий"
              >
                {companion}
              </button>
              <span className="text-[10px] text-[#8b9bb0] font-num">
                {companionLoading ? "…" : companionLast !== null ? formatPrice(companionLast, 2) : "—"}
              </span>
            </div>
            <CandleChart
              ticker={companion}
              quote={null}
              timeframe={timeframe}
              candles={companionCandles}
              loading={companionLoading}
              error={companionError}
              onChangeTimeframe={() => undefined}
            />
          </div>
        )}
      </div>
    </div>
  );
}
