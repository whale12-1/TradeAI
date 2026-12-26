import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

vi.mock("lightweight-charts", () => ({
  ColorType: { Solid: "solid" },
  CrosshairMode: { Normal: 0 },
  LineStyle: { Solid: 0, Dotted: 1, Dashed: 2 },
  createChart: vi.fn(() => ({
    addCandlestickSeries: vi.fn(() => ({
      setData: vi.fn(),
      setMarkers: vi.fn(),
      createPriceLine: vi.fn(() => ({ id: 1 })),
      removePriceLine: vi.fn(),
      coordinateToPrice: vi.fn(() => 285.0),
      priceToCoordinate: vi.fn(() => 120),
    })),
    addHistogramSeries: vi.fn(() => ({ setData: vi.fn() })),
    addLineSeries: vi.fn(() => ({ setData: vi.fn(), applyOptions: vi.fn() })),
    priceScale: vi.fn(() => ({ applyOptions: vi.fn() })),
    timeScale: vi.fn(() => ({
      fitContent: vi.fn(),
      applyOptions: vi.fn(),
      setVisibleLogicalRange: vi.fn(),
      subscribeVisibleTimeRangeChange: vi.fn(),
      subscribeVisibleLogicalRangeChange: vi.fn(),
      unsubscribeVisibleTimeRangeChange: vi.fn(),
      unsubscribeVisibleLogicalRangeChange: vi.fn(),
      timeToCoordinate: vi.fn(() => 100),
      logicalToCoordinate: vi.fn(() => 100),
    })),
    subscribeCrosshairMove: vi.fn(),
    subscribeClick: vi.fn(),
    applyOptions: vi.fn(),
    remove: vi.fn(),
  })),
}));

import { BottomPanel } from "../components/BottomPanel";
import { CandleChart } from "../components/CandleChart";
import { LeftSidebar } from "../components/LeftSidebar";
import { OrderDiffCard } from "../components/OrderDiffCard";
import { StatusBar } from "../components/StatusBar";
import { TopBar } from "../components/TopBar";
import {
  closeWindow,
  isDesktopWindow,
  isWindowMaximized,
  minimizeWindow,
  startWindowDragging,
  toggleMaximizeWindow,
} from "../lib/windowControls";
import type {
  HardwareTelemetry,
  OrderDiffView,
  PortfolioSummary,
  Quote,
  UserWorkspace,
} from "../types/api";

const SAMPLE_HARDWARE: HardwareTelemetry = {
  os_name: "Windows 11",
  cpu_model: "AMD Ryzen 7 8845H",
  physical_cores: 8,
  logical_cores: 16,
  ram_total_gb: 27.8,
  ram_used_gb: 12.4,
  ram_free_gb: 15.4,
  ram_percent: 44.6,
  gpus: [],
  torch_version: "2.5.1+cpu",
  cuda_available: false,
  recommended_llm_slot: "1 слот GGUF",
  max_active_llm_slots: 1,
  ml_device_policy: "cpu-only",
};

const SAMPLE_PORTFOLIO: PortfolioSummary = {
  broker_mode: "paper",
  account_id: "paper-default",
  account_name: "Paper",
  cash_rub: "950000.00",
  positions_value_rub: "50000.00",
  total_equity_rub: "1000000.00",
  daily_pnl_rub: "4200.00",
  daily_pnl_pct: "0.42",
  unrealized_pnl_rub: "1200.00",
  commission_rate_pct: "0.05",
  trading_halted: false,
  positions: [],
  updated_at: "2026-12-20T12:00:00Z",
};

const SAMPLE_QUOTE: Quote = {
  ticker: "SBER",
  name: "Сбербанк",
  sector: "Финансы",
  lot_size: 10,
  last_price: "285.40",
  prev_close: "283.00",
  change_abs: "2.40",
  change_pct: "0.85",
  volume: "120000",
  updated_at: "2026-12-20T12:00:00Z",
  is_index: false,
  asset_class: "stock",
  board: "TQBR",
};

