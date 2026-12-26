import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AutopilotView } from "../components/AutopilotView";
import * as api from "../lib/api";

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return {
    ...actual,
    fetchAutopilotStatus: vi.fn(),
  fetchBasisRadar: vi.fn().mockResolvedValue({
    pairs: [],
    snapshots_count: 0,
    recent_snapshots: [],
    last_collected_at: null,
    note_ru: "",
  }),
  };
});

describe("Stage 17A AutopilotView layers and stacked layout", () => {
  it("renders active layer badges and stacks event feed below the running bots table", async () => {
    vi.mocked(api.fetchAutopilotStatus).mockResolvedValueOnce({
      autopilot_paused: false,
      running: true,
      broker_mode: "tinvest_sandbox",
      live_blocked: false,
      kill_switch_active: false,
      started_at: "2026-12-21T08:00:00Z",
      last_cycle_at: "2026-12-21T08:15:00Z",
      uptime_sec: 900,
      cycles_count: 15,
      active_bots_count: 2,
      sandbox_auto_bots_count: 2,
      pending_exit_retries: [],
      bots: [
        {
          bot_id: "forts_1d_vol_squeeze",
          strategy_id: "volatility_squeeze",
          name_ru: "FORTS 1D Volatility Squeeze",
          mode: "PAPER",
          timeframe: "1d",
          tickers: ["IMOEXF", "USDRUBF", "GLDRUBF"],
          execution_mode: "limit_pullback",
          risk_pct: "0.75",
          tp_atr_mult: "3.0",
          sl_atr_mult: "2.0",
          time_exit_bars: 24,
          session_filter: "all",
          ml_mode: "off",
          ml_min_prob: "0.50",
          is_autopilot: true,
          daily_pnl_rub: "12345.67",
          daily_stop_limit_rub: "5000.00",
          broker_stop_order_id: "stp-123",
          open_position: null,
          active_layers: ["Cluster", "BE", "PTP", "Trail", "Stag"],
          last_error: null,
          last_signal: null,
          updated_at: "2026-12-21T08:15:00Z",
        },
        {
          bot_id: "neo_1h_intraday_momentum",
          strategy_id: "neo_intraday_momentum",
          name_ru: "Neo 1H Intraday Momentum",
          mode: "SHADOW",
          timeframe: "1h",
          tickers: ["TSLAPERPA", "NVDAPERPA"],
          execution_mode: "market_open",
          risk_pct: "0.50",
          tp_atr_mult: "2.5",
          sl_atr_mult: "1.5",
          time_exit_bars: 12,
          session_filter: "all",
          ml_mode: "off",
          ml_min_prob: "0.50",
          is_autopilot: true,
          daily_pnl_rub: "0.00",
          daily_stop_limit_rub: "5000.00",
          broker_stop_order_id: null,
          open_position: null,
          active_layers: ["Cluster", "BE", "Trail", "EOD"],
          last_error: null,
          last_signal: null,
          updated_at: "2026-12-21T08:15:00Z",
        },
      ],
      recent_events: [],
    });

    render(
      <AutopilotView brokerMode="tinvest_sandbox" killSwitchActive={false} />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("autopilot-bot-row-forts_1d_vol_squeeze")).toBeInTheDocument();
    });

    // Active layer badges are displayed
    const squeezeLayers = screen.getByTestId("bot-layers-forts_1d_vol_squeeze");
    expect(squeezeLayers).toHaveTextContent("Cluster");
    expect(squeezeLayers).toHaveTextContent("BE");
    expect(squeezeLayers).toHaveTextContent("PTP");
    expect(squeezeLayers).toHaveTextContent("Trail");

    const neoLayers = screen.getByTestId("bot-layers-neo_1h_intraday_momentum");
    expect(neoLayers).toHaveTextContent("EOD");

    // Both preset buttons live inside the consolidated Presets dropdown (Stage 30C).
    fireEvent.click(screen.getByTestId("autopilot-presets-dropdown-btn"));
    expect(screen.getByTestId("autopilot-deploy-preset-btn")).toBeInTheDocument();
    expect(screen.getByTestId("autopilot-deploy-neo-preset-btn")).toBeInTheDocument();

    // Event feed is mounted below the table in full-width stacked layout
    const feed = screen.getByTestId("autopilot-event-feed");
    expect(feed).toHaveClass("w-full");
    expect(feed).not.toHaveClass("lg:w-[340px]");
  });
});
