import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  AlertTriangle,
  Database,
  ExternalLink,
  MessageSquarePlus,
  Plus,
  RefreshCw,
  Rss,
  Sparkles,
  Tag,
  Trash2,
} from "lucide-react";
import {
  addNewsSource,
  deleteNewsSource,
  fetchNews,
  fetchNewsSources,
  fetchRecorderStatus,
  refreshNewsNow,
  runRecorderLabelNow,
  seedDemoNews,
  toggleNewsSource,
  toggleRecorder,
} from "../lib/api";
import { decimalSign, formatPercent } from "../lib/format";
import type {
  NewsItemView,
  NewsShockLevel,
  NewsSourceView,
  RecorderStatusResponse,
} from "../types/api";

type NewsFilter = "all" | "ticker" | "macro" | "high";
type CustomSourceType = "rss" | "telegram_web";

export interface NewsRadarTabProps {
  activeTicker: string;
  onSelectTicker?: (ticker: string) => void;
  onAskCopilot?: (prompt: string) => void;
  onNewsUpdated?: () => void;
}

const MSK_TIME_FMT = new Intl.DateTimeFormat("ru-RU", {
  timeZone: "Europe/Moscow",
  day: "2-digit",
  month: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
});

const RU_INT_FMT = new Intl.NumberFormat("ru-RU", {
  maximumFractionDigits: 0,
});

const RU_DEC1_FMT = new Intl.NumberFormat("ru-RU", {
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});

function formatMskTime(iso: string | null | undefined): string {
  if (!iso) {
    return "—";
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  return MSK_TIME_FMT.format(date);
}

function formatIntRu(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  return RU_INT_FMT.format(value);
}

function formatDiskRu(
  diskKb: number | null | undefined,
  diskMb: number | null | undefined,
): string {
  if (diskMb !== null && diskMb !== undefined && Number.isFinite(diskMb) && diskMb >= 1) {
    return `${RU_DEC1_FMT.format(diskMb)}\u00A0МБ`;
  }
  if (diskKb === null || diskKb === undefined || !Number.isFinite(diskKb)) {
    return "—";
  }
  if (diskKb === 0) {
    return "0\u00A0КБ";
  }
  return `${RU_DEC1_FMT.format(diskKb)}\u00A0КБ`;
}

function isSafeHttpUrl(url: string | null | undefined): boolean {
  if (!url) {
    return false;
  }
  const trimmed = url.trim();
  if (!trimmed.startsWith("http://") && !trimmed.startsWith("https://")) {
    return false;
  }
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === "http:" || parsed.protocol === "https:";
  } catch {
    return false;
  }
}

function shockBadgeClass(level: NewsShockLevel | string): string {
  if (level === "HIGH") {
    return "border-amber-500/55 bg-amber-500/18 text-amber-300";
  }
  if (level === "MEDIUM") {
    return "border-blue-500/25 bg-[#3B82F6]/[0.12] text-blue-400";
  }
  return "border-[#27272A] bg-[#09090B] text-[#A1A1AA]";
}

function sentimentMeta(sentiment: string): { dotCls: string; textCls: string; label: string } {
  if (sentiment === "POSITIVE") {
    return { dotCls: "bg-emerald-400", textCls: "text-emerald-300", label: "Поз." };
  }
  if (sentiment === "NEGATIVE") {
    return { dotCls: "bg-rose-400", textCls: "text-rose-300", label: "Нег." };
  }
  return { dotCls: "bg-[#71717A]", textCls: "text-[#A1A1AA]", label: "Нейт." };
}

function sourceTypeBadge(sourceType: string): { label: string; cls: string } {
  if (sourceType === "moex_iss") {
    return { label: "MOEX", cls: "border-emerald-500/40 bg-emerald-500/12 text-emerald-300" };
  }
  if (sourceType === "telegram_web") {
    return { label: "TG", cls: "border-blue-500/25 bg-[#3B82F6]/[0.12] text-blue-400" };
  }
  return { label: "RSS", cls: "border-amber-500/40 bg-amber-500/12 text-amber-300" };
}

