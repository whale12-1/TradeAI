import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { McpServerSection } from "../components/settings/McpServerSection";
import type { McpServerInfo } from "../types/quantMcp";

const fetchMcpInfoMock = vi.fn();

vi.mock("../lib/quantMcpApi", () => ({
  fetchMcpInfo: (...args: unknown[]) => fetchMcpInfoMock(...args),
}));

describe("Stage 25C — Dual-Era MCP 2026-07-28 & stdio Bridge Settings UI", () => {
  beforeEach(() => {
    fetchMcpInfoMock.mockReset();
  });

  it("renders dual-era HTTP and stdio snippets with placeholders only and live counts", async () => {
    const tools = Array.from({ length: 13 }, (_, idx) => ({
      name: idx === 12 ? "search_research_documents" : `tool_${idx + 1}`,
      description: `Read-only tool ${idx + 1}`,
      inputSchema: { type: "object" },
      annotations: {
        readOnlyHint: true,
        destructiveHint: false,
        idempotentHint: true,
        openWorldHint: false,
      },
    }));
    const info: McpServerInfo = {
      endpoint_path: "/api/v1/mcp",
      protocol_version: "2026-07-28",
      protocol_versions: ["2026-07-28", "2025-11-25"],
      server_name: "tradecursor-mcp-readonly",
      server_display_name: "TradeCursor",
      server_version: "2.0.0",
      read_only: true,
      execution_blocked: true,
      auth_header: "X-Session-Token",
      token_placeholder: "<TRADECURSOR_SESSION_TOKEN>",
      tools_count: 13,
      tools,
      resources: [],
      resource_templates_count: 4,
      prompts_count: 4,
      stdio_command: "uv run python -m src.mcp.stdio_bridge",
    };
    fetchMcpInfoMock.mockResolvedValue(info);

    render(<McpServerSection />);
    await waitFor(() => {
      expect(screen.getByTestId("mcp-server-section")).toBeTruthy();
    });

    expect(screen.getByTestId("mcp-protocol-versions").textContent).toContain("2026-07-28");
    expect(screen.getByTestId("mcp-protocol-versions").textContent).toContain("2025-11-25");
    expect(screen.getByTestId("mcp-tools-count-badge").textContent).toContain("13 RO");
    expect(screen.getByTestId("mcp-prompts-count-badge").textContent).toContain("4");
    expect(screen.getByTestId("mcp-templates-count-badge").textContent).toContain("4");

    const httpText = screen.getByTestId("mcp-config-snippet").textContent ?? "";
    expect(httpText).toContain("<TRADECURSOR_SESSION_TOKEN>");
    expect(httpText).toContain("2026-07-28");

    fireEvent.click(screen.getByTestId("mcp-mode-stdio"));
    const stdioText = screen.getByTestId("mcp-stdio-snippet").textContent ?? "";
    expect(stdioText).toContain("src.mcp.stdio_bridge");
    expect(stdioText).toContain("<TRADECURSOR_SESSION_TOKEN>");
    expect(stdioText).toContain("<PATH_TO_BACKEND>");
  });
});
