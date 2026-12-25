import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("lightweight-charts", () => ({
  ColorType: { Solid: "solid" },
  CrosshairMode: { Normal: 0 },
  LineStyle: { Solid: 0, Dotted: 1, Dashed: 2 },
  createChart: vi.fn(() => ({
    addCandlestickSeries: vi.fn(() => ({
      setData: vi.fn(),
      setMarkers: vi.fn(),
      createPriceLine: vi.fn(() => ({ id: 1 })),
      removePriceLine: vi.fn(),
      coordinateToPrice: vi.fn(() => 285),
      priceToCoordinate: vi.fn(() => 120),
    })),
    addHistogramSeries: vi.fn(() => ({ setData: vi.fn() })),
    addLineSeries: vi.fn(() => ({ setData: vi.fn(), applyOptions: vi.fn() })),
    priceScale: vi.fn(() => ({ applyOptions: vi.fn() })),
    timeScale: vi.fn(() => ({
      fitContent: vi.fn(),
      applyOptions: vi.fn(),
      setVisibleLogicalRange: vi.fn(),
      subscribeVisibleTimeRangeChange: vi.fn(),
      subscribeVisibleLogicalRangeChange: vi.fn(),
      unsubscribeVisibleTimeRangeChange: vi.fn(),
      unsubscribeVisibleLogicalRangeChange: vi.fn(),
      timeToCoordinate: vi.fn(() => 100),
      logicalToCoordinate: vi.fn(() => 100),
    })),
    subscribeCrosshairMove: vi.fn(),
    subscribeClick: vi.fn(),
    applyOptions: vi.fn(),
    remove: vi.fn(),
  })),
}));

const apiMocks = vi.hoisted(() => ({
  fetchQuikScreener: vi.fn(),
  downloadScreenerCsv: vi.fn(),
  domClickOrder: vi.fn(),
  domPreviewBracket: vi.fn(),
  createOrderDiff: vi.fn(),
  previewRiskSize: vi.fn(),
}));

vi.mock("../lib/api", async () => ({
  ...(await vi.importActual<typeof import("../lib/api")>("../lib/api")),
  ...apiMocks,
  resolveApiBase: async () => "http://127.0.0.1:8765",
  resolveSessionToken: async () => "test-session-token",
}));

const screenerMocks = vi.hoisted(() => ({
  fetchScreenerFilterPresets: vi.fn(),
  createScreenerFilterPreset: vi.fn(),
  updateScreenerFilterPreset: vi.fn(),
  deleteScreenerFilterPreset: vi.fn(),
  validateScreenerFilterExpr: vi.fn(),
  fetchScreenerFormatRules: vi.fn(),
  createScreenerFormatRule: vi.fn(),
  updateScreenerFormatRule: vi.fn(),
  deleteScreenerFormatRule: vi.fn(),
}));
vi.mock("../lib/screenerApi", () => screenerMocks);

const proxyMocks = vi.hoisted(() => ({
  fetchProxySettings: vi.fn(),
  updateProxySettings: vi.fn(),
  testProxyConnection: vi.fn(),
}));
vi.mock("../lib/proxySettingsApi", () => proxyMocks);

const diagnosticsMocks = vi.hoisted(() => ({ downloadDiagnosticsBundle: vi.fn() }));
vi.mock("../lib/diagnosticsApi", () => diagnosticsMocks);

const exchangeMocks = vi.hoisted(() => ({
  fetchMarketTransportStatus: vi.fn(),
  fetchExchangeSpec: vi.fn(),
}));
vi.mock("../lib/marketExchangeApi", () => exchangeMocks);

const executionMocks = vi.hoisted(() => ({
  fetchMaxLots: vi.fn(),
  createExecutionOrderDiff: vi.fn(),
}));
vi.mock("../lib/executionApi", () => executionMocks);

