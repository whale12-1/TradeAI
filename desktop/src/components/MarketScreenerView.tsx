import { useCallback, useEffect, useMemo, useRef, useState, type JSX } from "react";
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  ChevronLeft,
  ChevronRight,
  Columns3,
  Download,
  LineChart,
  RefreshCw,
  Search,
  ShieldAlert,
  Sparkles,
  Zap,
} from "lucide-react";
import { downloadScreenerCsv, fetchQuikScreener } from "../lib/api";
import { decimalSign, formatPercent, formatPrice, formatRub } from "../lib/format";
import type { ScreenerPluginSignal, ScreenerRow, UniverseCounts } from "../types/api";

export interface MarketScreenerViewProps {
  activeTicker: string;
  onSelectTicker: (ticker: string) => void;
  onOpenConditionalOrder: (ticker: string) => void;
  onAskCopilot: (prompt: string) => void;
}

type PresetId = "all" | "rvol_high" | "news_shock" | "futures" | "bonds";
type AssetClassFilter = "all" | "stock" | "futures" | "bond";
type SortDir = "asc" | "desc";

const PAGE_SIZE = 50;

const MIN_TURNOVER_OPTIONS: Array<{ value: string; label: string }> = [
  { value: "", label: "Любой оборот" },
  { value: "10000000", label: "> 10 млн ₽" },
  { value: "100000000", label: "> 100 млн ₽" },
  { value: "1000000000", label: "> 1 млрд ₽" },
];

interface BaseColumnDef {
  key: string;
  label: string;
  align: "left" | "right" | "center";
  sortable: boolean;
  defaultVisible: boolean;
}

const BASE_COLUMNS: BaseColumnDef[] = [
  { key: "ticker", label: "Тикер", align: "left", sortable: true, defaultVisible: true },
  { key: "name", label: "Название", align: "left", sortable: true, defaultVisible: true },
  { key: "asset_class", label: "Класс", align: "center", sortable: true, defaultVisible: true },
  { key: "last_price", label: "Цена", align: "right", sortable: true, defaultVisible: true },
  { key: "change_pct", label: "Изм. %", align: "right", sortable: true, defaultVisible: true },
  { key: "turnover_rub", label: "Оборот ₽", align: "right", sortable: true, defaultVisible: true },
  { key: "spread_bps", label: "Спред б.п.", align: "right", sortable: true, defaultVisible: true },
  { key: "rvol", label: "RVOL", align: "right", sortable: true, defaultVisible: true },
  { key: "vwap_dist_pct", label: "К VWAP %", align: "right", sortable: true, defaultVisible: true },
  { key: "regime", label: "Режим", align: "center", sortable: true, defaultVisible: true },
  { key: "ytm_pct", label: "YTM %", align: "right", sortable: true, defaultVisible: true },
];

const PRESET_OPTIONS: Array<{ id: PresetId; label: string }> = [
  { id: "all", label: "Все" },
  { id: "rvol_high", label: "RVOL > 1.5" },
  { id: "news_shock", label: "Новости" },
  { id: "futures", label: "FORTS" },
  { id: "bonds", label: "Облигации" },
];

const ASSET_OPTIONS: Array<{ id: AssetClassFilter; label: string }> = [
  { id: "all", label: "Все" },
  { id: "stock", label: "Акции" },
  { id: "futures", label: "FORTS" },
  { id: "bond", label: "Облигации" },
];

function formatDecimalNoPercent(
  value: string | null | undefined,
  decimals = 2,
  signed = false,
): string {
  const formatted = formatPercent(value, signed, decimals);
  return formatted === "—" ? "—" : formatted.replace(/%$/, "");
}

