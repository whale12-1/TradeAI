import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { OptionsView } from "../components/options/OptionsView";
import type {
  OptionChainResponse,
  OptionPresetResponse,
  OptionStrategyAnalysis,
  OptionStrategyRiskPreview,
} from "../types/options";

const mockChain: OptionChainResponse = {
  underlying: "Si",
  label_ru: "USD/RUB (Si)",
  underlying_asset: "SiH7",
  model: "BLACK_76",
  board: "ROPD",
  source: "moex_iss_ropd",
  source_status: "live",
  error_ru: null,
  expiry_date: "2027-01-21",
  expirations: ["2027-01-21", "2027-02-18"],
  dte_days: 31,
  underlying_price: "84500.0000",
  central_strike: "84500.0000",
  point_value: "1.0000",
  atm_iv_pct: "24.50",
  skew_25d_pct: "3.20",
  put_call_oi_ratio: "1.45",
  rows: [
    {
      strike: "83000.0000",
      is_atm: false,
      call: {
        ticker: "Si83000BA7",
        option_type: "CALL",
        bid: "2900.0000",
        ask: "2960.0000",
        last: "2930.0000",
        mark_price: "2930.0000",
        settle_price: "2930.0000",
        oi: 120,
        volume: 20,
        iv_pct: "25.10",
        delta: "0.6200",
        gamma: "0.000040",
        vega: "85.0000",
        theta: "-28.0000",
        rho: "-12.0000",
        theoretical_price: "2930.0000",
        im_seller: "7000.00",
        im_buyer: "2930.00",
      },
      put: {
        ticker: "Si83000MA7",
        option_type: "PUT",
        bid: "1390.0000",
        ask: "1440.0000",
        last: "1415.0000",
        mark_price: "1415.0000",
        settle_price: "1415.0000",
        oi: 260,
        volume: 35,
        iv_pct: "26.20",
        delta: "-0.3800",
        gamma: "0.000040",
        vega: "85.0000",
        theta: "-26.0000",
        rho: "-8.0000",
        theoretical_price: "1415.0000",
        im_seller: "6100.00",
        im_buyer: "1415.00",
      },
    },
    {
      strike: "84500.0000",
      is_atm: true,
      call: {
        ticker: "Si84500BA7",
        option_type: "CALL",
        bid: "1980.0000",
        ask: "2020.0000",
        last: "2000.0000",
        mark_price: "2000.0000",
        settle_price: "2000.0000",
        oi: 340,
        volume: 95,
        iv_pct: "24.50",
        delta: "0.5000",
        gamma: "0.000050",
        vega: "98.0000",
        theta: "-32.0000",
        rho: "-9.0000",
        theoretical_price: "2000.0000",
        im_seller: "6500.00",
        im_buyer: "2000.00",
      },
      put: {
        ticker: "Si84500MA7",
        option_type: "PUT",
        bid: "1960.0000",
        ask: "2010.0000",
        last: "1985.0000",
        mark_price: "1985.0000",
        settle_price: "1985.0000",
        oi: 410,
        volume: 110,
        iv_pct: "24.50",
        delta: "-0.4900",
        gamma: "0.000050",
        vega: "98.0000",
        theta: "-31.0000",
        rho: "-9.0000",
        theoretical_price: "1985.0000",
        im_seller: "6500.00",
        im_buyer: "1985.00",
      },
    },
  ],
  smile: [
    { strike: "83000.0000", iv_pct: "26.20", call_iv_pct: "25.10", put_iv_pct: "26.20" },
    { strike: "84500.0000", iv_pct: "24.50", call_iv_pct: "24.50", put_iv_pct: "24.50" },
    { strike: "86000.0000", iv_pct: "23.00", call_iv_pct: "23.00", put_iv_pct: "23.40" },
  ],
  updated_at: "2026-12-21T10:00:00Z",
};

