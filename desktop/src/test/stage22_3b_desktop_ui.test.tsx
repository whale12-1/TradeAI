import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const apiMocks = vi.hoisted(() => ({
  domClickOrder: vi.fn(),
  domPreviewBracket: vi.fn(),
  fetchNews: vi.fn(async () => ({ items: [], count: 0 })),
}));

vi.mock("../lib/api", async () => ({
  ...(await vi.importActual<typeof import("../lib/api")>("../lib/api")),
  ...apiMocks,
  resolveApiBase: async () => "http://127.0.0.1:8765",
  resolveSessionToken: async () => "test-session-token",
}));

const pocketMocks = vi.hoisted(() => ({
  createPocketItem: vi.fn(async (item: unknown) => ({ id: "pocket-1", ...(item as object) })),
}));
vi.mock("../lib/pocketApi", () => ({
  listPocketItems: vi.fn(async () => ({ items: [], count: 0 })),
  createPocketItem: pocketMocks.createPocketItem,
  patchPocketItem: vi.fn(),
  deletePocketItem: vi.fn(),
  clearPocket: vi.fn(),
  validatePocket: vi.fn(),
  executePocket: vi.fn(),
}));

const executionMocks = vi.hoisted(() => ({
  fetchMaxLots: vi.fn(async () => ({
    ticker: "SBER",
    account_id: null,
    max_buy_lots: 100,
    max_sell_lots: 100,
    max_buy_margin_lots: null,
    max_sell_margin_lots: null,
    dlong: "0.17",
    dshort: "0.17",
    dlong_min: "0.17",
    dshort_min: "0.17",
    price: null,
    data_status: "ok",
  })),
  createExecutionOrderDiff: vi.fn(),
}));
vi.mock("../lib/executionApi", () => executionMocks);

const exchangeMocks = vi.hoisted(() => ({
  fetchMarketTransportStatus: vi.fn(),
  fetchExchangeSpec: vi.fn(),
}));
vi.mock("../lib/marketExchangeApi", () => exchangeMocks);

import { BottomPanel } from "../components/BottomPanel";
import { DomProPanel } from "../components/dom/DomProPanel";
import { MarketTransportIndicator } from "../components/market/MarketTransportIndicator";
import { StatusBar } from "../components/StatusBar";
import { TopBar } from "../components/TopBar";
import type {
  Orderbook,
  PocketItemInput,
  RiskLimits,
  SessionGuardStatus,
} from "../types/api";

const ORDERBOOK: Orderbook = {
  ticker: "SBER",
  bids: [{ price: "285.00", quantity: 10, total_rub: "285000.00" }],
  asks: [{ price: "285.40", quantity: 10, total_rub: "285400.00" }],
  spread_abs: "0.40",
  spread_pct: "0.14",
  updated_at: "2026-12-25T10:00:00Z",
  source: "moex",
};

const RISK_LIMITS: RiskLimits = {
  trading_halted: false,
  max_risk_per_trade_pct: "1.0",
  max_position_weight_pct: "25.0",
  max_position_pct: "25.0",
  daily_loss_limit_pct: "3.0",
  max_daily_loss_rub: "30000",
  max_trades_per_day: 8,
  cooldown_losses_trigger: 3,
  cooldown_minutes: 30,
  stock_commission_pct: "0.05",
  futures_commission_pct: "0.01",
  antitilt_enabled: true,
};

const EXCHANGE_SPEC = {
  ticker: "SBER",
  board: "TQBR",
  asset_class: "stock",
  lot_size: 10,
  price_step: "0.01",
  step_price: "0.01",
  point_value: "1",
  initial_margin_rub: null,
  clearing_windows_msk: [],
  price_limit_up: "320.00",
  price_limit_down: "250.00",
  open_interest: null,
  open_interest_delta: null,
  trading_status: "NORMAL_TRADING",
  is_discrete_auction: false,
  market_data_updated_at: "2026-12-25T10:00:00Z",
  market_data_stale: false,
  supported_time_in_force: ["DAY", "IOC", "FOK", "POST_ONLY"],
  dlong: "0.17",
  dshort: "0.17",
};

function makeSession(overrides?: Partial<SessionGuardStatus>): SessionGuardStatus {
  return {
    session: "MAIN",
    label_ru: "Основная торговая сессия",
    is_thin: false,
    is_open: true,
    minutes_to_close: 120,
    msk_time_iso: "2026-12-25T12:00:00+03:00",
    overnight_cash_hint: null,
    trades_today: 1,
    max_trades_per_day: 8,
    antitilt_enabled: true,
    cooldown_active: false,
    cooldown_until_utc: null,
    cooldown_remaining_seconds: 0,
    consecutive_losses: 0,
    cooldown_losses_trigger: 3,
    cooldown_minutes: 30,
    ...overrides,
  };
}

const BASE_TOP_BAR_PROPS = {
  portfolio: null,
  liveSummary: null,
  tradingHalted: false,
  killSwitchBusy: false,
  copilotOpen: false,
  onToggleKillSwitch: vi.fn(),
};

