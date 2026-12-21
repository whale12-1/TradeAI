import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AutopilotView } from "../components/AutopilotView";
import type { AutopilotStatus } from "../types/api";

const mockStatus: AutopilotStatus = {
  autopilot_paused: false,
  running: true,
  broker_mode: "tinvest_sandbox",
  live_blocked: false,
  kill_switch_active: false,
  started_at: "2026-12-21T10:00:00Z",
  last_cycle_at: "2026-12-21T10:05:00Z",
  uptime_sec: 300,
  cycles_count: 10,
  active_bots_count: 2,
  sandbox_auto_bots_count: 0,
  pending_exit_retries: [],
  portfolio_risk: {
    vol_target_enabled: true,
    target_annual_vol_pct: "10.00",
    max_vol_scale: "2.50",
    max_portfolio_heat_pct: "8.00",
    current_vol_scale: "1.4000",
    current_heat_pct: "2.00",
    cash_overlay_enabled: false,
    cash_overlay_ticker: "LQDT",
    cash_overlay_target_pct: "80.00",
    cash_overlay_blocked_live: false,
    allocation_mode: "equal",
    allocation_weights: { comm_tsmom_cont_1d: "0.5000", core_donchian_1d: "0.5000" },
    allocation_multipliers: { comm_tsmom_cont_1d: "1.0000", core_donchian_1d: "1.0000" },
    equity_rub: "1000000.00",
    idle_cash_rub: "950000.00",
    min_margin_buffer_rub: "200000.00",
    current_lqdt_rub: "0.00",
    target_lqdt_rub: "750000.00",
    rebalance_delta_rub: "750000.00",
    estimated_carry_annual_pct: "14.00",
  },
  bots: [
    {
      bot_id: "comm_tsmom_cont_1d",
      strategy_id: "forts_tsmom_continuous",
      name_ru: "Товары TSMOM Continuous",
      mode: "SHADOW",
      timeframe: "1d",
      tickers: ["BR_CONT", "NG_CONT", "SV_CONT", "GD_CONT"],
      execution_mode: "market_open",
      risk_pct: "1.00",
      tp_atr_mult: "5.0",
      sl_atr_mult: "2.0",
      time_exit_bars: 25,
      session_filter: "all",
      ml_mode: "off",
      ml_min_prob: "0.50",
      is_autopilot: true,
      daily_pnl_rub: "0.00",
      daily_stop_limit_rub: "5000.00",
      broker_stop_order_id: null,
      open_position: null,
      allocation_weight: "0.4500",
      allocation_weight_pct: "45.00",
      risk_parity_multiplier: "1.3500",
      last_error: null,
      last_signal: null,
      updated_at: "2026-12-21T10:05:00Z",
    },
  ],
  recent_events: [],
};

const apiMocks = vi.hoisted(() => ({
  fetchAutopilotStatus: vi.fn(),
  fetchBasisRadar: vi.fn().mockResolvedValue({
    pairs: [],
    snapshots_count: 0,
    recent_snapshots: [],
    last_collected_at: null,
    note_ru: "",
  }),
  updateAutopilotPortfolioRisk: vi.fn(),
  deploySandboxEquitiesPreset: vi.fn(),
  deploySandboxPairsPreset: vi.fn(),
  deploySandboxCommoditiesPreset: vi.fn(),
  deploySandboxFortsPreset: vi.fn(),
  deploySandboxNeoIntradayPreset: vi.fn(),
  deploySandboxBondsPreset: vi.fn(),
  pauseAutopilot: vi.fn(),
  resumeAutopilot: vi.fn(),
  createAutopilotBot: vi.fn(),
  updateAutopilotBot: vi.fn(),
  deleteAutopilotBot: vi.fn(),
}));

vi.mock("../lib/api", () => apiMocks);

describe("Stage 17F AutopilotView Allocation Mode (Equal / Risk Parity) & Weight %", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.fetchAutopilotStatus.mockResolvedValue(mockStatus);
    apiMocks.updateAutopilotPortfolioRisk.mockResolvedValue({
      ...mockStatus,
      portfolio_risk: {
        ...mockStatus.portfolio_risk!,
        allocation_mode: "risk_parity",
      },
    });
  });

  it("switches allocation mode to risk_parity and renders bot weight %", async () => {
    const onEvent = vi.fn();
    render(
      <AutopilotView brokerMode="tinvest_sandbox" killSwitchActive={false} onEvent={onEvent} />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("allocation-mode-toggle")).toBeInTheDocument();
    });
    expect(screen.getByTestId("bot-weight-comm_tsmom_cont_1d")).toHaveTextContent("45,00%");
    expect(screen.getByTestId("bot-weight-comm_tsmom_cont_1d")).toHaveAttribute(
      "title",
      expect.stringContaining("1,35"),
    );

    fireEvent.click(screen.getByTestId("allocation-mode-btn-risk_parity"));
    await waitFor(() => {
      expect(apiMocks.updateAutopilotPortfolioRisk).toHaveBeenCalledWith({
        allocation_mode: "risk_parity",
      });
    });
    expect(onEvent).toHaveBeenCalledWith("info", expect.stringContaining("Risk Parity"));
  });
});
