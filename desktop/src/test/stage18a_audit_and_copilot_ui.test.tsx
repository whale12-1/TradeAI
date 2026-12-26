import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createRef } from "react";
import { describe, expect, it, vi } from "vitest";
import autopilotViewSrc from "../components/AutopilotView.tsx?raw";
import basisStripSrc from "../components/autopilot/AutopilotBasisStrip.tsx?raw";
import botRowSrc from "../components/autopilot/AutopilotBotRow.tsx?raw";
import riskBarSrc from "../components/autopilot/AutopilotRiskBar.tsx?raw";
import { AutopilotView } from "../components/AutopilotView";
import { CopilotPanel } from "../components/CopilotPanel";
import type { AutopilotStatus, CopilotMessageView, OrderDiffView } from "../types/api";

vi.mock("../lib/aiAdvisorApi", () => ({
  fetchPreTradeCoach: vi.fn((_req: unknown, signal?: AbortSignal) => new Promise(() => {
    signal?.addEventListener("abort", () => undefined, { once: true });
  })),
}));

vi.mock("../lib/api", () => ({
  captureActiveScreen: vi.fn(),
  submitCopilotFeedback: vi.fn(),
  createAutopilotBot: vi.fn(),
  deleteAutopilotBot: vi.fn(),
  deploySandboxBondsPreset: vi.fn(),
  deploySandboxCommoditiesPreset: vi.fn(),
  deploySandboxEquitiesPreset: vi.fn(),
  deploySandboxFortsPreset: vi.fn(),
  deploySandboxGlobalMacroPreset: vi.fn().mockResolvedValue({
    preset: "sandbox-global-macro",
    created_count: 3,
    total_bots: 3,
    bots: [],
  }),
  deploySandboxNeoIntradayPreset: vi.fn(),
  deploySandboxPairsPreset: vi.fn(),
  deploySandboxPortableAlphaPreset: vi.fn(),
  deploySandboxStructuralAlphaPreset: vi.fn(),
  deploySandboxTacticalNearTermPreset: vi.fn(),
  fetchAutopilotStatus: vi.fn(),
  fetchBasisRadar: vi.fn().mockResolvedValue({
    pairs: [],
    snapshots_count: 0,
    recent_snapshots: [],
    last_collected_at: null,
    note_ru: "",
  }),
  pauseAutopilot: vi.fn(),
  resumeAutopilot: vi.fn(),
  updateAutopilotBot: vi.fn(),
  updateAutopilotPortfolioRisk: vi.fn(),
}));

import { deploySandboxGlobalMacroPreset, fetchAutopilotStatus } from "../lib/api";

function makeBlockedForeignDiff(ticker = "MSTRF"): OrderDiffView {
  return {
    id: "diff-stale-mstrf",
    broker_mode: "paper",
    ticker,
    ticker_name: ticker,
    sector: "—",
    side: "buy",
    order_type: "MARKET",
    limit_price: null,
    lots: 10,
    quantity: 10,
    lot_size: 1,
    entry_price: "0.00",
    stop_loss: null,
    take_profit: null,
    notional_rub: "0.00",
    commission_rub: "0.00",
    total_cash_impact_rub: "0.00",
    potential_profit_rub: null,
    risk_rub: null,
    risk_pct: null,
    stop_distance_pct: null,
    take_distance_pct: null,
    risk_reward_ratio: null,
    verdict: "BLOCK",
    status: "DRAFT",
    checks: [
      {
        code: "SIZING_INVALID",
        severity: "BLOCK",
        message: `Инструмент ${ticker} недоступен для торговых заявок.`,
      },
    ],
    reason: "stale test",
    source: "copilot",
    before: {
      cash_rub: "500000.00",
      position_lots: 0,
      position_qty: 0,
      position_value_rub: "0.00",
      ticker_weight_pct: "0.00",
      sector_weight_pct: "0.00",
    },
    after: {
      cash_rub: "500000.00",
      position_lots: 10,
      position_qty: 10,
      position_value_rub: "0.00",
      ticker_weight_pct: "0.00",
      sector_weight_pct: "0.00",
    },
    execution: null,
    created_at: "2026-12-20T14:14:25Z",
    updated_at: "2026-12-20T14:14:25Z",
    executed_at: null,
    time_in_force: "DAY",
  };
}

