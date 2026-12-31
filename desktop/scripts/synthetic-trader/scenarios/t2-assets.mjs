import { expect } from "@playwright/test";
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { fileURLToPath } from "node:url";
import { assertRemoteLock } from "../safety.mjs";

const python = fileURLToPath(new URL("../../../../backend/.venv/" +
  (process.platform === "win32" ? "Scripts/python.exe" : "bin/python"), import.meta.url));

export async function flattenCashAssetFixture({ page, runtime, config }) {
  if (config.mode !== "paper" || config.attachExisting) return;
  assertRemoteLock(await runtime.health(), "paper");
  const ui = (id) => page.getByTestId(id);
  // The core DOM scenario needs the original seeded holdings. Close those
  // fixtures only after the last cycle, using the real Flatten All UI.
  await ui("topbar-account-margin").click();
  await ui("account-flatten-all").click();
  const modal = ui("flatten-all-modal");
  await modal.getByTestId("flatten-execute").click();
  await expect(modal.getByTestId("flatten-result")).toContainText(/ошибок 0/);
  expect((await runtime.request("/portfolio?fresh=true")).positions).toEqual([]);
  expect(await runtime.request("/orders/active")).toEqual([]);
  await modal.getByRole("button", { name: "Закрыть", exact: true }).last().click();
}

async function checkCash(before, after, fill, rate, bond) {
  const { stdout } = await promisify(execFile)(python, ["-c", `
import sys
from decimal import Decimal as D, ROUND_HALF_UP
before, price, qty, rate, face, nkd = map(D, sys.argv[1:7])
def q2(n): return n.quantize(D('0.01'), rounding=ROUND_HALF_UP)
gross = (q2(price * face / 100) + nkd) * qty if face else price * qty
gross = q2(gross)
expected_fee = q2(gross * rate / 100)
expected_cash = before - gross - expected_fee if sys.argv[7] == 'buy' else before + gross - expected_fee
print(format(expected_cash, 'f'))
print(format(expected_fee, 'f'))
`, before, fill.price, String(fill.quantity), rate,
  bond?.face_value_rub ?? "0", bond?.accrued_interest_rub ?? "0", fill.side]);
  const [cash, fee] = stdout.trim().split(/\r?\n/);
  expect(decimal(after)).toBe(decimal(cash));
  expect(decimal(fill.commission_rub)).toBe(decimal(fee));
}

async function checkFutures(spec, quote, before, after, fill) {
  const { stdout } = await promisify(execFile)(python, ["-c", `
import json, sys
from decimal import Decimal as D, ROUND_HALF_UP
s, quote, before, after, fill = json.loads(sys.argv[1])
step, value, point = (D(s[k]) for k in ('price_step', 'step_price', 'point_value'))
go = D(s['initial_margin_rub']) if s['initial_margin_rub'] else None
assert min(step, value) > 0 and value / step == point
assert go is None or go > 0
assert D(quote) > 0 and D(quote) % step == 0
if fill:
    price = D(fill['price'])
    assert price == D(quote) and price % step == 0, (price, quote)
    neo = s['board'] == 'SPBDMFUT'
    fee = D('0.00') if neo else D('2.00')
    assert D(fill['commission_rub']) == fee
    buy = fill['side'] == 'buy'
    q2 = lambda n: n.quantize(D('.01'), rounding=ROUND_HALF_UP)
    gross = q2(price / step * value * fill['quantity'])
    cash = D(before['cash_rub']) + (1 if not buy else -1) * gross - fee
    assert D(after['cash_rub']) == cash, (after['cash_rub'], cash)
    # No reference GO for SPBDMFUT: paper reports its existing futures estimate.
    reserved = q2(gross * D('0.15')) if neo and go is None else go * fill['lots']
    margin = D(before['starting_margin_rub']) + (1 if buy else -1) * reserved
    assert D(after['starting_margin_rub']) == margin
`, JSON.stringify([spec, quote, before, after, fill])]);
  expect(stdout).toBe("");
}

