import { createRef } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CopilotPanel } from "../components/CopilotPanel";
import { TraderRulesModal } from "../components/ai/TraderRulesModal";
import { ReasoningStepsTimeline } from "../components/ai/ReasoningStepsTimeline";
import type { CopilotMessageView } from "../types/api";

const fetchTraderRulesMock = vi.fn();
const saveTraderRulesMock = vi.fn();
const submitStructuredFeedbackMock = vi.fn();

vi.mock("../lib/aiWorkspaceApi", () => ({
  fetchTraderRules: (...args: unknown[]) => fetchTraderRulesMock(...args),
  saveTraderRules: (...args: unknown[]) => saveTraderRulesMock(...args),
  submitAiStructuredFeedback: (...args: unknown[]) => submitStructuredFeedbackMock(...args),
}));

describe("Stage 25A — Streaming Copilot, Reasoning Timeline, Context Scope & Rules UI", () => {
  beforeEach(() => {
    fetchTraderRulesMock.mockReset();
    saveTraderRulesMock.mockReset();
    submitStructuredFeedbackMock.mockReset();
  });

  it("renders collapsible ReasoningStepsTimeline with active skill badge", () => {
    render(
      <ReasoningStepsTimeline
        steps={[
          {
            step_id: "s1",
            event_type: "INFO",
            message: "Загружен навык /утро",
            details: { skill: "утро" },
            ts_utc: "2026-12-26T10:00:00Z",
          },
          {
            step_id: "s2",
            event_type: "SUCCESS",
            message: "Контекст собран",
            ts_utc: "2026-12-26T10:00:01Z",
          },
        ]}
        activeSkill="утро"
      />,
    );

    expect(screen.getByTestId("reasoning-active-skill").textContent).toBe("/утро");
    expect(screen.queryByTestId("reasoning-steps-list")).toBeNull();
    fireEvent.click(screen.getByTestId("reasoning-steps-toggle"));
    expect(screen.getByTestId("reasoning-steps-list").textContent).toContain("Загружен навык /утро");
    expect(screen.getByTestId("reasoning-steps-list").textContent).toContain("Контекст собран");
  });

  it("shows secondary context badge, global data toggle, fullscreen toggle, and streaming state", () => {
    const onToggleGlobalData = vi.fn();
    const onOpenTraderRules = vi.fn();
    render(
      <CopilotPanel
        open
        activeTicker="SBER"
        timeframe="1d"
        hardware={null}
        mlStatus={null}
        inputRef={createRef<HTMLTextAreaElement>()}
        onClose={vi.fn()}
        loading
        streamingSteps={[
          {
            step_id: "st1",
            event_type: "INFO",
            message: "Собран 3-уровневый контекст рабочей доски",
            details: { primary: 1, secondary: 2 },
            ts_utc: "2026-12-26T10:00:00Z",
          },
        ]}
        streamingText="Идёт формирование сводки по SBER…"
        streamingActiveSkill="утро"
        attachedWidgets={[
          {
            instance_id: "dom-1",
            widget_type: "dom_pro",
            title: "DOM Pro",
            ticker: "SBER",
            metrics: {},
          },
        ]}
        secondaryWidgets={[
          { instance_id: "chart-1", widget_type: "chart", title: "График", ai_visible: true },
          { instance_id: "news-1", widget_type: "news", title: "Новости", ai_visible: true },
        ]}
        globalDataEnabled={false}
        onToggleGlobalData={onToggleGlobalData}
        onOpenTraderRules={onOpenTraderRules}
      />,
    );

    expect(screen.getByTestId("copilot-attached-widget-dom-1")).toBeTruthy();
    expect(screen.getByTestId("copilot-secondary-count").textContent).toBe("Доска (2)");
    expect(screen.getByTestId("copilot-streaming-message").textContent).toContain(
      "Идёт формирование сводки по SBER…",
    );

    fireEvent.click(screen.getByTestId("copilot-global-data-toggle"));
    expect(onToggleGlobalData).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId("copilot-open-rules-btn"));
    expect(onOpenTraderRules).toHaveBeenCalledTimes(1);

    const panel = screen.getByTestId("copilot-panel");
    expect(panel.getAttribute("data-fullscreen")).toBe("false");
    fireEvent.click(screen.getByTestId("copilot-fullscreen-btn"));
    expect(panel.getAttribute("data-fullscreen")).toBe("true");
  });

  it("submits structured thumbs-down feedback with tags and comment", async () => {
    submitStructuredFeedbackMock.mockResolvedValue({
      id: 1,
      trace_id: "trc-123",
      message_id: "msg-a1",
      vote: "thumbs_down",
      tags: ["Неточные данные"],
      comment: "Уточнить стоп",
      created_at: "2026-12-26T10:00:00Z",
      updated_at: "2026-12-26T10:00:00Z",
    });

    const messages: CopilotMessageView[] = [
      {
        id: "msg-a1",
        role: "assistant",
        content: "Ответ ассистента",
        mentions: [],
        tool_trace: [],
        order_diff: null,
        attachment_meta: null,
        trace_id: "trc-123",
        provider: "fallback_deterministic",
        created_at: "2026-12-26T10:00:00Z",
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
      />,
    );

    fireEvent.click(screen.getByTestId("feedback-bad-msg-a1"));
    const tagBtn = screen.getByRole("button", { name: "Неточные данные" });
    fireEvent.click(tagBtn);
    fireEvent.change(screen.getByTestId("feedback-note-msg-a1"), {
      target: { value: "Уточнить стоп" },
    });
    fireEvent.click(screen.getByTestId("feedback-save-msg-a1"));

    await waitFor(() => {
      expect(submitStructuredFeedbackMock).toHaveBeenCalledWith({
        trace_id: "trc-123",
        message_id: "msg-a1",
        vote: "thumbs_down",
        tags: ["Неточные данные"],
        comment: "Уточнить стоп",
        corrected_answer: null,
      });
    });
  });

  it("loads and saves TraderRulesModal markdown", async () => {
    fetchTraderRulesMock.mockResolvedValue({
      content_markdown: "- Риск не более 1%",
      updated_at: "2026-12-26T10:00:00Z",
      byte_length: 30,
      max_bytes: 16384,
      rules_count: 1,
      checklist: ["Риск не более 1%"],
    });
    saveTraderRulesMock.mockResolvedValue({
      content_markdown: "- Риск не более 1%\n- Всегда ставить стоп",
      updated_at: "2026-12-26T10:05:00Z",
      byte_length: 60,
      max_bytes: 16384,
      rules_count: 2,
      checklist: ["Риск не более 1%", "Всегда ставить стоп"],
    });

    render(<TraderRulesModal open onClose={vi.fn()} />);

    await waitFor(() => {
      expect((screen.getByTestId("trader-rules-textarea") as HTMLTextAreaElement).value).toBe(
        "- Риск не более 1%",
      );
    });

    fireEvent.change(screen.getByTestId("trader-rules-textarea"), {
      target: { value: "- Риск не более 1%\n- Всегда ставить стоп" },
    });
    fireEvent.click(screen.getByTestId("trader-rules-save-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("trader-rules-saved-notice").textContent).toContain("2 пунктов");
    });
  });
});