const SAMPLE_WORKSPACES: UserWorkspace[] = [
  {
    id: "ws_trading",
    name: "Торговый",
    description: "",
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
    description: "",
    view_type: "quik_table",
    layout: {},
    is_default: true,
    sort_order: 1,
    created_at: "",
    updated_at: "",
  },
];

const SAMPLE_DIFF: OrderDiffView = {
  id: "diff-stage16-1",
  broker_mode: "paper",
  ticker: "SBER",
  ticker_name: "Сбербанк",
  sector: "Финансы",
  side: "buy",
  order_type: "LIMIT",
  limit_price: "284.00",
  lots: 2,
  quantity: 20,
  lot_size: 10,
  entry_price: "284.00",
  stop_loss: "280.00",
  take_profit: "294.00",
  notional_rub: "5680.00",
  commission_rub: "2.84",
  total_cash_impact_rub: "5682.84",
  potential_profit_rub: "200.00",
  risk_rub: "80.00",
  risk_pct: "0.01",
  stop_distance_pct: "-1.41",
  take_distance_pct: "3.52",
  risk_reward_ratio: "2.50",
  source: "manual",
  reason: "Отбой от поддержки",
  status: "DRAFT",
  verdict: "WARN",
  before: {
    cash_rub: "950000.00",
    position_lots: 0,
    position_qty: 0,
    position_value_rub: "0.00",
    ticker_weight_pct: "0.00",
    sector_weight_pct: "0.00",
  },
  after: {
    cash_rub: "944317.16",
    position_lots: 2,
    position_qty: 20,
    position_value_rub: "5680.00",
    ticker_weight_pct: "0.57",
    sector_weight_pct: "0.57",
  },
  checks: [
    { code: "CASH_CHECK", severity: "OK", message: "Свободного кэша достаточно" },
    { code: "THIN_SESSION_MARKET", severity: "WARN", message: "Вечерняя сессия — повышенный спред" },
    { code: "MAX_TRADES_PER_DAY", severity: "BLOCK", message: "Превышен дневной лимит сделок" },
  ],
  pre_trade_checks: {
    spread: { spread_abs: "0.10", spread_bps: "3.5", spread_atr_pct: "1.2", status: "OK" },
    correlation: {
      status: "OK",
      group: "banks",
      max_effective_corr: "0.78",
      peers: [{ ticker: "VTBR", corr: "0.78", group: "banks", effective: "0.78" }],
    },
    portfolio_heat: { open_risk_rub: "8000.00", heat_pct: "0.8", warn_pct: "2.0", max_pct: "3.0" },
    news_shock: null,
    clearing: undefined,
  },
  execution: null,
  created_at: "2026-12-20T12:00:00Z",
  updated_at: "2026-12-20T12:00:00Z",
  executed_at: null,
    time_in_force: "DAY",
};

