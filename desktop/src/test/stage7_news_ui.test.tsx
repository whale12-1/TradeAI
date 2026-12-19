import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type {
  NewsItemView,
  NewsSourceView,
  RecorderStatusResponse,
} from "../types/api";

const apiMocks = vi.hoisted(() => ({
  fetchNews: vi.fn(),
  refreshNewsNow: vi.fn(),
  seedDemoNews: vi.fn(),
  fetchNewsSources: vi.fn(),
  addNewsSource: vi.fn(),
  toggleNewsSource: vi.fn(),
  deleteNewsSource: vi.fn(),
  fetchRecorderStatus: vi.fn(),
  toggleRecorder: vi.fn(),
  runRecorderLabelNow: vi.fn(),
}));

vi.mock("../lib/api", () => apiMocks);

import { BottomPanel } from "../components/BottomPanel";
import { NewsRadarTab } from "../components/NewsRadarTab";

const MOCK_NEWS_ITEMS: NewsItemView[] = [
  {
    id: "news-1",
    title: "Сбербанк рекомендовал рекордные дивиденды за год",
    summary: "Совет директоров рекомендовал выплату дивидендов.",
    url: "https://www.moex.com/n12345",
    primary_source: "MOEX ISS",
    sources_list: [
      { source: "MOEX ISS", url: "https://www.moex.com/n12345", ts_published: "2026-12-19T12:00:00Z" },
      { source: "ЦРКИ e-disclosure", url: "https://e-disclosure.ru/1", ts_published: "2026-12-19T12:01:00Z" },
      { source: "РБК TG", url: "https://t.me/s/rbc/1", ts_published: "2026-12-19T12:02:00Z" },
    ],
    repost_count: 3,
    tickers: ["SBER"],
    category: "DIVIDENDS",
    sentiment: "POSITIVE",
    impact_score: 92,
    shock_level: "HIGH",
    trigger_phrases: ["дивиденды"],
    classified_by: "rules",
    ts_published_utc: "2026-12-19T12:00:00Z",
    ts_received_utc: "2026-12-19T12:00:10Z",
    price_t0: "280.00",
    ret_5m_pct: "0.8",
    ret_15m_pct: "1.4",
    ret_60m_pct: "2.1",
    labeled_status: "LABELED",
  },
  {
    id: "news-2",
    title: "Банк России повысил сигнал по ключевой ставке",
    summary: "Пресс-релиз ЦБ РФ по денежно-кредитной политике.",
    url: "javascript:alert(1)",
    primary_source: "ЦБ РФ",
    sources_list: [
      { source: "ЦБ РФ", url: "https://cbr.ru/press", ts_published: "2026-12-19T10:30:00Z" },
    ],
    repost_count: 1,
    tickers: ["MACRO", "GAZP"],
    category: "CBR_MACRO",
    sentiment: "NEGATIVE",
    impact_score: 84,
    shock_level: "MEDIUM",
    trigger_phrases: ["ключевой ставке"],
    classified_by: "rules",
    ts_published_utc: "2026-12-19T10:30:00Z",
    ts_received_utc: "2026-12-19T10:30:05Z",
    price_t0: "130.00",
    ret_5m_pct: "-0.8",
    ret_15m_pct: null,
    ret_60m_pct: null,
    labeled_status: "LABELED",
  },
];

const MOCK_SOURCES: NewsSourceView[] = [
  {
    id: "src-moex",
    name: "MOEX ISS",
    source_type: "moex_iss",
    url: "https://iss.moex.com/iss/sitenews.json",
    enabled: true,
    is_builtin: true,
    last_fetched_at: "2026-12-19T12:00:00Z",
    last_error: null,
    items_count: 42,
    created_at: "2026-12-19T08:00:00Z",
  },
  {
    id: "src-custom-rss",
    name: "Interfax RSS",
    source_type: "rss",
    url: "https://www.interfax.ru/rss.asp",
    enabled: true,
    is_builtin: false,
    last_fetched_at: "2026-12-19T11:55:00Z",
    last_error: "Таймаут запроса",
    items_count: 7,
    created_at: "2026-12-19T09:00:00Z",
  },
];

