import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { ComponentProps } from "react";
import { DOCKVIEW_COMPONENTS } from "../components/workspace/WidgetRegistry";

vi.mock("../components/workspace/WorkspaceBridgeContext", () => ({
  useWorkspaceBridge: () => ({
    getWidgetConfig: () => undefined,
    activeTicker: "SBER",
    activeTimeframe: "1h",
    quotes: [],
    regimes: {},
    enabledModules: null,
  }),
}));
vi.mock("../components/CandleChart", () => ({
  CandleChart: ({ ticker }: { ticker: string }) => <span>{ticker}</span>,
}));
vi.mock("../lib/api", async (original) => ({
  ...await original<typeof import("../lib/api")>(),
  fetchCandles: vi.fn().mockResolvedValue([]),
}));

it("opens MultiChart from the chart widget and restores the single chart", async () => {
  const Chart = DOCKVIEW_COMPONENTS.chart;
  render(<Chart {...{ params: { instanceId: "chart-main" } } as ComponentProps<typeof Chart>} />);
  const toggle = screen.getByTestId("chart-multichart-toggle");
  expect(screen.queryByTestId("multichart-view")).not.toBeInTheDocument();
  fireEvent.click(toggle);
  expect(await screen.findByTestId("multichart-view")).toBeInTheDocument();
  await waitFor(() => expect(screen.getByTestId("multichart-companion")).toHaveTextContent("IMOEXF"));
  fireEvent.click(toggle);
  expect(screen.queryByTestId("multichart-view")).not.toBeInTheDocument();
  expect(screen.getByText("SBER")).toBeInTheDocument();
});
