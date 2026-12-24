import { createRef } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const setMarkersMock = vi.fn();

vi.mock("lightweight-charts", () => {
  return {
    ColorType: { Solid: "solid" },
    CrosshairMode: { Normal: 0 },
    LineStyle: { Solid: 0, Dotted: 1, Dashed: 2 },
    createChart: vi.fn(() => ({
      addCandlestickSeries: vi.fn(() => ({
        setData: vi.fn(),
        setMarkers: setMarkersMock,
        createPriceLine: vi.fn(() => ({ id: Math.random() })),
        removePriceLine: vi.fn(),
        coordinateToPrice: vi.fn(() => 285.5),
      })),
      addHistogramSeries: vi.fn(() => ({
        setData: vi.fn(),
      })),
      addLineSeries: vi.fn(() => ({
        setData: vi.fn(),
        applyOptions: vi.fn(),
      })),
      priceScale: vi.fn(() => ({
        applyOptions: vi.fn(),
      })),
      timeScale: vi.fn(() => ({
        applyOptions: vi.fn(),
        fitContent: vi.fn(),
        setVisibleLogicalRange: vi.fn(),
        getVisibleLogicalRange: vi.fn(() => ({ from: 0, to: 10 })),
        timeToCoordinate: vi.fn((t: number) => (t % 1000) / 2 + 80),
        coordinateToTime: vi.fn(() => null),
        logicalToCoordinate: vi.fn((idx: number) => idx * 80 + 80),
        coordinateToLogical: vi.fn((x: number) => Math.max(0, Math.floor((x - 80) / 80))),
        subscribeVisibleTimeRangeChange: vi.fn(),
        subscribeVisibleLogicalRangeChange: vi.fn(),
        unsubscribeVisibleTimeRangeChange: vi.fn(),
        unsubscribeVisibleLogicalRangeChange: vi.fn(),
      })),
      subscribeCrosshairMove: vi.fn(),
      subscribeClick: vi.fn(),
      applyOptions: vi.fn(),
      takeScreenshot: vi.fn(),
      remove: vi.fn(),
    })),
  };
});

import { CandleChart } from "../components/CandleChart";
import { CopilotPanel } from "../components/CopilotPanel";
import { OrderDiffCard } from "../components/OrderDiffCard";
import type {
  Candle,
  ChartSelection,
  HardwareTelemetry,
  NewsChartMarker,
  OrderDiffView,
  Quote,
  ZoneAnalysisResponse,
} from "../types/api";

const SAMPLE_QUOTE: Quote = {
  ticker: "SBER",
  name: "Сбербанк",
  sector: "Финансы",
  lot_size: 10,
  last_price: "285.40",
  prev_close: "282.00",
  change_abs: "3.40",
  change_pct: "1.21",
  volume: "1234567",
  updated_at: "2026-12-19T12:00:00Z",
  is_index: false,
  asset_class: "stock",
  board: "TQBR",
};

const SAMPLE_CANDLES: Candle[] = [
  {
    ticker: "SBER",
    timeframe: "5m",
    ts: "2026-12-19T07:00:00Z",
    open: "280.00",
    high: "281.50",
    low: "279.80",
    close: "281.10",
    volume: "12000",
    ema20: "280.40",
    ema50: "280.00",
  },
  {
    ticker: "SBER",
    timeframe: "5m",
    ts: "2026-12-19T07:05:00Z",
    open: "281.10",
    high: "283.20",
    low: "280.90",
    close: "282.80",
    volume: "18000",
    ema20: "281.20",
    ema50: "280.50",
  },
  {
    ticker: "SBER",
    timeframe: "5m",
    ts: "2026-12-19T07:10:00Z",
    open: "282.80",
    high: "286.00",
    low: "282.50",
    close: "285.40",
    volume: "34000",
    ema20: "282.50",
    ema50: "281.20",
  },
];

const SAMPLE_MARKERS: NewsChartMarker[] = [
  {
    id: "news-1",
    ts: "2026-12-19T07:05:00Z",
    time_unix: Math.floor(Date.parse("2026-12-19T07:05:00Z") / 1000),
    title: "Сбербанк рекомендовал рекордные дивиденды 35,2 руб. на акцию",
    category: "DIVIDENDS",
    sentiment: "POSITIVE",
    impact_score: 88,
    shock_level: "HIGH",
    repost_count: 3,
    primary_source: "MOEX ISS",
    tickers: ["SBER"],
    url: "https://www.moex.com/n12345",
    ret_5m_pct: "0.84",
    ret_15m_pct: "1.42",
  },
  {
    id: "news-2",
    ts: "2026-12-19T07:10:00Z",
    time_unix: Math.floor(Date.parse("2026-12-19T07:10:00Z") / 1000),
    title: "ЦБ РФ сохранил жёсткую риторику по ставке",
    category: "CBR_MACRO",
    sentiment: "NEGATIVE",
    impact_score: 65,
    shock_level: "MEDIUM",
    repost_count: 1,
    primary_source: "ЦБ РФ",
    tickers: ["MACRO", "IMOEXF"],
    url: "javascript:alert(1)",
    ret_5m_pct: "-0.35",
    ret_15m_pct: null,
  },
];

