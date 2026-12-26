import { createRef } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CopilotPanel } from "../components/CopilotPanel";
import { AiWidgetPanel } from "../components/workspace/AiWidgetPanel";
import { AiArtifactCard } from "../components/ai/AiArtifactCard";
import { BondsScreenerView } from "../components/BondsScreenerView";
import type { AiWidgetSpecV1 } from "../types/aiWorkspace";
import type { CopilotMessageView } from "../types/api";

const fetchAiWidgetMock = vi.fn();
const patchAiWidgetMock = vi.fn();
const applyAiArtifactMock = vi.fn();
const fetchBondsMock = vi.fn();
const fetchGCurveMock = vi.fn();

vi.mock("../lib/aiWorkspaceApi", () => ({
  fetchAiWidget: (...args: unknown[]) => fetchAiWidgetMock(...args),
  fetchAiWidgets: vi.fn().mockResolvedValue([]),
  patchAiWidget: (...args: unknown[]) => patchAiWidgetMock(...args),
  refreshAiWidget: vi.fn(),
  submitAiStructuredFeedback: vi.fn(),
}));

vi.mock("../lib/aiOperatorApi", () => ({
  applyAiArtifact: (...args: unknown[]) => applyAiArtifactMock(...args),
}));

vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return {
    ...actual,
    fetchBonds: (...args: unknown[]) => fetchBondsMock(...args),
    fetchBondsGCurve: (...args: unknown[]) => fetchGCurveMock(...args),
  };
});

