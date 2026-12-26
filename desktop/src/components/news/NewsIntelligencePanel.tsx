import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import {
  ChevronDown,
  ChevronRight,
  ExternalLink,
  MessageSquarePlus,
  Plus,
  RefreshCw,
  Rss,
  Sparkles,
  Trash2,
} from "lucide-react";
import {
  fetchNewsIntelSources,
  fetchNewsStories,
  refreshNewsIntel,
  seedDemoNewsIntel,
  updateNewsIntelSources,
  type NewsIntelSource,
  type NewsStoryItem,
  type ReactionStatus,
  type VerificationStatus,
} from "../../lib/newsIntelligenceApi";

export interface NewsIntelligencePanelProps {
  activeTicker?: string;
  onSelectTicker?: (ticker: string) => void;
  onAskCopilot?: (prompt: string) => void;
  onNewsUpdated?: () => void;
}

const MSK_FMT = new Intl.DateTimeFormat("ru-RU", {
  timeZone: "Europe/Moscow",
  day: "2-digit",
  month: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
});

const EVENT_TYPE_LABELS: Record<string, string> = {
  BOND_DEFAULT_OR_RESTRUCTURING: "ВДО / Дефолт",
  SPO_OR_DILUTION: "Допэмиссия",
  CBR_RATE_OR_MACRO: "ЦБ РФ / Макро",
  SANCTIONS_OR_REGULATORY: "Санкции / Регул.",
  DIVIDENDS: "Дивиденды",
  COMMODITY_FX_SHOCK: "Сырьё / FX",
  MNA_BUYBACK: "M&A / Байбэк",
  EARNINGS_IFRS_RAS: "МСФО / РСБУ",
  ANALYST_OPINION_OR_NOISE: "Мнение / Шум",
};

function formatMsk(iso: string): string {
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return "—";
  return MSK_FMT.format(dt);
}

function formatDecRu(val: string | null | undefined): string {
  if (val === null || val === undefined || val === "") return "—";
  return val.replace(".", ",");
}

function isSafeHttpUrl(url: string | null | undefined): boolean {
  if (!url) return false;
  try {
    const parsed = new URL(url.trim());
    return parsed.protocol === "https:" || parsed.protocol === "http:";
  } catch {
    return false;
  }
}

function credibilityBadge(status: VerificationStatus, sourcesCount: number): {
  label: string;
  cls: string;
} {
  switch (status) {
    case "OFFICIAL":
      return { label: "ОФИЦИАЛЬНО", cls: "bg-[var(--color-up-tint)] text-[#86EFAC]" };
    case "CORROBORATED":
      return {
        label: `ПОДТВЕРЖДЕНО · ${sourcesCount}`,
        cls: "bg-[var(--color-accent-tint)] text-[#93C5FD]",
      };
    case "SINGLE_SOURCE":
      return { label: "1 ИСТОЧНИК", cls: "bg-[var(--color-warn-tint)] text-[#FCD34D]" };
    case "RUMOR_OR_OPINION":
    default:
      return { label: "СЛУХ", cls: "bg-white/[0.06] text-[var(--text-muted)]" };
  }
}

function reactionBadge(status: ReactionStatus, atr: string | null, vol: string | null): {
  label: string;
  cls: string;
} {
  if (status === "MARKET_MOVING") {
    const parts = [
      atr !== null ? `${formatDecRu(atr)} ATR` : null,
      vol !== null ? `Vol ${formatDecRu(vol)}×` : null,
    ].filter(Boolean);
    return {
      label: parts.length > 0 ? `ДВИГАЕТ РЫНОК · ${parts.join(" · ")}` : "ДВИГАЕТ РЫНОК",
      cls: "bg-[var(--color-down-tint)] text-[#FCA5A5]",
    };
  }
  if (status === "PRICED_IN") {
    return { label: "В ЦЕНЕ", cls: "bg-white/[0.06] text-[var(--text-secondary)]" };
  }
  return { label: "ОЖИДАНИЕ", cls: "bg-white/[0.04] text-[var(--text-muted)]" };
}