const MOCK_RECORDER: RecorderStatusResponse = {
  enabled: true,
  market_snapshots_count: 1240,
  news_events_count: 35,
  labeled_count: 18,
  pending_count: 17,
  disk_bytes: 524288,
  disk_kb: 512,
  disk_mb: 0.5,
  max_days: 30,
  max_mb: 500,
  ml_ready: false,
  ml_readiness_note_ru: "Нужно минимум 100 размеченных событий",
  category_summary: [
    {
      category: "DIVIDENDS",
      count: 10,
      labeled_count: 8,
      avg_ret_5m_pct: "0.8",
      avg_ret_15m_pct: "1.2",
      avg_ret_60m_pct: "1.9",
    },
    {
      category: "CBR_MACRO",
      count: 6,
      labeled_count: 4,
      avg_ret_5m_pct: "-0.5",
      avg_ret_15m_pct: "-1.1",
      avg_ret_60m_pct: null,
    },
  ],
  last_snapshot_at: "2026-12-19T12:00:00Z",
  last_labeled_at: "2026-12-19T11:50:00Z",
};

describe("Stage 7 — BottomPanel News tab & badge", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.fetchNews.mockImplementation(async (params?: { shock_level?: string; hours?: number }) => {
      if (params?.shock_level === "HIGH" && params?.hours === 1) {
        return { items: [MOCK_NEWS_ITEMS[0]], count: 3 };
      }
      return { items: MOCK_NEWS_ITEMS, count: MOCK_NEWS_ITEMS.length };
    });
    apiMocks.fetchNewsSources.mockResolvedValue({ sources: MOCK_SOURCES, count: MOCK_SOURCES.length });
    apiMocks.fetchRecorderStatus.mockResolvedValue(MOCK_RECORDER);
  });

  it("registers Новости tab, shows HIGH-shock badge count, and renders NewsRadarTab on click", async () => {
    const onSelectTicker = vi.fn();
    const onAskCopilot = vi.fn();
    render(
      <BottomPanel
        ticker="SBER"
        orderbook={null}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
        onSelectTicker={onSelectTicker}
        onAskCopilot={onAskCopilot}
      />,
    );

    expect(screen.getByTestId("bottom-tab-news")).toHaveTextContent("Новости");
    expect(await screen.findByTestId("news-high-count-badge")).toHaveTextContent("3");

    fireEvent.click(screen.getByTestId("bottom-tab-news"));
    expect(await screen.findByTestId("news-radar-tab")).toBeInTheDocument();
    expect(await screen.findAllByTestId("news-item-row")).toHaveLength(2);
  });
});

