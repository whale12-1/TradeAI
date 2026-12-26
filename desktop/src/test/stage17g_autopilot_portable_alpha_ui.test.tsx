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
  active_bots_count: 4,
  sandbox_auto_bots_count: 2,
  pending_exit_retries: [],
  portfolio_risk: {
    vol_target_enabled: true,
    target_annual_vol_pct: "12.00",
    max_vol_scale: "3.00",
    max_portfolio_heat_pct: "8.00",
    current_vol_scale: "1.2000",
    current_heat_pct: "2.00",
    cash_overlay_enabled: true,
    cash_overlay_ticker: "LQDT",
    cash_overlay_target_pct: "80.00",
    cash_overlay_blocked_live: false,
    allocation_mode: "risk_parity",
    allocation_weights: { pa_core_vol_squeeze_1d: "0.3200" },
    allocation_multipliers: { pa_core_vol_squeeze_1d: "1.2800" },
    equity_rub: "1000000.00",
    idle_cash_rub: "950000.00",
    min_margin_buffer_rub: "200000.00",
    current_lqdt_rub: "750000.00",
    target_lqdt_rub: "750000.00",
    rebalance_delta_rub: "0.00",
    estimated_carry_annual_pct: "14.00",
  },
  forward_test: {
    frozen_at: "2026-12-21T10:00:00Z",
    active_trading_days: 5,
    target_days: 20,
    signals_total: 12,
    orders_filled: 9,
    e2c_filtered_count: 3,
    fill_rate_pct: "75.00",
    avg_slippage_bps: "1.80",
    ready_for_review: false,
  },
  bots: [
    {
      bot_id: "pa_core_vol_squeeze_1d",
      strategy_id: "volatility_squeeze",
      name_ru: "PA Core Vol-Squeeze+SE (E2C≥4)",
      mode: "PAPER",
      timeframe: "1d",
      tickers: ["IMOEXF", "CNYRUBF"],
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
      min_atr_to_cost_ratio: "4.00",
      active_layers: ["Cluster", "BE", "PTP", "Trail", "Stag", "E2C ≥ 4"],
      allocation_weight: "0.3200",
      allocation_weight_pct: "32.00",
      risk_parity_multiplier: "1.2800",
      last_error: null,
      last_signal: null,
      updated_at: "2026-12-21T10:05:00Z",
    },
  ],
  recent_events: [
    {
      id: "ev_e2c_1",
      dedup_key: "pa_core_vol_squeeze_1d:IMOEXF:1d:2026-12-21T10:00:00Z",
      bot_id: "pa_core_vol_squeeze_1d",
      strategy_id: "volatility_squeeze",
      ticker: "IMOEXF",
      timeframe: "1d",
      bar_ts: "2026-12-21T10:00:00Z",
      direction: "LONG",
      entry_price: "2700.00",
      stop_loss: "2680.00",
      take_profit: "2750.00",
      atr: "10.00",
      mode: "PAPER",
      reason: "squeeze_breakout",
      ml_score: null,
      regime_id: null,
      regime_label_ru: null,
      execution_status: "E2C_FILTERED",
      order_diff_id: null,
      created_at: "2026-12-21T10:05:00Z",
    },
  ],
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
  deploySandboxPortableAlphaPreset: vi.fn(),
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

describe("Stage 17G AutopilotView Portable Alpha Preset, E2C Badge & E2C_FILTERED", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.fetchAutopilotStatus.mockResolvedValue(mockStatus);
    apiMocks.deploySandboxPortableAlphaPreset.mockResolvedValue({
      preset: "sandbox-portable-alpha",
      created_count: 4,
      total_bots: 4,
      allocation_mode: "risk_parity",
      target_annual_vol_pct: "12.00",
      max_vol_scale: "3.00",
      bots: mockStatus.bots,
    });
  });

  it("renders Portable Alpha button, E2C layer badge, E2C_FILTERED event and forward-test badge", async () => {
    const onEvent = vi.fn();
    render(
      <AutopilotView brokerMode="tinvest_sandbox" killSwitchActive={false} onEvent={onEvent} />,
    );

    fireEvent.click(await screen.findByTestId("autopilot-presets-dropdown-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("autopilot-deploy-portable-alpha-btn")).toBeInTheDocument();
    });

    expect(screen.getByTestId("bot-layers-pa_core_vol_squeeze_1d")).toHaveTextContent("E2C ≥ 4");
    expect(screen.getByTestId("event-status-ev_e2c_1")).toHaveTextContent("E2C_FILTERED");
    expect(screen.getByTestId("event-status-ev_e2c_1").className).toContain("text-[#F59E0B]");
    expect(screen.getByTestId("autopilot-forward-test-badge")).toHaveTextContent(
      "Форвард-тест: 5/20 дн.",
    );
    expect(screen.getByTestId("autopilot-forward-test-badge")).toHaveTextContent("E2C: 3");

    fireEvent.click(screen.getByTestId("autopilot-deploy-portable-alpha-btn"));
    await waitFor(() => {
      expect(apiMocks.deploySandboxPortableAlphaPreset).toHaveBeenCalledTimes(1);
    });
    expect(onEvent).toHaveBeenCalledWith("ok", expect.stringContaining("Portable Alpha"));
  });

  it("disables Portable Alpha button in tinvest_live mode", async () => {
    render(<AutopilotView brokerMode="tinvest_live" killSwitchActive={false} />);

    fireEvent.click(await screen.findByTestId("autopilot-presets-dropdown-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("autopilot-deploy-portable-alpha-btn")).toBeDisabled();
    });
  });
});
