import { createRef } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import appSrc from "../App.tsx?raw";
import {
  Badge,
  Button,
  IconButton,
  Input,
  SegmentedControl,
  Select,
} from "../components/ui";
import { BottomPanel } from "../components/BottomPanel";
import { CopilotPanel } from "../components/CopilotPanel";
import { TopBar } from "../components/TopBar";
import type { CopilotMessageView, OrderDiffView } from "../types/api";

const COMPONENT_SOURCES = import.meta.glob("../components/**/*.{ts,tsx}", {
  query: "?raw",
  import: "default",
  eager: true,
}) as Record<string, string>;

const SAMPLE_DIFF: OrderDiffView = {
  id: "diff-16b-1",
  broker_mode: "paper",
  ticker: "SBER",
  ticker_name: "Сбербанк",
  sector: "Финансы",
  side: "buy",
  order_type: "LIMIT",
  limit_price: "284.00",
  lots: 1,
  quantity: 10,
  lot_size: 10,
  entry_price: "284.00",
  stop_loss: "280.00",
  take_profit: "294.00",
  notional_rub: "2840.00",
  commission_rub: "1.42",
  total_cash_impact_rub: "2841.42",
  potential_profit_rub: "100.00",
  risk_rub: "40.00",
  risk_pct: "0.01",
  stop_distance_pct: "-1.41",
  take_distance_pct: "3.52",
  risk_reward_ratio: "2.50",
  source: "manual",
  reason: "Тест",
  status: "DRAFT",
  verdict: "OK",
  before: {
    cash_rub: "1000000.00",
    position_lots: 0,
    position_qty: 0,
    position_value_rub: "0.00",
    ticker_weight_pct: "0.00",
    sector_weight_pct: "0.00",
  },
  after: {
    cash_rub: "997158.58",
    position_lots: 1,
    position_qty: 10,
    position_value_rub: "2840.00",
    ticker_weight_pct: "0.28",
    sector_weight_pct: "0.28",
  },
  checks: [{ code: "CASH_CHECK", severity: "OK", message: "OK" }],
  execution: null,
  created_at: "2026-12-20T12:00:00Z",
  updated_at: "2026-12-20T12:00:00Z",
  executed_at: null,
    time_in_force: "DAY",
};

