import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { QuantInvestigatorModal } from "../components/ai/QuantInvestigatorModal";
import { McpServerSection } from "../components/settings/McpServerSection";
import type { McpServerInfo, QuantResearchRunView } from "../types/quantMcp";

const fetchRunsMock = vi.fn();
const runInvestigateMock = vi.fn();
const fetchMcpInfoMock = vi.fn();

vi.mock("../lib/quantMcpApi", () => ({
  fetchQuantRuns: (...args: unknown[]) => fetchRunsMock(...args),
  runQuantInvestigation: (...args: unknown[]) => runInvestigateMock(...args),
  fetchMcpInfo: (...args: unknown[]) => fetchMcpInfoMock(...args),
  adoptShadowCandidate: vi.fn().mockResolvedValue({ ok: true }),
}));

describe("Stage 24C — Quant Investigator & Read-Only MCP UI", () => {
  beforeEach(() => {
    fetchRunsMock.mockReset();
    runInvestigateMock.mockReset();
    fetchMcpInfoMock.mockReset();
  });

  it("renders Quant Investigator iterations, pin button, and gates SHADOW adoption", async () => {
    const onPinWidget = vi.fn();
    const run: QuantResearchRunView = {
      run_id: "qrun-1",
      goal: "Импульс SBER",
      status: "COMPLETED",
      verdict: "NO_ROBUST_EDGE",
      iterations: [
        {
          iteration: 1,
          hypothesis: "Базовый скан",
          search_params: {},
          funnel_summary: {},
          bottleneck_code: "COST_DOMINATED",
          bottleneck_diagnosis: "Издержки съедают прибыль",
          best_strategy: "orb_rvol",
          best_ticker: "SBER",
          best_timeframe: "1h",
          oos_trades: 12,
          oos_net_pnl_rub: "-1500.00",
          oos_expectancy_r: "-0.12",
          fees_to_gross_pct: "120.00",
          stress_2x_net_pnl_rub: "-4000.00",
          daily_t_stat: null,
          dsr_prob: null,
          verdict: "REJECTED_COSTS",
          filter_reasons: [],
        },
      ],
      comparison_rows: [
        {
          iteration: 1,
          strategy: "orb_rvol",
          ticker: "SBER",
          timeframe: "1h",
          oos_trades: 12,
          oos_net_pnl_rub: "-1500.00",
          oos_expectancy_r: "-0.12",
          stress_2x_net_pnl_rub: "-4000.00",
          fees_to_gross_pct: "120.00",
          max_dd_pct: "3.50",
          verdict: "REJECTED_COSTS",
          passes_filters: false,
        },
      ],
      pinnable_widget: {
        widget_id: "aiw-q-1",
        title: "Квант: SBER",
        renderer: "comparison_table",
        updated_at_utc: "2026-12-26T10:00:00Z",
        source_citations: [],
        payload: { columns: [], rows: [] },
      },
      adopt_shadow_candidate_id: null,
      summary: "Преимущество не подтверждено",
      execution_blocked: true,
      created_at: "2026-12-26T10:00:00Z",
    };
    fetchRunsMock.mockResolvedValue([run]);

    render(
      <QuantInvestigatorModal
        open
        brokerMode="paper"
        tradingHalted={false}
        onClose={vi.fn()}
        onPinWidget={onPinWidget}
      />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("quant-active-run")).toBeTruthy();
    });
    expect(screen.getByTestId("quant-iteration-1").textContent).toContain("COST_DOMINATED");
    expect((screen.getByTestId("quant-adopt-shadow-btn") as HTMLButtonElement).disabled).toBe(
      true,
    );

    fireEvent.click(screen.getByTestId("quant-pin-widget-btn"));
    expect(onPinWidget).toHaveBeenCalledWith(run.pinnable_widget);
  });

  it("renders MCP Server section with 12 read-only tools and placeholder token only", async () => {
    const tools = Array.from({ length: 12 }, (_, idx) => ({
      name: `tool_${idx + 1}`,
      description: `Read-only tool ${idx + 1}`,
      inputSchema: { type: "object" },
    }));
    const info: McpServerInfo = {
      endpoint_path: "/api/v1/mcp",
      protocol_version: "2025-03-26",
      server_name: "tradecursor-mcp-readonly",
      server_version: "1.0.0",
      read_only: true,
      execution_blocked: true,
      auth_header: "X-Session-Token",
      token_placeholder: "<TRADECURSOR_SESSION_TOKEN>",
      tools_count: 12,
      tools,
      resources: [],
    };
    fetchMcpInfoMock.mockResolvedValue(info);

    render(<McpServerSection />);

    await waitFor(() => {
      expect(screen.getByTestId("mcp-server-section")).toBeTruthy();
    });
    expect(screen.getByTestId("mcp-readonly-badge").textContent).toContain("AI-to-Money Wall");
    expect(screen.getByTestId("mcp-config-snippet").textContent).toContain(
      "<TRADECURSOR_SESSION_TOKEN>",
    );
    expect(screen.getByTestId("mcp-tool-tool_12")).toBeTruthy();
  });
});