function reactionColorClass(value: string | null | undefined): string {
  const sign = decimalSign(value);
  if (sign === 1) {
    return "text-emerald-300";
  }
  if (sign === -1) {
    return "text-rose-300";
  }
  return "text-[#A1A1AA]";
}

function buildCopilotPrompt(item: NewsItemView, activeTicker: string): string {
  const targetTicker =
    item.tickers.find((t) => t !== "MACRO") ?? (activeTicker || "MACRO");
  return (
    `Разбери новость @${targetTicker} @news: «${item.title}» ` +
    `(категория: ${item.category}, шок: ${item.shock_level}, источник: ${item.primary_source}). ` +
    `Какие факты, риски и сценарии реакции рынка стоит проверить (без инвестиционных рекомендаций)?`
  );
}

function buildSourcesTooltip(item: NewsItemView): string {
  if (item.sources_list && item.sources_list.length > 0) {
    const uniqueNames = Array.from(new Set(item.sources_list.map((s) => s.source).filter(Boolean)));
    if (uniqueNames.length > 0) {
      return `Источники: ${uniqueNames.join(", ")}`;
    }
  }
  return `Источник: ${item.primary_source}`;
}

function hasReactionData(item: NewsItemView): boolean {
  return (
    item.labeled_status === "LABELED" ||
    item.ret_5m_pct !== null && item.ret_5m_pct !== undefined ||
    item.ret_15m_pct !== null && item.ret_15m_pct !== undefined ||
    item.ret_60m_pct !== null && item.ret_60m_pct !== undefined
  );
}

