import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AutopilotView } from "../components/AutopilotView";
import { PlaybooksManagerModal } from "../components/ai/PlaybooksManagerModal";
import type { AutopilotStatus } from "../types/api";

vi.mock("../lib/api", () => ({
  createAutopilotBot: vi.fn(),
  deleteAutopilotBot: vi.fn(),
  deploySandboxBondsPreset: vi.fn(),
  deploySandboxCommoditiesPreset: vi.fn(),
  deploySandboxEquitiesPreset: vi.fn(),
  deploySandboxFortsPreset: vi.fn(),
  deploySandboxGlobalMacroPreset: vi.fn(),
  deploySandboxNeoIntradayPreset: vi.fn(),
  deploySandboxPairsPreset: vi.fn(),
  deploySandboxPortableAlphaPreset: vi.fn(),
  deploySandboxStructuralAlphaPreset: vi.fn().mockResolvedValue({
    preset: "sandbox-structural-alpha",
    created_count: 1,
    total_bots: 1,
    bots: [],
  }),
  deploySandboxTacticalNearTermPreset: vi.fn(),
  fetchAutopilotStatus: vi.fn(),
  fetchBasisRadar: vi.fn().mockResolvedValue({
    pairs: [],
    snapshots_count: 0,
    recent_snapshots: [],
    last_collected_at: null,
    note_ru: "",
  }),
  pauseAutopilot: vi.fn(),
  resumeAutopilot: vi.fn(),
  updateAutopilotBot: vi.fn(),
  updateAutopilotPortfolioRisk: vi.fn(),
}));

vi.mock("../lib/optionsApi", () => ({
  fetchOptionsIvRadar: vi.fn().mockResolvedValue({ items: [], snapshots_count: 0 }),
}));

vi.mock("../lib/aiWorkspaceApi", () => ({
  fetchPlaybooks: vi.fn().mockResolvedValue([
    {
      slug: "альфа",
      title: "Структурная альфа и граница капитала",
      description: "Сравнение 4 структурных рукавов и Capital-Efficiency Frontier",
      prompt_template: "Покажи структурную альфу и границу капитала.",
      tools: ["bots_tournament", "daily_brief"],
      is_builtin: true,
      created_at: "2026-12-26T12:00:00Z",
      updated_at: "2026-12-26T12:00:00Z",
    },
  ]),
  upsertPlaybook: vi.fn(),
  deletePlaybook: vi.fn(),
}));

import { deploySandboxStructuralAlphaPreset, fetchAutopilotStatus } from "../lib/api";

function makeStatus(brokerMode: AutopilotStatus["broker_mode"]): AutopilotStatus {
  return {
    broker_mode: brokerMode,
    autopilot_paused: false,
    kill_switch_active: false,
    uptime_sec: 120,
    cycles_count: 4,
    active_bots_count: 0,
    last_cycle_at: "2026-12-26T12:00:00Z",
    bots: [],
    recent_events: [],
    pending_exit_retries: [],
    portfolio_risk: {
      vol_target_enabled: false,
      target_annual_vol_pct: "12.00",
      current_vol_scale: "1.00",
      current_heat_pct: "0.00",
      max_portfolio_heat_pct: "5.00",
      cash_overlay_enabled: true,
      cash_overlay_target_pct: "80.00",
      allocation_mode: "risk_parity",
    },
  } as unknown as AutopilotStatus;
}

describe("Stage 27 — Structural SHADOW preset UI & /альфа playbook", () => {
  it("deploys Structural SHADOW preset in paper mode", async () => {
    vi.mocked(fetchAutopilotStatus).mockResolvedValue(makeStatus("paper"));
    render(<AutopilotView brokerMode="paper" killSwitchActive={false} />);

    fireEvent.click(await screen.findByTestId("autopilot-presets-dropdown-btn"));
    const btn = await screen.findByTestId("autopilot-deploy-structural-btn");
    expect(btn).not.toBeDisabled();
    expect(btn.textContent).toContain("Структура (SHADOW)");

    fireEvent.click(btn);
    await waitFor(() => {
      expect(deploySandboxStructuralAlphaPreset).toHaveBeenCalledTimes(1);
    });
  });

  it("disables Structural SHADOW preset in tinvest_live and tinvest_readonly", async () => {
    vi.mocked(fetchAutopilotStatus).mockResolvedValue(makeStatus("tinvest_live"));
    const { rerender } = render(
      <AutopilotView brokerMode="tinvest_live" killSwitchActive={false} />,
    );
    fireEvent.click(await screen.findByTestId("autopilot-presets-dropdown-btn"));
    const liveBtn = await screen.findByTestId("autopilot-deploy-structural-btn");
    expect(liveBtn).toBeDisabled();

    vi.mocked(fetchAutopilotStatus).mockResolvedValue(makeStatus("tinvest_readonly"));
    rerender(<AutopilotView brokerMode="tinvest_readonly" killSwitchActive={false} />);
    const roBtn = await screen.findByTestId("autopilot-deploy-structural-btn");
    expect(roBtn).toBeDisabled();
  });

  it("shows built-in /альфа playbook in PlaybooksManagerModal", async () => {
    render(
      <PlaybooksManagerModal
        open={true}
        onClose={vi.fn()}
        onRunPlaybook={vi.fn()}
      />,
    );
    expect(await screen.findByText(/\/альфа/)).toBeInTheDocument();
    expect(screen.getByText(/Структурная альфа и граница капитала/)).toBeInTheDocument();
  });
});
