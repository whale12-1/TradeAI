import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AutopilotView } from "../components/AutopilotView";
import { OptionsView } from "../components/options/OptionsView";
import { StatusBar } from "../components/StatusBar";
import type { OptionChainResponse } from "../types/options";

const mockApi = vi.hoisted(() => ({
  fetchOptionChain: vi.fn(),
  fetchOptionPreset: vi.fn(),
  analyzeOptionStrategyApi: vi.fn(),
  previewOptionStrategyRiskApi: vi.fn(),
  fetchAutopilotStatus: vi.fn(),
  fetchBasisRadar: vi.fn(),
  fetchOptionsIvRadar: vi.fn(),
}));

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return {
    ...actual,
    ...mockApi,
  };
});

function makeChain(underlying: string, price: string): OptionChainResponse {
  return {
    underlying,
    label_ru: underlying,
    underlying_asset: `${underlying}H7`,
    model: "BLACK_76",
    board: "ROPD",
    source: "moex_iss_ropd",
    source_status: "live",
    error_ru: null,
    expiry_date: "2027-01-21",
    expirations: ["2027-01-21"],
    dte_days: 30,
    underlying_price: price,
    central_strike: price,
    point_value: "1",
    atm_iv_pct: "25.00",
    skew_25d_pct: "2.00",
    put_call_oi_ratio: "1.10",
    rows: [],
    smile: [],
    updated_at: "2026-12-21T12:00:00Z",
  };
}

describe("Stage 19A memory hygiene, AbortController & StatusBar RSS", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockApi.fetchBasisRadar.mockResolvedValue({
      pairs: [],
      snapshots_count: 0,
      recent_snapshots: [],
      last_collected_at: null,
      note_ru: "",
    });
    mockApi.fetchOptionsIvRadar.mockResolvedValue({
      underlyings: [],
      snapshots_count: 0,
      recent_snapshots: [],
      last_collected_at: null,
      note_ru: "",
    });
    mockApi.fetchAutopilotStatus.mockResolvedValue({
      running: true,
      autopilot_paused: false,
      uptime_sec: 60,
      cycles_count: 1,
      last_cycle_at: null,
      broker_mode: "paper",
      kill_switch_active: false,
      active_bots_count: 0,
      total_bots_count: 0,
      last_reconcile_status: "OK",
      bots: [],
      recent_signals: [],
    });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("aborts stale OptionsView requests when switching underlying rapidly", async () => {
    let resolveSi!: (val: OptionChainResponse) => void;
    let siSignal: AbortSignal | undefined;

    mockApi.fetchOptionChain.mockImplementation(
      (u: string, _exp?: string | null, signal?: AbortSignal) => {
        if (u === "Si") {
          siSignal = signal;
          return new Promise<OptionChainResponse>((resolve) => {
            resolveSi = resolve;
          });
        }
        return Promise.resolve(makeChain(u, "99999.0000"));
      },
    );

    render(<OptionsView />);
    await waitFor(() => expect(mockApi.fetchOptionChain).toHaveBeenCalledTimes(1));

    // Rapidly switch from Si to RI before Si resolves
    fireEvent.click(screen.getByTestId("underlying-tab-RI"));

    await waitFor(() => {
      expect(screen.getByText("99 999,00")).toBeInTheDocument();
    });
    expect(siSignal?.aborted).toBe(true);

    // Resolving the stale Si response must NOT overwrite RI
    await act(async () => {
      resolveSi(makeChain("Si", "11111.0000"));
      await Promise.resolve();
    });
    expect(screen.getByText("99 999,00")).toBeInTheDocument();
    expect(screen.queryByText("11 111,00")).not.toBeInTheDocument();
  });

  it("cleans up AutopilotView polling interval and aborts in-flight fetch on unmount", async () => {
    const clearIntervalSpy = vi.spyOn(window, "clearInterval");
    let capturedSignal: AbortSignal | undefined;
    mockApi.fetchAutopilotStatus.mockImplementation((signal?: AbortSignal) => {
      capturedSignal = signal;
      return new Promise(() => undefined);
    });

    const { unmount } = render(
      <AutopilotView brokerMode="paper" killSwitchActive={false} />,
    );
    await waitFor(() => expect(mockApi.fetchAutopilotStatus).toHaveBeenCalledTimes(1));
    expect(capturedSignal?.aborted).toBe(false);

    unmount();
    expect(clearIntervalSpy).toHaveBeenCalled();
    expect(capturedSignal?.aborted).toBe(true);
    clearIntervalSpy.mockRestore();
  });

  it("renders TradeCursor process RSS in StatusBar with system RAM tooltip", () => {
    render(
      <StatusBar
        brokerMode="paper"
        wsConnected={true}
        hardware={{
          os_name: "Windows 11",
          cpu_model: "Ryzen 7",
          physical_cores: 8,
          logical_cores: 16,
          ram_total_gb: 27.8,
          ram_used_gb: 14.2,
          ram_free_gb: 13.6,
          ram_percent: 51.1,
          process_rss_mb: 245.4,
          gpus: [],
          torch_version: null,
          cuda_available: false,
          recommended_llm_slot: "CPU",
          max_active_llm_slots: 1,
          ml_device_policy: "cpu",
        }}
      />,
    );
    const ramEl = screen.getByTestId("statusbar-ram-indicator");
    expect(ramEl).toHaveTextContent("245 МБ");
    expect(ramEl.getAttribute("title")).toContain("Процесс: 245 МБ");
    expect(ramEl.getAttribute("title")).toContain("Система:");
  });
});