function assetClassMeta(assetClass: string): { label: string; cls: string } {
  if (assetClass === "futures") {
    return {
      label: "FORTS",
      cls: "border-amber-500/35 bg-amber-500/10 text-amber-300",
    };
  }
  if (assetClass === "bond") {
    return {
      label: "Облиг.",
      cls: "border-sky-500/35 bg-sky-500/10 text-sky-300",
    };
  }
  return {
    label: "Акция",
    cls: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  };
}

function regimeMeta(regime: string | null): { label: string; cls: string } | null {
  if (!regime) {
    return null;
  }
  if (regime === "calm_trend_up") {
    return {
      label: "Тренд ↑",
      cls: "border-emerald-500/35 bg-emerald-500/10 text-emerald-300",
    };
  }
  if (regime === "calm_trend_down") {
    return {
      label: "Тренд ↓",
      cls: "border-rose-500/35 bg-rose-500/10 text-rose-300",
    };
  }
  if (regime === "choppy_range") {
    return {
      label: "Флэт",
      cls: "border-slate-400/25 bg-slate-500/10 text-[#9db0c6]",
    };
  }
  if (regime === "high_vol_stress") {
    return {
      label: "Стресс",
      cls: "border-amber-500/40 bg-amber-500/12 text-amber-300",
    };
  }
  return {
    label: regime,
    cls: "border-slate-400/20 bg-slate-500/10 text-[#8b9bb0]",
  };
}

function pluginToneClass(tone: ScreenerPluginSignal["tone"]): string {
  if (tone === "positive") {
    return "border-emerald-500/35 bg-emerald-500/12 text-emerald-300";
  }
  if (tone === "negative") {
    return "border-rose-500/35 bg-rose-500/12 text-rose-300";
  }
  if (tone === "warning") {
    return "border-amber-500/35 bg-amber-500/12 text-amber-300";
  }
  if (tone === "info") {
    return "border-sky-500/35 bg-sky-500/12 text-sky-300";
  }
  return "border-slate-400/20 bg-slate-500/10 text-[#9db0c6]";
}

function pluginColumnLabel(colKey: string): string {
  return colKey.replace(/_/g, " ");
}

