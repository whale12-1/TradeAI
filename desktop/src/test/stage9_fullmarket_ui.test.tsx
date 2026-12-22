import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type {
  IntradayScannerRow,
  Quote,
  ScreenerRow,
  UniverseCounts,
  WideInstrument,
} from "../types/api";

const apiMocks = vi.hoisted(() => ({
  searchMarketInstruments: vi.fn(),
  fetchQuikScreener: vi.fn(),
}));

vi.mock("../lib/api", () => apiMocks);

import { CommandPalette } from "../components/CommandPalette";
import { LeftSidebar } from "../components/LeftSidebar";
import { MarketScreenerView } from "../components/MarketScreenerView";

const LOCAL_QUOTES: Quote[] = [
  {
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
  },
];

const UNIVERSE_COUNTS: UniverseCounts = {
  stocks: 256,
  futures: 84,
  bonds: 172,
};

const WIDE_INSTRUMENTS: WideInstrument[] = [
  {
    ticker: "AFLT",
    name: "Аэрофлот",
    short_name: "Аэрофлот",
    asset_class: "stock",
    board: "TQBR",
    engine: "stock",
    market: "shares",
    last_price: "61.25",
    prev_close: "59.80",
    change_pct: "2.42",
    turnover_rub: "1850000000",
    bid: "61.20",
    ask: "61.26",
    spread_bps: 10,
    numtrades: 14200,
    lot_size: 10,
    open_interest: null,
    ytm_pct: null,
    updated_at: "2026-12-19T12:00:00Z",
  },
  {
    ticker: "SiH7",
    name: "Фьючерс USD/RUB 03.27",
    short_name: "Si-3.27",
    asset_class: "futures",
    board: "RFUD",
    engine: "futures",
    market: "forts",
    last_price: "94200.00",
    prev_close: "94500.00",
    change_pct: "-0.32",
    turnover_rub: "8400000000",
    bid: "94195.00",
    ask: "94205.00",
    spread_bps: 1,
    numtrades: 9500,
    lot_size: 1,
    open_interest: 1200000,
    ytm_pct: null,
    updated_at: "2026-12-19T12:00:00Z",
  },
  {
    ticker: "SU26238RMFS4",
    name: "ОФЗ 26238",
    short_name: "ОФЗ 26238",
    asset_class: "bond",
    board: "TQOB",
    engine: "stock",
    market: "bonds",
    last_price: "54.25",
    prev_close: "54.10",
    change_pct: "0.28",
    turnover_rub: "920000000",
    bid: "54.20",
    ask: "54.28",
    spread_bps: 15,
    numtrades: 3100,
    lot_size: 1,
    open_interest: null,
    ytm_pct: "15.85",
    updated_at: "2026-12-19T12:00:00Z",
  },
];

const SCANNER_ROWS: IntradayScannerRow[] = [
  {
    ticker: "AFLT",
    name: "Аэрофлот",
    asset_class: "stock",
    board: "TQBR",
    last_price: "61.25",
    change_pct: "2.42",
    turnover_rub: "1850000000",
    vwap: "60.40",
    vwap_deviation_pct: "1.41",
    orh: "60.80",
    orl: "59.90",
    rvol: "2.80",
    atr_intraday: "0.65",
    position_state: "orb_breakout_up",
    in_play_score: "9.2",
    orb_signal: "BREAKOUT_UP",
  },
];

function makeScreenerRows(prefix: string, count: number): ScreenerRow[] {
  return Array.from({ length: count }, (_, idx) => ({
    ticker: `${prefix}${idx + 1}`,
    name: `Инструмент ${prefix}${idx + 1}`,
    asset_class: idx % 2 === 0 ? "stock" : "futures",
    board: idx % 2 === 0 ? "TQBR" : "RFUD",
    last_price: "100.00",
    change_pct: "1.25",
    turnover_rub: "500000000",
    spread_bps: "2.5",
    rvol: "1.80",
    vwap_dist_pct: "0.35",
    regime: "calm_trend_up",
    active_news_shock: false,
    ytm_pct: null,
    plugin_signals: {},
  }));
}

