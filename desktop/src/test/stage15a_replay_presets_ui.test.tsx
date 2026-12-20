import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { BarReplayBar } from "../components/BarReplayBar";
import { WorkspaceBar } from "../components/WorkspaceBar";
import type {
  ProfilePreset,
  ReplayFinishReport,
  ReplaySessionState,
  UserWorkspace,
} from "../types/api";

const mockCreate = vi.fn();
const mockStep = vi.fn();
const mockOrder = vi.fn();
const mockFlatten = vi.fn();
const mockFinish = vi.fn();
const mockDelete = vi.fn();

vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return {
    ...actual,
    createReplaySession: (...args: unknown[]) => mockCreate(...args),
    stepReplaySession: (...args: unknown[]) => mockStep(...args),
    placeReplayOrder: (...args: unknown[]) => mockOrder(...args),
    flattenReplaySession: (...args: unknown[]) => mockFlatten(...args),
    finishReplaySession: (...args: unknown[]) => mockFinish(...args),
    deleteReplaySession: (...args: unknown[]) => mockDelete(...args),
  };
});

function makeSession(cursorIdx = 20): ReplaySessionState {
  return {
    session_id: "rpl-test-1",
    ticker: "SBER",
    timeframe: "1h",
    status: "ACTIVE",
    cursor_idx: cursorIdx,
    total_bars: 50,
    remaining_bars: 49 - cursorIdx,
    finished: false,
    virtual_now_utc: "2026-06-01T10:00:00Z",
    current_bar: {
      ticker: "SBER",
      timeframe: "1h",
      ts: "2026-06-01T10:00:00Z",
      open: "280.00",
      high: "282.00",
      low: "279.00",
      close: "281.50",
      volume: "10000",
      ema20: null,
      ema50: null,
    },
    bars: [],
    regime: {
      ticker: "SBER",
      regime: "calm_trend_up",
      label_ru: "Спокойный рост",
      confidence_pct: 72,
      changed_at: "2026-06-01",
      strategy_hint_ru: "",
      atr_pct: 1.2,
      trend_slope_pct: 2.5,
      volatility_pct: 22.0,
    },
    portfolio: {
      broker_mode: "paper",
      account_id: "replay-1",
      account_name: "Replay",
      cash_rub: "995000.00",
      positions_value_rub: "2815.00",
      total_equity_rub: "997815.00",
      daily_pnl_rub: "0.00",
      daily_pnl_pct: "0.00",
      unrealized_pnl_rub: "0.00",
      commission_rate_pct: "0.05",
      trading_halted: false,
      positions: [],
      updated_at: "2026-06-01T10:00:00Z",
    },
    positions: [],
    active_orders: [],
    conditional_orders: [],
    trades: [],
    equity_curve: [],
    last_events: ["Сессия SBER запущена"],
  };
}

const FINISH_REPORT: ReplayFinishReport = {
  session_id: "rpl-test-1",
  ticker: "SBER",
  timeframe: "1h",
  bars_replayed: 22,
  initial_capital_rub: "1000000.00",
  final_equity_rub: "1004200.00",
  gross_pnl_rub: "4500.00",
  fees_rub: "300.00",
  net_pnl_rub: "4200.00",
  max_dd_rub: "1200.00",
  max_dd_pct: "0.12",
  trades_count: 2,
  wins_count: 2,
  win_rate_pct: "100.00",
  avg_mae_r: "0.25",
  avg_mfe_r: "1.80",
  avg_realized_r: "1.20",
  trades: [],
  facts: {},
  coach_markdown: "### AI Post-Trade разбор\n\nОтличная дисциплина стопа.",
};

const WORKSPACES: UserWorkspace[] = [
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
    description: "QUIK",
    view_type: "quik_table",
    layout: {},
    is_default: true,
    sort_order: 1,
    created_at: "",
    updated_at: "",
  },
  {
    id: "ws_analytics",
    name: "Анализ и ML",
    description: "ML",
    view_type: "analytics",
    layout: {},
    is_default: true,
    sort_order: 2,
    created_at: "",
    updated_at: "",
  },
];

const PROFILES: ProfilePreset[] = [];

