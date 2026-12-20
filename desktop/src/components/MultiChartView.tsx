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
      className="flex-1 min-h-0 min-w-0 flex flex-col bg-[var(--bg-canvas)]"
      data-testid="multichart-view"
    >
      <div className="h-7 shrink-0 px-2.5 bg-[var(--bg-surface)] border-b border-[var(--border-subtle)] flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 min-w-0">
          <Columns2 className="h-3.5 w-3.5 text-[var(--text-secondary)] shrink-0" strokeWidth={1.5} />
          <span className="text-[11px] font-medium text-[var(--text-primary)] truncate">Мульти-график</span>
          <span className="text-[10px] text-[var(--text-muted)] truncate">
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
              className="h-5 rounded bg-[var(--bg-elevated)] border border-[var(--border-subtle)] text-[10px] text-[var(--text-primary)] px-1 cursor-pointer"
            >
              <option value="none">Без группы</option>
              <option value="blue">Синий</option>
              <option value="green">Зелёный</option>
              <option value="amber">Янтар.</option>
            </select>
          )}
          <label className="text-[10px] text-[var(--text-muted)]" htmlFor="multichart-companion-select">
            Поводырь
          </label>
          <select
            id="multichart-companion-select"
            data-testid="multichart-companion-select"
            value={companion}
            onChange={(e) => handleCompanionChange(e.target.value)}
            className="h-5 rounded bg-[var(--bg-elevated)] border border-[var(--border-subtle)] text-[10.5px] text-[var(--text-primary)] px-1.5 cursor-pointer"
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
            className={`h-5 px-2 rounded-md border border-transparent text-[10.5px] font-medium cursor-pointer transition-colors ${
              split
                ? "bg-[var(--bg-elevated)] text-[var(--text-primary)]"
                : "text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-white/[0.06]"
            }`}
            title="Показать второй график-поводырь рядом с рабочим тикером"
          >
            {split ? "1 график" : "2 графика"}
          </button>
        </div>
      </div>

      <div
        className={
          split ? "flex-1 min-h-0 grid grid-cols-2 divide-x divide-[var(--border-subtle)]" : "flex-1 min-h-0 flex"
        }
        data-testid="multichart-grid"
        data-split={split ? "true" : "false"}
      >
        <div className="min-w-0 min-h-0 flex flex-col overflow-hidden">
          {mainChart}
        </div>
        {split && (
          <div
            className="min-w-0 min-h-0 flex flex-col overflow-hidden"
            data-testid="multichart-companion"
          >
            <div className="h-6 shrink-0 px-2.5 flex items-center justify-between bg-[var(--bg-surface)] border-b border-[var(--border-subtle)]">
              <button
                type="button"
                data-testid="multichart-companion-ticker"
                onClick={() => onSelectTicker?.(companion)}
                className="text-[11px] font-semibold text-[var(--text-primary)] hover:text-white cursor-pointer"
                title="Открыть тикер-поводырь как рабочий"
              >
                {companion}
              </button>
              <span className="text-[10.5px] text-[var(--text-secondary)] font-num">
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
