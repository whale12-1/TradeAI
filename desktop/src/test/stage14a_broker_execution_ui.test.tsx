import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ConditionalOrdersModal } from "../components/ConditionalOrdersModal";
import { ConnectBrokerModal } from "../components/ConnectBrokerModal";
import { LeftSidebar } from "../components/LeftSidebar";
import { TopBar } from "../components/TopBar";
import type { BrokerStatus, PortfolioSummary } from "../types/api";

const samplePortfolio: PortfolioSummary = {
  broker_mode: "paper",
  account_id: "paper-default",
  account_name: "Бумажный счёт",
  cash_rub: "500000.00",
  positions_value_rub: "400000.00",
  total_equity_rub: "900000.00",
  daily_pnl_rub: "1500.00",
  daily_pnl_pct: "0.17",
  unrealized_pnl_rub: "2500.00",
  commission_rate_pct: "0.05",
  trading_halted: false,
  liquid_portfolio_rub: "900000.00",
  starting_margin_rub: "50000.00",
  minimal_margin_rub: "25000.00",
  free_margin_rub: "850000.00",
  leverage_ratio: "0.44",
  variation_margin_rub: "1200.00",
  accrued_interest_rub: "350.00",
  margin_enabled: true,
  positions: [],
  updated_at: "2026-12-20T10:00:00Z",
};

describe("Stage 14A UI", () => {
  it("shows server venue badge by default in tinvest_sandbox and allows switching to local", () => {
    render(
      <ConditionalOrdersModal
        open
        initialTicker="SBER"
        referencePrice="285.00"
        brokerMode="tinvest_sandbox"
        onClose={vi.fn()}
      />,
    );
    expect(screen.getByTestId("conditional-venue-badge")).toHaveTextContent("Серверная (брокер)");
    fireEvent.click(screen.getByTestId("cond-venue-local"));
    expect(screen.getByTestId("conditional-venue-badge")).toHaveTextContent("Локальная (терминал)");
    fireEvent.click(screen.getByTestId("cond-venue-server"));
    expect(screen.getByTestId("conditional-venue-badge")).toHaveTextContent("Серверная (брокер)");
  });

  it("renders margin, free GO, leverage, variation margin, and NKD in LeftSidebar portfolio", () => {
    render(
      <LeftSidebar
        quotes={[]}
        portfolio={samplePortfolio}
        brokerMode="paper"
        activeTicker="SBER"
        resetBusy={false}
        onSelectTicker={vi.fn()}
        onResetPaper={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByTestId("tab-portfolio"));
    expect(screen.getByTestId("portfolio-margin-metrics")).toBeInTheDocument();
    expect(screen.getByTestId("portfolio-free-margin")).toHaveTextContent("850");
    expect(screen.getByTestId("portfolio-leverage")).toHaveTextContent("0,44×");
    expect(screen.getByTestId("portfolio-variation-margin")).toHaveTextContent("1");
    expect(screen.getByTestId("portfolio-nkd")).toHaveTextContent("350");
  });

  it("hides zero NKD in LeftSidebar portfolio when no bonds are held", () => {
    render(
      <LeftSidebar
        quotes={[]}
        portfolio={{ ...samplePortfolio, accrued_interest_rub: "0.00", variation_margin_rub: "0.00" }}
        brokerMode="paper"
        activeTicker="SBER"
        resetBusy={false}
        onSelectTicker={vi.fn()}
        onResetPaper={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByTestId("tab-portfolio"));
    expect(screen.getByTestId("portfolio-margin-metrics")).toBeInTheDocument();
    expect(screen.queryByTestId("portfolio-nkd")).not.toBeInTheDocument();
    expect(screen.queryByTestId("portfolio-variation-margin")).not.toBeInTheDocument();
  });

  it("shows LIVE indicator and reconciliation status button in TopBar", () => {
    const onReconcile = vi.fn();
    render(
      <TopBar
        brokerMode="tinvest_live"
        portfolio={samplePortfolio}
        liveSummary={null}
        hardware={null}
        tradingHalted={false}
        killSwitchBusy={false}
        wsConnected
        copilotOpen={false}
        onOpenConnectModal={vi.fn()}
        onToggleKillSwitch={vi.fn()}
        onFocusModelHub={vi.fn()}
        reconciliationStatus={{
          status: "DRIFT_DETECTED",
          last_reconciled_at: "2026-12-20T10:00:00Z",
          discrepancies_count: 2,
          trigger: "manual",
        }}
        onReconcile={onReconcile}
      />,
    );
    expect(screen.getByTestId("connect-broker-btn")).toHaveTextContent("LIVE (РЕАЛЬНЫЕ ДЕНЬГИ)");
    expect(screen.getByTestId("reconcile-status-label")).toHaveTextContent("Сверка: 2");
    fireEvent.click(screen.getByTestId("reconcile-status-btn"));
    expect(onReconcile).toHaveBeenCalledTimes(1);
  });

  it("enforces 2-step LIVE confirm phrase in ConnectBrokerModal", async () => {
    const onSwitchMode = vi.fn().mockResolvedValue(undefined);
    const status: BrokerStatus = {
      mode: "paper",
      available_modes: ["paper", "tinvest_sandbox", "tinvest_readonly", "tinvest_live"],
      allow_live_trading: true,
      tinvest: null,
    };
    render(
      <ConnectBrokerModal
        open
        brokerStatus={status}
        onClose={vi.fn()}
        onConnect={vi.fn()}
        onSwitchMode={onSwitchMode}
      />,
    );
    fireEvent.click(screen.getByTestId("mode-option-tinvest_live"));
    expect(screen.getByTestId("live-mode-confirmation")).toBeInTheDocument();

    fireEvent.change(screen.getByTestId("live-confirm-phrase-input"), {
      target: { value: "YES" },
    });
    fireEvent.submit(screen.getByTestId("connect-broker-modal").querySelector("form")!);
    expect(onSwitchMode).not.toHaveBeenCalled();
    expect(await screen.findByRole("alert")).toHaveTextContent("LIVE");

    fireEvent.change(screen.getByTestId("live-confirm-phrase-input"), {
      target: { value: "LIVE" },
    });
    fireEvent.submit(screen.getByTestId("connect-broker-modal").querySelector("form")!);
    await waitFor(() => {
      expect(onSwitchMode).toHaveBeenCalledWith("tinvest_live", { confirm_phrase: "LIVE" });
    });
  });
});
