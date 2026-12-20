import { createRef } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { TopBar } from "../components/TopBar";
import { StatusBar } from "../components/StatusBar";
import { ConnectBrokerModal } from "../components/ConnectBrokerModal";
import { CopilotPanel } from "../components/CopilotPanel";
import type { BrokerConnectionInfo, HardwareTelemetry, PortfolioSummary } from "../types/api";

const SAMPLE_HARDWARE: HardwareTelemetry = {
  os_name: "Windows 11",
  cpu_model: "AMD Ryzen 7 8845H",
  physical_cores: 8,
  logical_cores: 16,
  ram_total_gb: 27.8,
  ram_used_gb: 14.2,
  ram_free_gb: 13.6,
  ram_percent: 51.1,
  gpus: [
    {
      name: "AMD Radeon 780M Graphics",
      vram_total_gb: 4.0,
      vram_free_gb: null,
      driver_version: "32.0",
      cuda_available: false,
      backend: "vulkan/igpu",
    },
  ],
  torch_version: "2.5.1+cpu",
  cuda_available: false,
  recommended_llm_slot: "1 слот: CPU/Vulkan GGUF 7B–8B Q4_K_M (32 ГБ DDR5)",
  max_active_llm_slots: 1,
  ml_device_policy: "cpu",
};

const SAMPLE_PORTFOLIO: PortfolioSummary = {
  broker_mode: "paper",
  account_id: "paper-1",
  account_name: "Paper RUB",
  cash_rub: "600000.00",
  positions_value_rub: "400000.00",
  total_equity_rub: "1000000.00",
  daily_pnl_rub: "15250.50",
  daily_pnl_pct: "1.55",
  unrealized_pnl_rub: "12000.00",
  commission_rate_pct: "0.05",
  trading_halted: false,
  positions: [],
  updated_at: "2026-12-19T12:00:00Z",
};

describe("TopBar & StatusBar", () => {
  it("invokes kill-switch callback and displays Russian-formatted equity", () => {
    const onToggleKillSwitch = vi.fn();
    const onOpenConnectModal = vi.fn();

    render(
      <>
        <TopBar
          portfolio={SAMPLE_PORTFOLIO}
          liveSummary={null}
          tradingHalted={false}
          killSwitchBusy={false}
          copilotOpen={true}
          onToggleKillSwitch={onToggleKillSwitch}
        />
        <StatusBar
          brokerMode="paper"
          wsConnected={true}
          hardware={SAMPLE_HARDWARE}
          onOpenConnectModal={onOpenConnectModal}
          onOpenModelHub={vi.fn()}
        />
      </>,
    );

    expect(screen.getByTestId("topbar-equity").textContent).toContain("000,00");
    expect(screen.getByTestId("topbar-daily-pnl").textContent).toContain("+15");
    expect(screen.getByTestId("topbar-daily-pnl").textContent).toContain("+1,55%");

    const killBtn = screen.getByTestId("kill-switch-btn");
    expect(killBtn).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(killBtn);
    expect(onToggleKillSwitch).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId("connect-broker-btn"));
    expect(onOpenConnectModal).toHaveBeenCalledTimes(1);
  });
});

describe("ConnectBrokerModal", () => {
  it("shows DPAPI notice and submits token returning masked info only", async () => {
    const maskedResponse: BrokerConnectionInfo = {
      mode: "tinvest_readonly",
      connected: true,
      account_id: "acc-1",
      account_name: "Брокерский счёт",
      token_masked: "t.ab…yz",
      is_sandbox: false,
      verified_at: "2026-12-19T12:00:00Z",
      message: "Только чтение активно",
    };
    const onConnect = vi.fn().mockResolvedValue(maskedResponse);
    const onSwitchMode = vi.fn().mockResolvedValue(undefined);
    const onClose = vi.fn();

    render(
      <ConnectBrokerModal
        open={true}
        brokerStatus={null}
        onClose={onClose}
        onConnect={onConnect}
        onSwitchMode={onSwitchMode}
      />,
    );

    expect(screen.getByText(/Windows Credential Manager \/ DPAPI/i)).toBeInTheDocument();

    const input = screen.getByTestId("tinvest-token-input");
    fireEvent.change(input, { target: { value: "t.secret_value_xyz" } });
    fireEvent.click(screen.getByTestId("broker-submit-btn"));

    await waitFor(() => {
      expect(onConnect).toHaveBeenCalledWith("t.secret_value_xyz", "tinvest_readonly");
    });

    const successBox = await screen.findByTestId("broker-connect-success");
    expect(successBox.textContent).toContain("t.ab…yz");
    expect(successBox.textContent).not.toContain("secret_value_xyz");
  });
});

describe("CopilotPanel", () => {
  it("toggles @-context chip in CopilotPanel and displays Model Hub telemetry in StatusBar", () => {
    const inputRef = createRef<HTMLTextAreaElement>();
    render(
      <>
        <CopilotPanel
          open={true}
          activeTicker="SBER"
          timeframe="1d"
          hardware={SAMPLE_HARDWARE}
          mlStatus={null}
          inputRef={inputRef}
          onClose={vi.fn()}
        />
        <StatusBar
          brokerMode="paper"
          wsConnected={true}
          hardware={SAMPLE_HARDWARE}
          onOpenModelHub={vi.fn()}
        />
      </>,
    );

    const tickerChip = screen.getByTestId("context-chip-ticker");
    expect(tickerChip).toHaveTextContent("@SBER");
    expect(tickerChip).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(tickerChip);
    expect(tickerChip).toHaveAttribute("aria-pressed", "false");

    const modelHub = screen.getByTestId("model-hub-card");
    expect(modelHub.textContent).toContain("Fallback");
    expect(modelHub.textContent).toContain("RAM");
    expect(modelHub.textContent).toContain("14,2");
  });
});