const SAMPLE_HW: HardwareTelemetry = {
  os_name: "Windows 11",
  cpu_model: "AMD Ryzen 7 8845H",
  physical_cores: 8,
  logical_cores: 16,
  ram_total_gb: 27.8,
  ram_used_gb: 13.5,
  ram_free_gb: 14.3,
  ram_percent: 48.6,
  gpus: [],
  torch_version: "2.5.1+cpu",
  cuda_available: false,
  recommended_llm_slot: "1 слот: Vulkan",
  max_active_llm_slots: 1,
  ml_device_policy: "cpu",
};

function makeOrderDiff(overrides?: Partial<OrderDiffView>): OrderDiffView {
  return {
    id: "diff-news-1",
    broker_mode: "paper",
    source: "copilot",
    status: "DRAFT",
    verdict: "WARN",
    ticker: "SBER",
    ticker_name: "Сбербанк",
    sector: "Финансы",
    side: "buy",
    order_type: "MARKET",
    limit_price: null,
    lots: 5,
    quantity: 50,
    lot_size: 10,
    entry_price: "285.40",
    stop_loss: "280.00",
    take_profit: "296.00",
    stop_distance_pct: "-1.89",
    take_distance_pct: "3.71",
    notional_rub: "14270.00",
    commission_rub: "5.71",
    total_cash_impact_rub: "14275.71",
    risk_rub: "270.00",
    risk_pct: "0.03",
    potential_profit_rub: "530.00",
    risk_reward_ratio: "1.96",
    before: {
      cash_rub: "1000000.00",
      position_lots: 0,
      position_qty: 0,
      position_value_rub: "0.00",
      ticker_weight_pct: "0.00",
      sector_weight_pct: "0.00",
    },
    after: {
      cash_rub: "985724.29",
      position_lots: 5,
      position_qty: 50,
      position_value_rub: "14270.00",
      ticker_weight_pct: "1.43",
      sector_weight_pct: "1.43",
    },
    checks: [],
    execution: null,
    reason: "Тестовая заявка",
    created_at: "2026-12-19T07:12:00Z",
    updated_at: "2026-12-19T07:12:00Z",
    executed_at: null,
    time_in_force: "DAY",
    ...overrides,
  };
}

beforeEach(() => {
  setMarkersMock.mockClear();
});