class CashAssetOrder {
  constructor(board, ticker) {
    this.board = board;
    this.ticker = ticker;
    this.ids = [`${board.toLowerCase()}-paper-order`];
    this.name = `assets_${board.toLowerCase()}_order`;
  }

  async run({ page, runtime, config, coverage }) {
    const [id] = this.ids;
    assertRemoteLock(await runtime.health(), config.mode);
    if (config.mode !== "paper" || config.attachExisting) {
      return coverage.skip(id, "isolated_paper_required; no sandbox order submitted");
    }
    coverage.start(id);
    const { ticker, board } = this;
    const ui = (key) => page.getByTestId(key);
    const post = async (path, button) => {
      const [response] = await Promise.all([
        page.waitForResponse((res) => res.request().method() === "POST" &&
          new URL(res.url()).pathname === `/api/v1${path}`, { timeout: 15_000 }),
        button.click(),
      ]);
      expect(response.ok(), `${path}: HTTP ${response.status()}`).toBe(true);
      return response.json();
    };
    const portfolio = () => runtime.request("/portfolio?fresh=true");
    const orders = () => runtime.request("/orders/active");
    const position = (state) => state.positions.find((row) => row.ticker === ticker)?.quantity ?? 0;
    const exposure = (state) => state.positions.map((row) => [row.ticker, row.quantity]).sort();
    const spec = await runtime.request(`/market/${ticker}/exchange-spec`);
    expect(spec).toMatchObject({ ticker, board });
    const isFuture = ["RFUD", "SPBDMFUT"].includes(board);
    const futureQuote = isFuture
      ? (await runtime.request("/market/tickers")).find((row) => row.ticker === ticker) : null;
    if (isFuture) expect(futureQuote).toMatchObject({ board, lot_size: spec.lot_size });
    if (board === "SPBDMFUT") expect(spec).toMatchObject({ lot_size: 1, price_step: "0.01",
      step_price: "0.8317", point_value: "83.17", initial_margin_rub: null });
    const bond = ["TQOB", "TQCB"].includes(board)
      ? (await runtime.request(`/bonds?search=${ticker}`)).bonds.find((row) => row.secid === ticker)
      : null;
    if (["TQOB", "TQCB"].includes(board)) {
      expect(bond).toBeDefined();
      expect(decimal(bond.accrued_interest_rub)).not.toBe("0");
    }
    const initial = await portfolio();
    expect(await orders()).toEqual([]);
    await ui("workspace-tab-ws_trading").click();
    await ui("tab-watchlist").click();
    await ui(`watchlist-row-${ticker}`).click();
    await expect(ui("chart-ticker").first()).toHaveText(ticker);
    const ticket = ui("manual-order-ticket");
    if (!(await ticket.isVisible())) await ui("toggle-order-ticket-btn").click();
    const submit = async (side) => {
      assertRemoteLock(await runtime.health(), config.mode);
      await ui(`ticket-side-${side}`).click();
      await ui("ticket-type-market").click();
      await ui("ticket-lots-input").fill("1");
      const draft = await post("/orders/diffs", ui("ticket-preview-btn"));
      expect(draft).toMatchObject({ ticker, side, lots: 1, status: "DRAFT" });
      const card = ticket.getByTestId(`order-diff-card-${draft.id}`);
      await expect(card).toHaveAttribute("data-diff-status", "DRAFT");
      const approved = await post(`/orders/diffs/${draft.id}/approve`, card.getByTestId("diff-approve-btn"));
      expect(approved).toMatchObject({ id: draft.id, status: "APPROVED_EXECUTED",
        execution: { ticker, side, lots: 1, quantity: spec.lot_size, status: "FILLED" } });
      return approved.execution;
    };
    try {
      const buy = await submit("buy");
      const opened = await portfolio();
      expect(position(opened)).toBe(position(initial) + spec.lot_size);
      if (futureQuote) {
        expect(initial.positions.some((row) => row.ticker === ticker)).toBe(false);
        expect(decimal(opened.positions.find((row) => row.ticker === ticker).avg_price)).toBe(decimal(buy.price));
        await checkFutures(spec, futureQuote.last_price, initial, opened, buy);
      } else await checkCash(initial.cash_rub, opened.cash_rub, buy, initial.commission_rate_pct, bond);
      const sell = await submit("sell");
      const closed = await portfolio();
      if (futureQuote) await checkFutures(spec, futureQuote.last_price, opened, closed, sell);
      else await checkCash(opened.cash_rub, closed.cash_rub, sell, initial.commission_rate_pct, bond);
      expect(exposure(closed)).toEqual(exposure(initial));
      expect(await orders()).toEqual([]);
    } finally {
      if (position(await portfolio()) === position(initial) + spec.lot_size) await submit("sell");
      if (await ticket.isVisible()) await ui("toggle-order-ticket-btn").click();
      await ui("watchlist-row-SBER").click();
    }
    coverage.pass(id);
  }
}

