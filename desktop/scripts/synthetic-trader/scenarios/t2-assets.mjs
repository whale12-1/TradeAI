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
      await checkCash(initial.cash_rub, opened.cash_rub, buy, initial.commission_rate_pct, bond);
      const sell = await submit("sell");
      const closed = await portfolio();
      await checkCash(opened.cash_rub, closed.cash_rub, sell, initial.commission_rate_pct, bond);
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

export const cashAssetScenarios = [
  new CashAssetInspection("TQBR", "SBER", 10, "0.01"),
  new CashAssetInspection("TQOB", "SU26238RMFS4", 1, "0.001"),
  new CashAssetInspection("TQCB", "RU000A107D58"),
  new CashAssetInspection("TQTF", "LQDT", 1, "0.0001"),
  new CashAssetOrder("TQBR", "SBER"),
  new CashAssetOrder("TQOB", "SU26238RMFS4"),
  new CashAssetOrder("TQCB", "RU000A107D58"),
  new CashAssetOrder("TQTF", "LQDT"),
];