describe("Stage 16: Obsidian IDE Design System", () => {
  it("applies Obsidian IDE CSS custom properties across TopBar, StatusBar, and shell panels", () => {
    render(
      <div>
        <TopBar
          portfolio={SAMPLE_PORTFOLIO}
          liveSummary={null}
          tradingHalted={false}
          killSwitchBusy={false}
          copilotOpen={true}
          onToggleKillSwitch={vi.fn()}
        />
        <StatusBar brokerMode="paper" wsConnected={true} />
      </div>,
    );

    const header = screen.getByRole("banner");
    const footer = screen.getByTestId("status-bar");
    expect(header.className).toContain("bg-[var(--bg-surface)]");
    expect(header.className).toContain("border-[var(--border-subtle)]");
    expect(footer.className).toContain("bg-[var(--bg-surface)]");
    expect(footer.className).toContain("border-[var(--border-subtle)]");
  });

  it("renders StatusBar with broker, feed, reconciliation, ping/drift, modules, hotkeys, LLM/RAM, and settings", () => {
    const onOpenConnectModal = vi.fn();
    const onReconcile = vi.fn();
    const onOpenExtensionsHub = vi.fn();
    const onOpenHotkeysModal = vi.fn();
    const onOpenModelHub = vi.fn();
    const onOpenSettings = vi.fn();

    render(
      <StatusBar
        brokerMode="paper"
        wsConnected={true}
        wsPingMs={18}
        clockDriftMs={3200}
        reconciliationStatus={{
          status: "OK",
          last_reconciled_at: "2026-12-20T12:00:00Z",
          discrepancies_count: 0,
          trigger: "startup",
        }}
        onReconcile={onReconcile}
        activeModulesCount={8}
        totalModulesCount={10}
        onOpenExtensionsHub={onOpenExtensionsHub}
        onOpenHotkeysModal={onOpenHotkeysModal}
        hardware={SAMPLE_HARDWARE}
        onOpenModelHub={onOpenModelHub}
        onOpenConnectModal={onOpenConnectModal}
        onOpenSettings={onOpenSettings}
      />,
    );

    expect(screen.getByTestId("status-bar")).toHaveClass("h-6");
    expect(screen.getByTestId("connect-broker-btn")).toHaveTextContent("PAPER");
    expect(screen.getByTestId("statusbar-feed-label")).toHaveTextContent("MOEX Live");
    expect(screen.getByTestId("reconcile-status-label")).toHaveTextContent("Сверка OK");
    expect(screen.getByTestId("ws-ping-badge")).toHaveTextContent("18 мс");
    expect(screen.getByTestId("clock-drift-badge")).toHaveTextContent("Δ3с");
    expect(screen.getByTestId("topbar-modules-btn")).toHaveTextContent("Модули 8/10");
    expect(screen.getByTestId("model-hub-card")).toHaveTextContent("12,4");

    fireEvent.click(screen.getByTestId("connect-broker-btn"));
    fireEvent.click(screen.getByTestId("reconcile-status-btn"));
    fireEvent.click(screen.getByTestId("topbar-modules-btn"));
    fireEvent.click(screen.getByTestId("topbar-hotkeys-btn"));
    fireEvent.click(screen.getByTestId("model-hub-card"));
    fireEvent.click(screen.getByTestId("statusbar-settings-btn"));

    expect(onOpenConnectModal).toHaveBeenCalledTimes(1);
    expect(onReconcile).toHaveBeenCalledTimes(1);
    expect(onOpenExtensionsHub).toHaveBeenCalledTimes(1);
    expect(onOpenHotkeysModal).toHaveBeenCalledTimes(1);
    expect(onOpenModelHub).toHaveBeenCalledTimes(1);
    expect(onOpenSettings).toHaveBeenCalledTimes(1);
  });

  it("handles windowControls safely outside Tauri and renders TopBar controls cleanly", async () => {
    expect(isDesktopWindow()).toBe(false);
    expect(await minimizeWindow()).toBe(false);
    expect(await toggleMaximizeWindow()).toBe(false);
    expect(await isWindowMaximized()).toBe(false);
    expect(await closeWindow()).toBe(false);
    expect(await startWindowDragging()).toBe(false);

    const onApplyPreset = vi.fn();
    const { rerender } = render(
      <TopBar
        portfolio={SAMPLE_PORTFOLIO}
        liveSummary={null}
        tradingHalted={false}
        killSwitchBusy={false}
        copilotOpen={true}
        onToggleKillSwitch={vi.fn()}
        onDetachWindow={vi.fn()}
        workspaces={SAMPLE_WORKSPACES}
        activeWorkspaceId="ws_trading"
        onSelectWorkspace={vi.fn()}
        onCreateWorkspace={vi.fn()}
        onDeleteWorkspace={vi.fn()}
        activePresetId="ai_pilot"
        onApplyPreset={onApplyPreset}
      />,
    );

    const header = screen.getByRole("banner");
    expect(header).toHaveAttribute("data-tauri-drag-region");
    expect(header.className).toContain("h-10");
    expect(screen.queryByTestId("window-controls")).not.toBeInTheDocument();

    // Stage 30C: legacy Чистый/AI/Алго switcher removed from TopBar.
    expect(screen.queryByTestId("terminal-preset-switcher")).not.toBeInTheDocument();
    expect(onApplyPreset).not.toHaveBeenCalled();

    rerender(
      <TopBar
        portfolio={SAMPLE_PORTFOLIO}
        liveSummary={null}
        tradingHalted={false}
        killSwitchBusy={false}
        copilotOpen={true}
        onToggleKillSwitch={vi.fn()}
        showWindowControls={true}
      />,
    );
    expect(screen.getByTestId("window-controls")).toBeInTheDocument();
    expect(screen.getByTestId("btn-window-minimize")).toBeInTheDocument();
    expect(screen.getByTestId("btn-window-maximize")).toBeInTheDocument();
    expect(screen.getByTestId("btn-window-close")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("btn-window-minimize"));
    fireEvent.click(screen.getByTestId("btn-window-maximize"));
    fireEvent.click(screen.getByTestId("btn-window-close"));
    await waitFor(() =>
      expect(screen.getByTestId("btn-window-maximize")).toHaveAttribute(
        "aria-label",
        "Восстановить окно",
      ),
    );
  });

  it("renders OrderDiffCard checks inside one compact card without individual bordered boxes", () => {
    render(
      <OrderDiffCard
        diff={SAMPLE_DIFF}
        onShowOnChart={vi.fn()}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />,
    );

    const card = screen.getByTestId("order-diff-card-diff-stage16-1");
    expect(card.className).toContain("bg-[#111113]");

    const list = screen.getByTestId("order-diff-checks-list");
    const rows = screen.getAllByTestId("order-diff-check-row");
    expect(list).toBeInTheDocument();
    expect(rows).toHaveLength(3);
    for (const row of rows) {
      expect(row.className).not.toContain("border-emerald-");
      expect(row.className).not.toContain("border-amber-");
      expect(row.className).not.toContain("border-rose-");
    }
    expect(screen.getByText("Свободного кэша достаточно")).toBeInTheDocument();
    expect(screen.getByTestId("risk-check-badge-THIN_SESSION_MARKET")).toBeInTheDocument();
    expect(screen.getByTestId("risk-check-badge-MAX_TRADES_PER_DAY")).toBeInTheDocument();
    expect(screen.getByTestId("pre-trade-context")).toBeInTheDocument();
    expect(screen.getByTestId("diff-show-chart-btn")).toBeInTheDocument();
  });

  it("renders LeftSidebar, CandleChart (including 4H), and BottomPanel without regressions", () => {
    render(
      <div>
        <LeftSidebar
          quotes={[SAMPLE_QUOTE]}
          portfolio={SAMPLE_PORTFOLIO}
          brokerMode="paper"
          activeTicker="SBER"
          resetBusy={false}
          onSelectTicker={vi.fn()}
          onResetPaper={vi.fn()}
        />
        <CandleChart
          ticker="SBER"
          quote={SAMPLE_QUOTE}
          timeframe="1h"
          candles={[]}
          loading={false}
          error={null}
          onChangeTimeframe={vi.fn()}
        />
        <BottomPanel
          ticker="SBER"
          orderbook={null}
          hardware={SAMPLE_HARDWARE}
          mlStatus={null}
          marketStats={undefined}
          events={[]}
        />
      </div>,
    );

    expect(screen.getByTestId("watchlist-row-SBER")).toBeInTheDocument();
    expect(screen.getByTestId("tf-4h")).toHaveTextContent("4H");
    expect(screen.getByTestId("microstructure-strip")).toBeInTheDocument();
    expect(screen.getByTestId("execution-pro-bar")).toBeInTheDocument();
  });
});