describe("Stage 18A: Copilot MSTRF fix, Autopilot decomposition & Obsidian hygiene", () => {
  it("collapses stale foreign-ticker DRAFT/BLOCK OrderDiffCard until expanded", () => {
    const staleMsg: CopilotMessageView = {
      id: "msg-stale-1",
      role: "assistant",
      content: "Подготовлен черновик MSTRF",
      mentions: [],
      tool_trace: [],
      order_diff: makeBlockedForeignDiff("MSTRF"),
      attachment_meta: null,
      provider: "fallback_deterministic",
      created_at: "2026-12-20T14:14:25Z",
    };

    render(
      <CopilotPanel
        open
        activeTicker="SBER"
        timeframe="1d"
        hardware={null}
        mlStatus={null}
        inputRef={createRef<HTMLTextAreaElement>()}
        onClose={() => {}}
        messages={[staleMsg]}
      />,
    );

    expect(screen.getByTestId("stale-diff-collapsed-diff-stale-mstrf")).toBeInTheDocument();
    expect(screen.queryByText(/Инструмент MSTRF недоступен/)).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId("stale-diff-expand-diff-stale-mstrf"));
    expect(screen.getByText(/Инструмент MSTRF недоступен/)).toBeInTheDocument();
  });

  it("renders decomposed AutopilotView subcomponents and Глобал (SHADOW) button", async () => {
    const mockStatus: AutopilotStatus = {
      autopilot_paused: false,
      running: true,
      broker_mode: "tinvest_sandbox",
      live_blocked: false,
      kill_switch_active: false,
      started_at: "2026-12-21T10:00:00Z",
      last_cycle_at: "2026-12-21T19:00:00Z",
      uptime_sec: 120,
      cycles_count: 5,
      active_bots_count: 1,
      sandbox_auto_bots_count: 0,
      pending_exit_retries: [],
      portfolio_risk: {
        vol_target_enabled: true,
        target_annual_vol_pct: "12.00",
        max_vol_scale: "3.00",
        max_portfolio_heat_pct: "8.00",
        current_vol_scale: "1.0000",
        current_heat_pct: "0.00",
        cash_overlay_enabled: true,
        cash_overlay_ticker: "LQDT",
        cash_overlay_target_pct: "80.00",
        cash_overlay_blocked_live: false,
        allocation_mode: "risk_parity",
        allocation_weights: { gm_test_1: "1.0000" },
        allocation_multipliers: { gm_test_1: "1.0000" },
        equity_rub: "1000000.00",
        idle_cash_rub: "1000000.00",
        min_margin_buffer_rub: "200000.00",
        current_lqdt_rub: "0.00",
        target_lqdt_rub: "800000.00",
        rebalance_delta_rub: "800000.00",
        estimated_carry_annual_pct: "14.00",
      },
      forward_test: {
        active_trading_days: 3,
        target_days: 20,
        ready_for_review: false,
        frozen_at: "2026-12-21T12:00:00Z",
        signals_total: 4,
        orders_filled: 2,
        fill_rate_pct: null,
        avg_slippage_bps: null,
        e2c_filtered_count: 1,
      },
      bots: [
        {
          bot_id: "gm_test_1",
          name_ru: "Global Equity Vol Squeeze 1D",
          strategy_id: "volatility_squeeze",
          timeframe: "1d",
          tickers: ["SF_CONT", "NA_CONT"],
          execution_mode: "market_open",
          risk_pct: "1.00",
          tp_atr_mult: "5.0",
          sl_atr_mult: "2.0",
          time_exit_bars: 25,
          session_filter: "all",
          ml_mode: "off",
          ml_min_prob: "0.50",
          is_autopilot: true,
          mode: "SHADOW",
          daily_pnl_rub: "0.00",
          daily_stop_limit_rub: "5000.00",
          active_layers: ["E2C ≥ 4,00"],
          min_atr_to_cost_ratio: "4.0",
          allocation_weight: "0.2500",
          allocation_weight_pct: "25.00",
          risk_parity_multiplier: "1.0000",
          server_stop_active: false,
          broker_stop_order_id: null,
          open_position: null,
          fill_rate_pct: null,
          avg_slippage_bps: null,
          last_error: null,
          last_signal: null,
          updated_at: "2026-12-21T19:00:00Z",
          active_contracts: { SF_CONT: "SFH7" },
        },
      ],
      recent_events: [],
    };
    vi.mocked(fetchAutopilotStatus).mockResolvedValue(mockStatus);

    render(<AutopilotView brokerMode="tinvest_sandbox" killSwitchActive={false} />);

    await waitFor(() => {
      expect(screen.getByTestId("autopilot-portfolio-risk-bar")).toBeInTheDocument();
      expect(screen.getByTestId("autopilot-basis-radar")).toBeInTheDocument();
      expect(screen.getByTestId("autopilot-bot-row-gm_test_1")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId("autopilot-presets-dropdown-btn"));
    const globBtn = screen.getByTestId("autopilot-deploy-global-macro-btn");
    expect(globBtn).toHaveTextContent("Глобал (SHADOW)");
    fireEvent.click(globBtn);
    await waitFor(() => {
      expect(deploySandboxGlobalMacroPreset).toHaveBeenCalledTimes(1);
    });
  });

  it("keeps zero legacy slate/teal/cyan colors in AutopilotView and extracted components", () => {
    for (const content of [autopilotViewSrc, riskBarSrc, basisStripSrc, botRowSrc]) {
      expect(content).not.toMatch(/\b(slate|teal|cyan)-\d+/);
    }
  });
});