function sourceHealthDot(src: NewsIntelSource): string {
  if (!src.enabled) return "bg-[var(--text-muted)] opacity-45";
  if (src.last_error) return "bg-[#F59E0B]";
  if (src.last_ok_utc) return "bg-[#22C55E]";
  return "bg-[var(--text-secondary)]";
}

function buildStoryPrompt(story: NewsStoryItem, fallbackTicker?: string): string {
  const t = story.tickers.find((x) => x !== "MACRO") ?? fallbackTicker ?? "MACRO";
  const summary = story.llm_context_summary || story.canonical_title;
  return (
    `Разбери верифицированную новость @${t} @news: «${summary}» ` +
    `(статус: ${story.verification_status}, влияние: ${story.impact_score}, реакция: ${story.reaction_status}). ` +
    `Какие факты, риски и сценарии стоит проверить (без инвестиционных рекомендаций)?`
  );
}

export function NewsIntelligencePanel({
  activeTicker,
  onSelectTicker,
  onAskCopilot,
  onNewsUpdated,
}: NewsIntelligencePanelProps) {
  const [stories, setStories] = useState<NewsStoryItem[]>([]);
  const [sources, setSources] = useState<NewsIntelSource[]>([]);
  const [hideRumors, setHideRumors] = useState(true);
  const [onlyMyTickers, setOnlyMyTickers] = useState(false);
  const [verifiedOnly, setVerifiedOnly] = useState(false);
  const [showSources, setShowSources] = useState(false);
  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({});
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [seeding, setSeeding] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sourceError, setSourceError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [tgSlug, setTgSlug] = useState("");
  const abortRef = useRef<AbortController | null>(null);

  const loadStories = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    try {
      const res = await fetchNewsStories(
        {
          hide_rumors: hideRumors,
          only_my_tickers: onlyMyTickers,
          verification_status: verifiedOnly ? "OFFICIAL,CORROBORATED" : undefined,
          limit: 60,
        },
        controller.signal,
      );
      if (!controller.signal.aborted) {
        setStories(res.items ?? []);
        setError(null);
      }
    } catch (err) {
      if (controller.signal.aborted) return;
      if (err instanceof DOMException && err.name === "AbortError") return;
      setError(err instanceof Error ? err.message : "Не удалось загрузить истории новостей");
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [hideRumors, onlyMyTickers, verifiedOnly]);

  const loadSources = useCallback(async (signal?: AbortSignal) => {
    try {
      const res = await fetchNewsIntelSources(signal);
      setSources(res.sources ?? []);
    } catch {
      // keep existing sources list
    }
  }, []);

  useEffect(() => {
    void loadStories();
    return () => abortRef.current?.abort();
  }, [loadStories]);

  useEffect(() => {
    const c = new AbortController();
    void loadSources(c.signal);
    return () => c.abort();
  }, [loadSources]);

  const handleRefresh = async () => {
    setRefreshing(true);
    setToast(null);
    try {
      const res = await refreshNewsIntel();
      const created = res.intelligence?.created_stories ?? 0;
      const merged = res.intelligence?.merged_sources ?? 0;
      setToast(`Историй: +${created} · Подтверждений: ${merged}`);
      await Promise.all([loadStories(), loadSources()]);
      onNewsUpdated?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка обновления новостей");
    } finally {
      setRefreshing(false);
    }
  };

  const handleSeedDemo = async () => {
    setSeeding(true);
    setToast(null);
    try {
      const res = await seedDemoNewsIntel();
      const created = res.intelligence_seed?.created_stories ?? 0;
      setToast(`Демо MOEX: историй +${created}`);
      await Promise.all([loadStories(), loadSources()]);
      onNewsUpdated?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка загрузки демо-историй");
    } finally {
      setSeeding(false);
    }
  };

  const handleToggleSource = async (src: NewsIntelSource) => {
    setSourceError(null);
    try {
      const res = await updateNewsIntelSources({ toggles: { [src.source_id]: !src.enabled } });
      setSources(res.sources ?? []);
    } catch (err) {
      setSourceError(err instanceof Error ? err.message : "Не удалось обновить источник");
    }
  };

  const handleAddTelegram = async (e: FormEvent) => {
    e.preventDefault();
    const cleaned = tgSlug.trim();
    if (!cleaned) return;
    setSourceError(null);
    try {
      const res = await updateNewsIntelSources({ add_telegram_slugs: [cleaned] });
      setSources(res.sources ?? []);
      setTgSlug("");
    } catch (err) {
      setSourceError(err instanceof Error ? err.message : "Некорректный slug Telegram-канала");
    }
  };

  const handleRemoveTelegram = async (slug: string) => {
    setSourceError(null);
    try {
      const res = await updateNewsIntelSources({ remove_telegram_slugs: [slug] });
      setSources(res.sources ?? []);
    } catch (err) {
      setSourceError(err instanceof Error ? err.message : "Не удалось удалить канал");
    }
  };

  return (
    <div
      data-testid="news-intelligence-panel"
      className="flex-1 min-h-0 flex flex-col overflow-hidden bg-[var(--bg-surface)] text-[var(--text-primary)]"
    >
      {/* Compact filter toolbar */}
      <div className="shrink-0 min-h-[32px] px-2.5 py-1 border-b border-[var(--border-subtle)] flex flex-wrap items-center justify-between gap-1.5">
        <div className="flex flex-wrap items-center gap-1">
          <button
            type="button"
            data-testid="news-hide-rumors-toggle"
            aria-pressed={hideRumors}
            onClick={() => setHideRumors((v) => !v)}
            className={`h-6 px-2 rounded-md text-[10.5px] font-medium cursor-pointer whitespace-nowrap transition-colors ${
              hideRumors
                ? "bg-[var(--color-up-tint)] text-[#86EFAC]"
                : "bg-white/[0.04] text-[var(--text-secondary)] hover:bg-white/[0.08]"
            }`}
          >
            Скрыть слухи
          </button>
          <button
            type="button"
            data-testid="news-my-tickers-toggle"
            aria-pressed={onlyMyTickers}
            onClick={() => setOnlyMyTickers((v) => !v)}
            className={`h-6 px-2 rounded-md text-[10.5px] font-medium cursor-pointer whitespace-nowrap transition-colors ${
              onlyMyTickers
                ? "bg-[var(--color-accent-tint)] text-[#93C5FD]"
                : "bg-white/[0.04] text-[var(--text-secondary)] hover:bg-white/[0.08]"
            }`}
          >
            Мои тикеры
          </button>
          <button
            type="button"
            data-testid="news-verified-only-toggle"
            aria-pressed={verifiedOnly}
            onClick={() => setVerifiedOnly((v) => !v)}
            className={`h-6 px-2 rounded-md text-[10.5px] font-medium cursor-pointer whitespace-nowrap transition-colors ${
              verifiedOnly
                ? "bg-[var(--color-accent-tint)] text-[#93C5FD]"
                : "bg-white/[0.04] text-[var(--text-secondary)] hover:bg-white/[0.08]"
            }`}
          >
            Только Tier-1/2
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-1 shrink-0">
          {toast && (
            <span className="text-[10px] font-num text-[#86EFAC] whitespace-nowrap mr-1">
              {toast}
            </span>
          )}
          <button
            type="button"
            data-testid="news-refresh-btn"
            disabled={refreshing}
            onClick={() => void handleRefresh()}
            className="h-6 px-2 rounded-md bg-[var(--bg-elevated)] hover:bg-[var(--bg-hover)] text-[10.5px] font-medium text-[var(--text-primary)] inline-flex items-center gap-1 cursor-pointer disabled:opacity-50 whitespace-nowrap"
          >
            <RefreshCw className={`h-3 w-3 ${refreshing ? "animate-spin" : ""}`} strokeWidth={1.5} />
            <span>Обновить</span>
          </button>
          <button
            type="button"
            data-testid="news-seed-demo-btn"
            disabled={seeding}
            onClick={() => void handleSeedDemo()}
            className="h-6 px-2 rounded-md bg-[var(--color-warn-tint)] hover:bg-[#F59E0B]/20 text-[10.5px] font-medium text-[#FCD34D] inline-flex items-center gap-1 cursor-pointer disabled:opacity-50 whitespace-nowrap"
          >
            <Sparkles className="h-3 w-3" strokeWidth={1.5} />
            <span>Демо MOEX</span>
          </button>
          <button
            type="button"
            data-testid="news-sources-toggle-btn"
            aria-expanded={showSources}
            onClick={() => {
              setShowSources((v) => !v);
              setSourceError(null);
            }}
            className={`h-6 px-2 rounded-md text-[10.5px] font-medium inline-flex items-center gap-1 cursor-pointer whitespace-nowrap transition-colors ${
              showSources
                ? "bg-[var(--color-accent-tint)] text-[#93C5FD]"
                : "bg-white/[0.04] text-[var(--text-secondary)] hover:bg-white/[0.08]"
            }`}
          >
            <Rss className="h-3 w-3" strokeWidth={1.5} />
            <span>Источники</span>
            {sources.length > 0 && (
              <span className="font-num text-[9.5px] opacity-80">({sources.length})</span>
            )}
          </button>
        </div>
      </div>

      {/* Collapsible Tier 1/2/3 Sources Manager */}
      {showSources && (
        <div
          data-testid="news-sources-panel"
          className="shrink-0 border-b border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 py-2 space-y-2 max-h-[52%] min-h-[72px] overflow-y-auto"
        >
          {[1, 2, 3].map((tier) => {
            const tierSources = sources.filter((s) => s.tier === tier);
            if (tierSources.length === 0) return null;
            const tierLabel =
              tier === 1
                ? "Tier-1 · Официальные первоисточники (1,00)"
                : tier === 2
                  ? "Tier-2 · Деловые агентства и макро (0,80)"
                  : "Tier-3 · Сообщество и Telegram (0,45)";
            return (
              <div key={tier} className="space-y-1">
                <div className="text-[9.5px] uppercase tracking-wider text-[var(--text-muted)]">
                  {tierLabel}
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {tierSources.map((src) => (
                    <div
                      key={src.source_id}
                      data-testid={`news-intel-source-${src.source_id}`}
                      title={src.last_error || src.url}
                      className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-md bg-[var(--bg-elevated)] text-[10px]"
                    >
                      <span
                        className={`h-1.5 w-1.5 rounded-full shrink-0 ${sourceHealthDot(src)}`}
                      />
                      <span className="truncate max-w-[160px] text-[var(--text-primary)]">
                        {src.name}
                      </span>
                      {src.latency_ms !== null && (
                        <span className="font-num text-[9.5px] text-[var(--text-muted)]">
                          {src.latency_ms}мс
                        </span>
                      )}
                      <button
                        type="button"
                        onClick={() => void handleToggleSource(src)}
                        className={`px-1 rounded text-[9px] font-medium cursor-pointer ${
                          src.enabled
                            ? "bg-[var(--color-up-tint)] text-[#86EFAC]"
                            : "bg-white/[0.06] text-[var(--text-muted)]"
                        }`}
                      >
                        {src.enabled ? "Вкл" : "Выкл"}
                      </button>
                      {!src.is_builtin && src.telegram_slug && (
                        <button
                          type="button"
                          aria-label={`Удалить ${src.name}`}
                          onClick={() => void handleRemoveTelegram(src.telegram_slug!)}
                          className="text-[var(--text-muted)] hover:text-[#FCA5A5] cursor-pointer"
                        >
                          <Trash2 className="h-3 w-3" strokeWidth={1.5} />
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            );
          })}

          <form onSubmit={(e) => void handleAddTelegram(e)} className="flex items-center gap-1.5 pt-1">
            <input
              type="text"
              data-testid="news-tg-slug-input"
              value={tgSlug}
              onChange={(e) => {
                setTgSlug(e.target.value);
                setSourceError(null);
              }}
              placeholder="Публичный TG-канал: slug или https://t.me/s/slug"
              className="h-6 flex-1 min-w-[200px] px-2 rounded-md bg-[var(--bg-surface)] border border-[var(--border-subtle)] text-[10.5px] text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:outline-none focus:border-[var(--border-strong)]"
            />
            <button
              type="submit"
              data-testid="news-tg-add-btn"
              className="h-6 px-2 rounded-md bg-[var(--color-accent-tint)] text-[#93C5FD] text-[10.5px] font-medium inline-flex items-center gap-1 cursor-pointer whitespace-nowrap"
            >
              <Plus className="h-3 w-3" strokeWidth={1.5} />
              <span>Добавить TG</span>
            </button>
          </form>

          {sourceError && (
            <div className="text-[10.5px] text-[#FCA5A5]" data-testid="news-source-error">
              {sourceError}
            </div>
          )}
        </div>
      )}

      {error && (
        <div className="shrink-0 px-3 py-1.5 bg-[var(--color-down-tint)] text-[11px] text-[#FCA5A5]">
          {error}
        </div>
      )}

      {/* Clustered Stories List */}
      <div className="flex-1 min-h-0 overflow-y-auto divide-y divide-[var(--border-subtle)]">
        {loading && stories.length === 0 ? (
          <div className="py-8 text-center text-[11.5px] text-[var(--text-muted)]">
            Загрузка историй новостей…
          </div>
        ) : stories.length === 0 ? (
          <div
            data-testid="news-empty-state"
            className="py-8 flex flex-col items-center gap-2 text-[11.5px] text-[var(--text-muted)]"
          >
            <span>Верифицированных историй по фильтру пока нет</span>
            <button
              type="button"
              onClick={() => void handleSeedDemo()}
              className="h-7 px-3 rounded-md bg-[var(--color-warn-tint)] text-[#FCD34D] text-[11px] font-medium cursor-pointer"
            >
              Загрузить демо MOEX
            </button>
          </div>
        ) : (
          stories.map((story) => {
            const cred = credibilityBadge(story.verification_status, story.sources_count);
            const rx = reactionBadge(
              story.reaction_status,
              story.price_delta_atr,
              story.volume_spike_ratio,
            );
            const expanded = Boolean(expandedIds[story.story_id]);
            return (
              <article
                key={story.story_id}
                data-testid="news-story-card"
                className="px-3 py-2 hover:bg-white/[0.025] transition-colors space-y-1"
              >
                <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
                  <span className="font-num text-[var(--text-muted)] whitespace-nowrap">
                    {formatMsk(story.first_seen_utc)} МСК
                  </span>
                  <span
                    data-testid="news-credibility-badge"
                    className={`px-1.5 py-px rounded text-[9.5px] font-semibold whitespace-nowrap ${cred.cls}`}
                  >
                    {cred.label}
                  </span>
                  <span className="px-1.5 py-px rounded bg-white/[0.05] text-[var(--text-secondary)] text-[9.5px] whitespace-nowrap">
                    {EVENT_TYPE_LABELS[story.event_type] ?? story.event_type}
                  </span>
                  <span
                    data-testid="news-impact-score"
                    className="px-1.5 py-px rounded bg-[var(--bg-elevated)] font-num font-semibold text-[var(--text-primary)] whitespace-nowrap"
                    title="Детерминированный скор влияния (0–100)"
                  >
                    {formatDecRu(story.impact_score)}
                  </span>
                  <span
                    data-testid="news-reaction-badge"
                    className={`px-1.5 py-px rounded text-[9.5px] font-num font-medium whitespace-nowrap ${rx.cls}`}
                  >
                    {rx.label}
                  </span>
                  {story.tickers.map((t) =>
                    t !== "MACRO" ? (
                      <button
                        key={t}
                        type="button"
                        onClick={() => onSelectTicker?.(t)}
                        className="px-1.5 py-px rounded bg-white/[0.08] hover:bg-white/[0.14] font-mono font-semibold text-[var(--text-primary)] text-[9.5px] cursor-pointer"
                      >
                        {t}
                      </button>
                    ) : (
                      <span
                        key={t}
                        className="px-1.5 py-px rounded bg-white/[0.04] font-mono text-[var(--text-muted)] text-[9.5px]"
                      >
                        MACRO
                      </span>
                    ),
                  )}
                </div>

                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0 flex-1">
                    <div className="text-[12px] font-medium text-[var(--text-primary)] leading-snug">
                      {story.canonical_title}
                    </div>
                    {story.sanitized_summary && (
                      <div className="mt-0.5 text-[11px] text-[var(--text-secondary)] line-clamp-2 leading-snug">
                        {story.sanitized_summary}
                      </div>
                    )}
                  </div>
                  <div className="flex items-center gap-1 shrink-0">
                    {onAskCopilot && (
                      <button
                        type="button"
                        title="Спросить ИИ о влиянии новости"
                        aria-label="Спросить ИИ"
                        data-testid="news-ask-ai-btn"
                        onClick={() => onAskCopilot(buildStoryPrompt(story, activeTicker))}
                        className="h-6 w-6 rounded-md hover:bg-white/[0.08] flex items-center justify-center text-[var(--text-muted)] hover:text-[var(--color-accent)] cursor-pointer"
                      >
                        <MessageSquarePlus className="h-3.5 w-3.5" strokeWidth={1.5} />
                      </button>
                    )}
                    {isSafeHttpUrl(story.primary_url) && (
                      <a
                        href={story.primary_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        aria-label="Открыть первоисточник"
                        className="h-6 w-6 rounded-md hover:bg-white/[0.08] flex items-center justify-center text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                      >
                        <ExternalLink className="h-3.5 w-3.5" strokeWidth={1.5} />
                      </a>
                    )}
                  </div>
                </div>

                {story.sources.length > 0 && (
                  <button
                    type="button"
                    onClick={() =>
                      setExpandedIds((prev) => ({
                        ...prev,
                        [story.story_id]: !prev[story.story_id],
                      }))
                    }
                    className="inline-flex items-center gap-1 text-[10px] text-[var(--text-muted)] hover:text-[var(--text-secondary)] cursor-pointer"
                  >
                    {expanded ? (
                      <ChevronDown className="h-3 w-3" strokeWidth={1.5} />
                    ) : (
                      <ChevronRight className="h-3 w-3" strokeWidth={1.5} />
                    )}
                    <span>
                      Источников: {story.sources_count} ({story.primary_source_name})
                    </span>
                  </button>
                )}

                {expanded && (
                  <div className="mt-1 pl-3 border-l border-[var(--border-subtle)] space-y-0.5 text-[10.5px]">
                    {story.sources.map((sr, idx) => (
                      <div key={`${sr.source_id}-${idx}`} className="flex items-center gap-2">
                        <span className="font-mono text-[9.5px] text-[var(--text-muted)]">
                          T{sr.tier}
                        </span>
                        <span className="text-[var(--text-secondary)]">{sr.source_name}</span>
                        <span className="font-num text-[var(--text-muted)]">
                          {formatMsk(sr.ts_published_utc)}
                        </span>
                        {isSafeHttpUrl(sr.url) && (
                          <a
                            href={sr.url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="text-[var(--color-accent)] hover:underline ml-auto"
                          >
                            Открыть
                          </a>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </article>
            );
          })
        )}
      </div>
    </div>
  );
}