describe("Stage 25B — Research Docs Citations, Chart/Note AI Widgets, sendToAgent & workspace_action", () => {
  beforeEach(() => {
    fetchAiWidgetMock.mockReset();
    patchAiWidgetMock.mockReset();
    applyAiArtifactMock.mockReset();
    fetchBondsMock.mockReset();
    fetchGCurveMock.mockReset();
  });

  it("renders attached document chips and opens read-only citation preview popover", () => {
    const onOpenResearchDocs = vi.fn();
    const onDetachDoc = vi.fn();
    const messages: CopilotMessageView[] = [
      {
        id: "msg-doc-1",
        role: "assistant",
        content: "По отчёту прибыль выросла.",
        mentions: [],
        tool_trace: [],
        order_diff: null,
        attachment_meta: null,
        provider: "fallback_deterministic",
        created_at: "2026-12-26T10:00:00Z",
        citations: [
          {
            id: "doc-cit-1",
            citation_kind: "document",
            label: "sber_report.pdf · стр. 4",
            doc_id: "doc-1",
            filename: "sber_report.pdf",
            page: 4,
            excerpt: "Чистая прибыль выросла на 12% г/г.",
            metric_hint: "BM25 2.4100",
            bbox: { x0: "40.00", top: "120.00", x1: "510.00", bottom: "145.00" },
          },
        ],
      },
    ];

    render(
      <CopilotPanel
        open
        activeTicker="SBER"
        timeframe="1d"
        hardware={null}
        mlStatus={null}
        inputRef={createRef<HTMLTextAreaElement>()}
        onClose={vi.fn()}
        messages={messages}
        attachedDocs={[
          {
            doc_id: "doc-1",
            filename: "sber_report.pdf",
            extension: ".pdf",
            mime_type: "application/pdf",
            size_bytes: 12000,
            page_count: 10,
            chunk_count: 25,
            sha256: "abc",
            created_at: "2026-12-26T10:00:00Z",
          },
        ]}
        onDetachDoc={onDetachDoc}
        onOpenResearchDocs={onOpenResearchDocs}
      />,
    );

    expect(screen.getByTestId("copilot-attached-doc-doc-1").textContent).toContain(
      "sber_report.pdf",
    );
    fireEvent.click(screen.getByTestId("copilot-attach-docs-btn"));
    expect(onOpenResearchDocs).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId("copilot-citation-doc-cit-1"));
    const preview = screen.getByTestId("doc-citation-preview");
    expect(preview.textContent).toContain("стр. 4");
    expect(preview.textContent).toContain("Чистая прибыль выросла на 12% г/г.");
    expect(preview.textContent).toContain("BM25 2.4100");
  });

  it("renders chart_spec SVG widget inside AiWidgetPanel", async () => {
    const chartSpec: AiWidgetSpecV1 = {
      widget_id: "aiw-chart-1",
      title: "Динамика SBER",
      renderer: "chart_spec",
      updated_at_utc: "2026-12-26T10:00:00Z",
      source_citations: [],
      payload: {
        chart_type: "line",
        x_label: "День",
        y_label: "₽",
        series: [
          {
            name: "Close",
            tone: "accent",
            points: [
              { x: "Пн", y: "280.10" },
              { x: "Вт", y: "282.50" },
            ],
          },
        ],
      },
    };
    fetchAiWidgetMock.mockResolvedValue(chartSpec);

    render(<AiWidgetPanel instanceId="inst-1" aiWidgetId="aiw-chart-1" />);
    await waitFor(() => {
      expect(screen.getByTestId("ai-widget-chart-aiw-chart-1")).toBeTruthy();
    });
    expect(screen.getByTestId("ai-widget-chart-aiw-chart-1").textContent).toContain("Close");
  });

  it("renders note_card widget and saves inline edits via patchAiWidget", async () => {
    const noteSpec: AiWidgetSpecV1 = {
      widget_id: "aiw-note-1",
      title: "Торговая заметка",
      renderer: "note_card",
      updated_at_utc: "2026-12-26T10:00:00Z",
      source_citations: [],
      payload: {
        markdown_body: "# Идея\n- Пробой 285",
        tags: ["sber"],
      },
    };
    fetchAiWidgetMock.mockResolvedValue(noteSpec);
    patchAiWidgetMock.mockResolvedValue({
      ...noteSpec,
      payload: { markdown_body: "# Идея\n- Обновлённый план", tags: ["sber"] },
    });

    render(<AiWidgetPanel instanceId="inst-2" aiWidgetId="aiw-note-1" />);
    await waitFor(() => {
      expect(screen.getByTestId("ai-widget-note-aiw-note-1")).toBeTruthy();
    });
    fireEvent.click(screen.getByTestId("ai-note-edit-aiw-note-1"));
    fireEvent.change(screen.getByTestId("ai-note-textarea-aiw-note-1"), {
      target: { value: "# Идея\n- Обновлённый план" },
    });
    fireEvent.click(screen.getByTestId("ai-note-save-aiw-note-1"));

    await waitFor(() => {
      expect(patchAiWidgetMock).toHaveBeenCalledWith("aiw-note-1", {
        payload: { markdown_body: "# Идея\n- Обновлённый план", tags: ["sber"] },
      });
    });
  });

  it("applies workspace_action artifact via manual confirm", async () => {
    const onApplied = vi.fn();
    applyAiArtifactMock.mockResolvedValue({
      applied: true,
      kind: "workspace_action",
      artifact_id: "wsa-1",
      detail: "Открытие виджета screener подтверждено.",
      result: { action: "open_widget", widget_type: "screener", ticker: null },
    });

    render(
      <AiArtifactCard
        artifact={{
          artifact_id: "wsa-1",
          kind: "workspace_action",
          title: "Открыть скринер",
          summary: "Открыть/сфокусировать виджет screener.",
          validation_status: "VALID",
          validation_errors: [],
          payload: { action: "open_widget", widget_type: "screener" },
          execution_blocked: true,
        }}
        onApplied={onApplied}
      />,
    );

    expect(screen.getByTestId("ai-artifact-card-workspace_action").textContent).toContain(
      "Выполнить на доске",
    );
    fireEvent.click(screen.getByTestId("ai-artifact-apply-btn"));

    await waitFor(() => {
      expect(applyAiArtifactMock).toHaveBeenCalledWith(
        expect.objectContaining({ confirm: true, source: "manual" }),
        expect.any(AbortSignal),
      );
      expect(onApplied).toHaveBeenCalledTimes(1);
    });
  });

  it("sends bond row context directly to Copilot via sendToAgent button", async () => {
    const onAskCopilot = vi.fn();
    fetchBondsMock.mockResolvedValue({
      key_rate_pct: "14.00",
      bonds: [
        {
          secid: "SU26254RMFS1",
          short_name: "ОФЗ 26254",
          name: "ОФЗ 26254",
          board: "TQOB",
          bond_type: "OFZ",
          credit_tier: "AAA",
          price_pct: "91.50",
          ytm_pct: "14.20",
          coupon_rate_pct: "13.00",
          accrued_interest_rub: "15.40",
          years_to_maturity: "3.50",
          spread_to_key_rate_bps: 20,
          g_spread_bps: 15,
          turnover_rub: "500000000",
          face_value: "1000",
          coupon_frequency: 2,
          maturity_date: "2030-05-15",
          duration_years: "2.90",
          is_floater: false,
        },
      ],
    });
    fetchGCurveMock.mockResolvedValue({
      source: "cache",
      as_of_utc: "2026-12-26T10:00:00Z",
      curve: [],
      bonds: [],
    });

    render(<BondsScreenerView onAskCopilot={onAskCopilot} />);
    await waitFor(() => {
      expect(screen.getByTestId("bond-action-copilot-SU26254RMFS1")).toBeTruthy();
    });
    fireEvent.click(screen.getByTestId("bond-action-copilot-SU26254RMFS1"));
    expect(onAskCopilot).toHaveBeenCalledTimes(1);
    expect(onAskCopilot.mock.calls[0]?.[0]).toContain("SU26254RMFS1");
    expect(onAskCopilot.mock.calls[0]?.[0]).toContain("14,20%");
  });
});