const mockAnalysis: OptionStrategyAnalysis = {
  underlying_price: "84500.0000",
  iv_shift_pct: "0.00",
  model: "BLACK_76",
  nearest_expiry: "2027-01-21",
  dte_days: 31,
  net_premium_rub: "-2020.00",
  net_delta: "0.5000",
  net_gamma: "0.000050",
  net_vega: "98.00",
  net_theta: "-32.00",
  net_rho: "-9.00",
  max_profit_rub: null,
  max_loss_rub: "-2020.00",
  breakevens: ["86520.00"],
  margin_estimate_rub: "2020.00",
  has_uncovered_short: false,
  payoff_curve: [
    { underlying_price: "78000.0000", expiry_pnl_rub: "-2020.00", t0_pnl_rub: "-1500.00", half_life_pnl_rub: "-1800.00" },
    { underlying_price: "84500.0000", expiry_pnl_rub: "-2020.00", t0_pnl_rub: "0.00", half_life_pnl_rub: "-900.00" },
    { underlying_price: "92000.0000", expiry_pnl_rub: "5480.00", t0_pnl_rub: "5600.00", half_life_pnl_rub: "5520.00" },
  ],
};

const mockRiskVerdict: OptionStrategyRiskPreview = {
  verdict: "ALLOW",
  checks: [{ code: "RISK_OK", severity: "OK", message: "Конструкция укладывается в лимиты риска." }],
  margin_estimate_rub: "2020.00",
  max_loss_rub: "-2020.00",
  max_profit_rub: null,
  risk_budget_rub: "20000.00",
  has_uncovered_short: false,
  execution_blocked: true,
  note_ru: "Предпросмотр риска выполнен локально.",
};

const mockPreset: OptionPresetResponse = {
  preset: "iron_condor",
  underlying: "Si",
  expiry_date: "2027-01-21",
  model: "BLACK_76",
  underlying_price: "84500.0000",
  legs: [
    {
      option_type: "CALL",
      side: "BUY",
      strike: "84500.0000",
      expiry_date: "2027-01-21",
      premium: "2020.0000",
      iv_pct: "24.50",
      quantity: 1,
      point_value: "1.0000",
    },
  ],
  underlying_leg: null,
  catalog: [],
};

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return {
    ...actual,
    fetchOptionChain: vi.fn(async (underlying: string, expiry?: string | null) => ({
      ...mockChain,
      underlying,
      expiry_date: expiry ?? mockChain.expiry_date,
    })),
    fetchOptionPreset: vi.fn(async () => mockPreset),
    analyzeOptionStrategyApi: vi.fn(async () => mockAnalysis),
    previewOptionStrategyRiskApi: vi.fn(async () => mockRiskVerdict),
  };
});

import { fetchOptionChain, previewOptionStrategyRiskApi } from "../lib/api";

describe("Stage 18B Options Desk UI", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("renders chain, switches underlying/expiry, adds leg via +B, renders SVGs and previews risk", async () => {
    render(<OptionsView />);

    await waitFor(() => {
      expect(screen.getByTestId("option-chain-table")).toBeInTheDocument();
      expect(screen.getByTestId("chain-row-84500.0000")).toBeInTheDocument();
    });

    // IV Smile SVG rendered
    expect(screen.getByTestId("iv-smile-svg")).toBeInTheDocument();

    // Switch underlying tab
    fireEvent.click(screen.getByTestId("underlying-tab-BR"));
    await waitFor(() => {
      expect(fetchOptionChain).toHaveBeenCalledWith("BR", undefined, expect.any(AbortSignal));
    });

    // Switch expiry tab
    fireEvent.click(screen.getByTestId("expiry-tab-2027-02-18"));
    await waitFor(() => {
      expect(fetchOptionChain).toHaveBeenCalledWith("BR", "2027-02-18", expect.any(AbortSignal));
    });

    // Click +B on ATM call -> adds leg into Strategy Builder & renders Payoff SVG
    fireEvent.click(screen.getByTestId("add-call-buy-84500.0000"));
    await waitFor(() => {
      expect(screen.getByTestId("strategy-leg-0")).toBeInTheDocument();
      expect(screen.getByTestId("payoff-profile-svg")).toBeInTheDocument();
    });

    // Click "Проверить риск" -> shows ALLOW verdict card
    fireEvent.click(screen.getByTestId("strategy-preview-risk-btn"));
    await waitFor(() => {
      expect(previewOptionStrategyRiskApi).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId("strategy-risk-badge")).toHaveTextContent("ALLOW");
    });
  });
});