class FuturesInspection {
  constructor(id, tickers) {
    this.ids = [id];
    this.name = id;
    this.tickers = tickers;
  }

  async run({ page, runtime, config, coverage }) {
    const [id] = this.ids;
    coverage.start(id);
    assertRemoteLock(await runtime.health(), config.mode);
    if (config.mode !== "paper" || config.attachExisting) {
      return coverage.skip(id, "requires isolated RFUD quotes and reference GO; not verified against sandbox market data");
    }
    const quotes = await runtime.request("/market/tickers");
    const ui = (key) => page.getByTestId(key);
    const ticket = ui("manual-order-ticket");
    await ui("workspace-tab-ws_trading").click();
    await ui("tab-watchlist").click();
    const wasVisible = await ticket.isVisible();
    try {
      for (const ticker of this.tickers) {
        const spec = await runtime.request(`/market/${ticker}/exchange-spec`);
        const quote = quotes.find((row) => row.ticker === ticker);
        expect(spec).toMatchObject({ ticker, board: "RFUD", asset_class: "forts_futures", lot_size: 1 });
        expect(quote).toMatchObject({ board: spec.board, lot_size: spec.lot_size });
        expect(decimal(quote.last_price)).toBe(ticker === "CNYRUBF" ? "13.2" : "13.275");
        await checkFutures(spec, quote.last_price);
        const row = ui(`watchlist-row-${ticker}`);
        await row.click();
        await expect(ui("chart-ticker").first()).toHaveText(ticker);
        await expect(row.getByTestId(`forts-badge-${ticker}`)).toBeVisible();
        expect(decimal(await row.locator("div.tabular-nums").first().innerText())).toBe(decimal(quote.last_price));
        if (id === "rfud-cnyrubf") {
          expect(decimal(spec.price_step)).toBe("0.001");
          expect(decimal(spec.step_price)).toBe("1");
          expect(decimal(spec.initial_margin_rub)).toBe("995.35");
          if (!wasVisible) await ui("toggle-order-ticket-btn").click();
          const details = ticket.getByTestId("forts-contract-spec");
          if ((await details.getAttribute("open")) === null) await details.locator("summary").click();
          for (const [field, value] of [["lot", String(spec.lot_size)], ["price-step", spec.price_step],
            ["step-value", spec.step_price], ["go", spec.initial_margin_rub]]) {
            const item = details.getByTestId(`forts-${field}`);
            await expect(item).toBeVisible();
            expect(decimal(await item.innerText())).toBe(decimal(value));
          }
          await details.locator("summary").click();
        }
      }
    } finally {
      if (!wasVisible && await ticket.isVisible()) await ui("toggle-order-ticket-btn").click();
      await ui("watchlist-row-SBER").click();
    }
    coverage.pass(id);
  }
}