import { CandleChart } from "../components/CandleChart";
import { DomProPanel } from "../components/dom/DomProPanel";
import { MarketScreenerView } from "../components/MarketScreenerView";
import { StatusBar } from "../components/StatusBar";
import { MarketTransportIndicator } from "../components/market/MarketTransportIndicator";
import { DiagnosticsSection } from "../components/settings/DiagnosticsSection";
import { ProxySettingsSection } from "../components/settings/ProxySettingsSection";
import type { Orderbook, ScreenerFilterPreset, ScreenerRow } from "../types/api";

const ORDERBOOK: Orderbook = {
  ticker: "SBER",
  bids: [{ price: "285.00", quantity: 1, total_rub: "28500" }],
  asks: [{ price: "285.40", quantity: 1, total_rub: "28540" }],
  spread_abs: "0.40",
  spread_pct: "0.14",
  updated_at: "2026-12-25T10:00:00Z",
  source: "moex",
};

const PRESET: ScreenerFilterPreset = {
  id: "p1",
  name: "Оборот",
  expr: "turnover_rub >= 500000000",
  created_at: "2026-12-25T10:00:00Z",
  updated_at: "2026-12-25T10:00:00Z",
};

function makeRow(overrides: Partial<ScreenerRow> & { ticker: string }): ScreenerRow {
  return {
    name: "Инструмент",
    asset_class: "stock",
    board: "TQBR",
    last_price: "285.40",
    change_pct: "1.25",
    turnover_rub: "600000000",
    spread_bps: "3.5",
    rvol: "1.20",
    vwap_dist_pct: "0.40",
    regime: "choppy_range",
    active_news_shock: false,
    ytm_pct: null,
    plugin_signals: {},
    ...overrides,
  };
}

function screenerResponse(rows: ScreenerRow[]) {
  return {
    rows,
    count: rows.length,
    total_count: rows.length,
    universe_counts: { stocks: rows.length, futures: 0, bonds: 0 },
    asset_class: "all",
    preset: "all",
    sort_by: "turnover_rub",
    sort_dir: "desc",
    filter_expr: null,
  };
}

function error422(message: string): Error & { status: number } {
  return Object.assign(new Error(message), { status: 422 });
}

function createDataTransfer(): DataTransfer {
  const store = new Map<string, string>();
  const transfer = {
    dropEffect: "none",
    effectAllowed: "all",
    files: [],
    items: [],
    get types() {
      return Array.from(store.keys());
    },
    setData(type: string, value: string) {
      store.set(type, value);
    },
    getData(type: string) {
      return store.get(type) ?? "";
    },
    clearData() {
      store.clear();
    },
    setDragImage: () => undefined,
  };
  return transfer as unknown as DataTransfer;
}

