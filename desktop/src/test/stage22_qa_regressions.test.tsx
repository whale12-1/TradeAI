import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const apiMocks = vi.hoisted(() => ({
  cancelAllConditionalOrders: vi.fn(),
  cancelConditionalOrder: vi.fn(),
  downloadAuditExport: vi.fn(),
  fetchConditionalOrders: vi.fn(),
  fetchNews: vi.fn(),
  fetchRiskAudit: vi.fn(),
  domClickOrder: vi.fn(),
  domPreviewBracket: vi.fn(),
}));
vi.mock("../lib/api", () => apiMocks);

const exchangeMocks = vi.hoisted(() => ({ fetchExchangeSpec: vi.fn() }));
vi.mock("../lib/marketExchangeApi", () => exchangeMocks);

const executionMocks = vi.hoisted(() => ({
  fetchMaxLots: vi.fn(),
  createExecutionOrderDiff: vi.fn(),
}));
vi.mock("../lib/executionApi", () => executionMocks);

const bondMocks = vi.hoisted(() => ({ priceBondFromYtm: vi.fn() }));
vi.mock("../lib/bondOrderApi", () => bondMocks);

import { BottomPanel } from "../components/BottomPanel";

describe("Stage 22-QA desktop regressions", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.fetchNews.mockResolvedValue({ items: [], count: 0 });
    apiMocks.fetchConditionalOrders.mockResolvedValue({ orders: [], count: 0 });
    apiMocks.fetchRiskAudit.mockResolvedValue({ events: [], count: 0 });
    exchangeMocks.fetchExchangeSpec.mockResolvedValue({
      ticker: "SBER",
      board: "TQBR",
      asset_class: "moex_equity",
      lot_size: 10,
      price_step: "0.01",
      step_price: "0.01",
      point_value: "1",
      initial_margin_rub: null,
      clearing_windows_msk: [],
      price_limit_up: null,
      price_limit_down: null,
      open_interest: null,
      open_interest_delta: null,
      trading_status: null,
      is_discrete_auction: false,
      market_data_updated_at: null,
      market_data_stale: true,
      supported_time_in_force: ["DAY", "IOC", "FOK"],
      dlong: null,
      dshort: null,
    });
    executionMocks.fetchMaxLots.mockResolvedValue({
      ticker: "SBER",
      account_id: "paper-default",
      max_buy_lots: 135,
      max_sell_lots: 92,
      max_buy_margin_lots: null,
      max_sell_margin_lots: null,
      dlong: null,
      dshort: null,
      dlong_min: null,
      dshort_min: null,
      data_status: "ok",
    });
  });

  it("expands the bottom panel when DOM Pro opens so its ladder keeps vertical room", async () => {
    const { container } = render(
      <BottomPanel
        ticker="SBER"
        orderbook={null}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
        enabledModules={null}
      />,
    );
    const section = container.querySelector("section");
    expect(section?.className).toContain("h-[232px]");

    fireEvent.click(screen.getByTestId("bottom-tab-orderbook"));
    fireEvent.click(await screen.findByTestId("toggle-dom-pro-btn"));

    expect(await screen.findByTestId("dom-pro-panel")).toBeInTheDocument();
    expect(section?.className).toContain("h-[390px]");
    expect(screen.getByTestId("bottom-panel-expand-btn")).toHaveAttribute(
      "aria-label",
      "Свернуть панель",
    );
  });
});