// Normalize locale separators and compare at the precision of the UI field.
// Never coerce a server Decimal to a binary float.
function decimal(text, places) {
  expect(typeof text).toBe("string");
  const plain = text.replace(/[\s₽%]/g, "").replace("−", "-").replace(",", ".");
  expect(plain).toMatch(/^-?\d+(?:\.\d+)?$/);
  const [whole, fraction = ""] = plain.split(".");
  const digits = fraction.slice(0, places).replace(/0+$/, "");
  return digits ? `${whole}.${digits}` : whole === "-0" ? "0" : whole;
}

class CashAssetInspection {
  constructor(board, ticker, lot, step) {
    this.board = board;
    this.ticker = ticker;
    this.lot = lot;
    this.step = step;
    this.bond = board === "TQOB" || board === "TQCB";
    this.name = `assets_${board.toLowerCase()}`;
    this.ids = [`${board.toLowerCase()}-inspect`, ...(board === "TQOB" ? ["ofz-calculator"] : [])];
  }

  async run({ page, runtime, config, window, coverage }) {
    const ui = (id) => page.getByTestId(id);
    const skip = (reason) => {
      for (const id of this.ids) if (coverage.enabled(id)) coverage.skip(id, `${this.board}/${this.ticker}: ${reason}`);
    };
    const [inspect, calculator] = this.ids;
    coverage.start(inspect);
    assertRemoteLock(await runtime.health(), config.mode);
    const sandbox = config.mode === "tinvest_sandbox";
    if (sandbox && !window.allowExecution) return skip("execution window closed");
    const { ticker, board } = this;
    const [spec, data] = await Promise.all([
      runtime.request(`/market/${ticker}/exchange-spec`),
      runtime.request(this.bond ? `/bonds?search=${ticker}` : "/market/tickers"),
    ]);
    const record = this.bond ? data.bonds.find((row) => row.secid === ticker) : data.find((row) => row.ticker === ticker);
    if (sandbox && (!record || spec.board !== board || decimal(this.bond ? record.price_pct ?? "0" : record.last_price ?? "0") === "0")) {
      return skip("board or priced instrument unavailable");
    }
    if (sandbox && (spec.is_discrete_auction || (spec.trading_status && spec.trading_status !== "T"))) {
      return skip(`trading not continuous (${spec.trading_status ?? "discrete auction"})`);
    }
    expect(record, `Missing ${board}/${ticker}`).toBeDefined();
    expect(spec).toMatchObject({ ticker, board });
    if (this.lot !== undefined) expect(spec.lot_size).toBe(this.lot);
    if (this.step !== undefined) expect(decimal(spec.price_step)).toBe(this.step);

    try {
      if (this.bond) {
        await ui("workspace-tab-ws_bonds").click();
        await ui("bonds-search-input").fill(ticker);
        const row = ui(`bond-row-${ticker}`);
        await row.click();
        await expect(row).toContainText(`${ticker} · ${board}`);
        const cells = row.getByRole("cell");
        expect(decimal(await cells.nth(2).innerText())).toBe(decimal(record.price_pct, 2));
        expect(decimal(await cells.nth(5).innerText())).toBe(decimal(record.accrued_interest_rub, 2));
        const panel = ui("bond-calculator-panel");
        await expect(panel).toContainText(ticker);
        coverage.pass(inspect);
        if (calculator && coverage.enabled(calculator)) {
          coverage.start(calculator);
          await this.calculate(page, runtime, panel, record);
          coverage.pass(calculator);
        }
      } else {
        await ui("workspace-tab-ws_trading").click();
        await ui("tab-watchlist").click();
        const row = ui(`watchlist-row-${ticker}`);
        await row.click();
        await expect(ui("chart-ticker").first()).toHaveText(ticker);
        await expect(row.locator("div.tabular-nums").first()).toContainText(/\d/);
        expect(record).toMatchObject({ board, lot_size: spec.lot_size });
        coverage.pass(inspect);
      }
    } finally {
      await ui("workspace-tab-ws_trading").click();
      await ui("tab-watchlist").click();
      await ui("watchlist-row-SBER").click();
    }
  }