describe("Stage 16B: Obsidian UI Kit, Viewport & Legacy Theme Purge", () => {
  it("renders UI Kit primitives cleanly on neutral obsidian tokens", () => {
    const onSeg = vi.fn();
    render(
      <div>
        <Button variant="primary" data-testid="ui-btn-primary">
          Primary
        </Button>
        <Button variant="danger" data-testid="ui-btn-danger">
          Danger
        </Button>
        <IconButton aria-label="Icon" data-testid="ui-icon-btn">
          X
        </IconButton>
        <Input placeholder="Search" data-testid="ui-input" />
        <Select data-testid="ui-select" defaultValue="a">
          <option value="a">A</option>
        </Select>
        <Badge variant="positive" data-testid="ui-badge">
          OK
        </Badge>
        <SegmentedControl
          value="all"
          onChange={onSeg}
          options={[
            { value: "all", label: "Все", testId: "seg-all" },
            { value: "stock", label: "Акции", testId: "seg-stock" },
          ]}
        />
      </div>,
    );

    expect(screen.getByTestId("ui-btn-primary").className).toContain("bg-[#FAFAFA]");
    expect(screen.getByTestId("ui-btn-danger").className).toContain("text-red-400");
    expect(screen.getByTestId("ui-icon-btn")).toBeInTheDocument();
    expect(screen.getByTestId("ui-input").className).toContain("bg-[#18181B]");
    expect(screen.getByTestId("ui-select").className).toContain("bg-[#18181B]");
    expect(screen.getByTestId("ui-badge").className).toContain("text-emerald-400");
    fireEvent.click(screen.getByTestId("seg-stock"));
    expect(onSeg).toHaveBeenCalledWith("stock");
  });

  it("enforces full-viewport overflow-hidden flex-col shell and StatusBar in App.tsx", () => {
    expect(appSrc).toContain("h-full max-h-screen w-full overflow-hidden flex flex-col flex-1 min-h-0 bg-[#09090B]");
    expect(appSrc).toContain('<main className="flex-1 min-h-0 flex flex-col overflow-hidden">');
    expect(appSrc).toContain("<StatusBar");
    expect(appSrc).toContain("leftSidebarOpen");
  });

  it("renders left and right panel collapse toggle buttons in TopBar", () => {
    const onToggleLeft = vi.fn();
    const onToggleCopilot = vi.fn();
    render(
      <TopBar
        portfolio={null}
        liveSummary={null}
        tradingHalted={false}
        killSwitchBusy={false}
        leftSidebarOpen={true}
        onToggleLeftSidebar={onToggleLeft}
        copilotOpen={true}
        onToggleCopilot={onToggleCopilot}
        onToggleKillSwitch={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByTestId("toggle-left-sidebar-btn"));
    fireEvent.click(screen.getByTestId("topbar-utility-menu-btn"));
    fireEvent.click(screen.getByTestId("utility-toggle-copilot-btn"));
    expect(onToggleLeft).toHaveBeenCalledTimes(1);
    expect(onToggleCopilot).toHaveBeenCalledTimes(1);
  });

  it("keeps DOM quick action buttons visible and moves secondary controls into settings popover", () => {
    render(
      <BottomPanel
        ticker="SBER"
        orderbook={null}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
        onFlattenPosition={vi.fn()}
        onReversePosition={vi.fn()}
        onCancelAllOrders={vi.fn()}
      />,
    );
    expect(screen.getByTestId("toggle-order-ticket-btn")).toBeVisible();
    expect(screen.getByTestId("btn-flatten-position")).toBeVisible();
    expect(screen.getByTestId("btn-reverse-position")).toBeVisible();
    expect(screen.getByTestId("btn-exec-cancel-all")).toBeVisible();
    expect(screen.getByTestId("dom-settings-btn")).toBeVisible();

    const popover = screen.getByTestId("dom-settings-popover");
    expect(popover.className).toContain("hidden");
    fireEvent.click(screen.getByTestId("dom-settings-btn"));
    expect(popover.className).not.toContain("hidden");
  });

  it("hides duplicate 'Показать уровни на графике' button when OrderDiffCard is present", () => {
    const msg: CopilotMessageView = {
      id: "m-1",
      role: "assistant",
      content: "Черновик готов",
      mentions: [],
      tool_trace: [],
      order_diff: SAMPLE_DIFF,
      attachment_meta: null,
      chart_annotations: [
        {
          kind: "level",
          price: "280.00",
          label: "Поддержка",
          color: "#22C55E",
        },
      ],
      provider: "fallback_deterministic",
      created_at: "2026-12-20T12:00:00Z",
    };

    render(
      <CopilotPanel
        open={true}
        activeTicker="SBER"
        timeframe="1d"
        hardware={null}
        mlStatus={null}
        inputRef={createRef<HTMLTextAreaElement>()}
        onClose={vi.fn()}
        messages={[msg]}
        onShowDiffOnChart={vi.fn()}
        onShowAnnotations={vi.fn()}
      />,
    );

    expect(screen.getByTestId("diff-show-chart-btn")).toBeInTheDocument();
    expect(screen.queryByTestId("copilot-show-annotations-btn")).not.toBeInTheDocument();
  });

  it("contains zero legacy slate/teal/cyan/sky utility classes in src/components/", () => {
    const forbidden =
      /\b(bg-slate-|text-slate-|border-slate-|bg-teal-|text-teal-|border-teal-|bg-cyan-|text-cyan-|border-cyan-|bg-sky-|border-sky-|text-sky-|accent-sky-|accent-teal-)\w*/g;
    const violations: string[] = [];
    for (const [filePath, text] of Object.entries(COMPONENT_SOURCES)) {
      const matches = text.match(forbidden);
      if (matches && matches.length > 0) {
        violations.push(`${filePath}: ${matches.join(", ")}`);
      }
    }
    expect(Object.keys(COMPONENT_SOURCES).length).toBeGreaterThan(20);
    expect(violations).toEqual([]);
  });
});