describe("Stage 9 — Full MOEX Spotlight, Sidebar Wide Search & Screener Pagination", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.searchMarketInstruments.mockResolvedValue({
      items: WIDE_INSTRUMENTS,
      count: WIDE_INSTRUMENTS.length,
      universe_counts: UNIVERSE_COUNTS,
    });
    apiMocks.fetchQuikScreener.mockImplementation(async (params?: { offset?: number; min_turnover_rub?: string }) => {
      const offset = params?.offset ?? 0;
      const rows = offset === 0 ? makeScreenerRows("S", 50) : makeScreenerRows("P", 12);
      return {
        rows,
        count: rows.length,
        total_count: params?.min_turnover_rub ? 42 : 62,
        limit: 50,
        offset,
        universe_counts: UNIVERSE_COUNTS,
        asset_class: "all",
        preset: "all",
        sort_by: "turnover_rub",
        sort_dir: "desc",
      };
    });
  });

  it("CommandPalette searches full MOEX with debounce, shows class badges & turnover, and calls onSelectInstrument", async () => {
    const onSelectInstrument = vi.fn();
    const onSelectTicker = vi.fn();
    const onClose = vi.fn();

    render(
      <CommandPalette
        open={true}
        onClose={onClose}
        quotes={LOCAL_QUOTES}
        activeTicker="SBER"
        activeTimeframe="5m"
        showVwap={true}
        showOrb={true}
        tradingHalted={false}
        brokerMode="paper"
        onSelectTicker={onSelectTicker}
        onSelectInstrument={onSelectInstrument}
        universeCounts={UNIVERSE_COUNTS}
        onSelectTimeframe={vi.fn()}
        onToggleVwap={vi.fn()}
        onToggleOrb={vi.fn()}
        onRefreshMoex={vi.fn()}
        onOpenModelHub={vi.fn()}
        onCancelAllOrders={vi.fn()}
        onExportLora={vi.fn()}
        onToggleKillSwitch={vi.fn()}
        onResetPaper={vi.fn()}
      />,
    );

    expect(screen.getByTestId("command-palette-universe-counts")).toHaveTextContent(
      "MOEX: 256 · FORTS: 84 · Облиг.: 172",
    );

    const input = screen.getByTestId("command-palette-input");
    fireEvent.change(input, { target: { value: "AFLT" } });

    await waitFor(() => {
      expect(apiMocks.searchMarketInstruments).toHaveBeenCalledWith("AFLT", "all", 25);
    });

    const afltRow = await screen.findByTestId("command-item-remote-AFLT");
    expect(afltRow).toHaveTextContent("Акция · TQBR");
    expect(afltRow).toHaveTextContent("+2,42%");
    expect(afltRow).toHaveTextContent("1,8 млрд ₽");

    const sih7Row = screen.getByTestId("command-item-remote-SiH7");
    expect(sih7Row).toHaveTextContent("FORTS");
    expect(sih7Row).toHaveTextContent("−0,32%");

    const ofzRow = screen.getByTestId("command-item-remote-SU26238RMFS4");
    expect(ofzRow).toHaveTextContent("ОФЗ");

    fireEvent.click(afltRow);
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onSelectInstrument).toHaveBeenCalledWith(
      expect.objectContaining({ ticker: "AFLT", board: "TQBR" }),
    );
    expect(onSelectTicker).toHaveBeenCalledWith("AFLT");
  });

  it("LeftSidebar renders wide MOEX search results and full-market scanner coverage badge", async () => {
    const onSelectTicker = vi.fn();
    const onSelectInstrument = vi.fn();

    render(
      <LeftSidebar
        quotes={LOCAL_QUOTES}
        portfolio={null}
        brokerMode="paper"
        activeTicker="SBER"
        resetBusy={false}
        onSelectTicker={onSelectTicker}
        onSelectInstrument={onSelectInstrument}
        universeCounts={UNIVERSE_COUNTS}
        onResetPaper={vi.fn()}
        scannerRows={SCANNER_ROWS}
      />,
    );

    // Search for a 2nd-tier MOEX stock from Watchlist
    const searchInput = screen.getByLabelText("Поиск тикера");
    fireEvent.change(searchInput, { target: { value: "AF" } });

    await waitFor(() => {
      expect(apiMocks.searchMarketInstruments).toHaveBeenCalledWith("AF", "all", 10);
    });

    const wideSection = await screen.findByTestId("sidebar-wide-search-results");
    expect(wideSection).toHaveTextContent("+ Открыть из всего MOEX");

    const wideAflt = await screen.findByTestId("sidebar-wide-row-AFLT");
    fireEvent.click(wideAflt);
    expect(onSelectInstrument).toHaveBeenCalledWith(
      expect.objectContaining({ ticker: "AFLT", asset_class: "stock" }),
    );
    expect(onSelectTicker).toHaveBeenCalledWith("AFLT");

    // Switch to В игре scanner tab and verify coverage badge & turnover
    fireEvent.change(searchInput, { target: { value: "" } });
    fireEvent.click(screen.getByTestId("sidebar-tab-scanner"));

    const badge = screen.getByTestId("scanner-coverage-badge");
    expect(badge).toHaveTextContent("Охват: 512 бумаг");

    const afltScannerRow = screen.getByTestId("scanner-row-AFLT");
    expect(afltScannerRow).toHaveTextContent("1,8 млрд ₽");
  });

  it("MarketScreenerView displays universe counts, filters by min turnover, and paginates", async () => {
    render(
      <MarketScreenerView
        activeTicker="SBER"
        onSelectTicker={vi.fn()}
        onOpenConditionalOrder={vi.fn()}
        onAskCopilot={vi.fn()}
      />,
    );

    await screen.findByTestId("screener-row-S1");
    expect(screen.getByTestId("screener-universe-counts")).toHaveTextContent(
      "Акции: 256 · FORTS: 84 · Облиг.: 172",
    );
    expect(screen.getByTestId("screener-pagination")).toHaveTextContent("Показано 1–50 из 62");
    expect(screen.getByTestId("screener-prev-page")).toBeDisabled();
    expect(screen.getByTestId("screener-next-page")).not.toBeDisabled();

    // Paginate forward
    fireEvent.click(screen.getByTestId("screener-next-page"));
    await waitFor(() =>
      expect(apiMocks.fetchQuikScreener).toHaveBeenLastCalledWith(
        expect.objectContaining({ limit: 50, offset: 50 }),
        expect.any(AbortSignal),
      ),
    );
    await waitFor(() =>
      expect(screen.getByTestId("screener-pagination")).toHaveTextContent("Показано 51–62 из 62"),
    );

    // Paginate back
    fireEvent.click(screen.getByTestId("screener-prev-page"));
    await screen.findByTestId("screener-row-S1");
    expect(apiMocks.fetchQuikScreener).toHaveBeenLastCalledWith(
      expect.objectContaining({ limit: 50, offset: 0 }),
      expect.any(AbortSignal),
    );

    // Filter by min turnover (should reset offset to 0)
    fireEvent.change(screen.getByTestId("screener-min-turnover"), {
      target: { value: "100000000" },
    });
    await waitFor(() => {
      expect(apiMocks.fetchQuikScreener).toHaveBeenLastCalledWith(
        expect.objectContaining({
          min_turnover_rub: "100000000",
          limit: 50,
          offset: 0,
        }),
        expect.any(AbortSignal),
      );
    });
  });
});
