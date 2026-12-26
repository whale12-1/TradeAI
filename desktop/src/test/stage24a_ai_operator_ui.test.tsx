import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AiArtifactCard } from "../components/ai/AiArtifactCard";
import type { AiActionArtifact } from "../types/aiOperator";

const applyMock = vi.fn();

vi.mock("../lib/aiOperatorApi", () => ({
  applyAiArtifact: (...args: unknown[]) => applyMock(...args),
}));

describe("Stage 24A — AiArtifactCard", () => {
  beforeEach(() => {
    applyMock.mockReset();
  });

  it("renders valid screener_filter artifact and applies explicitly as manual", async () => {
    const onApplied = vi.fn();
    applyMock.mockResolvedValue({
      applied: true,
      kind: "screener_filter",
      artifact_id: "flt-1",
      detail: "Фильтр скринера «AI: RVOL» сохранён.",
      result: { id: "preset-1", name: "AI: RVOL", expr: "rvol >= 1.5" },
    });

    const artifact: AiActionArtifact = {
      artifact_id: "flt-1",
      kind: "screener_filter",
      title: "AI: RVOL",
      summary: "Формула скринера (AST): rvol >= 1.5",
      validation_status: "VALID",
      validation_errors: [],
      payload: { name: "AI: RVOL", expr: "rvol >= 1.5" },
      execution_blocked: true,
    };

    render(<AiArtifactCard artifact={artifact} brokerMode="paper" onApplied={onApplied} />);
    expect(screen.getByText("VALID")).toBeTruthy();
    expect(screen.getByText("rvol >= 1.5")).toBeTruthy();

    fireEvent.click(screen.getByTestId("ai-artifact-apply-btn"));

    await waitFor(() => {
      expect(applyMock).toHaveBeenCalledWith(
        { artifact, confirm: true, source: "manual" },
        expect.any(AbortSignal),
      );
      expect(screen.getByTestId("ai-artifact-applied-notice").textContent).toContain(
        "Фильтр скринера",
      );
    });
    expect(onApplied).toHaveBeenCalledTimes(1);
  });

  it("disables pocket_draft_bundle apply button in tinvest_readonly", () => {
    const artifact: AiActionArtifact = {
      artifact_id: "pkt-1",
      kind: "pocket_draft_bundle",
      title: "Черновик корзины (1 поз.)",
      summary: "С проверкой RiskEngine",
      validation_status: "VALID",
      validation_errors: [],
      payload: {
        items: [
          {
            ticker: "SBER",
            side: "buy",
            lots: "2",
            price: "280.50",
            verdict: "ALLOW",
          },
        ],
        risk_preview: {
          total_estimated_notional_rub: "5610.00",
          total_estimated_fees_rub: "2.81",
        },
      },
      execution_blocked: true,
    };

    render(<AiArtifactCard artifact={artifact} brokerMode="tinvest_readonly" />);
    const btn = screen.getByTestId("ai-artifact-apply-btn") as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
    expect(screen.getByText("ALLOW")).toBeTruthy();
  });

  it("renders plugin AST/sandbox badges and toggles code preview", () => {
    const artifact: AiActionArtifact = {
      artifact_id: "plg-1",
      kind: "python_plugin_draft",
      title: "Python SDK плагин: ai_sber_demo",
      summary: "Read-only плагин прошёл AST и sandbox",
      validation_status: "VALID",
      validation_errors: [],
      payload: {
        plugin_id: "ai_sber_demo",
        source: "def run(ctx, ticker='SBER'):\n    return None\n",
        ast_valid: true,
        sandbox_status: "OK",
      },
      execution_blocked: true,
    };

    render(<AiArtifactCard artifact={artifact} brokerMode="paper" />);
    expect(screen.getByTestId("ai-plugin-ast-plg-1").textContent).toContain("OK");
    expect(screen.getByTestId("ai-plugin-sandbox-plg-1").textContent).toContain("OK");
    expect(screen.queryByText(/def run/)).toBeNull();
    fireEvent.click(screen.getByText("Код"));
    expect(screen.getByText(/def run/)).toBeTruthy();
  });

  it("disables apply button for INVALID artifact and shows validation errors", () => {
    const artifact: AiActionArtifact = {
      artifact_id: "plg-bad",
      kind: "python_plugin_draft",
      title: "Небезопасный плагин",
      summary: "Отклонён проверкой",
      validation_status: "INVALID",
      validation_errors: ["Запрещённый импорт: os"],
      payload: { ast_valid: false, sandbox_status: "BLOCKED" },
      execution_blocked: true,
    };

    render(<AiArtifactCard artifact={artifact} brokerMode="paper" />);
    expect(screen.getByText("Запрещённый импорт: os")).toBeTruthy();
    expect((screen.getByTestId("ai-artifact-apply-btn") as HTMLButtonElement).disabled).toBe(true);
  });
});