  async calculate(page, runtime, panel, record) {
    const control = (id) => panel.getByTestId(`bond-calc-${id}`);
    const price = decimal(record.price_pct) === "90.125" ? "91.125" : "90.125";
    await control("lots-input").fill("2");
    await control("comm-input").fill("0.05");
    const body = { secid: this.ticker, lots: 2, commission_pct: "0.05", price_pct: price };
    const finished = () => page.waitForEvent("requestfinished", { timeout: 15_000, predicate: (req) => {
      if (new URL(req.url()).pathname !== "/api/v1/bonds/calculate" || req.method() !== "POST") return false;
      const payload = req.postDataJSON();
      return Object.entries(body).every(([key, value]) => payload?.[key] === value);
    } });
    // Drain the debounced calculation for these exact inputs before submitting,
    // so it cannot abort the manual request after headers have arrived.
    await Promise.all([finished(), control("price-input").fill(price)]);
    const [request] = await Promise.all([
      finished(),
      control("submit-btn").click(),
    ]);
    expect((await request.response())?.status()).toBe(200);
    await expect(control("submit-btn")).toBeEnabled();
    // Use an independent live API calculation as the oracle; no CDP body read.
    const calc = await runtime.request("/bonds/calculate", { method: "POST", body, expected: [200] });
    const values = [
      [control("total-debit"), calc.total_debit_rub],
      [control("ytm"), calc.ytm_pct],
      [control("result").getByText("НКД", { exact: true }).locator("xpath=following-sibling::span"), calc.accrued_interest_total_rub],
    ];
    for (const [element, value] of values) {
      await expect(element).toBeVisible();
      expect(decimal(await element.innerText())).toBe(decimal(value, 2));
    }
  }
}

class OptionsInspection {
  name = "assets_ropd";
  ids = ["ropd-inspect"];

  async run({ page, runtime, config, coverage }) {
    const [id] = this.ids;
    coverage.start(id);
    assertRemoteLock(await runtime.health(), config.mode);
    const chain = await runtime.request("/options/chain?underlying=Si");
    if (config.mode !== "paper" && !chain.rows.length) {
      return coverage.skip(id, `ROPD/Si chain unavailable (${chain.source_status})`);
    }
    expect(chain.smile.length).toBeGreaterThan(0);
    const row = chain.rows.find((item) => item.call?.delta && item.call?.iv_pct);
    expect(row).toBeDefined();
    const portfolio = () => runtime.request("/portfolio?fresh=true");
    const orders = () => runtime.request("/orders/active");
    const before = await portfolio();
    expect(await orders()).toEqual([]);
    const mutations = [];
    const observe = (request) => {
      if (request.method() !== "GET" && /\/api\/v1\/(orders|positions)(\/|$)/.test(new URL(request.url()).pathname)) {
        mutations.push(request.method() + " " + new URL(request.url()).pathname);
      }
    };
    const ui = (key) => page.getByTestId(key);
    page.on("request", observe);
    try {
      await ui("workspace-tab-ws_options").click();
      const view = ui("options-view");
      await expect(view).toBeVisible();
      await view.getByTestId("underlying-tab-Si").click();
      await expect(view.getByText(/ATM IV:/).locator("..")).toContainText(/\d[\d.,]*%/);
      await expect(view.getByTestId(`chain-row-${row.strike}`)).toBeVisible();
      await view.getByTestId(`add-call-buy-${row.strike}`).click();
      await expect(view.getByTestId("payoff-profile-svg")).toBeVisible();
      const builder = view.getByTestId("option-strategy-builder");
      for (const greek of ["Δ", "Γ", "ν", "Θ"]) {
        await expect(builder.getByText(greek, { exact: true }).locator("..")).toContainText(/\d/);
      }
      const [response] = await Promise.all([
        page.waitForResponse((res) => new URL(res.url()).pathname === "/api/v1/options/strategy/preview-risk" && res.request().method() === "POST"),
        view.getByTestId("strategy-preview-risk-btn").click(),
      ]);
      expect(response.ok()).toBe(true);
      expect(await response.json()).toMatchObject({ execution_blocked: true });
      await expect(view.getByTestId("manual-order-ticket")).toHaveCount(0);
      await expect(view.getByTestId("strategy-clear-btn")).toBeEnabled();
      await view.getByTestId("strategy-clear-btn").click();
      expect(await orders()).toEqual([]);
      const after = await portfolio();
      expect(after.positions.map(({ ticker, quantity }) => [ticker, quantity])).toEqual(
        before.positions.map(({ ticker, quantity }) => [ticker, quantity]));
      expect(after.cash_rub).toBe(before.cash_rub);
      expect(mutations).toEqual([]);
    } finally {
      page.off("request", observe);
      await ui("workspace-tab-ws_trading").click();
    }
    coverage.pass(id);
  }
}