describe("Stage 22-3B master anti-tilt toggle", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("toggles antitilt_enabled OFF/ON with the audited reason and mutes the anti-tilt inputs", async () => {
    const onSaveRiskLimits = vi.fn().mockResolvedValue(undefined);
    render(
      <BottomPanel
        ticker="SBER"
        orderbook={ORDERBOOK}
        hardware={null}
        mlStatus={null}
        marketStats={undefined}
        events={[]}
        riskLimits={RISK_LIMITS}
        onSaveRiskLimits={onSaveRiskLimits}
        tradingHalted
      />,
    );

    fireEvent.click(screen.getByTestId("bottom-tab-journal"));

    // Enabled by default: no OFF badges, anti-tilt inputs editable, Kill Switch header intact.
    expect(screen.queryByTestId("antitilt-off-badge")).not.toBeInTheDocument();
    expect(screen.queryByTestId("antitilt-disabled-badge")).not.toBeInTheDocument();
    expect(screen.getByTestId("antitilt-toggle")).toHaveAttribute("aria-checked", "true");
    expect(screen.getByTestId("risk-limit-max-trades")).not.toBeDisabled();
    expect(screen.getByTestId("risk-limit-cooldown-losses")).not.toBeDisabled();
    expect(screen.getByText("HALT")).toBeInTheDocument();

    // Toggle OFF with an operator reason.
    fireEvent.change(screen.getByTestId("antitilt-reason-input"), {
      target: { value: "  Ручной контроль без анти-тильта  " },
    });
    fireEvent.click(screen.getByTestId("antitilt-toggle"));

    await waitFor(() => {
      expect(onSaveRiskLimits).toHaveBeenCalledWith({
        antitilt_enabled: false,
        antitilt_reason: "Ручной контроль без анти-тильта",
      });
    });

    expect(screen.getByTestId("antitilt-toggle")).toHaveAttribute("aria-checked", "false");
    expect(screen.getByTestId("antitilt-off-badge")).toHaveTextContent("Анти-тильт выкл.");
    expect(screen.getByTestId("antitilt-disabled-badge")).toHaveTextContent("Отключено");
    expect(screen.getByTestId("antitilt-max-trades-row")).toHaveAttribute(
      "data-antitilt-disabled",
      "true",
    );
    expect(screen.getByTestId("antitilt-cooldown-row").className).toContain("opacity-45");
    expect(screen.getByTestId("risk-limit-max-trades")).toBeDisabled();
    expect(screen.getByTestId("risk-limit-cooldown-losses")).toBeDisabled();
    expect(screen.getByTestId("risk-limit-cooldown-minutes")).toBeDisabled();
    expect(screen.getByTestId("antitilt-off-hint")).toHaveTextContent("Kill Switch");
    // The reason is consumed by the audit event and cleared afterwards.
    expect(screen.getByTestId("antitilt-reason-input")).toHaveValue("");
    // Kill Switch stays visibly active next to the muted anti-tilt badge.
    expect(screen.getByText("HALT")).toBeInTheDocument();

    // Toggle back ON with a new reason.
    fireEvent.change(screen.getByTestId("antitilt-reason-input"), {
      target: { value: "Возврат лимитов" },
    });
    fireEvent.click(screen.getByTestId("antitilt-toggle"));

    await waitFor(() => {
      expect(onSaveRiskLimits).toHaveBeenLastCalledWith({
        antitilt_enabled: true,
        antitilt_reason: "Возврат лимитов",
      });
    });

    expect(onSaveRiskLimits).toHaveBeenCalledTimes(2);
    expect(screen.queryByTestId("antitilt-off-badge")).not.toBeInTheDocument();
    expect(screen.queryByTestId("antitilt-disabled-badge")).not.toBeInTheDocument();
    expect(screen.getByTestId("antitilt-toggle")).toHaveAttribute("aria-checked", "true");
    expect(screen.getByTestId("risk-limit-max-trades")).not.toBeDisabled();
    expect(screen.getByTestId("risk-limit-cooldown-losses")).not.toBeDisabled();
  });

  it("suppresses the cooldown warning banner while anti-tilt is off and keeps Kill Switch", () => {
    const { rerender } = render(
      <TopBar
        {...BASE_TOP_BAR_PROPS}
        sessionStatus={makeSession({
          antitilt_enabled: true,
          cooldown_active: true,
          cooldown_remaining_seconds: 120,
        })}
      />,
    );

    expect(screen.getByTestId("cooldown-badge")).toHaveTextContent("Охлаждение 02:00");
    expect(screen.getByTestId("kill-switch-btn")).toBeInTheDocument();

    rerender(
      <TopBar
        {...BASE_TOP_BAR_PROPS}
        sessionStatus={makeSession({
          antitilt_enabled: false,
          cooldown_active: true,
          cooldown_remaining_seconds: 120,
        })}
      />,
    );

    expect(screen.queryByTestId("cooldown-badge")).not.toBeInTheDocument();
    expect(screen.queryByTestId("cooldown-modal")).not.toBeInTheDocument();
    expect(screen.getByTestId("kill-switch-btn")).toBeInTheDocument();
  });
});