describe("Stage 7 — NewsRadarTab", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.fetchNews.mockResolvedValue({ items: MOCK_NEWS_ITEMS, count: MOCK_NEWS_ITEMS.length });
    apiMocks.fetchNewsSources.mockResolvedValue({ sources: MOCK_SOURCES, count: MOCK_SOURCES.length });
    apiMocks.fetchRecorderStatus.mockResolvedValue(MOCK_RECORDER);
    apiMocks.refreshNewsNow.mockResolvedValue({ inserted: 4, deduplicated: 2, errors: [] });
    apiMocks.seedDemoNews.mockResolvedValue({
      inserted: 12,
      deduplicated: 0,
      stats: { ...MOCK_RECORDER, news_events_count: 47 },
    });
    apiMocks.toggleNewsSource.mockImplementation(async (id: string, enabled: boolean) => {
      const base = MOCK_SOURCES.find((s) => s.id === id) ?? MOCK_SOURCES[0];
      return { ...base, enabled };
    });
    apiMocks.addNewsSource.mockResolvedValue({
      id: "src-tg-1",
      name: "MOEX Alerts",
      source_type: "telegram_web",
      url: "https://t.me/s/moex_alerts",
      enabled: true,
      is_builtin: false,
      last_fetched_at: null,
      last_error: null,
      items_count: 0,
      created_at: "2026-12-19T12:10:00Z",
    });
    apiMocks.deleteNewsSource.mockResolvedValue({ deleted: true, id: "src-custom-rss" });
    apiMocks.toggleRecorder.mockResolvedValue({ ...MOCK_RECORDER, enabled: false });
    apiMocks.runRecorderLabelNow.mockResolvedValue({
      checked: 10,
      labeled: 5,
      still_pending: 5,
      result: { checked: 10, labeled: 5, still_pending: 5 },
      stats: { ...MOCK_RECORDER, labeled_count: 23, ml_ready: true },
    });
  });

  it("renders deduplication badge, reaction pills, safe links, ticker switch, and Copilot prompt", async () => {
    const onSelectTicker = vi.fn();
    const onAskCopilot = vi.fn();
    render(
      <NewsRadarTab
        activeTicker="SBER"
        onSelectTicker={onSelectTicker}
        onAskCopilot={onAskCopilot}
      />,
    );

    const rows = await screen.findAllByTestId("news-item-row");
    expect(rows).toHaveLength(2);

    // Deduplication badge on first row
    const repostBadge = screen.getByTestId("news-repost-badge");
    expect(repostBadge).toHaveTextContent("×3 ист.");
    expect(repostBadge.getAttribute("title")).toContain("ЦРКИ e-disclosure");

    // Event-study reaction pills with Russian comma decimals and dash for null
    const pills = screen.getAllByTestId("news-reaction-pills");
    expect(pills[0]).toHaveTextContent("5м:+0,8%·15м:+1,4%");
    expect(pills[1]).toHaveTextContent("5м:−0,8%·15м:—");

    // Safe external link rendered ONLY for http(s), never for javascript:
    const links = screen.getAllByRole("link", { name: "Открыть первоисточник" });
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveAttribute("href", "https://www.moex.com/n12345");
    expect(links[0]).toHaveAttribute("rel", "noopener noreferrer");

    // Clickable ticker chips (MACRO is not clickable button)
    fireEvent.click(screen.getByTestId("news-ticker-chip-GAZP"));
    expect(onSelectTicker).toHaveBeenCalledWith("GAZP");
    expect(screen.queryByTestId("news-ticker-chip-MACRO")).not.toBeInTheDocument();

    // Ask Copilot button sends non-IIR prompt referencing @ticker @news
    const copilotBtns = screen.getAllByTestId("news-ask-copilot-btn");
    expect(copilotBtns.length).toBeGreaterThan(0);
    fireEvent.click(copilotBtns[0]!);
    expect(onAskCopilot).toHaveBeenCalledTimes(1);
    const firstCall = onAskCopilot.mock.calls[0] as [string] | undefined;
    const prompt = firstCall?.[0] ?? "";
    expect(prompt).toContain("@SBER");
    expect(prompt).toContain("@news");
    expect(prompt).toContain("без инвестиционных рекомендаций");
  });

  it("handles filters, Обновить, and Демо MOEX actions calling onNewsUpdated", async () => {
    const onNewsUpdated = vi.fn();
    render(<NewsRadarTab activeTicker="SBER" onNewsUpdated={onNewsUpdated} />);
    await screen.findAllByTestId("news-item-row");

    // Filter switching
    fireEvent.click(screen.getByTestId("news-filter-ticker"));
    await waitFor(() => {
      expect(apiMocks.fetchNews).toHaveBeenLastCalledWith({ ticker: "SBER", limit: 60 });
    });

    fireEvent.click(screen.getByTestId("news-filter-macro"));
    await waitFor(() => {
      expect(apiMocks.fetchNews).toHaveBeenLastCalledWith({ category: "CBR_MACRO", limit: 60 });
    });

    fireEvent.click(screen.getByTestId("news-filter-high"));
    await waitFor(() => {
      expect(apiMocks.fetchNews).toHaveBeenLastCalledWith({ shock_level: "HIGH", limit: 60 });
    });

    // Refresh
    fireEvent.click(screen.getByTestId("news-refresh-btn"));
    expect(await screen.findByTestId("news-status-toast")).toHaveTextContent("Новых: 4 · Дублей: 2");
    expect(apiMocks.refreshNewsNow).toHaveBeenCalledTimes(1);
    expect(onNewsUpdated).toHaveBeenCalledTimes(1);

    // Seed Demo MOEX
    fireEvent.click(screen.getByTestId("news-seed-demo-btn"));
    await waitFor(() => {
      expect(apiMocks.seedDemoNews).toHaveBeenCalledTimes(1);
      expect(onNewsUpdated).toHaveBeenCalledTimes(2);
    });
    expect(screen.getByTestId("news-status-toast")).toHaveTextContent("Демо MOEX: новых 12");
  });

  it("manages Sources panel: toggle, add Telegram source, handle SSRF 400 error, delete custom", async () => {
    const onNewsUpdated = vi.fn();
    render(<NewsRadarTab activeTicker="SBER" onNewsUpdated={onNewsUpdated} />);
    await screen.findAllByTestId("news-item-row");

    expect(screen.queryByTestId("news-sources-panel")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("news-sources-toggle-btn"));

    const panel = await screen.findByTestId("news-sources-panel");
    expect(panel).toBeInTheDocument();
    expect(screen.getByTestId("news-source-err-icon-src-custom-rss")).toBeInTheDocument();

    // Built-in source must not have delete button
    expect(screen.queryByTestId("news-source-delete-src-moex")).not.toBeInTheDocument();
    expect(screen.getByTestId("news-source-delete-src-custom-rss")).toBeInTheDocument();

    // Toggle built-in source
    fireEvent.click(screen.getByTestId("news-source-toggle-src-moex"));
    await waitFor(() => {
      expect(apiMocks.toggleNewsSource).toHaveBeenCalledWith("src-moex", false);
    });

    // Switch type to Telegram and check placeholder
    fireEvent.change(screen.getByTestId("news-source-type-select"), {
      target: { value: "telegram_web" },
    });
    expect(screen.getByTestId("news-source-url-input")).toHaveAttribute(
      "placeholder",
      "https://t.me/s/channel",
    );

    // Add valid Telegram source
    fireEvent.change(screen.getByTestId("news-source-name-input"), {
      target: { value: "MOEX Alerts" },
    });
    fireEvent.change(screen.getByTestId("news-source-url-input"), {
      target: { value: "https://t.me/s/moex_alerts" },
    });
    fireEvent.click(screen.getByTestId("news-source-add-btn"));

    await waitFor(() => {
      expect(apiMocks.addNewsSource).toHaveBeenCalledWith({
        name: "MOEX Alerts",
        source_type: "telegram_web",
        url: "https://t.me/s/moex_alerts",
        enabled: true,
      });
    });
    expect(await screen.findByTestId("news-source-item-src-tg-1")).toBeInTheDocument();

    // SSRF 400 error displays inline cleanly
    apiMocks.addNewsSource.mockRejectedValueOnce(new Error("URL заблокирован SSRF-защитой"));
    fireEvent.change(screen.getByTestId("news-source-name-input"), {
      target: { value: "Bad Local" },
    });
    fireEvent.change(screen.getByTestId("news-source-url-input"), {
      target: { value: "http://127.0.0.1:8080/rss" },
    });
    fireEvent.click(screen.getByTestId("news-source-add-btn"));

    expect(await screen.findByTestId("news-source-error")).toHaveTextContent(
      "URL заблокирован SSRF-защитой",
    );

    // Delete custom source
    fireEvent.click(screen.getByTestId("news-source-delete-src-custom-rss"));
    await waitFor(() => {
      expect(apiMocks.deleteNewsSource).toHaveBeenCalledWith("src-custom-rss");
      expect(screen.queryByTestId("news-source-item-src-custom-rss")).not.toBeInTheDocument();
    });
  });

  it("renders Black-Box Recorder status strip, toggles recording, labels reactions, and shows category summary", async () => {
    render(<NewsRadarTab activeTicker="SBER" />);
    const strip = await screen.findByTestId("blackbox-status-strip");

    expect(strip).toHaveTextContent("Запись: вкл");
    expect(strip).toHaveTextContent("Срезов рынка: 1");
    expect(strip).toHaveTextContent("240");
    expect(strip).toHaveTextContent("Новостей: 35");
    expect(strip).toHaveTextContent("Размечено T+15m: 18");
    expect(strip).toHaveTextContent("Размер: 512,0");
    expect(screen.getByTestId("blackbox-readiness-pill")).toHaveTextContent("Сбор данных");

    const catSummary = screen.getByTestId("blackbox-category-summary");
    expect(catSummary).toHaveTextContent("DIVIDENDS: 5м +0,8% · 15м +1,2%");
    expect(catSummary).toHaveTextContent("CBR_MACRO: 5м −0,5% · 15м −1,1%");

    // Toggle recorder off
    fireEvent.click(screen.getByTestId("blackbox-toggle-btn"));
    await waitFor(() => {
      expect(apiMocks.toggleRecorder).toHaveBeenCalledWith(false);
    });
    expect(await screen.findByTestId("blackbox-toggle-btn")).toHaveTextContent("Запись: пауза");

    // Label now -> updates readiness to ML готов
    fireEvent.click(screen.getByTestId("blackbox-label-now-btn"));
    await waitFor(() => {
      expect(apiMocks.runRecorderLabelNow).toHaveBeenCalledTimes(1);
    });
    expect(await screen.findByTestId("blackbox-readiness-pill")).toHaveTextContent("ML готов");
    expect(screen.getByTestId("blackbox-status-strip")).toHaveTextContent("Размечено T+15m: 23");
  });
});
