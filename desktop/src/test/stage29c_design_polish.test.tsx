import { createRef } from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { CopilotPanel } from "../components/CopilotPanel";
import { AutopilotRiskBar } from "../components/autopilot/AutopilotRiskBar";
import { CandleChart } from "../components/CandleChart";
import type { CopilotMessageView } from "../types/api";

vi.mock("lightweight-charts", () => ({
  ColorType: { Solid: "solid" },
  CrosshairMode: { Normal: 0 },
  LineStyle: { Dashed: 2, Dotted: 1, Solid: 0 },
  createChart: () => ({
    addCandlestickSeries: () => ({
      setData: vi.fn(),
      setMarkers: vi.fn(),
      createPriceLine: () => ({ applyOptions: vi.fn() }),
      removePriceLine: vi.fn(),
      priceToCoordinate: () => null,
      coordinateToPrice: () => null,
    }),
    addHistogramSeries: () => ({ setData: vi.fn() }),
    addLineSeries: () => ({ setData: vi.fn(), applyOptions: vi.fn() }),
    priceScale: () => ({ applyOptions: vi.fn() }),
    timeScale: () => ({
      applyOptions: vi.fn(),
      fitContent: vi.fn(),
      setVisibleLogicalRange: vi.fn(),
      subscribeVisibleTimeRangeChange: vi.fn(),
      unsubscribeVisibleTimeRangeChange: vi.fn(),
      subscribeVisibleLogicalRangeChange: vi.fn(),
      unsubscribeVisibleLogicalRangeChange: vi.fn(),
      timeToCoordinate: () => null,
      coordinateToTime: () => null,
    }),
    subscribeCrosshairMove: vi.fn(),
    subscribeClick: vi.fn(),
    applyOptions: vi.fn(),
    removeSeries: vi.fn(),
    remove: vi.fn(),
  }),
}));

