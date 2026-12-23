import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AccountMarginModal } from "../components/broker/AccountMarginModal";
import { TopBar } from "../components/TopBar";

const brokerMocks = vi.hoisted(() => ({
  fetchBrokerAccounts: vi.fn(),
  fetchMarginLimits: vi.fn(),
  selectBrokerAccount: vi.fn(),
}));

vi.mock("../lib/brokerAccountApi", () => brokerMocks);

describe("Stage 20B exchange UI", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    brokerMocks.fetchBrokerAccounts.mockResolvedValue([
      { account_id: "acc-1", name: "Основной", account_type: "BROKER", status: "OPEN", access_level: "FULL_ACCESS", is_active: true, opened_at: null },
      { account_id: "acc-2", name: "ИИС", account_type: "IIS", status: "OPEN", access_level: "FULL_ACCESS", is_active: false, opened_at: null },
    ]);
    brokerMocks.fetchMarginLimits.mockResolvedValue({
      account_id: "acc-1", mode: "tinvest_live", as_of: null, source: "tinvest",
      npr1_rub: null, npr2_rub: "0", uds_pct: "12.50", margin_sufficiency_ratio: null,
      margin_status: "MARGIN_CALL", leverage_ratio: "2.10", cash_t0_rub: "0", cash_t1_rub: null,
      free_cash_rub: "1000", blocked_go_rub: null, blocked_orders_rub: "25.50",
      variation_margin_rub: null, data_issues: ["FORTS_GO_UNAVAILABLE"],
    });
    brokerMocks.selectBrokerAccount.mockResolvedValue({ account_id: "acc-2", name: "ИИС", account_type: "IIS", status: "OPEN", access_level: "FULL_ACCESS", is_active: true, opened_at: null });
  });

  it("shows MARGIN_CALL, preserves zero, renders null as dash and switches a confirmed LIVE account", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const onAccountChanged = vi.fn().mockResolvedValue(undefined);
    render(<AccountMarginModal brokerMode="tinvest_live" onClose={vi.fn()} onAccountChanged={onAccountChanged} />);

    expect(await screen.findByText("Маржин-колл")).toBeInTheDocument();
    expect(screen.getByText("FORTS_GO_UNAVAILABLE")).toBeInTheDocument();
    expect(screen.getAllByText("—").length).toBeGreaterThan(0);
    expect(screen.getAllByText(/0,00/).length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole("button", { name: "Выбрать" }));
    await waitFor(() => expect(brokerMocks.selectBrokerAccount).toHaveBeenCalledWith("acc-2", expect.any(AbortSignal)));
    await waitFor(() => expect(onAccountChanged).toHaveBeenCalledTimes(1));
  });

  it("uses the existing TopBar balance block as the entry point and shows only an alert dot", () => {
    const onOpen = vi.fn();
    render(<TopBar portfolio={null} liveSummary={null} tradingHalted={false} killSwitchBusy={false} copilotOpen={false} onToggleKillSwitch={vi.fn()} onOpenAccountMargin={onOpen} marginStatus="CAUTION" showWindowControls={false} />);
    fireEvent.click(screen.getByTestId("topbar-account-margin"));
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("topbar-margin-alert")).toBeInTheDocument();
  });
});