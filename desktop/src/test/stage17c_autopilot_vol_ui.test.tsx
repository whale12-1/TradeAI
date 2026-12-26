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
  active_bots_count: 0,
  sandbox_auto_bots_count: 0,
  pending_exit_retries: [],
  portfolio_risk: {
    vol_target_enabled: true,
    target_annual_vol_pct: "12.00",
    max_vol_scale: "2.50",
    max_portfolio_heat_pct: "8.00",
    current_vol_scale: "1.7000",
    current_heat_pct: "1.50",
    cash_overlay_enabled: false,
    cash_overlay_ticker: "LQDT",
    cash_overlay_target_pct: "80.00",
    cash_overlay_blocked_live: false,
    equity_rub: "1000000.00",
    idle_cash_rub: "950000.00",
    min_margin_buffer_rub: "200000.00",
    current_lqdt_rub: "0.00",
    target_lqdt_rub: "750000.00",
    rebalance_delta_rub: "750000.00",
    estimated_carry_annual_pct: "14.00",
  },
  bots: [],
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

describe("Stage 17C AutopilotView Portfolio Risk & Vol-Targeting bar", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.fetchAutopilotStatus.mockResolvedValue(mockStatus);
    apiMocks.updateAutopilotPortfolioRisk.mockImplementation(
      async (payload: Record<string, unknown>) => ({
        ...mockStatus,
        portfolio_risk: {
          ...mockStatus.portfolio_risk!,
          ...(payload.target_annual_vol_pct !== undefined
            ? { target_annual_vol_pct: String(payload.target_annual_vol_pct) }
            : {}),
          ...(payload.cash_overlay_enabled !== undefined
            ? { cash_overlay_enabled: Boolean(payload.cash_overlay_enabled) }
            : {}),
        },
      }),
    );
    apiMocks.deploySandboxEquitiesPreset.mockResolvedValue({
      preset: "sandbox-equities",
      created_count: 3,
      total_bots: 3,
      bots: [],
    });
    apiMocks.deploySandboxPairsPreset.mockResolvedValue({
      preset: "sandbox-pairs",
      created_count: 3,
      total_bots: 3,
      bots: [],
    });
  });

  it("renders Vol-Target bar, switches target 15%, toggles Cash-Overlay, and triggers presets", async () => {
    render(<AutopilotView brokerMode="tinvest_sandbox" killSwitchActive={false} />);

    await waitFor(() => {
      expect(screen.getByTestId("autopilot-portfolio-risk-bar")).toBeInTheDocument();
    });
    expect(screen.getByTestId("vol-target-scale-badge")).toHaveTextContent("1,70");

    fireEvent.click(screen.getByTestId("vol-target-btn-15"));
    await waitFor(() => {
      expect(apiMocks.updateAutopilotPortfolioRisk).toHaveBeenCalledWith({
        vol_target_enabled: true,
        target_annual_vol_pct: "15",
      });
    });

    await waitFor(() => {
      expect(screen.getByTestId("cash-overlay-toggle-btn")).not.toBeDisabled();
    });
    fireEvent.click(screen.getByTestId("cash-overlay-toggle-btn"));
    await waitFor(() => {
      expect(apiMocks.updateAutopilotPortfolioRisk).toHaveBeenCalledWith({
        cash_overlay_enabled: true,
      });
    });

    fireEvent.click(screen.getByTestId("autopilot-presets-dropdown-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("autopilot-deploy-equities-preset-btn")).not.toBeDisabled();
    });
    fireEvent.click(screen.getByTestId("autopilot-deploy-equities-preset-btn"));
    await waitFor(() => {
      expect(apiMocks.deploySandboxEquitiesPreset).toHaveBeenCalledTimes(1);
    });

    fireEvent.click(screen.getByTestId("autopilot-presets-dropdown-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("autopilot-deploy-pairs-preset-btn")).not.toBeDisabled();
    });
    fireEvent.click(screen.getByTestId("autopilot-deploy-pairs-preset-btn"));
    await waitFor(() => {
      expect(apiMocks.deploySandboxPairsPreset).toHaveBeenCalledTimes(1);
    });
  });

  it("disables Cash-Overlay toggle in tinvest_live", async () => {
    render(<AutopilotView brokerMode="tinvest_live" killSwitchActive={false} />);
    await waitFor(() => {
      expect(screen.getByTestId("cash-overlay-toggle-btn")).toBeDisabled();
    });
  });
});