export function MarketScreenerView({
  activeTicker,
  onSelectTicker,
  onOpenConditionalOrder,
  onAskCopilot,
}: MarketScreenerViewProps): JSX.Element {
  const [rows, setRows] = useState<ScreenerRow[]>([]);
  const [totalCount, setTotalCount] = useState<number>(0);
  const [universeCounts, setUniverseCounts] = useState<UniverseCounts | null>(null);
  const [offset, setOffset] = useState(0);
  const [minTurnover, setMinTurnover] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [preset, setPreset] = useState<PresetId>("all");
  const [assetClass, setAssetClass] = useState<AssetClassFilter>("all");
  const [searchInput, setSearchInput] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [sortBy, setSortBy] = useState("turnover_rub");
  const [sortDir, setSortDir] = useState<SortDir>("desc");
  const [columnsOpen, setColumnsOpen] = useState(false);
  const [hiddenColumns, setHiddenColumns] = useState<Set<string>>(
    () => new Set(BASE_COLUMNS.filter((c) => !c.defaultVisible).map((c) => c.key)),
  );
  const [exportingCsv, setExportingCsv] = useState(false);
  const popoverRef = useRef<HTMLDivElement | null>(null);

  const handleExportCsv = useCallback(async () => {
    setExportingCsv(true);
    try {
      await downloadScreenerCsv({
        asset_class: assetClass,
        preset,
        sort_by: sortBy,
        sort_dir: sortDir,
        search: debouncedSearch || null,
        min_turnover_rub: minTurnover || null,
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось экспортировать CSV");
    } finally {
      setExportingCsv(false);
    }
  }, [assetClass, preset, sortBy, sortDir, debouncedSearch, minTurnover]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedSearch(searchInput.trim());
      setOffset(0);
    }, 150);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  useEffect(() => {
    if (!columnsOpen) {
      return;
    }
    const onPointerDown = (e: MouseEvent) => {
      if (popoverRef.current && !popoverRef.current.contains(e.target as Node)) {
        setColumnsOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setColumnsOpen(false);
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [columnsOpen]);

  const loadRows = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetchQuikScreener({
        asset_class: assetClass,
        preset,
        sort_by: sortBy,
        sort_dir: sortDir,
        search: debouncedSearch || undefined,
        min_turnover_rub: minTurnover || undefined,
        limit: PAGE_SIZE,
        offset,
      });
      const nextRows = res?.rows ?? [];
      setRows(nextRows);
      setTotalCount(
        typeof res?.total_count === "number" ? res.total_count : (res?.count ?? nextRows.length),
      );
      if (res?.universe_counts) {
        setUniverseCounts(res.universe_counts);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось загрузить таблицу торгов");
    } finally {
      setLoading(false);
    }
  }, [assetClass, preset, sortBy, sortDir, debouncedSearch, minTurnover, offset]);

  useEffect(() => {
    void loadRows();
  }, [loadRows]);

  const pluginColumnKeys = useMemo(() => {
    const keys = new Set<string>();
    for (const row of rows) {
      if (row.plugin_signals) {
        for (const key of Object.keys(row.plugin_signals)) {
          keys.add(key);
        }
      }
    }
    return Array.from(keys).sort((a, b) => a.localeCompare(b));
  }, [rows]);

  const visibleBaseColumns = useMemo(
    () => BASE_COLUMNS.filter((col) => !hiddenColumns.has(col.key)),
    [hiddenColumns],
  );

  const visiblePluginColumns = useMemo(
    () => pluginColumnKeys.filter((key) => !hiddenColumns.has(`plugin:${key}`)),
    [pluginColumnKeys, hiddenColumns],
  );

  const toggleColumn = (colId: string) => {
    setHiddenColumns((prev) => {
      const next = new Set(prev);
      if (next.has(colId)) {
        next.delete(colId);
      } else {
        next.add(colId);
      }
      return next;
    });
  };

  const handleSort = (colKey: string) => {
    setOffset(0);
    if (sortBy === colKey) {
      setSortDir((prev) => (prev === "desc" ? "asc" : "desc"));
    } else {
      setSortBy(colKey);
      setSortDir(colKey === "ticker" || colKey === "name" || colKey === "asset_class" ? "asc" : "desc");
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

  const renderCell = (row: ScreenerRow, colKey: string): JSX.Element => {
    if (colKey === "ticker") {
      return (
        <div className="flex items-center gap-1.5 min-w-0">
          <span className="font-semibold text-[#f1f5f9] tracking-tight">{row.ticker}</span>
          {row.active_news_shock && (
            <span
              title="Активный новостной шок"
              className="inline-flex items-center gap-0.5 px-1 py-px rounded border border-amber-500/40 bg-amber-500/12 text-[9px] font-medium text-amber-300 shrink-0"
            >
              <Zap className="h-2.5 w-2.5" />
              Шок
            </span>
          )}
        </div>
      );
    }
    if (colKey === "name") {
      return (
        <span className="block max-w-[180px] truncate text-[#8b9bb0]" title={row.name}>
          {row.name}
        </span>
      );
    }
    if (colKey === "asset_class") {
      const meta = assetClassMeta(row.asset_class);
      return (
        <span className={`inline-block px-1.5 py-px rounded border text-[9.5px] font-medium ${meta.cls}`}>
          {meta.label}
        </span>
      );
    }
    if (colKey === "last_price") {
      return (
        <span className="font-num tabular-nums text-[#f1f5f9] font-medium">
          {formatPrice(row.last_price)}
        </span>
      );
    }
    if (colKey === "change_pct") {
      const sign = decimalSign(row.change_pct);
      const cls =
        sign === 1 ? "text-emerald-400" : sign === -1 ? "text-rose-400" : "text-[#8b9bb0]";
      return (
        <span className={`font-num tabular-nums font-medium ${cls}`}>
          {formatPercent(row.change_pct, true, 2)}
        </span>
      );
    }
    if (colKey === "turnover_rub") {
      return (
        <span className="font-num tabular-nums text-[#cbd5e1]">
          {formatRub(row.turnover_rub, 0)}
        </span>
      );
    }
    if (colKey === "spread_bps") {
      return (
        <span className="font-num tabular-nums text-[#8b9bb0]">
          {formatDecimalNoPercent(row.spread_bps, 1)}
        </span>
      );
    }
    if (colKey === "rvol") {
      const sign = decimalSign(row.rvol);
      return (
        <span
          className={`font-num tabular-nums ${
            sign === 0 ? "text-[#8b9bb0]" : "text-[#cbd5e1]"
          }`}
        >
          {formatDecimalNoPercent(row.rvol, 2)}
        </span>
      );
    }
    if (colKey === "vwap_dist_pct") {
      const sign = decimalSign(row.vwap_dist_pct);
      const cls =
        sign === 1 ? "text-emerald-400/90" : sign === -1 ? "text-rose-400/90" : "text-[#8b9bb0]";
      return (
        <span className={`font-num tabular-nums ${cls}`}>
          {formatPercent(row.vwap_dist_pct, true, 2)}
        </span>
      );
    }
    if (colKey === "regime") {
      const meta = regimeMeta(row.regime);
      if (!meta) {
        return <span className="text-[#5d6d82]">—</span>;
      }
      return (
        <span className={`inline-block px-1.5 py-px rounded border text-[9.5px] font-medium whitespace-nowrap ${meta.cls}`}>
          {meta.label}
        </span>
      );
    }
    if (colKey === "ytm_pct") {
      return (
        <span className="font-num tabular-nums text-sky-300">
          {formatPercent(row.ytm_pct, false, 2)}
        </span>
      );
    }
    return <span className="text-[#5d6d82]">—</span>;
  };

  const shownFrom = rows.length === 0 ? 0 : offset + 1;
  const shownTo = offset + rows.length;
  const effectiveTotal = Math.max(totalCount, shownTo);
  const canPrev = offset > 0;
  const canNext = offset + PAGE_SIZE < totalCount;

  return (
    <section
      data-testid="market-screener-view"
      className="flex-1 min-w-0 min-h-0 flex flex-col rounded-2xl bg-[#0d1117]/95 border border-white/[0.06] shadow-[inset_0_1px_0_rgba(255,255,255,0.05)] text-[#f1f5f9] overflow-hidden"
    >
      {/* Header Toolbar */}
      <div className="shrink-0 border-b border-white/[0.06] bg-white/[0.02] px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          <div className="relative flex items-center">
            <Search className="h-3.5 w-3.5 text-[#64748b] absolute left-2.5 pointer-events-none" />
            <input
              type="text"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="Тикер или название…"
              data-testid="screener-search-input"
              className="w-[180px] xl:w-[220px] h-8 pl-8 pr-2.5 rounded-xl bg-white/[0.04] border border-white/[0.06] focus:border-teal-500/50 focus:bg-white/[0.06] focus:outline-none text-[12px] text-[#f1f5f9] placeholder:text-[#64748b] transition-all duration-200 ease-out"
            />
          </div>

          <div
            className="flex items-center gap-0.5 rounded-xl bg-white/[0.04] p-1"
            role="group"
            aria-label="Пресеты скринера"
          >
            {PRESET_OPTIONS.map((opt) => (
              <button
                key={opt.id}
                type="button"
                onClick={() => {
                  setPreset(opt.id);
                  setOffset(0);
                }}
                data-testid={`screener-preset-${opt.id}`}
                className={`h-6 px-2.5 rounded-lg text-[11px] font-medium whitespace-nowrap cursor-pointer transition-all duration-200 ease-out ${
                  preset === opt.id
                    ? "bg-white/[0.09] text-[#f1f5f9] shadow-[inset_0_1px_0_rgba(255,255,255,0.06)]"
                    : "text-[#8b9bb0] hover:text-[#f1f5f9]"
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>

          <div
            className="flex items-center gap-0.5 rounded-xl bg-white/[0.04] p-1"
            role="group"
            aria-label="Класс актива"
          >
            {ASSET_OPTIONS.map((opt) => (
              <button
                key={opt.id}
                type="button"
                onClick={() => {
                  setAssetClass(opt.id);
                  setOffset(0);
                }}
                data-testid={`screener-asset-${opt.id}`}
                className={`h-6 px-2 rounded-lg text-[10.5px] font-medium whitespace-nowrap cursor-pointer transition-all duration-200 ease-out ${
                  assetClass === opt.id
                    ? "bg-sky-500/20 text-sky-200"
                    : "text-[#8b9bb0] hover:text-[#f1f5f9]"
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>

          <select
            value={minTurnover}
            onChange={(e) => {
              setMinTurnover(e.target.value);
              setOffset(0);
            }}
            data-testid="screener-min-turnover"
            aria-label="Минимальный оборот"
            className="h-8 px-2.5 rounded-xl bg-white/[0.04] border border-white/[0.06] text-[11px] font-medium text-[#cbd5e1] focus:border-teal-500/50 focus:outline-none cursor-pointer transition-all duration-200 ease-out"
          >
            {MIN_TURNOVER_OPTIONS.map((opt) => (
              <option key={opt.value || "any"} value={opt.value} className="bg-[#0e131b] text-[#f1f5f9]">
                {opt.label}
              </option>
            ))}
          </select>
        </div>

        <div className="flex items-center gap-2 shrink-0 ml-auto">
          {universeCounts && (
            <span
              data-testid="screener-universe-counts"
              className="hidden lg:inline-flex items-center px-2.5 py-1 rounded-xl bg-white/[0.035] border border-white/[0.06] text-[10.5px] font-num tabular-nums text-[#94a3b8] whitespace-nowrap"
            >
              Акции: {universeCounts.stocks} · FORTS: {universeCounts.futures} · Облиг.:{" "}
              {universeCounts.bonds}
            </span>
          )}

          <button
            type="button"
            onClick={() => void handleExportCsv()}
            disabled={exportingCsv}
            data-testid="screener-export-csv-btn"
            title="Экспорт текущей отфильтрованной таблицы в CSV (UTF-8 BOM для Excel)"
            className="h-8 px-3 rounded-xl bg-white/[0.04] hover:bg-white/[0.08] border border-white/[0.06] text-[11px] font-medium text-[#cbd5e1] hover:text-[#f1f5f9] flex items-center gap-1.5 cursor-pointer disabled:opacity-50 transition-all duration-200 ease-out whitespace-nowrap"
          >
            <Download className="h-3 w-3" />
            <span>CSV</span>
          </button>

          <button
            type="button"
            onClick={() => void loadRows()}
            disabled={loading}
            data-testid="screener-refresh-btn"
            className="h-8 px-3 rounded-xl bg-white/[0.04] hover:bg-white/[0.08] border border-white/[0.06] text-[11px] font-medium text-[#cbd5e1] hover:text-[#f1f5f9] flex items-center gap-1.5 cursor-pointer disabled:opacity-50 transition-all duration-200 ease-out whitespace-nowrap"
          >
            <RefreshCw className={`h-3 w-3 ${loading ? "animate-spin text-teal-400" : ""}`} />
            <span>Обновить</span>
          </button>

          <div className="relative" ref={popoverRef}>
            <button
              type="button"
              onClick={() => setColumnsOpen((prev) => !prev)}
              data-testid="screener-columns-btn"
              aria-expanded={columnsOpen}
              className={`h-8 px-3 rounded-xl border text-[11px] font-medium flex items-center gap-1.5 cursor-pointer transition-all duration-200 ease-out whitespace-nowrap ${
                columnsOpen
                  ? "border-teal-500/40 bg-teal-500/15 text-teal-200"
                  : "border-white/[0.06] bg-white/[0.04] text-[#cbd5e1] hover:text-[#f1f5f9] hover:bg-white/[0.08]"
              }`}
            >
              <Columns3 className="h-3.5 w-3.5" />
              <span>Колонки</span>
            </button>

            {columnsOpen && (
              <div
                data-testid="screener-columns-popover"
                className="absolute right-0 mt-1.5 w-[224px] max-h-[340px] overflow-y-auto rounded-2xl border border-white/[0.1] bg-[#0e131b]/95 backdrop-blur-xl shadow-2xl p-2 z-40"
              >
                <div className="px-2 pb-1.5 mb-1.5 border-b border-white/[0.06] text-[10px] font-semibold uppercase tracking-wider text-[#8b9bb0]">
                  Колонки таблицы QUIK
                </div>
                <div className="space-y-0.5">
                  {BASE_COLUMNS.map((col) => {
                    const checked = !hiddenColumns.has(col.key);
                    return (
                      <label
                        key={col.key}
                        className="flex items-center gap-2 px-2 py-1.5 rounded-lg hover:bg-white/[0.05] text-[11.5px] text-[#e2e8f0] cursor-pointer select-none transition-colors"
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => toggleColumn(col.key)}
                          data-testid={`screener-col-toggle-${col.key}`}
                          className="accent-teal-500 h-3.5 w-3.5 rounded"
                        />
                        <span>{col.label}</span>
                      </label>
                    );
                  })}
                </div>

                {pluginColumnKeys.length > 0 && (
                  <>
                    <div className="px-2 pt-2 pb-1 mt-2 border-t border-white/[0.06] text-[10px] font-semibold uppercase tracking-wider text-teal-300/90">
                      Сигналы Python SDK
                    </div>
                    <div className="space-y-0.5">
                      {pluginColumnKeys.map((key) => {
                        const id = `plugin:${key}`;
                        const checked = !hiddenColumns.has(id);
                        return (
                          <label
                            key={id}
                            className="flex items-center gap-2 px-2 py-1.5 rounded-lg hover:bg-white/[0.05] text-[11.5px] text-[#e2e8f0] cursor-pointer select-none transition-colors"
                          >
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() => toggleColumn(id)}
                              data-testid={`screener-col-toggle-${key}`}
                              className="accent-teal-500 h-3.5 w-3.5 rounded"
                            />
                            <span className="truncate">{pluginColumnLabel(key)}</span>
                          </label>
                        );
                      })}
                    </div>
                  </>
                )}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Table Body */}
      <div className="flex-1 min-h-0 overflow-auto px-1.5">
        {error && (
          <div className="m-2.5 px-3.5 py-2.5 rounded-xl border border-rose-500/30 bg-rose-500/10 text-[12px] text-rose-200 flex items-center justify-between gap-2">
            <span>{error}</span>
            <button
              type="button"
              onClick={() => void loadRows()}
              className="text-[11px] underline hover:text-white cursor-pointer"
            >
              Повторить
            </button>
          </div>
        )}

        {!error && loading && rows.length === 0 ? (
          <div className="p-10 text-center text-[12px] text-[#8b9bb0]">
            Загрузка котировок таблицы торгов…
          </div>
        ) : !error && rows.length === 0 ? (
          <div
            data-testid="screener-empty-state"
            className="p-10 text-center text-[12px] text-[#8b9bb0]"
          >
            По выбранным фильтрам инструменты не найдены.
          </div>
        ) : (
          <table className="w-full border-separate border-spacing-y-0.5 text-[11.5px]" data-testid="screener-table">
            <thead className="sticky top-0 z-10 bg-[#0d1117]/95 backdrop-blur-md text-[10px] uppercase tracking-wider text-[#64748b]">
              <tr>
                {visibleBaseColumns.map((col) => (
                  <th
                    key={col.key}
                    data-testid={`screener-th-${col.key}`}
                    onClick={() => (col.sortable ? handleSort(col.key) : undefined)}
                    className={`py-2.5 px-2 font-medium whitespace-nowrap select-none border-b border-white/[0.05] ${
                      col.sortable ? "cursor-pointer hover:text-[#f1f5f9] transition-colors" : ""
                    } ${
                      col.align === "right"
                        ? "text-right"
                        : col.align === "center"
                          ? "text-center"
                          : "text-left"
                    }`}
                  >
                    <span
                      className={`inline-flex items-center gap-1 ${
                        col.align === "right"
                          ? "justify-end"
                          : col.align === "center"
                            ? "justify-center"
                            : "justify-start"
                      }`}
                    >
                      <span>{col.label}</span>
                      {col.sortable && renderSortIcon(col.key)}
                    </span>
                  </th>
                ))}

                {visiblePluginColumns.map((colKey) => (
                  <th
                    key={`plugin-${colKey}`}
                    data-testid={`screener-th-${colKey}`}
                    className="py-2.5 px-2 font-medium text-center whitespace-nowrap text-teal-300/90 border-b border-white/[0.05]"
                  >
                    {pluginColumnLabel(colKey)}
                  </th>
                ))}

                <th className="py-2.5 px-2 font-medium text-right whitespace-nowrap border-b border-white/[0.05]">
                  Действия
                </th>
              </tr>
            </thead>

            <tbody>
              {rows.map((row, rowIdx) => {
                const isActive = row.ticker === activeTicker;
                return (
                  <tr
                    key={`${row.board}-${row.ticker}`}
                    data-testid={`screener-row-${row.ticker}`}
                    onClick={() => onSelectTicker(row.ticker)}
                    className={`cursor-pointer transition-all duration-150 ease-out ${
                      isActive
                        ? "bg-teal-500/10"
                        : rowIdx % 2 === 1
                          ? "bg-white/[0.015] hover:bg-white/[0.045]"
                          : "hover:bg-white/[0.045]"
                    }`}
                  >
                    {visibleBaseColumns.map((col, colIdx) => (
                      <td
                        key={col.key}
                        className={`py-2 px-2 whitespace-nowrap ${
                          colIdx === 0 ? "rounded-l-xl" : ""
                        } ${
                          col.align === "right"
                            ? "text-right"
                            : col.align === "center"
                              ? "text-center"
                              : "text-left"
                        }`}
                      >
                        {renderCell(row, col.key)}
                      </td>
                    ))}

                    {visiblePluginColumns.map((colKey) => {
                      const signal = row.plugin_signals?.[colKey];
                      return (
                        <td key={`plugin-${colKey}`} className="py-2 px-2 text-center whitespace-nowrap">
                          {signal ? (
                            <span
                              title={`Плагин: ${signal.plugin_id}`}
                              data-testid={`screener-plugin-badge-${row.ticker}-${colKey}`}
                              className={`inline-block px-1.5 py-0.5 rounded-md border text-[10px] font-medium ${pluginToneClass(signal.tone)}`}
                            >
                              {signal.value}
                            </span>
                          ) : (
                            <span className="text-[#5d6d82]">—</span>
                          )}
                        </td>
                      );
                    })}

                    <td
                      className="py-1.5 px-2 text-right whitespace-nowrap rounded-r-xl"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <div className="inline-flex items-center gap-1">
                        <button
                          type="button"
                          onClick={() => onSelectTicker(row.ticker)}
                          data-testid={`screener-action-chart-${row.ticker}`}
                          title={`Открыть график ${row.ticker}`}
                          className="h-6 px-2 rounded-lg bg-white/[0.04] hover:bg-teal-500/15 hover:text-teal-200 text-[10px] font-medium text-[#cbd5e1] inline-flex items-center gap-1 cursor-pointer transition-all duration-150"
                        >
                          <LineChart className="h-3 w-3" />
                          <span className="hidden xl:inline">График</span>
                        </button>
                        <button
                          type="button"
                          onClick={() => onOpenConditionalOrder(row.ticker)}
                          data-testid={`screener-action-cond-${row.ticker}`}
                          title={`Создать условную заявку по ${row.ticker}`}
                          className="h-6 px-2 rounded-lg bg-white/[0.04] hover:bg-amber-500/15 hover:text-amber-200 text-[10px] font-medium text-[#cbd5e1] inline-flex items-center gap-1 cursor-pointer transition-all duration-150"
                        >
                          <ShieldAlert className="h-3 w-3" />
                          <span className="hidden xl:inline">Условная</span>
                        </button>
                        <button
                          type="button"
                          onClick={() =>
                            onAskCopilot(
                              `Разбери инструмент ${row.ticker} (${row.name}): цена ${formatPrice(row.last_price)}, изменение ${formatPercent(row.change_pct, true, 2)}, RVOL ${formatDecimalNoPercent(row.rvol, 2)}, режим ${row.regime ?? "—"}. Какие ключевые уровни и риски?`,
                            )
                          }
                          data-testid={`screener-action-copilot-${row.ticker}`}
                          title={`Спросить Copilot про ${row.ticker}`}
                          className="h-6 px-2 rounded-lg bg-white/[0.04] hover:bg-sky-500/15 hover:text-sky-200 text-[10px] font-medium text-[#cbd5e1] inline-flex items-center gap-1 cursor-pointer transition-all duration-150"
                        >
                          <Sparkles className="h-3 w-3" />
                          <span className="hidden xl:inline">В Copilot</span>
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>

      {/* Footer status & pagination strip */}
      <div
        data-testid="screener-pagination"
        className="h-9 shrink-0 border-t border-white/[0.06] bg-white/[0.02] px-3.5 flex items-center justify-between gap-3 text-[11px] text-[#8b9bb0]"
      >
        <div className="flex items-center gap-3 min-w-0">
          <span className="font-num tabular-nums whitespace-nowrap">
            Показано{" "}
            <span className="text-[#f1f5f9] font-medium">
              {shownFrom}–{shownTo}
            </span>{" "}
            из <span className="text-[#f1f5f9] font-medium">{effectiveTotal}</span>
          </span>
          <span className="hidden md:inline truncate text-[#64748b]">
            Сортировка: <span className="text-[#cbd5e1]">{sortBy}</span> (
            {sortDir === "desc" ? "убыв." : "возр."})
          </span>
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          <button
            type="button"
            disabled={!canPrev || loading}
            onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
            data-testid="screener-prev-page"
            className="h-6 px-2 rounded-lg bg-white/[0.04] hover:bg-white/[0.08] border border-white/[0.06] text-[10.5px] font-medium text-[#cbd5e1] disabled:opacity-35 disabled:cursor-not-allowed cursor-pointer inline-flex items-center gap-0.5 transition-all duration-150"
          >
            <ChevronLeft className="h-3 w-3" />
            <span>Назад</span>
          </button>
          <button
            type="button"
            disabled={!canNext || loading}
            onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
            data-testid="screener-next-page"
            className="h-6 px-2 rounded-lg bg-white/[0.04] hover:bg-white/[0.08] border border-white/[0.06] text-[10.5px] font-medium text-[#cbd5e1] disabled:opacity-35 disabled:cursor-not-allowed cursor-pointer inline-flex items-center gap-0.5 transition-all duration-150"
          >
            <span>Далее</span>
            <ChevronRight className="h-3 w-3" />
          </button>
        </div>
      </div>
    </section>
  );
}