describe("Stage 22-2B desktop screener filters, drag-and-drop, proxy, diagnostics & push telemetry", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.fetchQuikScreener.mockResolvedValue(screenerResponse([makeRow({ ticker: "SBER" })]));
    apiMocks.domClickOrder.mockResolvedValue({ executed: false, diff: null });
    screenerMocks.fetchScreenerFilterPresets.mockResolvedValue({ filters: [PRESET], count: 1 });
    screenerMocks.validateScreenerFilterExpr.mockImplementation(async (expr: string) => ({
      valid: true,
      expr,
      fields_used: [],
      node_count: 1,
      max_depth: 1,
    }));
    screenerMocks.createScreenerFilterPreset.mockResolvedValue({ filter: PRESET });
    screenerMocks.updateScreenerFilterPreset.mockResolvedValue({ filter: PRESET });
    screenerMocks.deleteScreenerFilterPreset.mockResolvedValue({ deleted: true, id: "p1" });
    screenerMocks.fetchScreenerFormatRules.mockResolvedValue({ rules: [], count: 0 });
    screenerMocks.createScreenerFormatRule.mockResolvedValue({ rule: null });
    executionMocks.fetchMaxLots.mockResolvedValue(null);
    exchangeMocks.fetchExchangeSpec.mockResolvedValue({
      ticker: "SBER",
      board: "TQBR",
      asset_class: "stock",
      lot_size: 10,
      price_step: "0.01",
      step_price: "0.01",
      point_value: "0.01",
      initial_margin_rub: null,
      clearing_windows_msk: [],
      price_limit_up: null,
      price_limit_down: null,
      open_interest: null,
      open_interest_delta: null,
      trading_status: "N",
      is_discrete_auction: false,
      market_data_updated_at: null,
      market_data_stale: false,
      supported_time_in_force: ["DAY"],
      dlong: null,
      dshort: null,
    });
  });

  it("shows backend 422 formula errors inline and keeps filter_expr / filter_preset_id mutually exclusive", async () => {
    render(
      <MarketScreenerView
        activeTicker="IMOEX"
        onSelectTicker={vi.fn()}
        onOpenConditionalOrder={vi.fn()}
        onAskCopilot={vi.fn()}
      />,
    );
    await screen.findByTestId("screener-row-SBER");
    await screen.findByRole("option", { name: "Оборот" });
    expect(apiMocks.fetchQuikScreener).toHaveBeenCalledTimes(1);

    // 422 validation error: shown inline and no invalid screener query is fired.
    screenerMocks.validateScreenerFilterExpr.mockRejectedValueOnce(
      error422("Unknown screener field: 'bogus'."),
    );
    fireEvent.change(screen.getByTestId("screener-filter-expr-input"), {
      target: { value: "bogus > 1" },
    });
    fireEvent.click(screen.getByTestId("screener-filter-apply-btn"));
    const filterError = await screen.findByTestId("screener-filter-error");
    expect(filterError).toHaveTextContent("Формула отклонена сервером");
    expect(filterError).toHaveTextContent("Unknown screener field");
    expect(apiMocks.fetchQuikScreener).toHaveBeenCalledTimes(1);

    // Selecting a preset sends filter_preset_id only and clears the inline text.
    fireEvent.change(screen.getByTestId("screener-filter-preset-select"), {
      target: { value: "p1" },
    });
    await waitFor(() => expect(apiMocks.fetchQuikScreener).toHaveBeenCalledTimes(2));
    const presetArgs = apiMocks.fetchQuikScreener.mock.calls[1]?.[0] as Record<string, unknown>;
    expect(presetArgs).toMatchObject({ filter_preset_id: "p1" });
    expect("filter_expr" in presetArgs).toBe(false);
    expect(screen.getByTestId("screener-filter-expr-input")).toHaveValue("");

    // Editing text switches the active filter mode to filter_expr.
    fireEvent.change(screen.getByTestId("screener-filter-expr-input"), {
      target: { value: "change_pct > 2" },
    });
    fireEvent.click(screen.getByTestId("screener-filter-apply-btn"));
    await waitFor(() => {
      const lastArgs = apiMocks.fetchQuikScreener.mock.calls.at(-1)?.[0] as Record<string, unknown>;
      expect(lastArgs).toMatchObject({ filter_expr: "change_pct > 2" });
    });
    const lastArgs = apiMocks.fetchQuikScreener.mock.calls.at(-1)?.[0] as Record<string, unknown>;
    expect("filter_preset_id" in lastArgs).toBe(false);
    expect(screenerMocks.validateScreenerFilterExpr).toHaveBeenLastCalledWith(
      "change_pct > 2",
      expect.any(AbortSignal),
    );
  });

  it("manages saved presets (create/rename/delete) and exposes the backend field cheat-sheet", async () => {
    render(
      <MarketScreenerView
        activeTicker="IMOEX"
        onSelectTicker={vi.fn()}
        onOpenConditionalOrder={vi.fn()}
        onAskCopilot={vi.fn()}
      />,
    );
    await screen.findByTestId("screener-row-SBER");
    fireEvent.click(screen.getByTestId("screener-filters-btn"));
    await screen.findByTestId("screener-presets-modal");

    fireEvent.click(screen.getByTestId("screener-field-chip-change_pct"));
    fireEvent.click(screen.getByTestId("screener-field-chip-turnover_rub"));
    expect(screen.getByTestId("screener-preset-expr-input")).toHaveValue(
      "change_pct turnover_rub",
    );

    fireEvent.change(screen.getByTestId("screener-preset-name-input"), {
      target: { value: "Мой фильтр" },
    });
    fireEvent.change(screen.getByTestId("screener-preset-expr-input"), {
      target: { value: "change_pct > 2 AND turnover_rub >= 500000000" },
    });
    fireEvent.click(screen.getByTestId("screener-preset-create-btn"));
    await waitFor(() =>
      expect(screenerMocks.createScreenerFilterPreset).toHaveBeenCalledWith(
        { name: "Мой фильтр", expr: "change_pct > 2 AND turnover_rub >= 500000000" },
        expect.any(AbortSignal),
      ),
    );

    fireEvent.click(screen.getByTestId("screener-preset-edit-p1"));
    fireEvent.change(screen.getByTestId("screener-preset-edit-name-p1"), {
      target: { value: "Оборот 500 млн" },
    });
    fireEvent.click(screen.getByTestId("screener-preset-save-p1"));
    await waitFor(() =>
      expect(screenerMocks.updateScreenerFilterPreset).toHaveBeenCalledWith(
        "p1",
        { name: "Оборот 500 млн", expr: "turnover_rub >= 500000000" },
        expect.any(AbortSignal),
      ),
    );

    fireEvent.click(screen.getByTestId("screener-preset-delete-p1"));
    await waitFor(() =>
      expect(screenerMocks.deleteScreenerFilterPreset).toHaveBeenCalledWith(
        "p1",
        expect.any(AbortSignal),
      ),
    );
  });

  it("renders server row_tone / cell_tones with Obsidian tints and keeps 0 / null formatting", async () => {
    apiMocks.fetchQuikScreener.mockResolvedValue(
      screenerResponse([
        makeRow({
          ticker: "SBER",
          last_price: null,
          change_pct: "0",
          turnover_rub: "0",
          row_tone: "warning",
          cell_tones: { change_pct: "positive" },
        }),
        makeRow({ ticker: "GAZP", change_pct: "-1.5", row_tone: "negative", cell_tones: {} }),
      ]),
    );
    render(
      <MarketScreenerView
        activeTicker="IMOEX"
        onSelectTicker={vi.fn()}
        onOpenConditionalOrder={vi.fn()}
        onAskCopilot={vi.fn()}
      />,
    );

    const sberRow = await screen.findByTestId("screener-row-SBER");
    expect(sberRow).toHaveAttribute("data-row-tone", "warning");
    expect(sberRow.className).toContain("bg-[var(--color-warn-tint)]");

    const toneCell = screen.getByTestId("screener-cell-SBER-change_pct");
    expect(toneCell).toHaveAttribute("data-cell-tone", "positive");
    expect(toneCell.className).toContain("bg-[var(--color-up-tint)]");
    expect(toneCell.className).not.toContain("warn");
    expect(toneCell).toHaveTextContent("0,00%");
    expect(screen.getByTestId("screener-cell-SBER-last_price")).toHaveTextContent("—");
    expect(screen.getByTestId("screener-cell-SBER-turnover_rub")).toHaveTextContent("0");

    const gazpRow = screen.getByTestId("screener-row-GAZP");
    expect(gazpRow.className).toContain("bg-[var(--color-down-tint)]");
    const gazpChange = screen.getByTestId("screener-cell-GAZP-change_pct");
    expect(gazpChange).not.toHaveAttribute("data-cell-tone");
    expect(gazpChange).toHaveTextContent("1,50%");
  });

  it("validates and manages conditional formatting rules with tones and priorities", async () => {
    const rule = {
      id: "r1",
      name: "Провал",
      enabled: true,
      target_column: "*",
      expr: "change_pct < -2",
      tone: "negative",
      priority: 10,
      created_at: "2026-12-25T10:00:00Z",
      updated_at: "2026-12-25T10:00:00Z",
    };
    screenerMocks.fetchScreenerFormatRules.mockResolvedValue({ rules: [rule], count: 1 });
    screenerMocks.updateScreenerFormatRule.mockResolvedValue({
      rule: { ...rule, enabled: false },
    });
    screenerMocks.deleteScreenerFormatRule.mockResolvedValue({ deleted: true, id: "r1" });

    render(
      <MarketScreenerView
        activeTicker="IMOEX"
        onSelectTicker={vi.fn()}
        onOpenConditionalOrder={vi.fn()}
        onAskCopilot={vi.fn()}
      />,
    );
    await screen.findByTestId("screener-row-SBER");
    fireEvent.click(screen.getByTestId("screener-format-rules-btn"));
    await screen.findByTestId("screener-rules-modal");
    await screen.findByTestId("screener-rule-row-r1");
    expect(screen.getByTestId("screener-rule-tone-r1").className).toContain(
      "bg-[var(--color-down-tint)]",
    );

    // Backend 422 blocks creation before any mutation is sent.
    screenerMocks.validateScreenerFilterExpr.mockRejectedValueOnce(
      error422("Unknown screener field: 'nope'."),
    );
    fireEvent.change(screen.getByTestId("screener-rule-name-input"), {
      target: { value: "Объём" },
    });
    fireEvent.change(screen.getByTestId("screener-rule-expr-input"), {
      target: { value: "nope > 1" },
    });
    fireEvent.click(screen.getByTestId("screener-rule-save-btn"));
    expect(await screen.findByTestId("screener-rule-error")).toHaveTextContent(
      "Unknown screener field",
    );
    expect(screenerMocks.createScreenerFormatRule).not.toHaveBeenCalled();

    fireEvent.change(screen.getByTestId("screener-rule-target-select"), {
      target: { value: "rvol" },
    });
    fireEvent.change(screen.getByTestId("screener-rule-tone-select"), {
      target: { value: "accent" },
    });
    fireEvent.change(screen.getByTestId("screener-rule-expr-input"), {
      target: { value: "rvol >= 3" },
    });
    fireEvent.change(screen.getByTestId("screener-rule-priority-input"), {
      target: { value: "20" },
    });
    fireEvent.click(screen.getByTestId("screener-rule-save-btn"));
    await waitFor(() =>
      expect(screenerMocks.createScreenerFormatRule).toHaveBeenCalledWith(
        {
          name: "Объём",
          enabled: true,
          target_column: "rvol",
          expr: "rvol >= 3",
          tone: "accent",
          priority: 20,
        },
        expect.any(AbortSignal),
      ),
    );

    fireEvent.click(screen.getByTestId("screener-rule-toggle-r1"));
    await waitFor(() =>
      expect(screenerMocks.updateScreenerFormatRule).toHaveBeenCalledWith(
        "r1",
        {
          name: "Провал",
          enabled: false,
          target_column: "*",
          expr: "change_pct < -2",
          tone: "negative",
          priority: 10,
        },
        expect.any(AbortSignal),
      ),
    );

    fireEvent.click(screen.getByTestId("screener-rule-delete-r1"));
    await waitFor(() =>
      expect(screenerMocks.deleteScreenerFormatRule).toHaveBeenCalledWith(
        "r1",
        expect.any(AbortSignal),
      ),
    );
  });

  it("drags a screener ticker onto CandleChart to switch the ticker with zero order mutations", async () => {
    render(
      <MarketScreenerView
        activeTicker="IMOEX"
        onSelectTicker={vi.fn()}
        onOpenConditionalOrder={vi.fn()}
        onAskCopilot={vi.fn()}
      />,
    );
    const row = await screen.findByTestId("screener-row-SBER");
    expect(row).toHaveAttribute("draggable", "true");

    const transfer = createDataTransfer();
    fireEvent.dragStart(row, { dataTransfer: transfer });
    expect(transfer.getData("application/x-tradecursor-ticker")).toBe("SBER");
    expect(transfer.getData("text/plain")).toBe("SBER");

    const onDropTicker = vi.fn();
    render(
      <CandleChart
        ticker="SBER"
        quote={null}
        timeframe="1h"
        candles={[]}
        loading={false}
        error={null}
        onChangeTimeframe={vi.fn()}
        onDropTicker={onDropTicker}
      />,
    );
    const chartSection = screen.getByTestId("candle-chart-canvas").closest("section");
    expect(chartSection).not.toBeNull();

    fireEvent.dragEnter(chartSection as Element, { dataTransfer: transfer });
    expect(screen.getByTestId("ticker-drop-overlay")).toHaveTextContent("Открыть SBER");
    fireEvent.dragOver(chartSection as Element, { dataTransfer: transfer });
    fireEvent.drop(chartSection as Element, { dataTransfer: transfer });

    await waitFor(() => expect(onDropTicker).toHaveBeenCalledWith("SBER"));
    expect(screen.queryByTestId("ticker-drop-overlay")).not.toBeInTheDocument();
    expect(apiMocks.domClickOrder).not.toHaveBeenCalled();
    expect(apiMocks.domPreviewBracket).not.toHaveBeenCalled();
    expect(apiMocks.createOrderDiff).not.toHaveBeenCalled();
    expect(executionMocks.createExecutionOrderDiff).not.toHaveBeenCalled();
  });

  it("drops a screener ticker onto DOM Pro switching only the instrument", async () => {
    const onDropTicker = vi.fn();
    render(
      <DomProPanel
        ticker="SBER"
        orderbook={ORDERBOOK}
        tradingHalted={false}
        onDropTicker={onDropTicker}
      />,
    );
    const panel = screen.getByTestId("dom-pro-panel");
    const transfer = createDataTransfer();
    transfer.setData("application/x-tradecursor-ticker", "gazp");
    transfer.setData("text/plain", "gazp");

    fireEvent.dragEnter(panel, { dataTransfer: transfer });
    expect(await screen.findByTestId("ticker-drop-overlay")).toHaveTextContent("Открыть GAZP");
    fireEvent.dragOver(panel, { dataTransfer: transfer });
    fireEvent.drop(panel, { dataTransfer: transfer });

    await waitFor(() => expect(onDropTicker).toHaveBeenCalledWith("GAZP"));
    expect(screen.queryByTestId("ticker-drop-overlay")).not.toBeInTheDocument();
    expect(apiMocks.domClickOrder).not.toHaveBeenCalled();
    expect(apiMocks.domPreviewBracket).not.toHaveBeenCalled();
    expect(apiMocks.createOrderDiff).not.toHaveBeenCalled();
    expect(executionMocks.createExecutionOrderDiff).not.toHaveBeenCalled();
    expect(screen.queryByTestId("dom-pro-order-preview")).not.toBeInTheDocument();
  });

  it("keeps proxy credentials write-only, clears inputs after save, disables SOCKS5 and renders probe latency", async () => {
    proxyMocks.fetchProxySettings.mockResolvedValue({
      enabled: false,
      scheme: "http",
      host: "",
      port: 0,
      no_proxy: [],
      has_credentials: false,
      socks5_supported: false,
      proxy_url_redacted: null,
    });
    proxyMocks.updateProxySettings.mockResolvedValue({
      enabled: true,
      scheme: "http",
      host: "proxy.example.com",
      port: 8080,
      no_proxy: ["*.moex.com"],
      has_credentials: true,
      socks5_supported: false,
      proxy_url_redacted: "http://proxy.example.com:8080",
    });
    proxyMocks.testProxyConnection.mockResolvedValue({
      ok: true,
      latency_ms: 42,
      via_proxy: true,
      target_url: "https://iss.moex.com/iss/index.json",
      proxy_redacted_url: "http://proxy.example.com:8080",
      detail: "OK",
      error_code: null,
    });
    const setItemSpy = vi.spyOn(Storage.prototype, "setItem");

    render(<ProxySettingsSection />);
    await screen.findByTestId("proxy-scheme-select");
    const socksOption = screen.getByRole("option", { name: "SOCKS5" }) as HTMLOptionElement;
    expect(socksOption.disabled).toBe(true);
    expect(screen.getByTestId("proxy-socks5-hint")).toHaveTextContent("socksio");
    expect(screen.getByTestId("proxy-status-masked")).toHaveTextContent("не заданы");

    fireEvent.click(screen.getByTestId("proxy-enabled-toggle"));
    fireEvent.change(screen.getByTestId("proxy-host-input"), {
      target: { value: "proxy.example.com" },
    });
    fireEvent.change(screen.getByTestId("proxy-port-input"), { target: { value: "8080" } });
    fireEvent.change(screen.getByTestId("proxy-no-proxy-input"), {
      target: { value: "*.moex.com\n127.0.0.1" },
    });
    fireEvent.change(screen.getByTestId("proxy-username-input"), { target: { value: "alice" } });
    fireEvent.change(screen.getByTestId("proxy-password-input"), { target: { value: "s3cret" } });
    fireEvent.click(screen.getByTestId("proxy-save-btn"));

    await waitFor(() => expect(proxyMocks.updateProxySettings).toHaveBeenCalledTimes(1));
    const [payload, signal] = proxyMocks.updateProxySettings.mock.calls[0] as [
      Record<string, unknown>,
      AbortSignal,
    ];
    expect(signal).toBeInstanceOf(AbortSignal);
    expect(payload).toMatchObject({
      enabled: true,
      scheme: "http",
      host: "proxy.example.com",
      port: 8080,
      no_proxy: ["*.moex.com", "127.0.0.1"],
      username: "alice",
      password: "s3cret",
      clear_credentials: false,
    });
    await waitFor(() => expect(screen.getByTestId("proxy-password-input")).toHaveValue(""));
    expect(screen.getByTestId("proxy-username-input")).toHaveValue("");
    await waitFor(() =>
      expect(screen.getByTestId("proxy-status-masked")).toHaveTextContent("сохранены в DPAPI"),
    );
    expect(screen.getByTestId("proxy-redacted-url")).toHaveTextContent(
      "http://proxy.example.com:8080",
    );
    expect(setItemSpy).not.toHaveBeenCalled();
    const persisted = JSON.stringify({
      local: window.localStorage ?? null,
      session: window.sessionStorage ?? null,
    });
    expect(persisted).not.toContain("s3cret");
    expect(persisted).not.toContain("alice");

    proxyMocks.updateProxySettings.mockResolvedValueOnce({
      enabled: true,
      scheme: "http",
      host: "proxy.example.com",
      port: 8080,
      no_proxy: ["*.moex.com"],
      has_credentials: false,
      socks5_supported: false,
      proxy_url_redacted: "http://proxy.example.com:8080",
    });
    fireEvent.click(screen.getByTestId("proxy-clear-credentials-btn"));
    await waitFor(() => expect(proxyMocks.updateProxySettings).toHaveBeenCalledTimes(2));
    const clearPayload = proxyMocks.updateProxySettings.mock.calls[1]?.[0] as Record<string, unknown>;
    expect(clearPayload).toMatchObject({ clear_credentials: true });
    expect("username" in clearPayload).toBe(false);
    expect("password" in clearPayload).toBe(false);
    await waitFor(() =>
      expect(screen.getByTestId("proxy-status-masked")).toHaveTextContent("не заданы"),
    );

    fireEvent.click(screen.getByTestId("proxy-probe-btn"));
    const probeResult = await screen.findByTestId("proxy-probe-result");
    expect(probeResult).toHaveTextContent("42 мс");
    expect(proxyMocks.testProxyConnection).toHaveBeenCalledWith(expect.any(AbortSignal));
    setItemSpy.mockRestore();
  });

  it("downloads the sanitized diagnostics ZIP with the X-Session-Token header and safe filename", async () => {
    diagnosticsMocks.downloadDiagnosticsBundle.mockResolvedValue(
      "tradecursor-diagnostics-2026-12-25.zip",
    );
    render(<DiagnosticsSection />);
    expect(screen.getByTestId("diagnostics-section")).toHaveTextContent(
      "Токены, пароли прокси, счета, балансы и история сделок",
    );
    fireEvent.click(screen.getByTestId("diagnostics-download-btn"));
    const status = await screen.findByTestId("diagnostics-status");
    expect(status).toHaveTextContent("tradecursor-diagnostics-2026-12-25.zip");
    expect(diagnosticsMocks.downloadDiagnosticsBundle).toHaveBeenCalledWith(expect.any(AbortSignal));

    // Real client: authenticated fetch, Content-Disposition filename and dated fallback.
    const realDiagnostics = await vi.importActual<
      typeof import("../lib/diagnosticsApi")
    >("../lib/diagnosticsApi");
    const fetchSpy = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      headers: new Headers({
        "Content-Disposition": 'attachment; filename="tradecursor-diagnostics-2026-12-25.zip"',
      }),
      blob: async () => new Blob(["zip-bytes"], { type: "application/zip" }),
    });
    vi.stubGlobal("fetch", fetchSpy);

    const filename = await realDiagnostics.downloadDiagnosticsBundle();
    expect(filename).toBe("tradecursor-diagnostics-2026-12-25.zip");
    const [url, init] = fetchSpy.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("http://127.0.0.1:8765/api/v1/diagnostics/bundle.zip");
    expect(new Headers(init.headers).get("X-Session-Token")).toBe("test-session-token");

    fetchSpy.mockResolvedValueOnce({
      ok: true,
      status: 200,
      headers: new Headers(),
      blob: async () => new Blob(["zip-bytes"], { type: "application/zip" }),
    });
    const fallback = await realDiagnostics.downloadDiagnosticsBundle();
    expect(fallback).toMatch(/^tradecursor-diagnostics-\d{4}-\d{2}-\d{2}\.zip$/);
    vi.unstubAllGlobals();
  });

  it("renders Stage 22-1 push telemetry and a restrained degraded indicator inside the 24px StatusBar", async () => {
    exchangeMocks.fetchMarketTransportStatus.mockResolvedValue({
      feed_status: "broker_degraded",
      transport_mode: "push",
      stream_connected: true,
      market_stream_connected: true,
      orders_stream_connected: false,
      reconnect_count: 3,
      fallback_reason: "ORDERS_STREAM_DOWN",
      last_push_ts_utc: "2026-12-25T10:15:30Z",
      broker_degraded: true,
      stream_reconnects: 3,
      last_fallback_reason: "ORDERS_STREAM_DOWN",
    });
    render(
      <StatusBar
        brokerMode="tinvest_sandbox"
        wsConnected
        transportSlot={<MarketTransportIndicator />}
      />,
    );

    const indicator = await screen.findByTestId("transport-status");
    expect(indicator).toHaveTextContent("Push");
    expect(indicator).toHaveAttribute("data-broker-degraded", "true");
    expect(screen.getByTestId("transport-degraded-badge")).toBeInTheDocument();
    const title = indicator.getAttribute("title") ?? "";
    expect(title).toContain("Переподключения: 3");
    expect(title).toContain("Поток рынка: вкл");
    expect(title).toContain("Поток заявок: выкл");
    expect(title).toContain("ORDERS_STREAM_DOWN");
    expect(title).toContain("Брокер деградирован");
    expect(title).toMatch(/Последний push: \d{2}:\d{2}:\d{2}/);
    expect(screen.getByTestId("status-bar")).toHaveClass("h-6");
  });

  it("keeps a healthy Stage 22-1 push transport free of the degraded indicator", async () => {
    exchangeMocks.fetchMarketTransportStatus.mockResolvedValue({
      feed_status: "moex_live",
      transport_mode: "push",
      stream_connected: true,
      market_stream_connected: true,
      orders_stream_connected: true,
      reconnect_count: 0,
      fallback_reason: null,
      last_push_ts_utc: "2026-12-25T10:15:30Z",
      broker_degraded: false,
      stream_reconnects: 0,
      last_fallback_reason: null,
    });
    render(
      <StatusBar
        brokerMode="tinvest_sandbox"
        wsConnected
        transportSlot={<MarketTransportIndicator />}
      />,
    );

    const indicator = await screen.findByTestId("transport-status");
    expect(indicator).toHaveTextContent("Push");
    expect(indicator).toHaveAttribute("data-broker-degraded", "false");
    expect(screen.queryByTestId("transport-degraded-badge")).not.toBeInTheDocument();
    expect(indicator.getAttribute("title") ?? "").toContain("Поток заявок: вкл");
  });
});


