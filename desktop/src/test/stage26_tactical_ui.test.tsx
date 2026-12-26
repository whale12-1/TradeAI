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
  deploySandboxStructuralAlphaPreset: vi.fn(),
  deploySandboxTacticalNearTermPreset: vi.fn().mockResolvedValue({
    preset: "sandbox-tactical-near-term",
    created_count: 3,
    total_bots: 3,
    bots: [],
  }),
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
      slug: "тактика",
      title: "Тактика (1–3 мес · Анти-слив)",
      description: "Ближайший режим MOEX/FORTS, дисциплина E2C и тактические SHADOW-боты",
      prompt_template: "Покажи тактический режим рынка на ближайшие 1–3 месяца.",
      tools: ["bots_tournament", "daily_brief"],
      is_builtin: true,
      created_at: "2026-12-26T10:00:00Z",
      updated_at: "2026-12-26T10:00:00Z",
    },
  ]),
  upsertPlaybook: vi.fn(),
  deletePlaybook: vi.fn(),
}));

import { deploySandboxTacticalNearTermPreset, fetchAutopilotStatus } from "../lib/api";

function makeStatus(brokerMode: AutopilotStatus["broker_mode"]): AutopilotStatus {
  return {
    broker_mode: brokerMode,
    autopilot_paused: false,
    kill_switch_active: false,
    uptime_sec: 120,
    cycles_count: 4,
    active_bots_count: 0,
    last_cycle_at: "2026-12-26T10:00:00Z",
    bots: [],
    recent_events: [],
    pending_exit_retries: [],
    portfolio_risk: {
      vol_target_enabled: false,
      target_annual_vol_pct: "6.00",
      current_vol_scale: "1.00",
      current_heat_pct: "0.00",
      max_portfolio_heat_pct: "3.50",
      cash_overlay_enabled: true,
      cash_overlay_target_pct: "80.00",
      allocation_mode: "risk_parity",
    },
  } as unknown as AutopilotStatus;
}

describe("Stage 26 — Tactical SHADOW preset UI & /тактика playbook", () => {
  it("deploys Tactical SHADOW preset in paper mode and shows badge", async () => {
    vi.mocked(fetchAutopilotStatus).mockResolvedValue(makeStatus("paper"));
    render(<AutopilotView brokerMode="paper" killSwitchActive={false} />);

    fireEvent.click(await screen.findByTestId("autopilot-presets-dropdown-btn"));
    const btn = await screen.findByTestId("autopilot-deploy-tactical-btn");
    expect(screen.getByTestId("tactical-shadow-badge").textContent).toContain("SHADOW · Анти-слив");
    expect(btn).not.toBeDisabled();

    fireEvent.click(btn);
    await waitFor(() => {
      expect(deploySandboxTacticalNearTermPreset).toHaveBeenCalledTimes(1);
    });
  });

  it("disables Tactical SHADOW preset in tinvest_live and tinvest_readonly", async () => {
    vi.mocked(fetchAutopilotStatus).mockResolvedValue(makeStatus("tinvest_live"));
    const { rerender } = render(<AutopilotView brokerMode="tinvest_live" killSwitchActive={false} />);
    fireEvent.click(await screen.findByTestId("autopilot-presets-dropdown-btn"));
    const liveBtn = await screen.findByTestId("autopilot-deploy-tactical-btn");
    expect(liveBtn).toBeDisabled();

    vi.mocked(fetchAutopilotStatus).mockResolvedValue(makeStatus("tinvest_readonly"));
    rerender(<AutopilotView brokerMode="tinvest_readonly" killSwitchActive={false} />);
    const roBtn = await screen.findByTestId("autopilot-deploy-tactical-btn");
    expect(roBtn).toBeDisabled();
  });

  it("shows built-in /тактика playbook in PlaybooksManagerModal", async () => {
    render(
      <PlaybooksManagerModal
        open={true}
        onClose={vi.fn()}
        onRunPlaybook={vi.fn()}
      />,
    );
    expect(await screen.findByText(/\/тактика/)).toBeInTheDocument();
    expect(screen.getByText(/Тактика \(1–3 мес · Анти-слив\)/)).toBeInTheDocument();
  });
});
