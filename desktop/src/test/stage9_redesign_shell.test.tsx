import { createRef } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const lineSeriesMocks: Array<{
  setData: ReturnType<typeof vi.fn>;
  applyOptions: ReturnType<typeof vi.fn>;
}> = [];

vi.mock("lightweight-charts", () => {
  return {
    ColorType: { Solid: "solid" },
    CrosshairMode: { Normal: 0 },
    LineStyle: { Solid: 0, Dotted: 1, Dashed: 2 },
    createChart: vi.fn(() => ({
      addCandlestickSeries: vi.fn(() => ({
        setData: vi.fn(),
        setMarkers: vi.fn(),
        createPriceLine: vi.fn(() => ({ id: Math.random() })),
        removePriceLine: vi.fn(),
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
        setVisibleLogicalRange: vi.fn(),
        getVisibleLogicalRange: vi.fn(() => ({ from: 0, to: 1 })),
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
import { TopBar } from "../components/TopBar";
import { StatusBar } from "../components/StatusBar";
import type {
  Candle,
  CopilotMessageView,
  HardwareTelemetry,
  ProfilePreset,
  Quote,
  UserWorkspace,
} from "../types/api";

const SAMPLE_WORKSPACES: UserWorkspace[] = [
  {
    id: "ws_trading",
    name: "Торговый",
    description: "Основной",
    view_type: "trading",
    layout: {},
    is_default: true,
    sort_order: 0,
    created_at: "",
    updated_at: "",
  },
  {
    id: "ws_quik_table",
    name: "Таблица торгов",
    description: "Скринер",
    view_type: "quik_table",
    layout: {},
    is_default: true,
    sort_order: 1,
    created_at: "",
    updated_at: "",
  },
];

const SAMPLE_PROFILES: ProfilePreset[] = [
  {
    id: "intraday",
    name_ru: "Интрадей",
    description_ru: "Быстрый профиль",
    enabled_modules: ["market_table", "intraday_micro"],
    disk_level: "compact",
  },
];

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
    open: "282.00",
    high: "283.50",
    low: "281.90",
    close: "283.20",
    volume: "12000",
    ema20: "282.50",
    ema50: "281.80",
  },
];

const SAMPLE_HW: HardwareTelemetry = {
  os_name: "Windows 11",
  cpu_model: "AMD Ryzen 7 8845H",
  physical_cores: 8,
  logical_cores: 16,
  ram_total_gb: 27.8,
  ram_used_gb: 18.0,
  ram_free_gb: 9.8,
  ram_percent: 64.7,
  gpus: [],
  torch_version: "2.5.1+cpu",
  cuda_available: false,
  recommended_llm_slot: "1 слот: Vulkan",
  max_active_llm_slots: 1,
  ml_device_policy: "cpu",
};

const SAMPLE_MESSAGE: CopilotMessageView = {
  id: "msg-1",
  role: "assistant",
  content: "Текущая картина по SBER спокойная.",
  mentions: ["@SBER"],
  tool_trace: [],
  order_diff: null,
  attachment_meta: null,
  provider: "fallback_deterministic",
  created_at: "2026-12-19T12:00:00Z",
};

beforeEach(() => {
  lineSeriesMocks.length = 0;
});

describe("Stage 9 unified TopBar (46px header)", () => {
  it("renders embedded WorkspaceBar, Cursor-style command bar, and calm->crimson Kill Switch", () => {
    const onOpenCommandPalette = vi.fn();
    const onSelectWorkspace = vi.fn();
    const onOpenExtensionsHub = vi.fn();
    const onToggleKillSwitch = vi.fn();

    const { rerender } = render(
      <>
        <TopBar
          portfolio={null}
          liveSummary={null}
          tradingHalted={false}
          killSwitchBusy={false}
          copilotOpen={true}
          onToggleKillSwitch={onToggleKillSwitch}
          onOpenCommandPalette={onOpenCommandPalette}
          workspaces={SAMPLE_WORKSPACES}
          activeWorkspaceId="ws_trading"
          onSelectWorkspace={onSelectWorkspace}
          onCreateWorkspace={vi.fn()}
          onDeleteWorkspace={vi.fn()}
        />
        <StatusBar
          brokerMode="paper"
          wsConnected={true}
          activeProfileId="intraday"
          profiles={SAMPLE_PROFILES}
          onOpenExtensionsHub={onOpenExtensionsHub}
        />
      </>,
    );

    const header = screen.getByRole("banner");
    expect(header.className).toContain("h-10");

    // Embedded workspace tabs without profile badge duplicate
    expect(screen.getByTestId("workspace-bar")).toBeInTheDocument();
    expect(screen.queryByTestId("workspace-profile-badge")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("workspace-tab-ws_quik_table"));
    expect(onSelectWorkspace).toHaveBeenCalledWith("ws_quik_table");

    // Profile name shown on unified StatusBar modules button
    const modulesBtn = screen.getByTestId("topbar-modules-btn");
    expect(modulesBtn).toHaveTextContent("Интрадей");
    fireEvent.click(modulesBtn);
    expect(onOpenExtensionsHub).toHaveBeenCalledTimes(1);

    // Command bar opens palette
    const cmdBar = screen.getByTestId("open-command-palette");
    expect(cmdBar).toHaveTextContent("Поиск MOEX или команда…");
    expect(cmdBar).toHaveTextContent("Ctrl+P");
    fireEvent.click(cmdBar);
    expect(onOpenCommandPalette).toHaveBeenCalledTimes(1);

    // Calm Kill Switch when not halted
    const killBtn = screen.getByTestId("kill-switch-btn");
    expect(killBtn.className).not.toContain("bg-red-600");
    expect(killBtn.className).toContain("bg-[var(--bg-elevated)]");

    // Vivid crimson when halted
    rerender(
      <TopBar
        portfolio={null}
        liveSummary={null}
        tradingHalted={true}
        killSwitchBusy={false}
        copilotOpen={true}
        onToggleKillSwitch={onToggleKillSwitch}
        workspaces={SAMPLE_WORKSPACES}
        activeWorkspaceId="ws_trading"
        onSelectWorkspace={onSelectWorkspace}
        onCreateWorkspace={vi.fn()}
        onDeleteWorkspace={vi.fn()}
      />,
    );
    const haltedKillBtn = screen.getByTestId("kill-switch-btn");
    expect(haltedKillBtn.className).toContain("bg-red-600");
    expect(haltedKillBtn).toHaveTextContent("Стоп");
  });
});

describe("Stage 9 CandleChart glass Слои popover & lazy loader", () => {
  it("opens/closes Слои popover, toggles indicators, runs level/capture actions, and shows loading pill", () => {
    const onToggleVwap = vi.fn();
    const onToggleOrb = vi.fn();
    const onToggleNewsMarkers = vi.fn();
    const onCaptureChart = vi.fn();

    render(
      <CandleChart
        ticker="SBER"
        quote={SAMPLE_QUOTE}
        timeframe="5m"
        candles={SAMPLE_CANDLES}
        loading={true}
        error={null}
        onChangeTimeframe={vi.fn()}
        showVwap={true}
        onToggleVwap={onToggleVwap}
        showOrb={true}
        onToggleOrb={onToggleOrb}
        showNewsMarkers={true}
        onToggleNewsMarkers={onToggleNewsMarkers}
        onCaptureChart={onCaptureChart}
      />,
    );

    // Inline lazy-loading pill visible
    expect(screen.getByTestId("chart-lazy-loading")).toBeInTheDocument();

    // Popover closed initially
    expect(screen.queryByTestId("chart-layers-popover")).not.toBeInTheDocument();

    const layersBtn = screen.getByTestId("chart-layers-btn");
    expect(layersBtn).toHaveTextContent("Слои");
    expect(layersBtn).toHaveTextContent("5");

    // Open popover
    fireEvent.click(layersBtn);
    expect(screen.getByTestId("chart-layers-popover")).toBeInTheDocument();

    // Toggle EMA20, EMA50, VWAP, ORB, News
    fireEvent.click(screen.getByTestId("toggle-ema20"));
    expect(screen.getByTestId("toggle-ema20")).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(screen.getByTestId("toggle-ema50"));
    expect(screen.getByTestId("toggle-ema50")).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(screen.getByTestId("toggle-vwap"));
    expect(onToggleVwap).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByTestId("toggle-orb"));
    expect(onToggleOrb).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByTestId("toggle-news-markers"));
    expect(onToggleNewsMarkers).toHaveBeenCalledTimes(1);

    // Escape closes popover
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByTestId("chart-layers-popover")).not.toBeInTheDocument();

    // Reopen and trigger + Уровень (closes popover and enters draw mode)
    fireEvent.click(layersBtn);
    fireEvent.click(screen.getByTestId("chart-add-level-btn"));
    expect(screen.queryByTestId("chart-layers-popover")).not.toBeInTheDocument();
    expect(screen.getByTestId("chart-levels-strip")).toBeInTheDocument();

    // Reopen and trigger Снимок в Copilot
    fireEvent.click(layersBtn);
    fireEvent.click(screen.getByTestId("chart-capture-btn"));
    expect(screen.queryByTestId("chart-layers-popover")).not.toBeInTheDocument();
  });
});

describe("Stage 9 CopilotPanel Cursor-style composer", () => {
  it("shows quick chips in empty state, hides them during active chat, and opens Model Hub from bottom pill", () => {
    const inputRef = createRef<HTMLTextAreaElement>();
    const onOpenModelHub = vi.fn();

    const { rerender } = render(
      <>
        <CopilotPanel
          open={true}
          activeTicker="SBER"
          timeframe="5m"
          hardware={SAMPLE_HW}
          mlStatus={null}
          inputRef={inputRef}
          onClose={vi.fn()}
          onOpenModelHub={onOpenModelHub}
          activeToolsCount={19}
          totalToolsCount={19}
          messages={[]}
        />
        <StatusBar
          brokerMode="paper"
          wsConnected={true}
          hardware={SAMPLE_HW}
          onOpenModelHub={onOpenModelHub}
        />
      </>,
    );

    // Quick chips visible in empty state
    expect(screen.getByTestId("copilot-quick-chips")).toBeInTheDocument();
    expect(screen.getByTestId("chip-xray-audit")).toBeInTheDocument();
    expect(screen.getByTestId("quick-chip-intraday")).toBeInTheDocument();
    expect(screen.getByTestId("quick-chip-micro")).toBeInTheDocument();

    // Compact bottom model pill with both selectors and RAM formatted via Russian decimal comma
    const modelPill = screen.getByTestId("model-hub-card");
    expect(modelPill).toHaveTextContent("Fallback");
    expect(modelPill).toHaveTextContent("RAM 18,0");
    expect(modelPill.textContent).not.toContain("Radeon");

    expect(screen.getByTestId("copilot-tools-budget-badge")).toHaveTextContent("19/19");

    fireEvent.click(screen.getByTestId("copilot-provider-badge"));
    expect(onOpenModelHub).toHaveBeenCalledTimes(1);

    // Active chat hides quick chips from cluttering composer
    rerender(
      <CopilotPanel
        open={true}
        activeTicker="SBER"
        timeframe="5m"
        hardware={SAMPLE_HW}
        mlStatus={null}
        inputRef={inputRef}
        onClose={vi.fn()}
        onOpenModelHub={onOpenModelHub}
        messages={[SAMPLE_MESSAGE]}
      />,
    );
    expect(screen.queryByTestId("copilot-quick-chips")).not.toBeInTheDocument();
  });
});
