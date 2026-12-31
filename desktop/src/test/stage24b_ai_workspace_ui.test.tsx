import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createRef } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CopilotPanel } from "../components/CopilotPanel";
import { AiWidgetPanel } from "../components/workspace/AiWidgetPanel";
import type { AiWidgetSpecV1 } from "../types/aiWorkspace";
import type { CopilotMessageView } from "../types/api";

const fetchAiWidgetMock = vi.fn();
const refreshAiWidgetMock = vi.fn();

vi.mock("../lib/aiWorkspaceApi", () => ({
  fetchAiWidget: (...args: unknown[]) => fetchAiWidgetMock(...args),
  fetchAiWidgets: vi.fn().mockResolvedValue([]),
  refreshAiWidget: (...args: unknown[]) => refreshAiWidgetMock(...args),
  fetchPlaybooks: vi.fn().mockResolvedValue([]),
  upsertPlaybook: vi.fn(),
  deletePlaybook: vi.fn(),
  runPlaybook: vi.fn(),
}));

describe("Stage 24B — Citations, Attached Widgets, AiWidgetPanel & Playbooks", () => {
  beforeEach(() => {
    fetchAiWidgetMock.mockReset();
    refreshAiWidgetMock.mockReset();
  });

  it("renders attached widget chips, clickable citations, and pin button in CopilotPanel", () => {
    const onDetachWidget = vi.fn();
    const onCitationClick = vi.fn();
    const onPinWidget = vi.fn();
    const pinnable: AiWidgetSpecV1 = {
      widget_id: "aiw-1",
      title: "Бриф SBER",
      renderer: "brief_card",
      updated_at_utc: "2026-12-26T10:00:00Z",
      source_citations: [],
      payload: { headline: "Тест", bullets: ["Строка 1"], tags: ["paper"], status_tone: "neutral" },
    };
    const msg: CopilotMessageView = {
      id: "m-1",
      role: "assistant",
      content: "Анализ SBER",
      mentions: [],
      tool_trace: [],
      order_diff: null,
      attachment_meta: null,
      citations: [
        { id: "cit-dom", label: "DOM Pro · SBER", widget_type: "dom_pro", ticker: "SBER" },
      ],
      pinnable_widget: pinnable,
      provider: "deterministic",
      created_at: "2026-12-26T10:00:00Z",
    };

    render(
      <CopilotPanel
        open
        activeTicker="SBER"
        timeframe="1d"
        hardware={null}
        mlStatus={null}
        inputRef={createRef<HTMLTextAreaElement>()}
        onClose={vi.fn()}
        messages={[msg]}
        attachedWidgets={[
          { instance_id: "dom-1", widget_type: "dom_pro", title: "DOM Pro", ticker: "SBER" },
        ]}
        onDetachWidget={onDetachWidget}
        onCitationClick={onCitationClick}
        onPinWidget={onPinWidget}
        onSendMessage={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    expect(screen.getByTestId("copilot-attached-widget-dom-1")).toBeTruthy();
    fireEvent.click(screen.getByTestId("copilot-citation-cit-dom"));
    expect(onCitationClick).toHaveBeenCalledWith(
      expect.objectContaining({ widget_type: "dom_pro", ticker: "SBER" }),
    );
    fireEvent.click(screen.getByTestId("copilot-pin-widget-btn"));
    expect(onPinWidget).toHaveBeenCalledWith(pinnable);
  });

  it("shows slash-command playbook autocomplete and executes selected playbook", async () => {
    const onRunPlaybook = vi.fn().mockResolvedValue(undefined);
    render(
      <CopilotPanel
        open
        activeTicker="SBER"
        timeframe="1d"
        hardware={null}
        mlStatus={null}
        inputRef={createRef<HTMLTextAreaElement>()}
        onClose={vi.fn()}
        onSendMessage={vi.fn().mockResolvedValue(undefined)}
        onRunPlaybook={onRunPlaybook}
      />,
    );

    const input = screen.getByTestId("copilot-input");
    fireEvent.change(input, { target: { value: "/" } });
    expect(screen.getByTestId("playbook-autocomplete")).toBeTruthy();
    expect(screen.getByTestId("playbook-option-тактика")).toBeTruthy();
    expect(screen.getByTestId("playbook-option-альфа")).toBeTruthy();
    fireEvent.mouseDown(screen.getByTestId("playbook-option-утро"));
    await waitFor(() => {
      expect(onRunPlaybook).toHaveBeenCalledWith("утро");
    });
  });

  it("renders declarative AiWidgetPanel kpi_grid and handles null/zero without TS math", async () => {
    const onFocusOrOpenWidget = vi.fn();
    const spec: AiWidgetSpecV1 = {
      widget_id: "aiw-kpi",
      title: "KPI",
      renderer: "kpi_grid",
      updated_at_utc: "2026-12-26T10:00:00Z",
      source_citations: [{ id: "c1", label: "Журнал", widget_type: "journal" }],
      payload: {
        items: [
          { label: "Пусто", value: null, tone: "neutral" },
          { label: "Ноль", value: "0", tone: "positive" },
        ],
      },
      refresh_descriptor: { kind: "journal_summary" },
    };
    fetchAiWidgetMock.mockResolvedValue(spec);

    render(
      <AiWidgetPanel
        instanceId="inst-1"
        aiWidgetId="aiw-kpi"
        onFocusOrOpenWidget={onFocusOrOpenWidget}
      />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("ai-widget-kpi-inst-1".replace("inst-1", "aiw-kpi"))).toBeTruthy();
    });
    expect(screen.getByText("—")).toBeTruthy();
    expect(screen.getByText("0")).toBeTruthy();

    fireEvent.click(screen.getByTestId("ai-widget-citation-c1"));
    expect(onFocusOrOpenWidget).toHaveBeenCalledWith("journal", undefined);
  });
});