describe("CandleChart Stage 7 news markers & popover", () => {
  it("toggles Новости markers, opens popover on pill click, filters unsafe url, and asks Copilot", () => {
    const onAskCopilotNews = vi.fn();

    render(
      <CandleChart
        ticker="SBER"
        quote={SAMPLE_QUOTE}
        timeframe="5m"
        candles={SAMPLE_CANDLES}
        loading={false}
        error={null}
        onChangeTimeframe={vi.fn()}
        newsMarkers={SAMPLE_MARKERS}
        onAskCopilotNews={onAskCopilotNews}
      />,
    );

    // Open glass Слои popover to toggle news markers
    fireEvent.click(screen.getByTestId("chart-layers-btn"));
    const toggleBtn = screen.getByTestId("toggle-news-markers");
    expect(toggleBtn).toHaveAttribute("aria-pressed", "true");
    expect(toggleBtn).toHaveTextContent("Новости");
    expect(screen.getByTestId("news-markers-count")).toHaveTextContent("2");

    // Native series markers set for both news items
    expect(setMarkersMock).toHaveBeenCalled();
    const lastMarkersArg = setMarkersMock.mock.calls[setMarkersMock.mock.calls.length - 1]?.[0];
    expect(Array.isArray(lastMarkersArg)).toBe(true);
    expect(lastMarkersArg).toHaveLength(2);

    // Interactive pills rendered
    const pills = screen.getAllByTestId("news-marker-pill");
    expect(pills).toHaveLength(2);

    // Click first HIGH POSITIVE marker -> opens popover with full info & safe link
    fireEvent.click(pills[0]!);
    const popover = screen.getByTestId("news-marker-popover");
    expect(popover).toHaveTextContent("Сбербанк рекомендовал рекордные дивиденды 35,2 руб. на акцию");
    expect(popover).toHaveTextContent("Дивиденды");
    expect(popover).toHaveTextContent("Позитив");
    expect(popover).toHaveTextContent("HIGH · 88/100");
    expect(popover).toHaveTextContent("×3");
    expect(popover).toHaveTextContent("MOEX ISS");
    expect(popover).toHaveTextContent("+0,84%");
    expect(popover).toHaveTextContent("+1,42%");

    const safeLink = screen.getByTestId("news-popover-link");
    expect(safeLink).toHaveAttribute("href", "https://www.moex.com/n12345");
    expect(safeLink).toHaveAttribute("target", "_blank");
    expect(safeLink).toHaveAttribute("rel", "noopener noreferrer");

    // Click ask Copilot button
    fireEvent.click(screen.getByTestId("news-popover-ask-copilot"));
    expect(onAskCopilotNews).toHaveBeenCalledWith(
      expect.objectContaining({
        id: "news-1",
        title: "Сбербанк рекомендовал рекордные дивиденды 35,2 руб. на акцию",
        primary_source: "MOEX ISS",
      }),
    );
    expect(screen.queryByTestId("news-marker-popover")).not.toBeInTheDocument();

    // Second marker has javascript: URL -> must NOT render external link
    fireEvent.click(pills[1]!);
    expect(screen.getByTestId("news-marker-popover")).toHaveTextContent("ЦБ / Макро");
    expect(screen.queryByTestId("news-popover-link")).not.toBeInTheDocument();

    // Escape closes popover (and Слои menu)
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByTestId("news-marker-popover")).not.toBeInTheDocument();

    // Reopen Слои popover and toggle off hides pills & clears markers
    fireEvent.click(screen.getByTestId("chart-layers-btn"));
    const reopenedToggleBtn = screen.getByTestId("toggle-news-markers");
    fireEvent.click(reopenedToggleBtn);
    expect(reopenedToggleBtn).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryAllByTestId("news-marker-pill")).toHaveLength(0);
    expect(setMarkersMock).toHaveBeenLastCalledWith([]);
  });

  it("shows clickable related_news chip in zone-floating-bar and opens popover", () => {
    const selection: ChartSelection = {
      from: "2026-12-19T07:00:00Z",
      to: "2026-12-19T07:10:00Z",
      bars_count: 3,
      high: "286.00",
      low: "279.80",
      change_pct: "1.9",
    };

    const zoneAnalysis: ZoneAnalysisResponse = {
      ticker: "SBER",
      timeframe: "5m",
      from_ts: selection.from,
      to_ts: selection.to,
      bars_count: 3,
      duration_label_ru: "15 мин",
      open: "280.00",
      close: "285.40",
      change_rub: "5.40",
      change_pct: "1.9",
      high: "286.00",
      low: "279.80",
      range_pct: "2.2",
      close_position_pct: "90.3",
      pattern_type: "impulse_up",
      pattern_label_ru: "Импульс вверх",
      pattern_facts: [],
      total_volume: "64000",
      avg_volume: "21333",
      baseline_volume: "12000",
      vol_ratio: "1.8",
      volume_poc_price: "283.10",
      volume_trend: "rising",
      volume_trend_label_ru: "растущий",
      volume_bins: [],
      support_level: "279.80",
      resistance_level: "286.00",
      ema20: "282.50",
      ema50: "281.20",
      ema_context_ru: "выше EMA",
      vwap: "282.90",
      vwap_dist_pct: "0.9",
      rsi14_start: "48",
      rsi14_end: "66",
      atr14: "1.8",
      move_in_atr: "3.0",
      chart_annotations: [],
      cnn_analogues_summary: null,
      related_news: [
        {
          id: "zone-news-1",
          title: "Сбербанк отчитался по РПБУ с ростом прибыли на 12%",
          summary: "Чистая прибыль выросла.",
          url: "https://www.cbr.ru/press",
          primary_source: "ЦРКИ e-disclosure",
          sources_list: [],
          repost_count: 2,
          tickers: ["SBER"],
          category: "EARNINGS",
          sentiment: "POSITIVE",
          impact_score: 79,
          shock_level: "HIGH",
          trigger_phrases: ["прибыль"],
          classified_by: "rules",
          ts_published_utc: "2026-12-19T07:05:00Z",
          ts_received_utc: "2026-12-19T07:05:10Z",
          ret_5m_pct: "0.60",
          ret_15m_pct: "1.15",
        },
      ],
    };

    render(
      <CandleChart
        ticker="SBER"
        quote={SAMPLE_QUOTE}
        timeframe="5m"
        candles={SAMPLE_CANDLES}
        loading={false}
        error={null}
        onChangeTimeframe={vi.fn()}
        selection={selection}
        zoneAnalysis={zoneAnalysis}
      />,
    );

    const floatingBar = screen.getByTestId("zone-floating-bar");
    const chip = screen.getByTestId("zone-related-news-chip");
    expect(floatingBar).toContainElement(chip);
    expect(chip).toHaveTextContent("1 новость");

    fireEvent.click(chip);
    const popover = screen.getByTestId("news-marker-popover");
    expect(popover).toHaveTextContent("Сбербанк отчитался по РПБУ с ростом прибыли на 12%");
    expect(popover).toHaveTextContent("Отчётность");
    expect(popover).toHaveTextContent("+1,15%");
  });
});

