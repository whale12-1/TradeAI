import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AutopilotView } from "../components/AutopilotView";
import type { AutopilotBasisRadarResponse, AutopilotStatus } from "../types/api";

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
  active_bots_count: 1,
  sandbox_auto_bots_count: 0,
  pending_exit_retries: [],
  bots: [
    {
      bot_id: "comm_donchian_1d",
      strategy_id: "donchian_breakout",
      name_ru: "Товары Donchian+Cluster (SHADOW, WATCH)",
      mode: "SHADOW",
      timeframe: "1d",
      tickers: ["BR_CONT", "NG_CONT", "SV_CONT", "GD_CONT"],
      active_contracts: {
        BR_CONT: "BRF7",
        NG_CONT: "NGF7",
        SV_CONT: "SVH7",
        GD_CONT: "GDH7",
      },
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
      last_error: null,
      last_signal: null,
      updated_at: "2026-12-21T10:05:00Z",
    },
  ],
  recent_events: [],
};

const mockBasisRadar: AutopilotBasisRadarResponse = {
  pairs: [],
  snapshots_count: 0,
  recent_snapshots: [],
  last_collected_at: null,
  note_ru: "Ожидание котировок",
};

const apiMocks = vi.hoisted(() => ({
  fetchAutopilotStatus: vi.fn(),
  fetchBasisRadar: vi.fn(),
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

describe("Stage 17E AutopilotView commodities preset & active contracts", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.fetchAutopilotStatus.mockResolvedValue(mockStatus);
    apiMocks.fetchBasisRadar.mockResolvedValue(mockBasisRadar);
    apiMocks.deploySandboxCommoditiesPreset.mockResolvedValue({
      preset: "sandbox-commodities",
      created_count: 3,
      total_bots: 3,
      bots: mockStatus.bots,
    });
  });

  it("renders resolved front-month contracts and triggers sandbox-commodities preset", async () => {
    const onEvent = vi.fn();
    render(
      <AutopilotView brokerMode="tinvest_sandbox" killSwitchActive={false} onEvent={onEvent} />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("bot-active-contracts-comm_donchian_1d")).toHaveTextContent(
        "BRF7 · NGF7 · SVH7 · GDH7",
      );
    });
    expect(screen.getByTestId("bot-active-contracts-comm_donchian_1d")).toHaveAttribute(
      "title",
      "BR_CONT → BRF7, NG_CONT → NGF7, SV_CONT → SVH7, GD_CONT → GDH7",
    );

    fireEvent.click(screen.getByTestId("autopilot-presets-dropdown-btn"));
    const btn = screen.getByTestId("autopilot-deploy-commodities-preset-btn");
    expect(btn).toHaveTextContent("Товары (BR/NG/SV/GD)");
    fireEvent.click(btn);

    await waitFor(() => {
      expect(apiMocks.deploySandboxCommoditiesPreset).toHaveBeenCalledTimes(1);
    });
    expect(onEvent).toHaveBeenCalledWith(
      "ok",
      expect.stringContaining("Товары FORTS развёрнут в SHADOW"),
    );
  });
});
