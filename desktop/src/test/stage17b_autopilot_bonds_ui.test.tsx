import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AutopilotView } from "../components/AutopilotView";
import * as api from "../lib/api";
import type { AutopilotStatus } from "../types/api";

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
    deploySandboxBondsPreset: vi.fn(),
    deploySandboxFortsPreset: vi.fn(),
    deploySandboxNeoIntradayPreset: vi.fn(),
  };
});

const mockStatus: AutopilotStatus = {
  autopilot_paused: false,
  running: true,
  broker_mode: "tinvest_sandbox",
  live_blocked: false,
  kill_switch_active: false,
  started_at: "2026-12-21T10:00:00Z",
  last_cycle_at: "2026-12-21T10:05:00Z",
  uptime_sec: 300,
  cycles_count: 5,
  active_bots_count: 1,
  sandbox_auto_bots_count: 1,
  pending_exit_retries: [],
  last_reconcile_status: "OK",
  bots: [
    {
      bot_id: "forts_1d_vol_squeeze",
      strategy_id: "volatility_squeeze",
      name_ru: "FORTS 1D Volatility Squeeze",
      mode: "PAPER",
      timeframe: "1d",
      tickers: ["IMOEXF", "CNYRUBF"],
      execution_mode: "limit_pullback",
      risk_pct: "0.75",
      tp_atr_mult: "3.0",
      sl_atr_mult: "2.0",
      time_exit_bars: 16,
      session_filter: "all",
      ml_mode: "off",
      ml_min_prob: "0.50",
      is_autopilot: true,
      daily_pnl_rub: "1250.00",
      daily_stop_limit_rub: "5000.00",
      broker_stop_order_id: "stop_srv_1",
      server_stop_active: true,
      signals_total: 10,
      orders_filled: 8,
      fill_rate_pct: "80.00",
      avg_slippage_bps: "1.25",
      open_position: { ticker: "IMOEXF", stop_loss: "2810.50" },
      active_layers: ["Cluster", "BE", "PTP", "Trail", "Stag"],
      last_error: null,
      last_signal: null,
      updated_at: "2026-12-21T10:05:00Z",
    },
  ],
  recent_events: [],
};

describe("Stage 17B AutopilotView bonds preset & telemetry", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.fetchAutopilotStatus).mockResolvedValue(mockStatus);
    vi.mocked(api.deploySandboxBondsPreset).mockResolvedValue({
      preset: "sandbox-bonds",
      created_count: 1,
      total_bots: 1,
      bots: [],
    });
  });

  it("renders server stop price, Fill% / Slip telemetry, and deploys OFZ preset", async () => {
    render(<AutopilotView brokerMode="tinvest_sandbox" killSwitchActive={false} />);

    await waitFor(() => {
      expect(screen.getByTestId("bot-stop-status-forts_1d_vol_squeeze")).toBeInTheDocument();
    });

    expect(screen.getByTestId("bot-stop-status-forts_1d_vol_squeeze")).toHaveTextContent("Активен");
    expect(screen.getByTestId("bot-telemetry-forts_1d_vol_squeeze")).toHaveTextContent(
      "80.00% / 1.25 б.п.",
    );

    fireEvent.click(screen.getByTestId("autopilot-presets-dropdown-btn"));
    const bondsBtn = screen.getByTestId("autopilot-deploy-bonds-preset-btn");
    expect(bondsBtn).toHaveTextContent("ОФЗ (Ротация)");
    fireEvent.click(bondsBtn);

    await waitFor(() => {
      expect(api.deploySandboxBondsPreset).toHaveBeenCalledTimes(1);
    });
  });
});