describe("OrderDiffCard Stage 7 ACTIVE_NEWS_SHOCK banner", () => {
  it("renders amber warning banner from diff.active_news_shock without blocking approve button", () => {
    const diff = makeOrderDiff({
      active_news_shock: {
        id: "shock-1",
        title: "ЦБ РФ внепланово повысил ключевую ставку на 100 б.п.",
        sentiment: "NEGATIVE",
        impact_score: 94,
        shock_level: "HIGH",
        minutes_ago: 9,
        category: "CBR_MACRO",
      },
    });

    render(<OrderDiffCard diff={diff} tradingHalted={false} onApprove={vi.fn()} />);

    const banner = screen.getByTestId("active-news-shock-banner");
    expect(banner).toHaveTextContent("Свежий новостной шок · 9 мин назад");
    expect(banner).toHaveTextContent("Негатив · 94/100");
    expect(banner).toHaveTextContent("«ЦБ РФ внепланово повысил ключевую ставку на 100 б.п.»");
    expect(banner).toHaveTextContent(
      "Повышенный риск проскальзывания и импульса против позиции",
    );
    expect(screen.getByTestId("diff-approve-btn")).not.toBeDisabled();
  });

  it("renders amber warning banner from ACTIVE_NEWS_SHOCK risk check item", () => {
    const diff = makeOrderDiff({
      active_news_shock: null,
      checks: [
        {
          code: "ACTIVE_NEWS_SHOCK",
          severity: "WARN",
          message: "Выявлен свежий новостной шок по SBER",
          details: {
            news_id: "shock-2",
            title: "Ограничения против крупного банка",
            sentiment: "NEGATIVE",
            impact_score: 82,
            minutes_ago: 14,
          },
        },
      ],
    });

    render(<OrderDiffCard diff={diff} tradingHalted={false} />);

    const banner = screen.getByTestId("active-news-shock-banner");
    expect(banner).toHaveTextContent("Свежий новостной шок · 14 мин назад");
    expect(banner).toHaveTextContent("82/100");
    expect(banner).toHaveTextContent("«Ограничения против крупного банка»");
    expect(screen.getByTestId("risk-check-badge-ACTIVE_NEWS_SHOCK")).toHaveTextContent(
      "Новостной шок",
    );
  });
});

describe("CopilotPanel Stage 7 @news & @recorder mentions and quick chip", () => {
  it("shows @news and @recorder in autocomplete and populates input from quick chip", () => {
    const inputRef = createRef<HTMLTextAreaElement>();
    render(
      <CopilotPanel
        open={true}
        activeTicker="SBER"
        timeframe="5m"
        hardware={SAMPLE_HW}
        mlStatus={null}
        inputRef={inputRef}
        onClose={vi.fn()}
      />,
    );

    const input = screen.getByTestId("copilot-input") as HTMLTextAreaElement;

    fireEvent.change(input, { target: { value: "@ne", selectionStart: 3 } });
    const acNews = screen.getByTestId("mention-autocomplete");
    expect(acNews).toHaveTextContent("@news");
    expect(acNews).toHaveTextContent("Новости и шоки MOEX/ЦБ/ЦРКИ");

    fireEvent.change(input, { target: { value: "@rec", selectionStart: 4 } });
    const acRec = screen.getByTestId("mention-autocomplete");
    expect(acRec).toHaveTextContent("@recorder");
    expect(acRec).toHaveTextContent("Статус Чёрного ящика и Event-Study");

    const newsChip = screen.getByTestId("quick-chip-news");
    expect(newsChip).toHaveTextContent("Что по новостям @news?");
    fireEvent.click(newsChip);
    expect(input.value).toBe("Что по новостям @news?");
  });
});
