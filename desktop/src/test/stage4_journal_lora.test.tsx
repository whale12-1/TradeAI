import { createRef } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CopilotPanel } from "../components/CopilotPanel";
import { ModelHubModal } from "../components/ModelHubModal";
import { TradeJournalView } from "../components/TradeJournalView";
import * as api from "../lib/api";
import type {
  CopilotFeedbackView,
  CopilotMessageView,
  DatasetExportResponse,
  DatasetPreviewResponse,
  DatasetStats,
  HardwareTelemetry,
  JournalAiReviewResponse,
  JournalTradeView,
  ModelCatalogItem,
  ModelHubStatus,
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

const SAMPLE_HUB_STATUS: ModelHubStatus = {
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
  cloud_base_url: null,
  cloud_model: null,
  cloud_key_configured: false,
  cloud_key_masked: "не задан",
  battery_saver_enabled: false,
  ctx_size: 8192,
  n_gpu_layers: 24,
  max_active_slots: 1,
  hardware: SAMPLE_HW,
  registered_models: [],
  download_jobs: [],
};

const SAMPLE_CATALOG: ModelCatalogItem[] = [];

const SAMPLE_JOURNAL_TRADE: JournalTradeView = {
  trade_id: 42,
  account_id: "paper-default",
  ticker: "SBER",
  ticker_name: "Сбербанк",
  side: "buy",
  lots: 5,
  quantity: 50,
  lot_size: 10,
  price: "285.00",
  notional_rub: "14250.00",
  commission_rub: "7.13",
  executed_at: "2026-12-19T12:15:00Z",
  order_diff_id: "diff-42",
  stop_loss: "278.00",
  take_profit: "305.00",
  risk_pct: "0.35",
  risk_rub: "350.00",
  risk_reward_ratio: "2.86",
  tags: [],
  note: "",
  ai_review_markdown: null,
  discipline_score: null,
  journal_updated_at: null,
};

const SAMPLE_REVIEW: JournalAiReviewResponse = {
  trade_id: 42,
  discipline_score: 76,
  ai_review_markdown:
    "### Разбор сделки SBER\n- **Стоп-лосс:** установлен вне зоны шума.\n- **Теги:** отмечен эмоциональный фактор `FOMO`.",
  provider: "fallback_deterministic",
  factors: [],
  updated_at: "2026-12-19T12:20:00Z",
};

const SAMPLE_ASSISTANT_MSG: CopilotMessageView = {
  id: "msg-assistant-1",
  role: "assistant",
  content: "Текущий спред по SBER составляет 0,04%.",
  mentions: ["@SBER"],
  tool_trace: [],
  order_diff: null,
  attachment_meta: null,
  provider: "fallback_deterministic",
  created_at: "2026-12-19T12:10:00Z",
};

const SAMPLE_STATS: DatasetStats = {
  total: 12,
  by_category: {
    order_diff_tool_chain: 5,
    copilot_feedback: 4,
    journal_review: 3,
  },
};

const SAMPLE_PREVIEW: DatasetPreviewResponse = {
  total: 12,
  limit: 10,
  by_category: SAMPLE_STATS.by_category,
  samples: [
    {
      messages: [
        { role: "user", content: "Подготовь лимитную покупку SBER токен [REDACTED_TOKEN]" },
        {
          role: "assistant",
          content: "",
          tool_calls: [{ name: "propose_order_diff", arguments: { ticker: "SBER" } }],
        },
      ],
      tools: [{ type: "function", function: { name: "propose_order_diff" } }],
      meta: { category: "order_diff_tool_chain" },
    },
  ],
};

const SAMPLE_EXPORT: DatasetExportResponse = {
  path: "C:\\data\\datasets\\tradecursor_lora_20261219_123000.jsonl",
  filename: "tradecursor_lora_20261219_123000.jsonl",
  size_bytes: 15360,
  sample_count: 12,
  by_category: SAMPLE_STATS.by_category,
};

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return {
    ...actual,
    fetchJournal: vi.fn(),
    upsertJournalEntry: vi.fn(),
    generateJournalAiReview: vi.fn(),
    submitCopilotFeedback: vi.fn(),
    fetchModelHubStatus: vi.fn(),
    fetchModelCatalog: vi.fn(),
    fetchDatasetStats: vi.fn(),
    fetchDatasetPreview: vi.fn(),
    exportDatasetJsonl: vi.fn(),
  };
});

