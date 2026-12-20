import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const lineSeriesMocks: Array<{
  setData: ReturnType<typeof vi.fn>;
  applyOptions: ReturnType<typeof vi.fn>;
}> = [];
const createPriceLineMock = vi.fn(() => ({ id: Math.random() }));
const removePriceLineMock = vi.fn();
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
        createPriceLine: createPriceLineMock,
        removePriceLine: removePriceLineMock,
        coordinateToPrice: vi.fn(() => 285.5),
      })),
      addHistogramSeries: vi.fn(() => ({
        setData: vi.fn(),
      })),
      addLineSeries: vi.fn(() => {
        const mock = {
          setData: vi.fn(),
          applyOptions: vi.fn(),
        };
        lineSeriesMocks.push(mock);
        return mock;
      }),
      priceScale: vi.fn(() => ({
        applyOptions: vi.fn(),
      })),
      timeScale: vi.fn(() => ({
        applyOptions: vi.fn(),
        fitContent: vi.fn(),
        getVisibleLogicalRange: vi.fn(() => ({ from: 0, to: 1 })),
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
import { CommandPalette } from "../components/CommandPalette";
import { LeftSidebar } from "../components/LeftSidebar";
import { TopBar } from "../components/TopBar";
import { StatusBar } from "../components/StatusBar";
import type {
  Candle,
  IntradayOverlaysResponse,
  IntradayScannerRow,
  Quote,
  SessionGuardStatus,
} from "../types/api";

const QUOTES: Quote[] = [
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
  {
    ticker: "IMOEX",
    name: "Индекс МосБиржи",
    sector: "Индекс",
    lot_size: 1,
    last_price: "2945.10",
    prev_close: "2930.00",
    change_abs: "15.10",
    change_pct: "0.52",
    volume: "0",
    updated_at: "2026-12-19T12:00:00Z",
    is_index: true,
    asset_class: "index",
    board: "SNDX",
  },
  {
    ticker: "IMOEXF",
    name: "Вечный фьючерс IMOEX",
    sector: "FORTS",
    lot_size: 1,
    last_price: "2952.50",
    prev_close: "2940.00",
    change_abs: "12.50",
    change_pct: "0.43",
    volume: "55000",
    updated_at: "2026-12-19T12:00:00Z",
    is_index: false,
    asset_class: "futures",
    board: "RFUD",
  },
  {
    ticker: "CNYRUBF",
    name: "Вечный фьючерс CNY/RUB",
    sector: "FORTS",
    lot_size: 1,
    last_price: "13.45",
    prev_close: "13.40",
    change_abs: "0.05",
    change_pct: "0.37",
    volume: "84000",
    updated_at: "2026-12-19T12:00:00Z",
    is_index: false,
    asset_class: "futures",
    board: "RFUD",
  },
];

const SCANNER_ROWS: IntradayScannerRow[] = [
  {
    ticker: "SBER",
    name: "Сбербанк",
    asset_class: "stock",
    board: "TQBR",
    last_price: "285.40",
    change_pct: "1.21",
    vwap: "283.10",
    vwap_deviation_pct: "0.81",
    orh: "284.50",
    orl: "281.90",
    rvol: "2.45",
    atr_intraday: "1.20",
    position_state: "orb_breakout_up",
    in_play_score: "8.7",
    orb_signal: "BREAKOUT_UP",
  },
  {
    ticker: "IMOEXF",
    name: "Вечный фьючерс IMOEX",
    asset_class: "futures",
    board: "RFUD",
    last_price: "2952.50",
    change_pct: "-0.45",
    vwap: "2960.00",
    vwap_deviation_pct: "-0.25",
    orh: "2965.00",
    orl: "2954.00",
    rvol: "1.80",
    atr_intraday: "12.50",
    position_state: "orb_breakout_down",
    in_play_score: "7.2",
    orb_signal: "BREAKOUT_DOWN",
  },
  {
    ticker: "GAZP",
    name: "Газпром",
    asset_class: "stock",
    board: "TQBR",
    last_price: "142.10",
    change_pct: "0.10",
    vwap: "142.00",
    vwap_deviation_pct: "0.07",
    orh: "143.00",
    orl: "141.00",
    rvol: "1.05",
    atr_intraday: "0.60",
    position_state: "above_vwap",
    in_play_score: "4.1",
    orb_signal: "INSIDE",
  },
];

const SAMPLE_CANDLES: Candle[] = [
  {
    ticker: "SBER",
    timeframe: "5m",
    ts: "2026-12-19T07:00:00Z",
    open: "282.00",
    high: "283.50",
    low: "281.90",
    close: "283.20",
    volume: "12000",
    ema20: "282.50",
    ema50: "281.80",
  },
  {
    ticker: "SBER",
    timeframe: "5m",
    ts: "2026-12-19T07:05:00Z",
    open: "283.20",
    high: "285.60",
    low: "283.00",
    close: "285.40",
    volume: "24000",
    ema20: "283.10",
    ema50: "282.20",
  },
];

const SAMPLE_OVERLAYS: IntradayOverlaysResponse = {
  ticker: "SBER",
  timeframe: "5m",
  session_date: "2026-12-19",
  vwap: "283.40",
  vwap_upper_1s: "284.60",
  vwap_lower_1s: "282.20",
  orh: "284.50",
  orl: "281.90",
  rvol: "2.40",
  atr_intraday: "1.20",
  position_state: "orb_breakout_up",
  points: [
    {
      ts: "2026-12-19T07:00:00Z",
      vwap: "282.80",
      vwap_upper_1s: "283.50",
      vwap_lower_1s: "282.10",
      vwap_upper_2s: null,
      vwap_lower_2s: null,
      rvol: "1.50",
      atr_intraday: "1.00",
    },
    {
      ts: "2026-12-19T07:05:00Z",
      vwap: "283.40",
      vwap_upper_1s: "284.60",
      vwap_lower_1s: "282.20",
      vwap_upper_2s: null,
      vwap_lower_2s: null,
      rvol: "2.40",
      atr_intraday: "1.20",
    },
  ],
};

function makeSession(overrides?: Partial<SessionGuardStatus>): SessionGuardStatus {
  return {
    session: "MAIN",
    label_ru: "Основная сессия MOEX",
    is_thin: false,
    is_open: true,
    minutes_to_close: 180,
    msk_time_iso: "2026-12-19T14:00:00+03:00",
    overnight_cash_hint: null,
    trades_today: 2,
    max_trades_per_day: 6,
    cooldown_active: false,
    cooldown_until_utc: null,
    cooldown_remaining_seconds: 0,
    consecutive_losses: 0,
    cooldown_losses_trigger: 3,
    cooldown_minutes: 30,
    ...overrides,
  };
}

beforeEach(() => {
  lineSeriesMocks.length = 0;
  createPriceLineMock.mockClear();
  removePriceLineMock.mockClear();
  setMarkersMock.mockClear();
});

describe("CommandPalette", () => {
  it("fuzzy searches IMOEXF, supports arrow navigation and Enter selection", () => {
    const onSelectTicker = vi.fn();
    const onClose = vi.fn();

    render(
      <CommandPalette
        open={true}
        onClose={onClose}
        quotes={QUOTES}
        activeTicker="SBER"
        activeTimeframe="5m"
        showVwap={true}
        showOrb={true}
        tradingHalted={false}
        brokerMode="paper"
        onSelectTicker={onSelectTicker}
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

    const input = screen.getByTestId("command-palette-input");
    fireEvent.change(input, { target: { value: "IMX" } });

    const imoexfOption = screen.getByTestId("command-item-ticker-IMOEXF");
    expect(imoexfOption).toBeInTheDocument();
    expect(imoexfOption).toHaveTextContent("FORTS");

    // ArrowDown moves selection, ArrowUp moves back, Enter executes
    fireEvent.keyDown(input, { key: "ArrowDown" });
    fireEvent.keyDown(input, { key: "ArrowUp" });
    fireEvent.keyDown(input, { key: "Enter" });

    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onSelectTicker).toHaveBeenCalledWith("IMOEX");
  });

  it("executes quick actions and closes on Escape", () => {
    const onToggleVwap = vi.fn();
    const onExportLora = vi.fn();
    const onClose = vi.fn();

    render(
      <CommandPalette
        open={true}
        onClose={onClose}
        quotes={QUOTES}
        activeTicker="SBER"
        activeTimeframe="5m"
        showVwap={true}
        showOrb={true}
        tradingHalted={false}
        brokerMode="paper"
        onSelectTicker={vi.fn()}
        onSelectTimeframe={vi.fn()}
        onToggleVwap={onToggleVwap}
        onToggleOrb={vi.fn()}
        onRefreshMoex={vi.fn()}
        onOpenModelHub={vi.fn()}
        onCancelAllOrders={vi.fn()}
        onExportLora={onExportLora}
        onToggleKillSwitch={vi.fn()}
        onResetPaper={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByTestId("command-item-action-vwap"));
    expect(onToggleVwap).toHaveBeenCalledTimes(1);

    fireEvent.keyDown(screen.getByTestId("command-palette-input"), { key: "Escape" });
    expect(onClose).toHaveBeenCalled();
  });
});

describe("LeftSidebar Stage 5", () => {
  it("renders FORTS perpetual futures section in Watchlist with FORTS badges", () => {
    render(
      <LeftSidebar
        quotes={QUOTES}
        portfolio={null}
        brokerMode="paper"
        activeTicker="SBER"
        resetBusy={false}
        onSelectTicker={vi.fn()}
        onResetPaper={vi.fn()}
      />,
    );

    const fortsSection = screen.getByTestId("watchlist-forts-section");
    expect(fortsSection).toHaveTextContent("Вечные фьючерсы FORTS");
    expect(screen.getByTestId("forts-badge-IMOEXF")).toHaveTextContent("FORTS");
    expect(screen.getByTestId("forts-badge-CNYRUBF")).toHaveTextContent("FORTS");
  });

  it("renders В игре tab with asset filters, ORB badges, and row selection", () => {
    const onSelectTicker = vi.fn();

    render(
      <LeftSidebar
        quotes={QUOTES}
        portfolio={null}
        brokerMode="paper"
        activeTicker="SBER"
        resetBusy={false}
        onSelectTicker={onSelectTicker}
        onResetPaper={vi.fn()}
        scannerRows={SCANNER_ROWS}
      />,
    );

    fireEvent.click(screen.getByTestId("sidebar-tab-scanner"));
    expect(screen.getByTestId("scanner-view")).toBeInTheDocument();

    const sberRow = screen.getByTestId("scanner-row-SBER");
    expect(sberRow).toHaveTextContent("8,7");
    expect(sberRow).toHaveTextContent("2,45x");
    expect(sberRow).toHaveTextContent("+0,81%");
    expect(sberRow).toHaveTextContent("↑ ORB");

    const imoexfRow = screen.getByTestId("scanner-row-IMOEXF");
    expect(imoexfRow).toHaveTextContent("FORTS");
    expect(imoexfRow).toHaveTextContent("↓ ORB");

    const gazpRow = screen.getByTestId("scanner-row-GAZP");
    expect(gazpRow).toHaveTextContent("в диапазоне");

    // Filter to FORTS only
    fireEvent.click(screen.getByTestId("scanner-filter-futures"));
    expect(screen.queryByTestId("scanner-row-SBER")).not.toBeInTheDocument();
    expect(screen.getByTestId("scanner-row-IMOEXF")).toBeInTheDocument();

    // Filter to Stocks only
    fireEvent.click(screen.getByTestId("scanner-filter-stock"));
    expect(screen.getByTestId("scanner-row-SBER")).toBeInTheDocument();
    expect(screen.queryByTestId("scanner-row-IMOEXF")).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId("scanner-row-SBER"));
    expect(onSelectTicker).toHaveBeenCalledWith("SBER");
  });

  it("shows graceful empty state in В игре tab when no rows", () => {
    render(
      <LeftSidebar
        quotes={QUOTES}
        portfolio={null}
        brokerMode="paper"
        activeTicker="SBER"
        resetBusy={false}
        onSelectTicker={vi.fn()}
        onResetPaper={vi.fn()}
        scannerRows={[]}
      />,
    );

    fireEvent.click(screen.getByTestId("sidebar-tab-scanner"));
    expect(screen.getByText(/Нет 1m данных/)).toBeInTheDocument();
  });
});

describe("TopBar & StatusBar Session HUD & Anti-Tilt Cooldown", () => {
  const baseTopBarProps = {
    portfolio: null,
    liveSummary: null,
    tradingHalted: false,
    killSwitchBusy: false,
    copilotOpen: true,
    onToggleKillSwitch: vi.fn(),
  };

  it("shows emerald MAIN session badge and trades counter in StatusBar", () => {
    render(
      <StatusBar
        brokerMode="paper"
        wsConnected={true}
        sessionStatus={makeSession()}
      />,
    );

    const badge = screen.getByTestId("session-guard-badge");
    expect(badge).toHaveTextContent("Основная");
    expect(badge.className).toContain("emerald");
    expect(screen.getByTestId("trades-counter")).toHaveTextContent("Сделок: 2/6");
    expect(screen.queryByTestId("cooldown-badge")).not.toBeInTheDocument();
  });

  it("shows amber EVENING badge and muted CLOSED badge in StatusBar", () => {
    const { rerender } = render(
      <StatusBar
        brokerMode="paper"
        wsConnected={true}
        sessionStatus={makeSession({ session: "EVENING", is_thin: true })}
      />,
    );
    let badge = screen.getByTestId("session-guard-badge");
    expect(badge).toHaveTextContent("Вечерняя · тонкий");
    expect(badge.className).toContain("amber");

    rerender(
      <StatusBar
        brokerMode="paper"
        wsConnected={true}
        sessionStatus={makeSession({ session: "CLOSED", is_open: false })}
      />,
    );
    badge = screen.getByTestId("session-guard-badge");
    expect(badge).toHaveTextContent("Закрыто");
    expect(badge.className).toContain("text-[#8b9bb0]");
  });

  it("opens anti-tilt cooldown modal, displays overnight cash hint, and enforces reason >= 3 chars", async () => {
    const onResetCooldown = vi.fn().mockResolvedValue(undefined);
    const onOpenCommandPalette = vi.fn();

    render(
      <TopBar
        {...baseTopBarProps}
        onResetCooldown={onResetCooldown}
        onOpenCommandPalette={onOpenCommandPalette}
        sessionStatus={makeSession({
          cooldown_active: true,
          cooldown_remaining_seconds: 125,
          consecutive_losses: 3,
          overnight_cash_hint: "Овернайт-кэш: рассмотрите TMON/LQDT.",
        })}
      />,
    );

    fireEvent.click(screen.getByTestId("open-command-palette"));
    expect(onOpenCommandPalette).toHaveBeenCalledTimes(1);

    const cooldownBadge = screen.getByTestId("cooldown-badge");
    expect(cooldownBadge).toHaveTextContent("Охлаждение 02:05");

    fireEvent.click(cooldownBadge);
    expect(screen.getByTestId("cooldown-modal")).toBeInTheDocument();
    expect(screen.getByTestId("overnight-cash-hint")).toHaveTextContent("TMON/LQDT");

    const submitBtn = screen.getByTestId("cooldown-reset-submit");
    expect(submitBtn).toBeDisabled();

    const reasonInput = screen.getByTestId("cooldown-reason-input");
    fireEvent.change(reasonInput, { target: { value: "ok" } });
    expect(submitBtn).toBeDisabled();

    fireEvent.change(reasonInput, { target: { value: "Пересмотрел план" } });
    expect(submitBtn).not.toBeDisabled();
    fireEvent.click(submitBtn);

    await waitFor(() => {
      expect(onResetCooldown).toHaveBeenCalledWith("Пересмотрел план");
    });
  });
});

describe("CandleChart Stage 5 intraday controls", () => {
  it("renders 1m/5m/15m/1H/1D timeframe buttons, VWAP/ORB toggles, and RVOL badge", () => {
    const onChangeTimeframe = vi.fn();
    const onToggleVwap = vi.fn();
    const onToggleOrb = vi.fn();

    const { rerender } = render(
      <CandleChart
        ticker="SBER"
        quote={QUOTES[0]!}
        timeframe="5m"
        candles={SAMPLE_CANDLES}
        loading={false}
        error={null}
        onChangeTimeframe={onChangeTimeframe}
        overlays={SAMPLE_OVERLAYS}
        showVwap={true}
        onToggleVwap={onToggleVwap}
        showOrb={true}
        onToggleOrb={onToggleOrb}
      />,
    );

    for (const tf of ["1m", "5m", "15m", "1h", "1d"] as const) {
      expect(screen.getByTestId(`tf-${tf}`)).toBeInTheDocument();
    }

    fireEvent.click(screen.getByTestId("tf-15m"));
    expect(onChangeTimeframe).toHaveBeenCalledWith("15m");

    // Open glass Слои popover to access VWAP/ORB toggles
    fireEvent.click(screen.getByTestId("chart-layers-btn"));
    const vwapBtn = screen.getByTestId("toggle-vwap");
    const orbBtn = screen.getByTestId("toggle-orb");
    expect(vwapBtn).not.toBeDisabled();
    expect(orbBtn).not.toBeDisabled();

    fireEvent.click(vwapBtn);
    fireEvent.click(orbBtn);
    expect(onToggleVwap).toHaveBeenCalledTimes(1);
    expect(onToggleOrb).toHaveBeenCalledTimes(1);

    expect(screen.getByTestId("rvol-badge")).toHaveTextContent("RVOL 2,40x");

    // VWAP + ±1σ line series got populated (indices 2, 3, 4 after ema20/ema50)
    expect(lineSeriesMocks.length).toBe(5);
    expect(lineSeriesMocks[2]!.setData).toHaveBeenCalled();
    expect(lineSeriesMocks[3]!.setData).toHaveBeenCalled();
    expect(lineSeriesMocks[4]!.setData).toHaveBeenCalled();

    // ORH and ORL dashed price lines created
    expect(createPriceLineMock).toHaveBeenCalledTimes(2);

    // On 1d timeframe, VWAP and ORB toggles should be disabled
    rerender(
      <CandleChart
        ticker="SBER"
        quote={QUOTES[0]!}
        timeframe="1d"
        candles={SAMPLE_CANDLES}
        loading={false}
        error={null}
        onChangeTimeframe={onChangeTimeframe}
        overlays={null}
        showVwap={true}
        showOrb={true}
      />,
    );
    expect(screen.getByTestId("toggle-vwap")).toBeDisabled();
    expect(screen.getByTestId("toggle-orb")).toBeDisabled();
    expect(screen.queryByTestId("rvol-badge")).not.toBeInTheDocument();
  });
});
