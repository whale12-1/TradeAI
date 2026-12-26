import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { AutopilotView } from "../components/AutopilotView";
import { StatusBar } from "../components/StatusBar";
import type { AutopilotStatus } from "../types/api";

const mockStatus: AutopilotStatus = {
  autopilot_paused: false,
  running: true,
  broker_mode: "tinvest_sandbox",
  live_blocked: false,
  kill_switch_active: false,
  started_at: "2026-12-21T07:00:00Z",
  last_cycle_at: "2026-12-21T07:10:00Z",
  uptime_sec: 600,
  cycles_count: 12,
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
      tickers: ["IMOEXF", "CNYRUBF"],
      execution_mode: "limit_pullback",
      risk_pct: "0.75",
      tp_atr_mult: "4.0",
      sl_atr_mult: "2.0",
      time_exit_bars: 18,
      session_filter: "all",
      ml_mode: "off",
      ml_min_prob: "0.50",
      is_autopilot: true,
      daily_pnl_rub: "12500.00",
      daily_stop_limit_rub: "5000.00",
      broker_stop_order_id: "stop-1",
      open_position: null,
      last_error: null,
      last_signal: null,
      updated_at: "2026-12-21T07:10:00Z",
    },
  ],
  recent_events: [],
};

vi.mock("../lib/api", () => ({
  fetchAutopilotStatus: vi.fn(async () => mockStatus),
  fetchBasisRadar: vi.fn(async () => ({
    pairs: [],
    snapshots_count: 0,
    recent_snapshots: [],
    last_collected_at: null,
    note_ru: "",
  })),
  pauseAutopilot: vi.fn(async () => ({ ...mockStatus, autopilot_paused: true })),
  resumeAutopilot: vi.fn(async () => ({ ...mockStatus, autopilot_paused: false })),
  deploySandboxFortsPreset: vi.fn(async () => ({
    preset: "sandbox-forts-1d",
    created_count: 3,
    total_bots: 3,
    bots: mockStatus.bots,
  })),
  createAutopilotBot: vi.fn(async () => mockStatus.bots[0]),
  updateAutopilotBot: vi.fn(async () => mockStatus.bots[0]),
  deleteAutopilotBot: vi.fn(async () => ({ deleted: true, bot_id: "forts_1d_vol_squeeze" })),
}));

import {
  createAutopilotBot,
  deploySandboxFortsPreset,
  pauseAutopilot,
} from "../lib/api";

describe("Stage 16C Autopilot UI", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("renders fleet header, running bot with BROKER_SERVER stop, and pauses/deploys preset", async () => {
    render(<AutopilotView brokerMode="tinvest_sandbox" killSwitchActive={false} />);

    await waitFor(() => {
      expect(screen.getByText("FORTS 1D Volatility Squeeze")).toBeInTheDocument();
    });
    expect(screen.getByText("BROKER_SERVER")).toBeInTheDocument();
    expect(screen.getByText("SANDBOX AUTO")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("autopilot-toggle-btn"));
    await waitFor(() => {
      expect(pauseAutopilot).toHaveBeenCalledTimes(1);
    });

    fireEvent.click(screen.getByTestId("autopilot-presets-dropdown-btn"));
    fireEvent.click(screen.getByTestId("autopilot-deploy-preset-btn"));
    await waitFor(() => {
      expect(deploySandboxFortsPreset).toHaveBeenCalledTimes(1);
    });
  });

  it("opens hot-add bot modal and submits new bot", async () => {
    render(<AutopilotView brokerMode="tinvest_sandbox" killSwitchActive={false} />);
    await waitFor(() => {
      expect(screen.getByTestId("autopilot-add-bot-btn")).toBeInTheDocument();
    });
    fireEvent.click(screen.getByTestId("autopilot-add-bot-btn"));
    expect(screen.getByTestId("autopilot-add-modal")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("autopilot-submit-bot-btn"));
    await waitFor(() => {
      expect(createAutopilotBot).toHaveBeenCalledTimes(1);
    });
  });

  it("shows clickable Autopilot indicator in StatusBar", () => {
    const onOpenAutopilot = vi.fn();
    render(
      <StatusBar
        brokerMode="tinvest_sandbox"
        wsConnected={true}
        autopilotActiveCount={2}
        autopilotPaused={false}
        onOpenAutopilot={onOpenAutopilot}
      />,
    );
    const btn = screen.getByTestId("statusbar-autopilot-btn");
    expect(btn).toHaveTextContent("Автопилот: 2 акт.");
    fireEvent.click(btn);
    expect(onOpenAutopilot).toHaveBeenCalledTimes(1);
  });

  it("shows green SANDBOX dot when connected and amber/red when disconnected or errored", () => {
    const { rerender } = render(
      <StatusBar
        brokerMode="tinvest_sandbox"
        wsConnected={true}
        brokerConnected={true}
        brokerAccountId="sbx-123"
        brokerError={null}
      />,
    );
    expect(screen.getByTestId("broker-mode-badge").className).toContain("bg-[#22C55E]");

    rerender(
      <StatusBar
        brokerMode="tinvest_sandbox"
        wsConnected={true}
        brokerConnected={false}
        brokerError={null}
      />,
    );
    expect(screen.getByTestId("broker-mode-badge").className).toContain("bg-[#F59E0B]");

    rerender(
      <StatusBar
        brokerMode="tinvest_sandbox"
        wsConnected={true}
        brokerConnected={true}
        brokerError="503 unavailable"
      />,
    );
    expect(screen.getByTestId("broker-mode-badge").className).toContain("bg-[#EF4444]");
  });
});
