import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type JSX } from "react";
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  ChevronLeft,
  ChevronRight,
  Columns3,
  Download,
  LineChart,
  ListFilter,
  Paintbrush,
  RefreshCw,
  Search,
  ShieldAlert,
  Sparkles,
  Zap,
} from "lucide-react";
import { downloadScreenerCsv, fetchQuikScreener } from "../lib/api";
import { decimalSign, formatPercent, formatPrice, formatRub } from "../lib/format";
import { fetchScreenerFilterPresets, validateScreenerFilterExpr } from "../lib/screenerApi";
import { setTickerDragData } from "../lib/tickerDrag";
import type {
  ScreenerFilterPreset,
  ScreenerPluginSignal,
  ScreenerRow,
  UniverseCounts,
} from "../types/api";
import { screenerRowToneClass, screenerToneClass } from "./screener/screenerTones";
import {
  Badge,
  Button,
  IconButton,
  Input,
  SegmentedControl,
  Select,
  type BadgeVariant,
} from "./ui";

// Heavy preset/rule managers stay out of the startup and screener hot paths.
const ScreenerFilterPresetsModal = lazy(() =>
  import("./screener/ScreenerFilterPresetsModal").then((module) => ({
    default: module.ScreenerFilterPresetsModal,
  })),
);
const ScreenerFormatRulesModal = lazy(() =>
  import("./screener/ScreenerFormatRulesModal").then((module) => ({
    default: module.ScreenerFormatRulesModal,
  })),
);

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
  { key: "open_interest", label: "ОИ", align: "right", sortable: true, defaultVisible: false },
  { key: "open_interest_delta", label: "Δ ОИ", align: "right", sortable: true, defaultVisible: false },
  { key: "dlong", label: "dlong", align: "right", sortable: false, defaultVisible: false },
  { key: "dshort", label: "dshort", align: "right", sortable: false, defaultVisible: false },
];

const PRESET_OPTIONS: Array<{ value: PresetId; label: string; testId: string }> = [
  { value: "all", label: "Все", testId: "screener-preset-all" },
  { value: "rvol_high", label: "RVOL > 1.5", testId: "screener-preset-rvol_high" },
  { value: "news_shock", label: "Новости", testId: "screener-preset-news_shock" },
  { value: "futures", label: "FORTS", testId: "screener-preset-futures" },
  { value: "bonds", label: "Облигации", testId: "screener-preset-bonds" },
];

const ASSET_OPTIONS: Array<{ value: AssetClassFilter; label: string; testId: string }> = [
  { value: "all", label: "Все", testId: "screener-asset-all" },
  { value: "stock", label: "Акции", testId: "screener-asset-stock" },
  { value: "futures", label: "FORTS", testId: "screener-asset-futures" },
  { value: "bond", label: "Облиг.", testId: "screener-asset-bond" },
];

function formatDecimalNoPercent(
  value: string | null | undefined,
  decimals = 2,
  signed = false,
): string {
  const formatted = formatPercent(value, signed, decimals);
  return formatted === "—" ? "—" : formatted.replace(/%$/, "");
}

function assetClassMeta(assetClass: string): { label: string; variant: BadgeVariant } {
  if (assetClass === "futures") {
    return { label: "FORTS", variant: "warning" };
  }
  if (assetClass === "bond") {
    return { label: "Облиг.", variant: "accent" };
  }
  return { label: "Акция", variant: "neutral" };
}

function regimeMeta(regime: string | null): { label: string; variant: BadgeVariant } | null {
  if (!regime) {
    return null;
  }
  if (regime === "calm_trend_up") {
    return { label: "Тренд ↑", variant: "positive" };
  }
  if (regime === "calm_trend_down") {
    return { label: "Тренд ↓", variant: "negative" };
  }
  if (regime === "choppy_range") {
    return { label: "Флэт", variant: "neutral" };
  }
  if (regime === "high_vol_stress") {
    return { label: "Стресс", variant: "warning" };
  }
  return { label: regime, variant: "neutral" };
}