describe("Stage 29C — Obsidian design polish, Copilot ergonomics & toolbar decluttering", () => {
  it("suppresses duplicate header in embedded CopilotPanel and hides stacked quick prompts once messages exist", () => {
    const inputRef = createRef<HTMLTextAreaElement>();
    const ctx = {
      workspace: "trading" as const,
      activeTicker: "SBER",
      summaryLine: "SBER · 1D · Paper",
      quickPrompts: ["Разбери стакан SBER", "Проверь риск по SBER", "Оцени уровни SBER"] as [
        string,
        string,
        string,
      ],
    };

    const { rerender } = render(
      <CopilotPanel
        open
        embedded
        activeTicker="SBER"
        timeframe="1d"
        hardware={null}
        mlStatus={null}
        inputRef={inputRef}
        onClose={vi.fn()}
        messages={[]}
        workspaceAiContext={ctx}
        onPopOut={vi.fn()}
      />,
    );

    // Duplicate "AI Copilot" title row is suppressed in embedded mode.
    expect(screen.queryByText("Ctrl+K")).toBeNull();
    expect(screen.getByTestId("copilot-popout-btn")).toBeInTheDocument();
    expect(screen.getByTestId("copilot-messages-scroll")).toBeInTheDocument();
    // Empty state still displays quick prompts.
    expect(screen.getByTestId("copilot-quick-prompts")).toBeInTheDocument();

    const msgs: CopilotMessageView[] = [
      {
        id: "m1",
        role: "user",
        content: "Что по SBER?",
        mentions: [],
        tool_trace: [],
        order_diff: null,
        attachment_meta: null,
        provider: null,
        created_at: "2026-12-26T12:00:00Z",
      },
      {
        id: "m2",
        role: "assistant",
        content: "Торгуется у сопротивления.",
        mentions: [],
        tool_trace: [],
        order_diff: null,
        attachment_meta: null,
        provider: "fallback",
        created_at: "2026-12-26T12:00:01Z",
      },
    ];

    rerender(
      <CopilotPanel
        open
        embedded
        activeTicker="SBER"
        timeframe="1d"
        hardware={null}
        mlStatus={null}
        inputRef={inputRef}
        onClose={vi.fn()}
        messages={msgs}
        workspaceAiContext={ctx}
      />,
    );

    // Stacked quick prompts are hidden by default once a conversation starts.
    expect(screen.queryByTestId("copilot-quick-prompts")).toBeNull();
    const toggle = screen.getByTestId("copilot-toggle-prompts-btn");
    fireEvent.click(toggle);
    expect(screen.getByTestId("copilot-quick-prompts")).toBeInTheDocument();
  });

  it("groups Autopilot presets into a single Obsidian dropdown with live/ro blocks", () => {
    const onPortable = vi.fn();
    const onTactical = vi.fn();
    const onStructural = vi.fn();

    const { rerender } = render(
      <AutopilotRiskBar
        status={null}
        busy={false}
        isLiveBlocked={false}
        isReadOnlyBlocked={false}
        onSetVolTarget={vi.fn()}
        onSetAllocationMode={vi.fn()}
        onToggleCashOverlay={vi.fn()}
        onDeployEquitiesPreset={vi.fn()}
        onDeployPairsPreset={vi.fn()}
        onDeployCommoditiesPreset={vi.fn()}
        onDeployPortableAlphaPreset={onPortable}
        onDeployTacticalPreset={onTactical}
        onDeployStructuralPreset={onStructural}
      />,
    );

    expect(screen.queryByTestId("autopilot-presets-menu")).toBeNull();
    fireEvent.click(screen.getByTestId("autopilot-presets-dropdown-btn"));
    expect(screen.getByTestId("autopilot-presets-menu")).toBeInTheDocument();
    expect(screen.getByTestId("tactical-shadow-badge")).toHaveTextContent("SHADOW · Анти-слив");

    fireEvent.click(screen.getByTestId("autopilot-deploy-tactical-btn"));
    expect(onTactical).toHaveBeenCalledTimes(1);

    rerender(
      <AutopilotRiskBar
        status={null}
        busy={false}
        isLiveBlocked
        isReadOnlyBlocked={false}
        onSetVolTarget={vi.fn()}
        onSetAllocationMode={vi.fn()}
        onToggleCashOverlay={vi.fn()}
        onDeployEquitiesPreset={vi.fn()}
        onDeployPairsPreset={vi.fn()}
        onDeployCommoditiesPreset={vi.fn()}
        onDeployPortableAlphaPreset={onPortable}
        onDeployTacticalPreset={onTactical}
        onDeployStructuralPreset={onStructural}
      />,
    );

    fireEvent.click(screen.getByTestId("autopilot-presets-dropdown-btn"));
    expect(screen.getByTestId("autopilot-deploy-portable-alpha-btn")).toBeDisabled();
    expect(screen.getByTestId("autopilot-deploy-tactical-btn")).toBeDisabled();
    expect(screen.getByTestId("autopilot-deploy-structural-btn")).toBeDisabled();
  });

  it("collapses CandleChart secondary tools into «Инструменты ▾» menu on narrow panes", () => {
    const origRo = globalThis.ResizeObserver;
    const callbacks: Array<(entries: Array<{ contentRect: { width: number; height: number } }>) => void> = [];
    class FakeRO {
      constructor(cb: (entries: Array<{ contentRect: { width: number; height: number } }>) => void) {
        callbacks.push(cb);
      }
      observe() {
        // noop
      }
      disconnect() {
        // noop
      }
    }
    (globalThis as unknown as { ResizeObserver: unknown }).ResizeObserver = FakeRO;

    try {
      render(
        <CandleChart
          ticker="SBER"
          quote={null}
          timeframe="1d"
          candles={[]}
          loading={false}
          error={null}
          onChangeTimeframe={vi.fn()}
        />,
      );

      act(() => {
        for (const cb of callbacks) {
          cb([{ contentRect: { width: 420, height: 320 } }]);
        }
      });

      const overflowBtn = screen.getByTestId("chart-tools-overflow-btn");
      expect(overflowBtn).toBeInTheDocument();
      expect(screen.queryByTestId("chart-risk-first-btn")).toBeNull();

      fireEvent.click(overflowBtn);
      expect(screen.getByTestId("chart-tools-overflow-menu")).toBeInTheDocument();
      expect(screen.getByTestId("chart-risk-first-btn")).toBeInTheDocument();
      expect(screen.getByTestId("chart-ruler-btn")).toBeInTheDocument();
      expect(screen.getByTestId("chart-tools-btn")).toBeInTheDocument();
      expect(screen.getByTestId("chart-export-png")).toBeInTheDocument();
    } finally {
      (globalThis as unknown as { ResizeObserver: unknown }).ResizeObserver = origRo;
    }
  });
});
