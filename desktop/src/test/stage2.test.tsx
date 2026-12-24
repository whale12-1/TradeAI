import { createRef } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { OrderDiffCard } from "../components/OrderDiffCard";
import { CopilotPanel } from "../components/CopilotPanel";
import { ModelHubModal } from "../components/ModelHubModal";
import type {
  HardwareTelemetry,
  ModelCatalogItem,
  ModelHubStatus,
  OrderDiffView,
  Quote,
} from "../types/api";

const SAMPLE_HW: HardwareTelemetry = {
  os_name: "Windows 11",
  cpu_model: "AMD Ryzen 7 8845H",
  physical_cores: 8,
  logical_cores: 16,
  ram_total_gb: 27.8,
  ram_used_gb: 13.5,
  ram_free_gb: 14.3,
  ram_percent: 48.6,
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
  recommended_llm_slot: "1 слот: Vulkan",
  max_active_llm_slots: 1,
  ml_device_policy: "cpu",
};

const SAMPLE_STATUS: ModelHubStatus = {
  active_mode: "fallback",
  active_model_id: null,
  active_model_name: null,
  server_running: false,
  server_pid: null,
  server_url: null,
  server_port: null,
  llama_server_path: null,
  llama_server_found: false,
  ollama_url: "http://127.0.0.1:11434",
  ollama_running: false,
  ollama_models: [],
  ollama_model: null,
  cloud_base_url: "https://api.openai.com/v1",
  cloud_model: "gpt-4o-mini",
  cloud_key_configured: true,
  cloud_key_masked: "sk-1…890",
  battery_saver_enabled: false,
  ctx_size: 8192,
  n_gpu_layers: 24,
  max_active_slots: 1,
  hardware: SAMPLE_HW,
  registered_models: [],
  download_jobs: [],
};

const SAMPLE_CATALOG: ModelCatalogItem[] = [
  {
    id: "qwen3-8b-q4km",
    name: "Qwen 3 8B Instruct (Q4_K_M)",
    params_b: "8",
    quantization: "Q4_K_M",
    size_gb: "5.0",
    context_length: 8192,
    supports_vision: false,
    download_url: "https://example.com/qwen3-8b.gguf",
    sha256: null,
    compatibility: "optimal",
    compatibility_label: "Оптимально (Vulkan/DDR5)",
    estimated_ram_gb: "7.5",
    recommended_gpu_layers: 28,
    note: "Комфортно на 32 ГБ DDR5",
    installed: false,
    installed_model_id: null,
  },
];

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return {
    ...actual,
    fetchModelHubStatus: vi.fn(() => Promise.resolve(SAMPLE_STATUS)),
    fetchModelCatalog: vi.fn(() => Promise.resolve(SAMPLE_CATALOG)),
    pickLocalModelFile: vi.fn(() => Promise.resolve(null)),
  };
});

function makeDiff(overrides?: Partial<OrderDiffView>): OrderDiffView {
  return {
    id: "diff-1",
    broker_mode: "paper",
    source: "copilot",
    status: "DRAFT",
    verdict: "OK",
    ticker: "SBER",
    ticker_name: "Сбербанк",
    sector: "Финансы",
    side: "buy",
    lots: 5,
    quantity: 50,
    lot_size: 10,
    entry_price: "285.00",
    stop_loss: "275.00",
    take_profit: "310.00",
    stop_distance_pct: "-3.51",
    take_distance_pct: "8.77",
    notional_rub: "14250.00",
    commission_rub: "7.13",
    total_cash_impact_rub: "-14257.13",
    risk_rub: "500.00",
    risk_pct: "0.05",
    potential_profit_rub: "1250.00",
    risk_reward_ratio: "2.50",
    before: {
      cash_rub: "450000.00",
      position_lots: 10,
      position_qty: 100,
      position_value_rub: "28500.00",
      ticker_weight_pct: "2.85",
      sector_weight_pct: "10.00",
    },
    after: {
      cash_rub: "435742.87",
      position_lots: 15,
      position_qty: 150,
      position_value_rub: "42750.00",
      ticker_weight_pct: "4.28",
      sector_weight_pct: "11.43",
    },
    checks: [{ code: "KILL_SWITCH", severity: "OK", message: "Kill Switch выключен." }],
    execution: null,
    reason: "Тестовый черновик",
    created_at: "2026-12-19T12:00:00Z",
    updated_at: "2026-12-19T12:00:00Z",
    executed_at: null,
    time_in_force: "DAY",
    ...overrides,
  };
}

describe("OrderDiffCard", () => {
  it("enables Approve when OK and disables when BLOCK or Kill Switch active", () => {
    const onApprove = vi.fn();
    const { rerender } = render(
      <OrderDiffCard diff={makeDiff()} tradingHalted={false} onApprove={onApprove} />,
    );
    const approveBtn = screen.getByTestId("diff-approve-btn");
    expect(approveBtn).not.toBeDisabled();
    fireEvent.click(approveBtn);
    expect(onApprove).toHaveBeenCalledWith("diff-1");

    rerender(<OrderDiffCard diff={makeDiff({ verdict: "BLOCK" })} tradingHalted={false} />);
    expect(screen.getByTestId("diff-approve-btn")).toBeDisabled();

    rerender(<OrderDiffCard diff={makeDiff({ verdict: "OK" })} tradingHalted={true} />);
    expect(screen.getByTestId("diff-approve-btn")).toBeDisabled();
  });

  it("renders signed negative stop_distance_pct for long stop-loss below entry", () => {
    render(
      <OrderDiffCard
        diff={makeDiff({
          side: "buy",
          entry_price: "285.00",
          stop_loss: "253.08",
          stop_distance_pct: "-11.20",
        })}
        tradingHalted={false}
      />,
    );
    expect(screen.getByText(/−11,20%/)).toBeInTheDocument();
  });
});

describe("CopilotPanel @-autocomplete", () => {
  it("shows filtered @-mentions when typing @S", () => {
    const inputRef = createRef<HTMLTextAreaElement>();
    const tickers: Quote[] = [
      {
        ticker: "SBER",
        name: "Сбербанк",
        sector: "Финансы",
        lot_size: 10,
        last_price: "285.00",
        prev_close: "280.00",
        change_abs: "5.00",
        change_pct: "1.79",
        volume: "1000",
        updated_at: "2026-12-19T12:00:00Z",
        is_index: false,
      },
    ];
    render(
      <CopilotPanel
        open={true}
        activeTicker="SBER"
        timeframe="1d"
        hardware={SAMPLE_HW}
        mlStatus={null}
        tickers={tickers}
        inputRef={inputRef}
        onClose={vi.fn()}
      />,
    );
    const input = screen.getByTestId("copilot-input");
    fireEvent.change(input, { target: { value: "@SB", selectionStart: 3 } });
    const menu = screen.getByTestId("mention-autocomplete");
    expect(menu.textContent).toContain("@SBER");
  });
});

describe("ModelHubModal", () => {
  it("renders slot status, catalog badge, tab switching, and masked BYOK key", async () => {
    render(<ModelHubModal open={true} onClose={vi.fn()} hardware={SAMPLE_HW} />);
    await waitFor(() => {
      expect(screen.getByTestId("model-slot-status")).toHaveTextContent("Fallback");
    });
    expect(screen.getByText("Оптимально (Vulkan/DDR5)")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("model-tab-local"));
    expect(screen.getByTestId("register-local-form")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("model-tab-cloud"));
    expect(screen.getByText(/sk-1…890/)).toBeInTheDocument();
  });
});