export const cashAssetScenarios = [
  new CashAssetInspection("TQBR", "SBER", 10, "0.01"),
  new CashAssetInspection("TQOB", "SU26238RMFS4", 1, "0.001"),
  new CashAssetInspection("TQCB", "RU000A107D58"),
  new CashAssetInspection("TQTF", "LQDT", 1, "0.0001"),
  new CashAssetOrder("TQBR", "SBER"),
  new CashAssetOrder("TQOB", "SU26238RMFS4"),
  new CashAssetOrder("TQCB", "RU000A107D58"),
  new CashAssetOrder("TQTF", "LQDT"),
  new OptionsInspection(),
  new FuturesInspection("rfud-inspect", ["CNYRUBF", "CRH7"]),
  new CashAssetOrder("RFUD", "CNYRUBF"),
  new FuturesInspection("rfud-cnyrubf", ["CNYRUBF"]),
  new CashAssetOrder("SPBDMFUT", "TSLAPERPA"),
  {
    name: "assets_spbdmfut_inspect", ids: ["spbdmfut-inspect"],
    async run({ page, runtime, config, coverage }) {
      const id = "spbdmfut-inspect";
      coverage.start(id);
      assertRemoteLock(await runtime.health(), config.mode);
      if (config.mode !== "paper" || config.attachExisting) {
        return coverage.skip(id, "deterministic SPBDMFUT quote and reference spec require isolated paper");
      }
      const ticker = "TSLAPERPA";
      const spec = await runtime.request(`/market/${ticker}/exchange-spec`);
      const quote = (await runtime.request("/market/tickers")).find((row) => row.ticker === ticker);
      expect(spec).toMatchObject({ ticker, board: "SPBDMFUT", asset_class: "neo_perp", lot_size: 1,
        price_step: "0.01", step_price: "0.8317", point_value: "83.17",
        default_long_funding_bps_per_day: "6.50", default_short_funding_bps_per_day: "6.50" });
      expect(quote).toMatchObject({ board: spec.board, lot_size: spec.lot_size, last_price: "425.25" });
      await checkFutures(spec, quote.last_price);
      const ui = (key) => page.getByTestId(key);
      await ui("workspace-tab-ws_trading").click();
      await ui("tab-watchlist").click();
      await ui("bottom-tab-orderbook").click();
      const row = ui(`watchlist-row-${ticker}`);
      const ticket = ui("manual-order-ticket");
      const wasVisible = await ticket.isVisible();
      try {
        await row.click();
        await expect(ui("chart-ticker").first()).toHaveText(ticker);
        expect(decimal(await row.locator("div.tabular-nums").first().innerText())).toBe(decimal(quote.last_price));
        if (!wasVisible) await ui("toggle-order-ticket-btn").click();
        const details = ticket.getByTestId("forts-contract-spec");
        if ((await details.getAttribute("open")) === null) await details.locator("summary").click();
        for (const [key, value] of [["contract-board", spec.board], ["forts-lot", String(spec.lot_size)],
          ["forts-price-step", spec.price_step], ["forts-step-value", spec.step_price],
          ["contract-funding-long", spec.default_long_funding_bps_per_day],
          ["contract-funding-short", spec.default_short_funding_bps_per_day]]) {
          await expect(details.getByTestId(key)).toHaveText(value);
        }
      } finally {
        if (!wasVisible && await ticket.isVisible()) await ui("toggle-order-ticket-btn").click();
        await ui("watchlist-row-SBER").click();
      }
      coverage.pass(id);
    },
  },
  {
    name: "assets_sndx_inspect", ids: ["sndx-inspect"],
    async run({ page, runtime, config, coverage }) {
      const id = "sndx-inspect";
      coverage.start(id);
      assertRemoteLock(await runtime.health(), config.mode);
      if (config.mode !== "paper" || config.attachExisting) {
        return coverage.skip(id, "stable SNDX quote and account snapshots require isolated paper");
      }
      const ticker = "IMOEX";
      const quote = (await runtime.request("/market/tickers")).find((row) => row.ticker === ticker);
      expect(quote).toMatchObject({ board: "SNDX", is_index: true, last_price: "2850.00" });
      expect(await runtime.request(`/market/${ticker}/exchange-spec`)).toMatchObject({
        board: "SNDX", asset_class: "moex_index", execution_blocked: true, supported_time_in_force: [],
      });
      const portfolio = () => runtime.request("/portfolio?fresh=true");
      const orders = () => runtime.request("/orders/active");
      const before = await portfolio();
      expect(await orders()).toEqual([]);
      const mutations = [];
      const observe = (request) => {
        const path = new URL(request.url()).pathname;
        if (request.method() !== "GET" && /^\/api\/v1\/(orders|positions|conditional-orders|pocket)(\/|$)/.test(path)) {
          mutations.push(`${request.method()} ${path}`);
        }
      };
      const ui = (key) => page.getByTestId(key);
      page.on("request", observe);
      try {
        await ui("workspace-tab-ws_trading").click();
        await ui("tab-watchlist").click();
        await ui("bottom-tab-orderbook").click();
        const row = ui(`watchlist-row-${ticker}`);
        const [candles] = await Promise.all([
          page.waitForResponse((res) => {
            const url = new URL(res.url());
            return url.pathname === `/api/v1/market/${ticker}/candles` && url.searchParams.get("timeframe") === "1d";
          }),
          row.click(),
        ]);
        expect(candles.ok()).toBe(true);
        expect((await candles.json()).length).toBeGreaterThan(0);
        await expect(ui("chart-ticker").first()).toHaveText(ticker);
        await expect(ui("candle-chart-canvas").first().locator("canvas").first()).toBeVisible();
        expect(decimal(await row.locator("div.tabular-nums").first().innerText())).toBe(decimal(quote.last_price));
        await expect(ui("index-execution-blocked")).toBeVisible();
        await expect(ui("toggle-order-ticket-btn")).toHaveCount(0);
        await expect(ui("manual-order-ticket")).toHaveCount(0);
        await expect(ui("toggle-dom-pro-btn")).toBeDisabled();
        expect(await orders()).toEqual([]);
        const after = await portfolio();
        expect(after.cash_rub).toBe(before.cash_rub);
        expect(after.positions).toEqual(before.positions);
        expect(mutations).toEqual([]);
      } finally {
        page.off("request", observe);
        await ui("watchlist-row-SBER").click();
      }
      coverage.pass(id);
    },
  },
];