export function NewsRadarTab({
  activeTicker,
  onSelectTicker,
  onAskCopilot,
  onNewsUpdated,
}: NewsRadarTabProps) {
  const [filter, setFilter] = useState<NewsFilter>("all");
  const [items, setItems] = useState<NewsItemView[]>([]);
  const [loadingNews, setLoadingNews] = useState(false);
  const [newsError, setNewsError] = useState<string | null>(null);

  const [sources, setSources] = useState<NewsSourceView[]>([]);
  const [showSources, setShowSources] = useState(false);
  const [loadingSources, setLoadingSources] = useState(false);
  const [sourceError, setSourceError] = useState<string | null>(null);
  const [sourceBusyId, setSourceBusyId] = useState<string | null>(null);

  const [newSourceName, setNewSourceName] = useState("");
  const [newSourceType, setNewSourceType] = useState<CustomSourceType>("rss");
  const [newSourceUrl, setNewSourceUrl] = useState("");
  const [addingSource, setAddingSource] = useState(false);

  const [recorder, setRecorder] = useState<RecorderStatusResponse | null>(null);
  const [recorderBusy, setRecorderBusy] = useState(false);
  const [labelingBusy, setLabelingBusy] = useState(false);

  const [refreshing, setRefreshing] = useState(false);
  const [seedingDemo, setSeedingDemo] = useState(false);
  const [statusToast, setStatusToast] = useState<{ kind: "ok" | "err"; text: string } | null>(
    null,
  );

  const loadNews = useCallback(
    async (targetFilter: NewsFilter = filter) => {
      setLoadingNews(true);
      setNewsError(null);
      try {
        const params =
          targetFilter === "ticker"
            ? { ticker: activeTicker, limit: 60 }
            : targetFilter === "macro"
              ? { category: "CBR_MACRO", limit: 60 }
              : targetFilter === "high"
                ? { shock_level: "HIGH", limit: 60 }
                : { limit: 60 };
        const res = await fetchNews(params);
        setItems(res.items ?? []);
      } catch (err) {
        setNewsError(err instanceof Error ? err.message : "Не удалось загрузить новости");
      } finally {
        setLoadingNews(false);
      }
    },
    [activeTicker, filter],
  );

  const loadSources = useCallback(async () => {
    setLoadingSources(true);
    try {
      const res = await fetchNewsSources();
      setSources(res.sources ?? []);
    } catch (err) {
      setSourceError(err instanceof Error ? err.message : "Не удалось загрузить источники");
    } finally {
      setLoadingSources(false);
    }
  }, []);

  const loadRecorder = useCallback(async () => {
    try {
      const res = await fetchRecorderStatus();
      setRecorder(res);
    } catch {
      // Keep previous status silently if recorder endpoint is temporarily unavailable
    }
  }, []);

  useEffect(() => {
    void loadNews(filter);
  }, [filter, activeTicker, loadNews]);

  useEffect(() => {
    void loadSources();
    void loadRecorder();
  }, [loadSources, loadRecorder]);

  const handleRefresh = async () => {
    setRefreshing(true);
    setStatusToast(null);
    try {
      const res = await refreshNewsNow();
      const inserted = res.inserted ?? 0;
      const deduplicated = res.deduplicated ?? 0;
      const errCount = res.errors?.length ?? 0;
      setStatusToast({
        kind: errCount > 0 && inserted === 0 ? "err" : "ok",
        text: `Новых: ${formatIntRu(inserted)} · Дублей: ${formatIntRu(deduplicated)}${
          errCount > 0 ? ` · Ошибок: ${formatIntRu(errCount)}` : ""
        }`,
      });
      await Promise.all([loadNews(filter), loadSources(), loadRecorder()]);
      onNewsUpdated?.();
    } catch (err) {
      setStatusToast({
        kind: "err",
        text: err instanceof Error ? err.message : "Ошибка обновления новостей",
      });
    } finally {
      setRefreshing(false);
    }
  };

  const handleSeedDemo = async () => {
    setSeedingDemo(true);
    setStatusToast(null);
    try {
      const res = await seedDemoNews();
      const inserted = res.inserted ?? 0;
      const deduplicated = res.deduplicated ?? 0;
      setStatusToast({
        kind: "ok",
        text: `Демо MOEX: новых ${formatIntRu(inserted)} · дублей ${formatIntRu(deduplicated)}`,
      });
      if (res.stats) {
        setRecorder(res.stats);
      }
      await Promise.all([loadNews(filter), loadSources(), ...(res.stats ? [] : [loadRecorder()])]);
      onNewsUpdated?.();
    } catch (err) {
      setStatusToast({
        kind: "err",
        text: err instanceof Error ? err.message : "Не удалось загрузить демо MOEX",
      });
    } finally {
      setSeedingDemo(false);
    }
  };

  const handleToggleSource = async (source: NewsSourceView) => {
    setSourceBusyId(source.id);
    setSourceError(null);
    try {
      const updated = await toggleNewsSource(source.id, !source.enabled);
      setSources((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
      await loadNews(filter);
      onNewsUpdated?.();
    } catch (err) {
      setSourceError(err instanceof Error ? err.message : "Не удалось изменить статус источника");
    } finally {
      setSourceBusyId(null);
    }
  };

  const handleDeleteSource = async (source: NewsSourceView) => {
    setSourceBusyId(source.id);
    setSourceError(null);
    try {
      await deleteNewsSource(source.id);
      setSources((prev) => prev.filter((s) => s.id !== source.id));
      await loadNews(filter);
      onNewsUpdated?.();
    } catch (err) {
      setSourceError(err instanceof Error ? err.message : "Не удалось удалить источник");
    } finally {
      setSourceBusyId(null);
    }
  };

  const handleAddSource = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const name = newSourceName.trim();
    const url = newSourceUrl.trim();
    if (!name || !url) {
      setSourceError("Укажите название и URL источника");
      return;
    }
    setAddingSource(true);
    setSourceError(null);
    try {
      const created = await addNewsSource({
        name,
        source_type: newSourceType,
        url,
        enabled: true,
      });
      setSources((prev) => [...prev, created]);
      setNewSourceName("");
      setNewSourceUrl("");
      setStatusToast({ kind: "ok", text: `Добавлен источник: ${created.name}` });
      onNewsUpdated?.();
    } catch (err) {
      setSourceError(err instanceof Error ? err.message : "Источник отклонён проверкой");
    } finally {
      setAddingSource(false);
    }
  };

  const handleToggleRecorder = async () => {
    if (!recorder) {
      return;
    }
    setRecorderBusy(true);
    try {
      const updated = await toggleRecorder(!recorder.enabled);
      setRecorder(updated);
    } catch (err) {
      setStatusToast({
        kind: "err",
        text: err instanceof Error ? err.message : "Не удалось переключить запись",
      });
    } finally {
      setRecorderBusy(false);
    }
  };

  const handleLabelNow = async () => {
    setLabelingBusy(true);
    try {
      const res = await runRecorderLabelNow();
      setRecorder(res.stats);
      setStatusToast({
        kind: "ok",
        text: `Размечено реакций: ${formatIntRu(res.labeled)} · в ожидании: ${formatIntRu(res.still_pending)}`,
      });
      await loadNews(filter);
      onNewsUpdated?.();
    } catch (err) {
      setStatusToast({
        kind: "err",
        text: err instanceof Error ? err.message : "Ошибка разметки реакций",
      });
    } finally {
      setLabelingBusy(false);
    }
  };

  const labeledCategories = (recorder?.category_summary ?? []).filter((c) => c.labeled_count > 0);

  return (
    <div
      className="flex-1 min-h-0 flex flex-col overflow-hidden bg-[#111113]"
      data-testid="news-radar-tab"
    >
      {/* Top control bar */}
      <div className="shrink-0 min-h-[30px] px-2.5 py-1 border-b border-[#27272A]/70 flex flex-wrap items-center justify-between gap-1.5 bg-[#111113]">
        <div className="flex flex-wrap items-center gap-1 min-w-0">
          {(
            [
              ["all", "Все", "news-filter-all"],
              ["ticker", `Тикер (${activeTicker})`, "news-filter-ticker"],
              ["macro", "Макро/ЦБ", "news-filter-macro"],
              ["high", "HIGH-шоки", "news-filter-high"],
            ] as [NewsFilter, string, string][]
          ).map(([id, label, testId]) => (
            <button
              key={id}
              type="button"
              onClick={() => setFilter(id)}
              data-testid={testId}
              className={`h-[21px] px-2 rounded border text-[10.5px] font-medium transition-colors cursor-pointer whitespace-nowrap ${
                filter === id
                  ? id === "high"
                    ? "border-amber-500/55 bg-amber-500/18 text-amber-200"
                    : "border-emerald-500/45 bg-emerald-500/15 text-emerald-200"
                  : "border-[#27272A] bg-[#09090B] text-[#A1A1AA] hover:text-[#FAFAFA] hover:border-[#27272A]"
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-1.5 shrink-0 max-w-full">
          {statusToast && (
            <span
              data-testid="news-status-toast"
              className={`text-[10px] font-num truncate max-w-[260px] ${
                statusToast.kind === "ok" ? "text-emerald-300" : "text-rose-300"
              }`}
              title={statusToast.text}
            >
              {statusToast.text}
            </span>
          )}

          <button
            type="button"
            onClick={() => void handleRefresh()}
            disabled={refreshing}
            data-testid="news-refresh-btn"
            className="h-[22px] px-2 rounded border border-[#27272A] bg-[#18181B] hover:border-white/[0.18] hover:text-[#FAFAFA] text-[10.5px] font-medium text-[#FAFAFA] disabled:opacity-50 cursor-pointer disabled:cursor-not-allowed flex items-center gap-1 transition-colors whitespace-nowrap"
          >
            <RefreshCw className={`h-3 w-3 shrink-0 ${refreshing ? "animate-spin" : ""}`} />
            <span>Обновить</span>
          </button>

          <button
            type="button"
            onClick={() => void handleSeedDemo()}
            disabled={seedingDemo}
            data-testid="news-seed-demo-btn"
            className="h-[22px] px-2 rounded border border-amber-500/40 bg-amber-500/12 hover:bg-amber-500/20 text-[10.5px] font-medium text-amber-200 disabled:opacity-50 cursor-pointer disabled:cursor-not-allowed flex items-center gap-1 transition-colors whitespace-nowrap"
          >
            <Sparkles className="h-3 w-3 shrink-0" />
            <span>Демо MOEX</span>
          </button>

          <button
            type="button"
            onClick={() => {
              setShowSources((prev) => !prev);
              setSourceError(null);
            }}
            data-testid="news-sources-toggle-btn"
            aria-expanded={showSources}
            className={`h-[22px] px-2 rounded border text-[10.5px] font-medium cursor-pointer flex items-center gap-1 transition-colors whitespace-nowrap ${
              showSources
                ? "border-blue-500/25 bg-[#3B82F6]/[0.12] text-blue-400"
                : "border-[#27272A] bg-[#09090B] text-[#A1A1AA] hover:text-[#FAFAFA]"
            }`}
          >
            <Rss className="h-3 w-3 shrink-0" />
            <span>Источники</span>
            {sources.length > 0 && (
              <span className="font-num text-[9.5px] opacity-80">({sources.length})</span>
            )}
          </button>
        </div>
      </div>

      {/* Collapsible Sources Manager */}
      {showSources && (
        <div
          data-testid="news-sources-panel"
          className="shrink-0 border-b border-[#27272A] bg-[#09090B] px-2.5 py-2 space-y-2 max-h-[155px] overflow-y-auto"
        >
          <div className="flex flex-wrap items-center gap-1.5">
            {loadingSources && sources.length === 0 ? (
              <span className="text-[10.5px] text-[#71717A]">Загрузка источников…</span>
            ) : (
              sources.map((src) => {
                const typeBadge = sourceTypeBadge(src.source_type);
                const busy = sourceBusyId === src.id;
                return (
                  <div
                    key={src.id}
                    data-testid={`news-source-item-${src.id}`}
                    className={`inline-flex items-center gap-1.5 px-1.5 py-0.5 rounded border text-[10px] max-w-full ${
                      src.enabled
                        ? "border-[#27272A] bg-[#18181B] text-[#FAFAFA]"
                        : "border-[#27272A] bg-[#09090B] text-[#71717A]"
                    }`}
                  >
                    <span className={`px-1 py-px rounded border text-[9px] font-mono ${typeBadge.cls}`}>
                      {typeBadge.label}
                    </span>
                    <span className="truncate max-w-[140px] font-medium" title={src.url}>
                      {src.name}
                    </span>
                    <span className="font-num text-[#A1A1AA] whitespace-nowrap">
                      {formatIntRu(src.items_count)}
                    </span>
                    {src.last_error && (
                      <span
                        className="inline-flex items-center text-amber-300"
                        title={src.last_error}
                        data-testid={`news-source-err-icon-${src.id}`}
                      >
                        <AlertTriangle className="h-3 w-3" />
                      </span>
                    )}
                    <button
                      type="button"
                      role="switch"
                      aria-checked={src.enabled}
                      aria-label={`Переключить источник ${src.name}`}
                      disabled={busy}
                      onClick={() => void handleToggleSource(src)}
                      data-testid={`news-source-toggle-${src.id}`}
                      className={`px-1.5 py-px rounded border text-[9px] font-medium cursor-pointer disabled:opacity-45 transition-colors ${
                        src.enabled
                          ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                          : "border-[#27272A] bg-[#09090B] text-[#A1A1AA]"
                      }`}
                    >
                      {src.enabled ? "Вкл" : "Выкл"}
                    </button>
                    {!src.is_builtin && (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void handleDeleteSource(src)}
                        aria-label={`Удалить источник ${src.name}`}
                        title="Удалить источник"
                        data-testid={`news-source-delete-${src.id}`}
                        className="p-0.5 rounded text-[#A1A1AA] hover:text-rose-300 hover:bg-rose-500/12 cursor-pointer disabled:opacity-45 transition-colors"
                      >
                        <Trash2 className="h-3 w-3" />
                      </button>
                    )}
                  </div>
                );
              })
            )}
          </div>

          <form
            onSubmit={(e) => void handleAddSource(e)}
            className="flex flex-wrap items-center gap-1.5"
          >
            <input
              type="text"
              value={newSourceName}
              onChange={(e) => {
                setNewSourceName(e.target.value);
                setSourceError(null);
              }}
              placeholder="Название источника"
              data-testid="news-source-name-input"
              className="h-[22px] w-[140px] max-w-full px-2 rounded bg-[#09090B] border border-[#27272A] focus:border-white/[0.22] focus:outline-none text-[10.5px] text-[#FAFAFA] placeholder:text-[#71717A]"
            />
            <select
              value={newSourceType}
              onChange={(e) => {
                setNewSourceType(e.target.value as CustomSourceType);
                setSourceError(null);
              }}
              aria-label="Тип источника"
              data-testid="news-source-type-select"
              className="h-[22px] px-1.5 rounded bg-[#09090B] border border-[#27272A] focus:border-white/[0.22] focus:outline-none text-[10.5px] text-[#FAFAFA]"
            >
              <option value="rss">RSS</option>
              <option value="telegram_web">Telegram (t.me/s/)</option>
            </select>
            <input
              type="text"
              value={newSourceUrl}
              onChange={(e) => {
                setNewSourceUrl(e.target.value);
                setSourceError(null);
              }}
              placeholder={
                newSourceType === "telegram_web"
                  ? "https://t.me/s/channel"
                  : "https://example.com/rss.xml"
              }
              data-testid="news-source-url-input"
              className="h-[22px] flex-1 min-w-[180px] px-2 rounded bg-[#09090B] border border-[#27272A] focus:border-white/[0.22] focus:outline-none text-[10.5px] text-[#FAFAFA] placeholder:text-[#71717A]"
            />
            <button
              type="submit"
              disabled={addingSource}
              data-testid="news-source-add-btn"
              className="h-[22px] px-2 rounded border border-emerald-500/45 bg-emerald-500/15 hover:bg-emerald-500/25 text-[10.5px] font-medium text-emerald-200 disabled:opacity-45 cursor-pointer disabled:cursor-not-allowed flex items-center gap-1 transition-colors whitespace-nowrap"
            >
              <Plus className="h-3 w-3 shrink-0" />
              <span>Добавить</span>
            </button>
          </form>

          {sourceError && (
            <div
              data-testid="news-source-error"
              role="alert"
              className="px-2 py-1 rounded border border-rose-500/45 bg-rose-500/12 text-[10.5px] text-rose-200 break-words"
            >
              {sourceError}
            </div>
          )}
        </div>
      )}

      {/* News Feed */}
      <div className="flex-1 min-h-0 overflow-y-auto overflow-x-hidden divide-y divide-[#27272A]/45">
        {newsError && (
          <div
            data-testid="news-feed-error"
            className="px-3 py-2 text-[11px] text-rose-300 bg-rose-500/10 border-b border-rose-500/30"
          >
            {newsError}
          </div>
        )}

        {loadingNews && items.length === 0 ? (
          <div className="px-3 py-6 text-center text-[11px] text-[#71717A]">
            Загрузка новостей…
          </div>
        ) : items.length === 0 ? (
          <div
            data-testid="news-empty-state"
            className="px-3 py-6 flex flex-col items-center justify-center gap-2 text-center"
          >
            <span className="text-[11px] text-[#A1A1AA]">
              Новостей по выбранному фильтру пока нет
            </span>
            <div className="flex flex-wrap items-center justify-center gap-2">
              <button
                type="button"
                onClick={() => void handleSeedDemo()}
                disabled={seedingDemo}
                className="h-[24px] px-2.5 rounded border border-amber-500/45 bg-amber-500/15 hover:bg-amber-500/25 text-[11px] font-medium text-amber-200 cursor-pointer disabled:opacity-50"
              >
                Загрузить демо MOEX
              </button>
              <button
                type="button"
                onClick={() => void handleRefresh()}
                disabled={refreshing}
                className="h-[24px] px-2.5 rounded border border-[#27272A] bg-[#18181B] hover:border-white/[0.18] text-[11px] font-medium text-[#FAFAFA] cursor-pointer disabled:opacity-50"
              >
                Обновить
              </button>
            </div>
          </div>
        ) : (
          items.map((item) => {
            const sent = sentimentMeta(item.sentiment);
            const showSafeLink = isSafeHttpUrl(item.url);
            const showReactions = hasReactionData(item);
            return (
              <div
                key={item.id}
                data-testid="news-item-row"
                className="px-2.5 py-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] hover:bg-[#18181B]/75 transition-colors min-w-0"
              >
                <span className="text-[10px] font-num text-[#71717A] shrink-0 whitespace-nowrap">
                  {formatMskTime(item.ts_published_utc)} МСК
                </span>

                <span
                  className={`px-1 py-px rounded border text-[9px] font-mono font-semibold shrink-0 ${shockBadgeClass(
                    item.shock_level,
                  )}`}
                >
                  {item.shock_level}
                </span>

                <span
                  className={`inline-flex items-center gap-1 text-[10px] font-medium shrink-0 ${sent.textCls}`}
                  title={item.sentiment}
                >
                  <span className={`h-1.5 w-1.5 rounded-full ${sent.dotCls}`} />
                  <span>{sent.label}</span>
                </span>

                <div className="flex items-center gap-1 shrink-0">
                  {item.tickers.map((t) =>
                    t !== "MACRO" ? (
                      <button
                        key={t}
                        type="button"
                        onClick={() => onSelectTicker?.(t)}
                        data-testid={`news-ticker-chip-${t}`}
                        className="px-1.5 py-px rounded border border-white/[0.12] bg-white/[0.08] hover:bg-white/[0.08] text-[9.5px] font-mono font-semibold text-[#FAFAFA] cursor-pointer transition-colors"
                      >
                        {t}
                      </button>
                    ) : (
                      <span
                        key={t}
                        className="px-1.5 py-px rounded border border-[#27272A] bg-[#09090B] text-[9.5px] font-mono text-[#A1A1AA]"
                      >
                        MACRO
                      </span>
                    ),
                  )}
                </div>

                <div className="flex-1 min-w-[160px] flex items-center gap-1 text-[#FAFAFA]">
                  <span className="truncate" title={item.title}>
                    {item.title}
                  </span>
                  {showSafeLink && (
                    <a
                      href={item.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      aria-label="Открыть первоисточник"
                      title={item.primary_source}
                      className="text-[#71717A] hover:text-[#FAFAFA] shrink-0"
                    >
                      <ExternalLink className="h-3 w-3" />
                    </a>
                  )}
                </div>

                {item.repost_count > 1 && (
                  <span
                    data-testid="news-repost-badge"
                    title={buildSourcesTooltip(item)}
                    className="px-1.5 py-px rounded border border-purple-500/40 bg-purple-500/12 text-[9.5px] font-num font-medium text-purple-200 shrink-0 whitespace-nowrap"
                  >
                    ×{formatIntRu(item.repost_count)} ист.
                  </span>
                )}

                {showReactions && (
                  <span
                    data-testid="news-reaction-pills"
                    title={
                      item.ret_60m_pct != null
                        ? `T+60м: ${formatPercent(item.ret_60m_pct, true, 1)}`
                        : "Реакция цены после публикации"
                    }
                    className="px-1.5 py-px rounded border border-[#27272A] bg-[#09090B] text-[9.5px] font-num shrink-0 whitespace-nowrap flex items-center gap-1"
                  >
                    <span className="text-[#71717A]">5м:</span>
                    <span className={reactionColorClass(item.ret_5m_pct)}>
                      {formatPercent(item.ret_5m_pct, true, 1)}
                    </span>
                    <span className="text-[#71717A]">·</span>
                    <span className="text-[#71717A]">15м:</span>
                    <span className={reactionColorClass(item.ret_15m_pct)}>
                      {formatPercent(item.ret_15m_pct, true, 1)}
                    </span>
                  </span>
                )}

                <button
                  type="button"
                  onClick={() => onAskCopilot?.(buildCopilotPrompt(item, activeTicker))}
                  disabled={!onAskCopilot}
                  data-testid="news-ask-copilot-btn"
                  className="h-[20px] px-1.5 rounded border border-blue-500/25 bg-[#3B82F6]/[0.12] hover:bg-white/[0.08] text-[9.5px] font-medium text-blue-400 disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed flex items-center gap-1 shrink-0 whitespace-nowrap transition-colors"
                >
                  <MessageSquarePlus className="h-3 w-3 shrink-0" />
                  <span>В Copilot</span>
                </button>
              </div>
            );
          })
        )}
      </div>

      {/* Compact Black-Box Recorder Status Strip */}
      <div
        data-testid="blackbox-status-strip"
        className="shrink-0 border-t border-[#27272A] bg-[#09090B] px-2.5 py-1 flex flex-col gap-1 text-[10px]"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2 min-w-0">
            <button
              type="button"
              onClick={() => void handleToggleRecorder()}
              disabled={!recorder || recorderBusy}
              aria-pressed={recorder?.enabled ?? false}
              data-testid="blackbox-toggle-btn"
              className={`h-[20px] px-2 rounded border text-[10px] font-medium cursor-pointer disabled:opacity-45 flex items-center gap-1 transition-colors whitespace-nowrap ${
                recorder?.enabled
                  ? "border-emerald-500/45 bg-emerald-500/15 text-emerald-300"
                  : "border-[#27272A] bg-[#18181B] text-[#A1A1AA] hover:text-[#FAFAFA]"
              }`}
            >
              <Database className="h-3 w-3 shrink-0" />
              <span>{recorder?.enabled ? "Запись: вкл" : "Запись: пауза"}</span>
            </button>

            <span className="font-num text-[#A1A1AA] whitespace-nowrap">
              Срезов рынка:{" "}
              <span className="text-[#FAFAFA]">
                {formatIntRu(recorder?.market_snapshots_count)}
              </span>
              {" · "}Новостей:{" "}
              <span className="text-[#FAFAFA]">{formatIntRu(recorder?.news_events_count)}</span>
              {" · "}Размечено T+15m:{" "}
              <span className="text-[#FAFAFA]">{formatIntRu(recorder?.labeled_count)}</span>
              {" · "}Размер:{" "}
              <span className="text-[#FAFAFA]">
                {formatDiskRu(recorder?.disk_kb, recorder?.disk_mb)}
              </span>
            </span>

            {recorder && (
              <span
                data-testid="blackbox-readiness-pill"
                title={recorder.ml_readiness_note_ru}
                className={`px-1.5 py-px rounded border text-[9.5px] font-medium whitespace-nowrap ${
                  recorder.ml_ready
                    ? "border-emerald-500/40 bg-emerald-500/12 text-emerald-300"
                    : "border-[#27272A] bg-[#09090B] text-[#A1A1AA]"
                }`}
              >
                {recorder.ml_ready ? "ML готов" : "Сбор данных"}
              </span>
            )}
          </div>

          <button
            type="button"
            onClick={() => void handleLabelNow()}
            disabled={labelingBusy}
            data-testid="blackbox-label-now-btn"
            className="h-[20px] px-2 rounded border border-white/[0.12] bg-white/[0.08] hover:bg-white/[0.08] text-[10px] font-medium text-[#FAFAFA] disabled:opacity-45 cursor-pointer disabled:cursor-not-allowed flex items-center gap-1 whitespace-nowrap transition-colors"
          >
            <Tag className="h-3 w-3 shrink-0" />
            <span>{labelingBusy ? "Разметка…" : "Разметить реакции"}</span>
          </button>
        </div>

        {labeledCategories.length > 0 && (
          <div
            data-testid="blackbox-category-summary"
            className="flex flex-wrap items-center gap-1.5 text-[9.5px] font-num"
          >
            {labeledCategories.map((cat) => (
              <span
                key={cat.category}
                className="px-1.5 py-px rounded border border-[#27272A] bg-[#09090B] text-[#A1A1AA] whitespace-nowrap"
              >
                <span className="font-mono text-[#FAFAFA]">{cat.category}</span>:{" "}
                5м{" "}
                <span className={reactionColorClass(cat.avg_ret_5m_pct)}>
                  {formatPercent(cat.avg_ret_5m_pct, true, 1)}
                </span>
                {" · "}15м{" "}
                <span className={reactionColorClass(cat.avg_ret_15m_pct)}>
                  {formatPercent(cat.avg_ret_15m_pct, true, 1)}
                </span>
              </span>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