describe("Stage 22-3B DOM Pro «В карман»", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    exchangeMocks.fetchExchangeSpec.mockResolvedValue(EXCHANGE_SPEC);
  });

  it("stages the DOM Pro parameters into Transaction Pocket and never fires broker mutations", async () => {
    const onStagePocket = vi.fn(async (item: PocketItemInput) => {
      await pocketMocks.createPocketItem(item);
    });
    render(
      <DomProPanel
        ticker="SBER"
        orderbook={ORDERBOOK}
        brokerMode="paper"
        tradingHalted={false}
        onStagePocket={onStagePocket}
      />,
    );

    await waitFor(() => {
      expect(exchangeMocks.fetchExchangeSpec).toHaveBeenCalledTimes(1);
    });

    fireEvent.click(screen.getByTestId("dom-pro-lots-5"));
    fireEvent.change(screen.getByTestId("dom-tif-select"), { target: { value: "IOC" } });
    await waitFor(() => {
      expect(screen.getByTestId("dom-tif-select")).toHaveValue("IOC");
    });

    fireEvent.click(screen.getByTestId("dom-pro-stage-pocket"));

    await waitFor(() => {
      expect(pocketMocks.createPocketItem).toHaveBeenCalledWith({
        ticker: "SBER",
        side: "buy",
        order_type: "LIMIT",
        lots: "5",
        price: "285.00",
        time_in_force: "IOC",
        note: "DOM Pro",
      });
    });

    expect(pocketMocks.createPocketItem).toHaveBeenCalledTimes(1);
    expect(apiMocks.domClickOrder).not.toHaveBeenCalled();
    expect(apiMocks.domPreviewBracket).not.toHaveBeenCalled();
    expect(executionMocks.createExecutionOrderDiff).not.toHaveBeenCalled();
  });

  it("respects the tinvest_readonly guard for staging", async () => {
    render(
      <DomProPanel
        ticker="SBER"
        orderbook={ORDERBOOK}
        brokerMode="tinvest_readonly"
        tradingHalted={false}
        onStagePocket={vi.fn()}
      />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("dom-max-buy")).toHaveTextContent("100");
    });
    expect(screen.getByTestId("dom-pro-stage-pocket")).toBeDisabled();
  });

  it("hides «В карман» when no staging handler is wired", async () => {
    render(
      <DomProPanel
        ticker="SBER"
        orderbook={ORDERBOOK}
        brokerMode="paper"
        tradingHalted={false}
      />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("dom-max-buy")).toHaveTextContent("100");
    });
    expect(screen.queryByTestId("dom-pro-stage-pocket")).not.toBeInTheDocument();
  });
});

describe("Stage 22-3B StatusBar transport telemetry", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("renders the readable Russian explanation for WSS_PROXY_UNSUPPORTED", async () => {
    exchangeMocks.fetchMarketTransportStatus.mockResolvedValue({
      feed_status: "broker",
      transport_mode: "rest",
      stream_connected: false,
      stream_reconnects: 2,
      last_fallback_reason: "WSS_PROXY_UNSUPPORTED",
      market_stream_connected: false,
      orders_stream_connected: false,
      last_push_ts_utc: null,
      reconnect_count: 2,
      fallback_reason: "WSS_PROXY_UNSUPPORTED",
      broker_degraded: true,
    });

    const { unmount } = render(
      <StatusBar
        brokerMode="tinvest_sandbox"
        wsConnected
        transportSlot={<MarketTransportIndicator />}
      />,
    );

    const indicator = await screen.findByTestId("transport-status");
    expect(indicator).toHaveTextContent("REST");
    expect(indicator).toHaveAttribute("title", expect.stringContaining("WSS_PROXY_UNSUPPORTED"));
    expect(screen.getByTestId("transport-fallback-hint")).toHaveTextContent(
      "Прокси не поддерживает WSS — активен REST-фоллбэк",
    );
    expect(screen.getByTestId("transport-degraded-badge")).toBeInTheDocument();

    unmount();
  });

  it("keeps unrelated fallback reasons free of the WSS hint", async () => {
    exchangeMocks.fetchMarketTransportStatus.mockResolvedValue({
      feed_status: "broker",
      transport_mode: "rest",
      stream_connected: false,
      stream_reconnects: 1,
      last_fallback_reason: "STREAM_FAILED",
      fallback_reason: "STREAM_FAILED",
      broker_degraded: true,
    });

    const { unmount } = render(
      <StatusBar
        brokerMode="paper"
        wsConnected
        transportSlot={<MarketTransportIndicator />}
      />,
    );

    await screen.findByTestId("transport-status");
    expect(screen.queryByTestId("transport-fallback-hint")).not.toBeInTheDocument();

    unmount();
  });
});