function pluginBadgeVariant(tone: ScreenerPluginSignal["tone"]): BadgeVariant {
  if (tone === "positive") return "positive";
  if (tone === "negative") return "negative";
  if (tone === "warning") return "warning";
  if (tone === "info") return "accent";
  return "neutral";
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

  // Stage 22-2B — server-side formula filter presets & conditional formatting.
  const [filterPresets, setFilterPresets] = useState<ScreenerFilterPreset[]>([]);
  const [presetsLoaded, setPresetsLoaded] = useState(false);
  const [selectedPresetId, setSelectedPresetId] = useState("");
  const [filterExprInput, setFilterExprInput] = useState("");
  const [appliedFilter, setAppliedFilter] = useState<{
    filter_expr?: string;
    filter_preset_id?: string;
  }>({});
  const [filterError, setFilterError] = useState<string | null>(null);
  const [filterBusy, setFilterBusy] = useState(false);
  const [presetsModalOpen, setPresetsModalOpen] = useState(false);
  const [presetsInitialExpr, setPresetsInitialExpr] = useState("");
  const [rulesModalOpen, setRulesModalOpen] = useState(false);
  const presetsAbortRef = useRef<AbortController | null>(null);
  const validateAbortRef = useRef<AbortController | null>(null);

  const loadPresets = useCallback(async () => {
    presetsAbortRef.current?.abort();
    const controller = new AbortController();
    presetsAbortRef.current = controller;
    try {
      const res = await fetchScreenerFilterPresets(controller.signal);
      if (controller.signal.aborted) return;
      setFilterPresets(res?.filters ?? []);
      setPresetsLoaded(true);
    } catch {
      // Saved presets are an optional secondary surface; the screener stays usable without them.
    }
  }, []);

  useEffect(() => {
    if (!document.hidden) {
      void loadPresets();
    }
    const onVisibility = () => {
      if (!document.hidden) {
        void loadPresets();
      } else {
        presetsAbortRef.current?.abort();
      }
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      presetsAbortRef.current?.abort();
      validateAbortRef.current?.abort();
    };
  }, [loadPresets]);

  useEffect(() => {
    if (!presetsLoaded || !selectedPresetId) {
      return;
    }
    if (!filterPresets.some((preset) => preset.id === selectedPresetId)) {
      setSelectedPresetId("");
      setAppliedFilter((previous) =>
        previous.filter_preset_id === selectedPresetId ? {} : previous,
      );
    }
  }, [presetsLoaded, filterPresets, selectedPresetId]);

  const exportAbortRef = useRef<AbortController | null>(null);
  useEffect(() => () => exportAbortRef.current?.abort(), []);

  const handleExportCsv = useCallback(async () => {
    exportAbortRef.current?.abort();
    const controller = new AbortController();
    exportAbortRef.current = controller;
    setExportingCsv(true);
    try {
      await downloadScreenerCsv(
        {
          asset_class: assetClass,
          preset,
          sort_by: sortBy,
          sort_dir: sortDir,
          search: debouncedSearch || null,
          min_turnover_rub: minTurnover || null,
        },
        controller.signal,
      );
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(err instanceof Error ? err.message : "Не удалось экспортировать CSV");
      }
    } finally {
      if (!controller.signal.aborted) setExportingCsv(false);
    }
  }, [assetClass, preset, sortBy, sortDir, debouncedSearch, minTurnover]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      const nextSearch = searchInput.trim();
      setDebouncedSearch((previous) => {
        if (previous === nextSearch) return previous;
        setOffset(0);
        return nextSearch;
      });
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

  const handlePresetSelect = (nextId: string) => {
    setFilterError(null);
    validateAbortRef.current?.abort();
    setFilterBusy(false);
    setSelectedPresetId(nextId);
    setOffset(0);
    if (!nextId) {
      setAppliedFilter({});
      return;
    }
    // Mutual exclusivity: a selected preset replaces any inline formula text.
    setFilterExprInput("");
    setAppliedFilter({ filter_preset_id: nextId });
  };

  const handleExprChange = (value: string) => {
    setFilterExprInput(value);
    if (filterError) {
      setFilterError(null);
    }
    if (selectedPresetId) {
      setSelectedPresetId("");
    }
    if (appliedFilter.filter_preset_id) {
      // Editing text switches the active filter mode from preset to inline formula.
      setAppliedFilter({});
      setOffset(0);
    }
  };

  const applyFilterExpr = useCallback(async () => {
    const expr = filterExprInput.trim();
    setFilterError(null);
    validateAbortRef.current?.abort();
    if (!expr) {
      setFilterBusy(false);
      setSelectedPresetId("");
      setAppliedFilter({});
      setOffset(0);
      return;
    }
    const controller = new AbortController();
    validateAbortRef.current = controller;
    setFilterBusy(true);
    try {
      const res = await validateScreenerFilterExpr(expr, controller.signal);
      if (controller.signal.aborted) return;
      const normalized = res?.expr?.trim() || expr;
      setFilterExprInput(normalized);
      setSelectedPresetId("");
      setAppliedFilter({ filter_expr: normalized });
      setOffset(0);
    } catch (err) {
      if (controller.signal.aborted) return;
      const status = (err as { status?: number } | null)?.status;
      const message = err instanceof Error ? err.message : "Некорректная формула фильтра";
      setFilterError(
        status === 422 ? `Формула отклонена сервером: ${message}` : message,
      );
    } finally {
      if (!controller.signal.aborted) {
        setFilterBusy(false);
      }
    }
  }, [filterExprInput]);

  const resetFilters = () => {
    validateAbortRef.current?.abort();
    setFilterBusy(false);
    setFilterExprInput("");
    setSelectedPresetId("");
    setAppliedFilter({});
    setFilterError(null);
    setOffset(0);
  };

  const rowsAbortRef = useRef<AbortController | null>(null);
  const rowsSeqRef = useRef(0);

  const loadRows = useCallback(async () => {
    rowsAbortRef.current?.abort();
    const controller = new AbortController();
    rowsAbortRef.current = controller;
    const seq = ++rowsSeqRef.current;

    setLoading(true);
    setError(null);
    try {
      const res = await fetchQuikScreener(
        {
          asset_class: assetClass,
          preset,
          sort_by: sortBy,
          sort_dir: sortDir,
          search: debouncedSearch || undefined,
          min_turnover_rub: minTurnover || undefined,
          // Mutual exclusivity: never send both filter_expr and filter_preset_id.
          ...(appliedFilter.filter_preset_id
            ? { filter_preset_id: appliedFilter.filter_preset_id }
            : appliedFilter.filter_expr
              ? { filter_expr: appliedFilter.filter_expr }
              : {}),
          limit: PAGE_SIZE,
          offset,
        },
        controller.signal,
      );
      if (seq !== rowsSeqRef.current || controller.signal.aborted) return;
      const nextRows = res?.rows ?? [];
      setRows(nextRows);
      setTotalCount(
        typeof res?.total_count === "number" ? res.total_count : (res?.count ?? nextRows.length),
      );
      if (res?.universe_counts) {
        setUniverseCounts(res.universe_counts);
      }
    } catch (err) {
      const isAborted =
        (err instanceof DOMException && err.name === "AbortError") ||
        (typeof err === "object" &&
          err !== null &&
          (err as { name?: string }).name === "AbortError");
      if (seq !== rowsSeqRef.current || controller.signal.aborted || isAborted) return;
      setError(err instanceof Error ? err.message : "Не удалось загрузить таблицу торгов");
    } finally {
      if (seq === rowsSeqRef.current && !controller.signal.aborted) {
        setLoading(false);
      }
    }
  }, [assetClass, preset, sortBy, sortDir, debouncedSearch, minTurnover, offset, appliedFilter]);

  useEffect(() => {
    void loadRows();
  }, [loadRows]);

  useEffect(() => {
    const handler = (ev: Event) => {
      const detail = (ev as CustomEvent<{ expr?: string }>).detail;
      if (detail?.expr) {
        setFilterExprInput(detail.expr);
        setSelectedPresetId("");
        setAppliedFilter({ filter_expr: detail.expr });
        setFilterError(null);
        setOffset(0);
      }
      void loadPresets();
      void loadRows();
    };
    window.addEventListener("tradecursor:apply-screener-filter", handler);
    return () => window.removeEventListener("tradecursor:apply-screener-filter", handler);
  }, [loadPresets, loadRows]);

  useEffect(() => {
    return () => {
      rowsAbortRef.current?.abort();
    };
  }, []);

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
      setSortDir(
        colKey === "ticker" || colKey === "name" || colKey === "asset_class" ? "asc" : "desc",
      );
    }
  };

  const displayedRows = rows;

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

  const renderCell = (row: ScreenerRow, colKey: string): JSX.Element => {
    if (colKey === "ticker") {
      return (
        <div className="flex items-center gap-1.5 min-w-0">
          <span className="font-semibold text-[#FAFAFA] tracking-tight">{row.ticker}</span>
          {row.active_news_shock && (
            <Badge variant="warning" title="Активный новостной шок">
              <Zap className="h-2.5 w-2.5" strokeWidth={1.5} />
              Шок
            </Badge>
          )}
          {row.is_discrete_auction === true && <Badge variant="warning" title="Дискретный аукцион">ДА</Badge>}
        </div>
      );
    }
    if (colKey === "name") {
      return (
        <span className="block max-w-[190px] truncate text-[#A1A1AA]" title={row.name}>
          {row.name}
        </span>
      );
    }
    if (colKey === "asset_class") {
      const meta = assetClassMeta(row.asset_class);
      return <Badge variant={meta.variant}>{meta.label}</Badge>;
    }
    if (colKey === "last_price") {
      return (
        <span className="font-num tabular-nums text-[#FAFAFA] font-medium">
          {formatPrice(row.last_price)}
        </span>
      );
    }
    if (colKey === "change_pct") {
      const sign = decimalSign(row.change_pct);
      const cls =
        sign === 1 ? "text-[#22C55E]" : sign === -1 ? "text-[#EF4444]" : "text-[#A1A1AA]";
      return (
        <span className={`font-num tabular-nums font-medium ${cls}`}>
          {formatPercent(row.change_pct, true, 2)}
        </span>
      );
    }
    if (colKey === "turnover_rub") {
      return (
        <span className="font-num tabular-nums text-[#A1A1AA]">
          {formatRub(row.turnover_rub, 0)}
        </span>
      );
    }
    if (colKey === "spread_bps") {
      return (
        <span className="font-num tabular-nums text-[#71717A]">
          {formatDecimalNoPercent(row.spread_bps, 1)}
        </span>
      );
    }
    if (colKey === "rvol") {
      const sign = decimalSign(row.rvol);
      return (
        <span className={`font-num tabular-nums ${sign === 0 ? "text-[#71717A]" : "text-[#FAFAFA]"}`}>
          {formatDecimalNoPercent(row.rvol, 2)}
        </span>
      );
    }
    if (colKey === "vwap_dist_pct") {
      const sign = decimalSign(row.vwap_dist_pct);
      const cls =
        sign === 1 ? "text-[#22C55E]/90" : sign === -1 ? "text-[#EF4444]/90" : "text-[#71717A]";
      return (
        <span className={`font-num tabular-nums ${cls}`}>
          {formatPercent(row.vwap_dist_pct, true, 2)}
        </span>
      );
    }
    if (colKey === "regime") {
      const meta = regimeMeta(row.regime);
      if (!meta) {
        return <span className="text-[#71717A]">—</span>;
      }
      return <Badge variant={meta.variant}>{meta.label}</Badge>;
    }
    if (colKey === "ytm_pct") {
      return (
        <span className="font-num tabular-nums text-[#A1A1AA]">
          {formatPercent(row.ytm_pct, false, 2)}
        </span>
      );
    }
    if (colKey === "open_interest" || colKey === "open_interest_delta") {
      const value = row[colKey];
      const cls = colKey === "open_interest_delta" && value !== null && value !== undefined ? value > 0 ? "text-[#22C55E]" : value < 0 ? "text-[#EF4444]" : "text-[var(--text-secondary)]" : "text-[var(--text-secondary)]";
      return <span className={`font-num tabular-nums ${cls}`}>{value === null || value === undefined ? "—" : new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0, signDisplay: colKey === "open_interest_delta" ? "exceptZero" : "auto" }).format(value)}</span>;
    }
    if (colKey === "dlong" || colKey === "dshort") {
      return (
        <span className="font-num tabular-nums text-[var(--text-secondary)]" data-testid={`screener-${colKey}-${row.ticker}`}>
          {formatDecimalNoPercent(row[colKey], 4)}
        </span>
      );
    }
    return <span className="text-[#71717A]">—</span>;
  };

  const shownFrom = rows.length === 0 ? 0 : offset + 1;
  const shownTo = offset + rows.length;
  const effectiveTotal = Math.max(totalCount, shownTo);
  const canPrev = offset > 0;
  const canNext = offset + PAGE_SIZE < totalCount;

  return (
    <section
      data-testid="market-screener-view"
      className="flex-1 min-w-0 min-h-0 flex flex-col bg-[#111113] text-[#FAFAFA] overflow-hidden"
    >
      {/* Flat Obsidian Toolbar */}
      <div className="shrink-0 border-b border-white/[0.07] bg-[#111113] px-3 py-2 flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 min-w-0">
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
              placeholder="Тикер или название…"
              data-testid="screener-search-input"
              className="w-[180px] xl:w-[210px] pl-8"
            />
          </div>

          <SegmentedControl
            value={preset}
            options={PRESET_OPTIONS}
            onChange={(next) => {
              setPreset(next);
              setOffset(0);
            }}
            ariaLabel="Пресеты скринера"
          />

          <SegmentedControl
            value={assetClass}
            options={ASSET_OPTIONS}
            onChange={(next) => {
              setAssetClass(next);
              setOffset(0);
            }}
            ariaLabel="Класс актива"
          />

          <Select
            uiSize="sm"
            value={minTurnover}
            onChange={(e) => {
              setMinTurnover(e.target.value);
              setOffset(0);
            }}
            data-testid="screener-min-turnover"
            aria-label="Минимальный оборот"
          >
            {MIN_TURNOVER_OPTIONS.map((opt) => (
              <option key={opt.value || "any"} value={opt.value} className="bg-[#18181B] text-[#FAFAFA]">
                {opt.label}
              </option>
            ))}
          </Select>
        </div>

        <div className="flex items-center gap-1.5 shrink-0 ml-auto">
          {universeCounts && (
            <span
              data-testid="screener-universe-counts"
              className="hidden xl:inline-flex items-center px-2 py-1 rounded bg-white/[0.04] text-[10.5px] font-num tabular-nums text-[#71717A] whitespace-nowrap"
            >
              Акции: {universeCounts.stocks} · FORTS: {universeCounts.futures} · Облиг.:{" "}
              {universeCounts.bonds}
            </span>
          )}

          <Button
            variant="ghost"
            size="sm"
            onClick={() => void handleExportCsv()}
            disabled={exportingCsv}
            data-testid="screener-export-csv-btn"
            title="Экспорт текущей отфильтрованной таблицы в CSV (UTF-8 BOM для Excel)"
          >
            <Download className="h-3.5 w-3.5" strokeWidth={1.5} />
            <span>CSV</span>
          </Button>

          <Button
            variant="ghost"
            size="sm"
            onClick={() => void loadRows()}
            disabled={loading}
            data-testid="screener-refresh-btn"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} strokeWidth={1.5} />
            <span>Обновить</span>
          </Button>

          <div className="relative" ref={popoverRef}>
            <Button
              variant={columnsOpen ? "secondary" : "ghost"}
              size="sm"
              onClick={() => setColumnsOpen((prev) => !prev)}
              data-testid="screener-columns-btn"
              aria-expanded={columnsOpen}
            >
              <Columns3 className="h-3.5 w-3.5" strokeWidth={1.5} />
              <span>Колонки</span>
            </Button>

            {columnsOpen && (
              <div
                data-testid="screener-columns-popover"
                className="absolute right-0 mt-1.5 w-[220px] max-h-[340px] overflow-y-auto rounded-lg border border-white/[0.12] bg-[#18181B] shadow-2xl shadow-black/70 p-2 z-40"
              >
                <div className="px-2 pb-1.5 mb-1 border-b border-white/[0.07] text-[10px] font-semibold uppercase tracking-wider text-[#71717A]">
                  Колонки таблицы QUIK
                </div>
                <div className="space-y-0.5">
                  {BASE_COLUMNS.map((col) => {
                    const checked = !hiddenColumns.has(col.key);
                    return (
                      <label
                        key={col.key}
                        className="flex items-center gap-2 px-2 py-1 rounded hover:bg-white/[0.05] text-[11.5px] text-[#FAFAFA] cursor-pointer select-none"
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => toggleColumn(col.key)}
                          data-testid={`screener-col-toggle-${col.key}`}
                          className="accent-[#3B82F6] h-3.5 w-3.5 rounded"
                        />
                        <span>{col.label}</span>
                      </label>
                    );
                  })}
                </div>

                {pluginColumnKeys.length > 0 && (
                  <>
                    <div className="px-2 pt-2 pb-1 mt-1.5 border-t border-white/[0.07] text-[10px] font-semibold uppercase tracking-wider text-[#A1A1AA]">
                      Сигналы Python SDK
                    </div>
                    <div className="space-y-0.5">
                      {pluginColumnKeys.map((key) => {
                        const id = `plugin:${key}`;
                        const checked = !hiddenColumns.has(id);
                        return (
                          <label
                            key={id}
                            className="flex items-center gap-2 px-2 py-1 rounded hover:bg-white/[0.05] text-[11.5px] text-[#FAFAFA] cursor-pointer select-none"
                          >
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() => toggleColumn(id)}
                              data-testid={`screener-col-toggle-${key}`}
                              className="accent-[#3B82F6] h-3.5 w-3.5 rounded"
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

      {/* Stage 22-2B Server-Side Formula Filter Bar */}
      <div
        data-testid="screener-filter-bar"
        className="shrink-0 border-b border-white/[0.07] bg-[#111113] px-3 py-1.5 flex flex-wrap items-center gap-2"
      >
        <Select
          uiSize="sm"
          value={selectedPresetId}
          onChange={(event) => handlePresetSelect(event.target.value)}
          data-testid="screener-filter-preset-select"
          aria-label="Сохранённый пресет фильтра"
          className="w-[150px]"
        >
          <option value="" className="bg-[#18181B] text-[#FAFAFA]">
            Без пресета
          </option>
          {filterPresets.map((preset) => (
            <option
              key={preset.id}
              value={preset.id}
              className="bg-[#18181B] text-[#FAFAFA]"
            >
              {preset.name}
            </option>
          ))}
        </Select>

        <Input
          uiSize="sm"
          value={filterExprInput}
          onChange={(event) => handleExprChange(event.target.value)}
          placeholder="change_pct > 2 AND turnover_rub >= 500000000"
          data-testid="screener-filter-expr-input"
          aria-label="Формула фильтра скринера"
          spellCheck={false}
          className="flex-1 min-w-[220px] max-w-[430px] font-mono"
        />

        <Button
          variant="secondary"
          size="sm"
          onClick={() => void applyFilterExpr()}
          disabled={filterBusy}
          data-testid="screener-filter-apply-btn"
        >
          {filterBusy ? "Проверка…" : "Применить"}
        </Button>
        <Button
          variant="ghost"
          size="sm"
          onClick={resetFilters}
          data-testid="screener-filter-reset-btn"
        >
          Сбросить
        </Button>
        <Button
          variant="ghost"
          size="sm"
          onClick={() => {
            setPresetsInitialExpr(filterExprInput.trim());
            setPresetsModalOpen(true);
          }}
          data-testid="screener-filter-save-btn"
        >
          Сохранить пресет
        </Button>

        <div className="flex items-center gap-1 ml-auto">
          {appliedFilter.filter_expr && (
            <Badge variant="accent" title={appliedFilter.filter_expr}>
              Формула активна
            </Badge>
          )}
          {appliedFilter.filter_preset_id && (
            <Badge variant="accent">Пресет активен</Badge>
          )}
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              setPresetsInitialExpr("");
              setPresetsModalOpen(true);
            }}
            data-testid="screener-filters-btn"
          >
            <ListFilter className="h-3.5 w-3.5" strokeWidth={1.5} />
            <span>Фильтры</span>
          </Button>
          <Button
            variant="ghost"
            size="sm"
            onClick={() => setRulesModalOpen(true)}
            data-testid="screener-format-rules-btn"
          >
            <Paintbrush className="h-3.5 w-3.5" strokeWidth={1.5} />
            <span>Подсветка</span>
          </Button>
        </div>

        {filterError && (
          <div
            data-testid="screener-filter-error"
            className="w-full text-[11px] text-[#FCA5A5] font-mono"
          >
            {filterError}
          </div>
        )}
      </div>

      {/* Table Body */}
      <div className="flex-1 min-h-0 overflow-auto">
        {error && (
          <div className="m-3 px-3 py-2 rounded-md border border-red-500/25 bg-red-500/10 text-[12px] text-red-300 flex items-center justify-between gap-2">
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
          <div className="p-10 text-center text-[12px] text-[#71717A]">
            Загрузка котировок таблицы торгов…
          </div>
        ) : !error && rows.length === 0 ? (
          <div
            data-testid="screener-empty-state"
            className="p-10 text-center text-[12px] text-[#71717A]"
          >
            По выбранным фильтрам инструменты не найдены.
          </div>
        ) : (
          <table className="w-full border-collapse text-[11.5px]" data-testid="screener-table">
            <thead className="sticky top-0 z-10 bg-[#111113] text-[10px] uppercase tracking-wider text-[#71717A]">
              <tr className="border-b border-white/[0.07]">
                {visibleBaseColumns.map((col) => (
                  <th
                    key={col.key}
                    data-testid={`screener-th-${col.key}`}
                    onClick={() => (col.sortable ? handleSort(col.key) : undefined)}
                    className={`h-8 px-2.5 font-medium whitespace-nowrap select-none ${
                      col.sortable ? "cursor-pointer hover:text-[#FAFAFA] transition-colors" : ""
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
                    className="h-8 px-2.5 font-medium text-center whitespace-nowrap text-[#A1A1AA]"
                  >
                    {pluginColumnLabel(colKey)}
                  </th>
                ))}

                <th className="h-8 px-2.5 font-medium text-right whitespace-nowrap">Действия</th>
              </tr>
            </thead>

            <tbody>
              {displayedRows.map((row) => {
                const isActive = row.ticker === activeTicker;
                const rowTone = row.row_tone ?? null;
                const rowToneClass = screenerRowToneClass(rowTone);
                return (
                  <tr
                    key={`${row.board}-${row.ticker}`}
                    data-testid={`screener-row-${row.ticker}`}
                    data-row-tone={rowTone ?? undefined}
                    draggable={true}
                    onDragStart={(event) => {
                      setTickerDragData(event.dataTransfer, row.ticker);
                    }}
                    onClick={() => onSelectTicker(row.ticker)}
                    className={`group h-9 border-b border-white/[0.05] cursor-pointer transition-colors ${
                      isActive
                        ? "bg-[#18181B] shadow-[inset_2px_0_0_#3B82F6]"
                        : rowToneClass || "hover:bg-white/[0.03]"
                    }`}
                  >
                    {visibleBaseColumns.map((col) => {
                      const cellTone = row.cell_tones?.[col.key] ?? null;
                      return (
                        <td
                          key={col.key}
                          data-testid={`screener-cell-${row.ticker}-${col.key}`}
                          data-cell-tone={cellTone ?? undefined}
                          className={`px-2.5 whitespace-nowrap ${
                            col.align === "right"
                              ? "text-right"
                              : col.align === "center"
                                ? "text-center"
                                : "text-left"
                          } ${cellTone ? screenerToneClass(cellTone) : ""}`}
                        >
                          {renderCell(row, col.key)}
                        </td>
                      );
                    })}

                    {visiblePluginColumns.map((colKey) => {
                      const signal = row.plugin_signals?.[colKey];
                      return (
                        <td key={`plugin-${colKey}`} className="px-2.5 text-center whitespace-nowrap">
                          {signal ? (
                            <Badge
                              variant={pluginBadgeVariant(signal.tone)}
                              title={`Плагин: ${signal.plugin_id}`}
                              data-testid={`screener-plugin-badge-${row.ticker}-${colKey}`}
                            >
                              {signal.value}
                            </Badge>
                          ) : (
                            <span className="text-[#71717A]">—</span>
                          )}
                        </td>
                      );
                    })}

                    <td
                      className="px-2 text-right whitespace-nowrap"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <div className="inline-flex items-center gap-0.5 opacity-30 group-hover:opacity-100 focus-within:opacity-100 transition-opacity">
                        <IconButton
                          size="xs"
                          onClick={() => onSelectTicker(row.ticker)}
                          data-testid={`screener-action-chart-${row.ticker}`}
                          title={`Открыть график ${row.ticker}`}
                          aria-label={`Открыть график ${row.ticker}`}
                        >
                          <LineChart className="h-3.5 w-3.5" strokeWidth={1.5} />
                        </IconButton>
                        <IconButton
                          size="xs"
                          tone="warning"
                          onClick={() => onOpenConditionalOrder(row.ticker)}
                          data-testid={`screener-action-cond-${row.ticker}`}
                          title={`Создать условную заявку по ${row.ticker}`}
                          aria-label={`Создать условную заявку по ${row.ticker}`}
                        >
                          <ShieldAlert className="h-3.5 w-3.5" strokeWidth={1.5} />
                        </IconButton>
                        <IconButton
                          size="xs"
                          onClick={() =>
                            onAskCopilot(
                              `Разбери инструмент ${row.ticker} (${row.name}): цена ${formatPrice(row.last_price)}, изменение ${formatPercent(row.change_pct, true, 2)}, RVOL ${formatDecimalNoPercent(row.rvol, 2)}, режим ${row.regime ?? "—"}. Какие ключевые уровни и риски?`,
                            )
                          }
                          data-testid={`screener-action-copilot-${row.ticker}`}
                          title={`Спросить Copilot про ${row.ticker}`}
                          aria-label={`Спросить Copilot про ${row.ticker}`}
                        >
                          <Sparkles className="h-3.5 w-3.5" strokeWidth={1.5} />
                        </IconButton>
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
        className="h-8 shrink-0 border-t border-white/[0.07] bg-[#111113] px-3 flex items-center justify-between gap-3 text-[11px] text-[#71717A]"
      >
        <div className="flex items-center gap-3 min-w-0">
          <span className="font-num tabular-nums whitespace-nowrap">
            Показано <span className="text-[#FAFAFA] font-medium">{shownFrom}–{shownTo}</span> из{" "}
            <span className="text-[#FAFAFA] font-medium">{effectiveTotal}</span>
          </span>
          <span className="hidden md:inline truncate">
            Сортировка: <span className="text-[#A1A1AA]">{sortBy}</span> (
            {sortDir === "desc" ? "убыв." : "возр."})
          </span>
        </div>

        <div className="flex items-center gap-1 shrink-0">
          <Button
            variant="ghost"
            size="xs"
            disabled={!canPrev || loading}
            onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
            data-testid="screener-prev-page"
          >
            <ChevronLeft className="h-3 w-3" strokeWidth={1.5} />
            <span>Назад</span>
          </Button>
          <Button
            variant="ghost"
            size="xs"
            disabled={!canNext || loading}
            onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
            data-testid="screener-next-page"
          >
            <span>Далее</span>
            <ChevronRight className="h-3 w-3" strokeWidth={1.5} />
          </Button>
        </div>
      </div>

      {/* Stage 22-2B lazy filter preset manager */}
      {presetsModalOpen && (
        <Suspense fallback={null}>
          <ScreenerFilterPresetsModal
            open
            presets={filterPresets}
            initialExpr={presetsInitialExpr}
            onChanged={loadPresets}
            onClose={() => setPresetsModalOpen(false)}
          />
        </Suspense>
      )}

      {/* Stage 22-2B lazy conditional formatting rules manager */}
      {rulesModalOpen && (
        <Suspense fallback={null}>
          <ScreenerFormatRulesModal
            open
            onChanged={() => void loadRows()}
            onClose={() => setRulesModalOpen(false)}
          />
        </Suspense>
      )}
    </section>
  );
}
