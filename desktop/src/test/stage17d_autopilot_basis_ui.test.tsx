import { render, screen, waitFor } from "@testing-library/react";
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
  active_bots_count: 0,
  sandbox_auto_bots_count: 0,
  pending_exit_retries: [],
  bots: [],
  recent_events: [],
};

const mockBasisRadar: AutopilotBasisRadarResponse = {
  pairs: [
    {
      perp_ticker: "SBERF",
      spot_ticker: "SBER",
      latest_live: {
        ts_utc: "2026-12-21T10:00:00Z",
        perp_ticker: "SBERF",
        spot_ticker: "SBER",
        perp_price: "273.50",
        spot_price: "270.00",
        basis_pct: "1.2963",
        annualized_basis_pct: "15.77",
        spread_bps: "3.65",
      },
      historical_1d: {
        bars_count: 675,
        last_date: "2026-12-20",
        last_basis_pct: "1.1000",
        avg_30d_basis_pct: "0.9500",
        min_basis_pct: "-0.5000",
        max_basis_pct: "2.1000",
      },
    },
    {
      perp_ticker: "GAZPF",
      spot_ticker: "GAZP",
      latest_live: null,
      historical_1d: {
        bars_count: 677,
        last_date: "2026-12-20",
        last_basis_pct: "-0.2500",
        avg_30d_basis_pct: "0.1000",
        min_basis_pct: "-1.2000",
        max_basis_pct: "1.5000",
      },
    },
  ],
  snapshots_count: 1,
  recent_snapshots: [],
  last_collected_at: "2026-12-21T10:00:00Z",
  note_ru: "Фактический базис",
};

const apiMocks = vi.hoisted(() => ({
  fetchAutopilotStatus: vi.fn(),
  fetchBasisRadar: vi.fn(),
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

describe("Stage 17D AutopilotView Basis Radar strip", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.fetchAutopilotStatus.mockResolvedValue(mockStatus);
    apiMocks.fetchBasisRadar.mockResolvedValue(mockBasisRadar);
  });

  it("renders live and historical basis percentages in Basis Radar", async () => {
    render(<AutopilotView brokerMode="tinvest_sandbox" killSwitchActive={false} />);

    await waitFor(() => {
      expect(screen.getByTestId("autopilot-basis-radar")).toBeInTheDocument();
      expect(screen.getByTestId("basis-pair-SBERF")).toHaveTextContent("SBERF/SBER:");
      expect(screen.getByTestId("basis-pair-SBERF")).toHaveTextContent("+");
      expect(screen.getByTestId("basis-pair-GAZPF")).toHaveTextContent("GAZPF/GAZP:");
    });
    expect(screen.getByTestId("autopilot-basis-radar")).toHaveTextContent("Снимков: 1");
  });
});