describe("Stage 15A: BarReplayBar", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("renders simulation badge, starts session, steps, orders, flattens, and shows finish report", async () => {
    const onSession = vi.fn();
    const onReport = vi.fn();
    const onClose = vi.fn();

    mockCreate.mockResolvedValueOnce(makeSession(20));
    const { rerender } = render(
      <BarReplayBar
        ticker="SBER"
        initialTimeframe="1h"
        session={null}
        report={null}
        onSessionChange={onSession}
        onReportChange={onReport}
        onClose={onClose}
      />,
    );

    expect(screen.getByTestId("replay-sim-badge")).toHaveTextContent("SIMULATION / BAR REPLAY");
    fireEvent.click(screen.getByTestId("replay-start-btn"));
    await waitFor(() => {
      expect(mockCreate).toHaveBeenCalledWith(
        expect.objectContaining({ ticker: "SBER", timeframe: "1h" }),
      );
    });
    expect(onSession).toHaveBeenCalled();

    const active = makeSession(20);
    mockStep.mockResolvedValueOnce(makeSession(21));
    mockOrder.mockResolvedValueOnce({
      order: {
        order_id: "o1",
        ticker: "SBER",
        side: "buy",
        lots: 2,
        quantity: 20,
        price: "281.50",
        commission_rub: "2.82",
        status: "FILLED",
        executed_at: "2026-06-01T10:00:00Z",
      },
      risk_verdict: "OK",
      risk_checks: [],
      session: makeSession(21),
    });
    mockFlatten.mockResolvedValueOnce(makeSession(21));
    mockFinish.mockResolvedValueOnce(FINISH_REPORT);

    rerender(
      <BarReplayBar
        ticker="SBER"
        initialTimeframe="1h"
        session={active}
        report={null}
        onSessionChange={onSession}
        onReportChange={onReport}
        onClose={onClose}
      />,
    );

    fireEvent.click(screen.getByTestId("replay-step-btn"));
    await waitFor(() => expect(mockStep).toHaveBeenCalledWith("rpl-test-1", 1));

    fireEvent.click(screen.getByTestId("replay-speed-5x"));
    fireEvent.change(screen.getByTestId("replay-lots-input"), { target: { value: "2" } });
    fireEvent.change(screen.getByTestId("replay-sl-input"), { target: { value: "276" } });
    fireEvent.change(screen.getByTestId("replay-tp-input"), { target: { value: "292" } });
    fireEvent.click(screen.getByTestId("replay-buy-btn"));
    await waitFor(() => {
      expect(mockOrder).toHaveBeenCalledWith(
        "rpl-test-1",
        expect.objectContaining({
          side: "buy",
          order_type: "MARKET",
          lots: 2,
          stop_loss: "276",
          take_profit: "292",
        }),
      );
    });

    fireEvent.click(screen.getByTestId("replay-flatten-btn"));
    await waitFor(() => expect(mockFlatten).toHaveBeenCalledWith("rpl-test-1"));

    fireEvent.click(screen.getByTestId("replay-finish-btn"));
    await waitFor(() => expect(mockFinish).toHaveBeenCalledWith("rpl-test-1"));
    expect(onReport).toHaveBeenCalledWith(FINISH_REPORT);

    rerender(
      <BarReplayBar
        ticker="SBER"
        initialTimeframe="1h"
        session={active}
        report={FINISH_REPORT}
        onSessionChange={onSession}
        onReportChange={onReport}
        onClose={onClose}
      />,
    );
    expect(screen.getByTestId("replay-finish-report")).toBeInTheDocument();
    expect(screen.getByTestId("replay-report-net")).toHaveTextContent("4");
    expect(screen.getByTestId("replay-report-dd")).toHaveTextContent("1");
  });
});

describe("Stage 15A: WorkspaceBar preset switcher", () => {
  it("switches pure_terminal / ai_pilot / full_algo presets and reflects module visibility", () => {
    const onApplyPreset = vi.fn();
    render(
      <WorkspaceBar
        workspaces={WORKSPACES}
        activeWorkspaceId="ws_trading"
        enabledModules={["intraday_micro", "conditional_orders", "execution_pro"]}
        activeProfileId={null}
        activePresetId="pure_terminal"
        profiles={PROFILES}
        onSelectWorkspace={vi.fn()}
        onCreateWorkspace={vi.fn()}
        onDeleteWorkspace={vi.fn()}
        onOpenProfilesModal={vi.fn()}
        onApplyPreset={onApplyPreset}
      />,
    );

    expect(screen.getByTestId("terminal-preset-switcher")).toBeInTheDocument();
    expect(screen.getByTestId("preset-btn-pure_terminal")).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByTestId("workspace-tab-ws_quik_table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("workspace-tab-ws_analytics")).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId("preset-btn-ai_pilot"));
    expect(onApplyPreset).toHaveBeenCalledWith("ai_pilot");

    fireEvent.click(screen.getByTestId("preset-btn-full_algo"));
    expect(onApplyPreset).toHaveBeenCalledWith("full_algo");
  });
});