describe("Stage 4 — TradeJournalView", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.fetchJournal).mockResolvedValue([SAMPLE_JOURNAL_TRADE]);
    vi.mocked(api.upsertJournalEntry).mockResolvedValue({
      ...SAMPLE_JOURNAL_TRADE,
      tags: ["по плану", "FOMO"],
      note: "Вход по импульсу, но со стопом",
      journal_updated_at: "2026-12-19T12:18:00Z",
    });
    vi.mocked(api.generateJournalAiReview).mockResolvedValue(SAMPLE_REVIEW);
  });

  it("expands row, toggles tags, saves note, and generates AI review with discipline score", async () => {
    render(<TradeJournalView refreshToken={1} />);

    await waitFor(() => {
      expect(screen.getByTestId("journal-trade-row-42")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId("journal-trade-row-42"));
    expect(screen.getByTestId("journal-review-card-42")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("journal-tag-42-по плану"));
    fireEvent.click(screen.getByTestId("journal-tag-42-FOMO"));

    const noteEl = screen.getByTestId("journal-note-42");
    fireEvent.change(noteEl, { target: { value: "Вход по импульсу, но со стопом" } });

    fireEvent.click(screen.getByTestId("journal-save-42"));
    await waitFor(() => {
      expect(api.upsertJournalEntry).toHaveBeenCalledWith(42, {
        tags: ["по плану", "FOMO"],
        note: "Вход по импульсу, но со стопом",
        order_diff_id: "diff-42",
      });
    });

    fireEvent.click(screen.getByTestId("journal-ai-review-42"));
    await waitFor(() => {
      expect(api.generateJournalAiReview).toHaveBeenCalledWith(42);
      expect(screen.getByTestId("journal-score-42")).toHaveTextContent("76/100");
    });

    expect(screen.getByTestId("journal-ai-review-text-42")).toHaveTextContent(
      "Разбор сделки SBER",
    );
    expect(screen.getByTestId("journal-ai-review-text-42")).toHaveTextContent("не ИИР");
  });

  it("falls back to trades prop when /api/v1/journal is unreachable", async () => {
    vi.mocked(api.fetchJournal).mockRejectedValue(new Error("Offline"));
    render(
      <TradeJournalView
        trades={[
          {
            id: 7,
            account_id: "paper-default",
            ticker: "GAZP",
            side: "sell",
            quantity: 20,
            lots: 2,
            lot_size: 10,
            price: "150.50",
            notional_rub: "3010.00",
            commission_rub: "1.51",
            executed_at: "2026-12-19T11:00:00Z",
          },
        ]}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText("GAZP")).toBeInTheDocument();
    });
    expect(screen.getByText("Продажа")).toBeInTheDocument();
    expect(screen.getByText("150,50")).toBeInTheDocument();
  });
});

describe("Stage 4 — CopilotPanel feedback", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.submitCopilotFeedback).mockImplementation(async (msgId, payload) => {
      const saved: CopilotFeedbackView = {
        id: 1,
        message_id: msgId,
        rating: payload.rating,
        corrected_answer: payload.corrected_answer ?? null,
        note: payload.note ?? null,
        created_at: "2026-12-19T12:12:00Z",
        updated_at: "2026-12-19T12:12:00Z",
      };
      return saved;
    });
  });

  it("submits good feedback on thumbs up and corrected answer on thumbs down", async () => {
    const onFeedbackSaved = vi.fn();
    render(
      <CopilotPanel
        open={true}
        activeTicker="SBER"
        timeframe="1d"
        hardware={SAMPLE_HW}
        mlStatus={null}
        inputRef={createRef<HTMLTextAreaElement>()}
        onClose={vi.fn()}
        messages={[SAMPLE_ASSISTANT_MSG]}
        onFeedbackSaved={onFeedbackSaved}
      />,
    );

    fireEvent.click(screen.getByTestId("feedback-good-msg-assistant-1"));
    await waitFor(() => {
      expect(api.submitCopilotFeedback).toHaveBeenCalledWith("msg-assistant-1", {
        rating: "good",
      });
    });
    expect(onFeedbackSaved).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId("feedback-bad-msg-assistant-1"));
    const correctionBox = screen.getByPlaceholderText("Как было бы лучше ответить? (для LoRA)");
    fireEvent.change(correctionBox, {
      target: { value: "Укажи также лучший bid/ask и объём на уровне." },
    });

    fireEvent.click(screen.getByTestId("feedback-save-msg-assistant-1"));
    await waitFor(() => {
      expect(api.submitCopilotFeedback).toHaveBeenCalledWith("msg-assistant-1", {
        rating: "bad",
        corrected_answer: "Укажи также лучший bid/ask и объём на уровне.",
        note: null,
      });
    });
    expect(onFeedbackSaved).toHaveBeenCalledTimes(2);
  });
});

describe("Stage 4 — ModelHubModal LoRA Dataset Studio tab", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.fetchModelHubStatus).mockResolvedValue(SAMPLE_HUB_STATUS);
    vi.mocked(api.fetchModelCatalog).mockResolvedValue(SAMPLE_CATALOG);
    vi.mocked(api.fetchDatasetStats).mockResolvedValue(SAMPLE_STATS);
    vi.mocked(api.fetchDatasetPreview).mockResolvedValue(SAMPLE_PREVIEW);
    vi.mocked(api.exportDatasetJsonl).mockResolvedValue(SAMPLE_EXPORT);
  });

  it("renders dataset stats, PII scrubber badge, sanitized preview, and exports JSONL", async () => {
    render(<ModelHubModal open={true} onClose={vi.fn()} hardware={SAMPLE_HW} />);

    fireEvent.click(screen.getByTestId("tab-lora-dataset"));

    await waitFor(() => {
      expect(api.fetchDatasetStats).toHaveBeenCalled();
      expect(api.fetchDatasetPreview).toHaveBeenCalledWith(10);
      expect(screen.getByTestId("lora-stats-grid")).toHaveTextContent("12");
    });

    expect(screen.getByTestId("pii-scrubber-badge")).toHaveTextContent(
      "Секреты и пути очищены (PII Scrubber)",
    );
    expect(screen.getByTestId("lora-preview-list")).toHaveTextContent("[REDACTED_TOKEN]");
    expect(screen.getByTestId("lora-preview-list")).toHaveTextContent("tools: 1");
    expect(screen.getByText(/train_lora_template\.py/)).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("btn-export-dataset"));
    await waitFor(() => {
      expect(api.exportDatasetJsonl).toHaveBeenCalled();
      expect(screen.getByTestId("dataset-export-result")).toHaveTextContent(
        "tradecursor_lora_20261219_123000.jsonl",
      );
    });
    expect(screen.getByTestId("dataset-export-result")).toHaveTextContent(SAMPLE_EXPORT.path);
  });
});
