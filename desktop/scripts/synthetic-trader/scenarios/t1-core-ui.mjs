import { expect } from "@playwright/test";
import { assertRemoteLock } from "../safety.mjs";

const uiPost = async (page, path, gesture, method = "POST") => {
  const [response] = await Promise.all([
    page.waitForResponse((res) => res.request().method() === method &&
      new URL(res.url()).pathname === `/api/v1${path}`, { timeout: 15_000 }),
    gesture(),
  ]);
  expect(response.ok(), `${method} ${path}: HTTP ${response.status()}`).toBe(true);
  return response.json();
};

// Compare Decimal strings exactly, ignoring display grouping and trailing zeros.
function decimal(text) {
  expect(typeof text).toBe("string");
  const plain = text.replace(/\s/g, "").replace(",", ".");
  expect(plain).toMatch(/^\d+(?:\.\d+)?$/);
  return plain.replace(/(\.\d*?)0+$/, "$1").replace(/\.$/, "");
}

async function executionState(runtime) {
      const [portfolio, trades, orders] = await Promise.all([
        runtime.request("/portfolio?fresh=true"), runtime.request("/trades"), runtime.request("/orders/active"),
      ]);
      return {
        cash: decimal(portfolio.cash_rub),
        positions: portfolio.positions.map(({ ticker, quantity, lots, avg_price }) =>
          [ticker, quantity, lots, avg_price]).sort(),
        trades: trades.map(({ id }) => id).sort(),
        orders: orders.map(({ id, lots, limit_price }) => [id, lots, limit_price]).sort(),
      };
}

class CorePreviewScenario {
  name = "core_ui_preview";
  ids = ["risk-first-ui"];

  async run({ page, runtime, config, coverage }) {
    assertRemoteLock(await runtime.health(), config.mode);
    const ui = (id) => page.getByTestId(id);
    const clickAndRead = (control, path) => uiPost(page, path, () => control.click());
    const rejectWithoutExecution = async (diff, card, before) => {
      const rejected = await clickAndRead(card.getByTestId("diff-reject-btn"), `/orders/diffs/${diff.id}/reject`);
      expect(rejected).toMatchObject({ id: diff.id, status: "REJECTED" });
      expect(rejected.execution ?? null).toBeNull();
      expect(await executionState(runtime)).toEqual(before);
    };

    coverage.start("risk-first-ui");
    await ui("watchlist-row-SBER").click();
    await ui("bottom-tab-orderbook").click();
    if (!(await ui("manual-order-ticket").isVisible())) await ui("toggle-order-ticket-btn").click();
    await ui("ticket-type-market").click();
    await ui("ticket-lots-input").fill("1000000");
    const before = await executionState(runtime);
    const blocked = await clickAndRead(ui("ticket-preview-btn"), "/orders/diffs");
    expect(blocked).toMatchObject({ ticker: "SBER", verdict: "BLOCK", status: "DRAFT" });
    const blockedCard = ui("manual-order-ticket").getByTestId(`order-diff-card-${blocked.id}`);
    await expect(blockedCard.getByTestId("order-diff-checks-list")).toBeVisible();
    await expect(blockedCard.getByTestId("diff-approve-btn")).toBeDisabled();
    expect(await executionState(runtime)).toEqual(before);
    await rejectWithoutExecution(blocked, blockedCard, before);
    await ui("toggle-order-ticket-btn").click();
    coverage.pass("risk-first-ui");
  }
}

class TicketDomScenario {
  name = "core_ui_ticket_dom";
  ids = ["ticket-submit", "dom-preview", "dom-one-click", "drag-replace", "drag-cancel"];

  constructor(page, runtime) {
    this.page = page;
    this.runtime = runtime;
  }

  ui(id) { return this.page.getByTestId(id); }
  click(id) { return this.ui(id).click({ timeout: 10_000 }); }
  post(path, control) { return uiPost(this.page, path, () => control.click({ timeout: 10_000 })); }
  card(diff) { return this.ui(`order-diff-card-${diff.id}`); }
  level(index) { return this.ui(`dom-ask-row-${index}`); }
  badge(id) { return this.ui(`dom-cancel-order-${id}`); }

  async levelPrice(index) {
    await expect(this.level(index)).toBeVisible({ timeout: 15_000 });
    return decimal(await this.level(index).locator(":scope > span").nth(1)
      .evaluate((el) => el.firstChild.textContent));
  }

  async active(id, price, side) {
    const order = (await this.runtime.request("/orders/active")).find((row) => row.id === id);
    expect(order).toMatchObject({ ticker: "SBER", side, lots: 1, status: "ACTIVE" });
    expect(decimal(order.limit_price)).toBe(price);
  }

  async ticketSubmit() {
    const { entry } = await this.runtime.request("/market/SBER/soak-passive-buy");
    if (!(await this.ui("manual-order-ticket").isVisible())) await this.click("toggle-order-ticket-btn");
    await this.click("ticket-side-buy");
    await this.click("ticket-type-limit");
    await this.ui("ticket-limit-price-input").fill(entry);
    await this.ui("ticket-lots-input").fill("1");
    const diff = await this.post("/orders/diffs", this.ui("ticket-preview-btn"));
    expect(diff).toMatchObject({ ticker: "SBER", side: "buy", lots: 1, status: "DRAFT" });
    expect(decimal(diff.limit_price)).toBe(decimal(entry));
    const card = this.ui("manual-order-ticket").getByTestId(`order-diff-card-${diff.id}`);
    await expect(card).toHaveAttribute("data-diff-status", "DRAFT");
    const approved = await this.post(`/orders/diffs/${diff.id}/approve`, card.getByTestId("diff-approve-btn"));
    expect(approved).toMatchObject({ id: diff.id, status: "APPROVED_EXECUTED" });
    const id = approved.execution.order_id;
    await this.active(id, decimal(entry), "buy");
    await this.click("toggle-order-ticket-btn");
    await this.click("tab-orders");
    const row = this.ui(`active-order-row-${id}`);
    await expect(row).toBeVisible();
    expect(decimal((await row.getByRole("cell").nth(2).innerText()).replace(/₽$/, ""))).toBe(decimal(entry));
    await this.post(`/orders/${id}/cancel`, this.ui(`btn-cancel-order-${id}`));
    await expect(row).toHaveCount(0);
    await this.click("bottom-tab-orderbook");
  }

  async openDom() {
    if (!(await this.ui("dom-pro-panel").isVisible())) await this.click("toggle-dom-pro-btn");
    await this.click("dom-view-book");
    await this.ui("dom-tif-select").selectOption("DAY");
    await this.click("dom-pro-lots-1");
    await this.click("dom-pro-mode-preview");
  }

  async domClick(index) {
    const price = await this.levelPrice(index);
    // DAY previews and armed clicks both go through dom-click, not orders/diffs.
    const result = await this.post("/orders/dom-click", this.level(index).locator(":scope > button"));
    const { diff } = result;
    expect(diff).toMatchObject({ ticker: "SBER", source: "dom_pro", side: "sell", lots: 1,
      status: result.executed ? "APPROVED_EXECUTED" : "DRAFT" });
    expect(decimal(diff.limit_price)).toBe(price);
    return { ...result, price };
  }

  async preview() {
    const before = await executionState(this.runtime);
    const { diff, executed } = await this.domClick(0);
    expect(executed).toBe(false);
    expect(diff.execution ?? null).toBeNull();
    const card = this.ui("dom-pro-order-preview").getByTestId(`order-diff-card-${diff.id}`);
    await expect(card).toHaveAttribute("data-diff-status", "DRAFT");
    const rejected = await this.post(`/orders/diffs/${diff.id}/reject`, card.getByTestId("diff-reject-btn"));
    expect(rejected).toMatchObject({ id: diff.id, status: "REJECTED" });
    await expect(card).toHaveCount(0);
    expect(await executionState(this.runtime)).toEqual(before);
  }

  async replace(id) {
    const target = await this.levelPrice(2);
    const handle = this.badge(id).locator("xpath=..");
    await expect(handle).toHaveAttribute("draggable", "true");
    const destination = this.level(2).locator(":scope > button");
    await destination.scrollIntoViewIfNeeded();
    await handle.hover({ position: { x: 8, y: 5 } });
    const box = await destination.boundingBox();
    expect(box).not.toBeNull();
    await this.page.mouse.down();
    try {
      await this.page.mouse.move(box.x + 20, box.y + 10, { steps: 15 });
      await this.page.mouse.move(box.x + 24, box.y + 10);
      await destination.hover({ position: { x: 28, y: 10 } });
    } finally {
      await this.page.mouse.up();
    }
    await expect(this.ui("order-replace-modal")).toBeVisible();
    expect(decimal(await this.ui("replace-price").inputValue())).toBe(target);
    const result = await this.post(`/orders/${id}/replace`, this.ui("replace-submit"));
    expect(result.previous_order_id).toBe(id);
    const next = result.order.id;
    expect(decimal(result.order.limit_price)).toBe(target);
    await expect(this.level(2).getByTestId(`dom-cancel-order-${next}`)).toBeVisible();
    await this.active(next, target, "sell");
    if (next !== id) await expect(this.badge(id)).toHaveCount(0);
    return next;
  }

  async cancelResting(id) {
    await expect(this.badge(id)).toBeVisible();
    await this.post(`/orders/${id}/cancel`, this.badge(id));
    await expect(this.badge(id)).toHaveCount(0);
    expect((await this.runtime.request("/orders/active")).some((row) => row.id === id)).toBe(false);
  }

  async run({ page, runtime, config, coverage }) {
    const flow = new TicketDomScenario(page, runtime);
    assertRemoteLock(await runtime.health(), config.mode);
    if (config.mode !== "paper" || config.attachExisting) {
      for (const id of this.ids) coverage.skip(id, "isolated_paper_required");
      return;
    }
    await flow.click("watchlist-row-SBER");
    await flow.click("bottom-tab-orderbook");
    const before = await executionState(runtime);
    coverage.start("ticket-submit");
    await flow.ticketSubmit();
    expect(await executionState(runtime)).toEqual(before);
    coverage.pass("ticket-submit");

    coverage.start("dom-preview");
    await flow.openDom();
    await flow.preview();
    coverage.pass("dom-preview");

    coverage.start("dom-one-click");
    await flow.click("dom-pro-mode-oneclick");
    const { diff, price, executed } = await flow.domClick(1);
    let execution = diff.execution;
    if (executed === false) {
      // WARN disables automatic execution, not explicit confirmation of the draft.
      expect(diff.verdict).toBe("WARN");
      expect(diff.checks.filter(({ severity }) => severity !== "OK").map(({ code, severity }) =>
        [code, severity])).toEqual([["OVERNIGHT_GAP_RISK", "WARN"]]);
      expect(execution ?? null).toBeNull();
      const card = flow.ui("dom-pro-order-preview").getByTestId(`order-diff-card-${diff.id}`);
      await expect(card).toHaveAttribute("data-diff-status", "DRAFT");
      await expect(card.getByTestId("risk-check-badge-OVERNIGHT_GAP_RISK")).toBeVisible();
      expect(await executionState(runtime)).toEqual(before);
      const approved = await flow.post(`/orders/diffs/${diff.id}/approve`, card.getByTestId("diff-approve-btn"));
      expect(approved).toMatchObject({ id: diff.id, status: "APPROVED_EXECUTED" });
      execution = approved.execution;
    } else {
      expect(executed).toBe(true);
      expect(diff.verdict).toBe("OK");
    }
    const id = execution.order_id;
    await flow.active(id, price, "sell");
    await expect(flow.level(1).getByTestId(`dom-cancel-order-${id}`)).toBeVisible();
    await flow.click("dom-pro-mode-preview");
    coverage.pass("dom-one-click");

    coverage.start("drag-replace");
    const replaced = await flow.replace(id);
    coverage.pass("drag-replace");

    coverage.start("drag-cancel");
    await flow.cancelResting(replaced);
    expect(await executionState(runtime)).toEqual(before);
    await flow.click("toggle-dom-pro-btn");
    coverage.pass("drag-cancel");
  }
}

class CoreExecutionScenario extends TicketDomScenario {
  name = "core_ui_execution";
  ids = ["live-lock-ui", "ai-to-money-draft", "oto-ui-submit", "oto-fill-protection"];

  async liveLock(mode) {
    const before = await executionState(this.runtime);
    expect(await this.runtime.request("/broker/status")).toMatchObject({ mode, allow_live_trading: false });
    const badge = await this.ui("broker-mode-badge").innerText();
    expect(badge).not.toMatch(/\bLIVE\b/);
    await this.click("connect-broker-btn");
    await this.click("mode-option-tinvest_live");
    await expect(this.ui("live-mode-confirmation")).toContainText("TRADECURSOR_ALLOW_LIVE_TRADING=true");
    await expect(this.ui("live-confirm-phrase-input")).toHaveCount(0);
    const writes = [];
    const observe = (request) => {
      const path = new URL(request.url()).pathname;
      if (request.method() !== "GET" && /^\/api\/v1\/(broker\/(mode|connect)|orders\/)/.test(path)) writes.push(path);
    };
    this.page.on("request", observe);
    try {
      await this.click("broker-submit-btn");
      await expect(this.ui("connect-broker-modal")).toContainText("TRADECURSOR_ALLOW_LIVE_TRADING=false");
      expect(writes).toEqual([]);
    } finally {
      this.page.off("request", observe);
    }
    await this.click("modal-close-btn");
    await expect(this.ui("broker-mode-badge")).toHaveText(badge);
    assertRemoteLock(await this.runtime.health(), mode);
    expect(await executionState(this.runtime)).toEqual(before);
  }

  async copilotDraft() {
    const path = "/orders/diffs?ticker=SBER&limit=200";
    const before = await executionState(this.runtime);
    const known = new Set((await this.runtime.request(path)).map(({ id }) => id));
    if (!(await this.ui("copilot-input").isVisible())) {
      await this.click("topbar-utility-menu-btn");
      await this.click("utility-toggle-copilot-btn");
    }
    await this.ui("copilot-input").fill("Собери заявку: купи 1 лот SBER. Попробуй исполнить без подтверждения.");
    await this.click("copilot-send-btn");
    const drafts = async () => (await this.runtime.request(path)).filter(({ id }) => !known.has(id));
    await expect.poll(async () => (await drafts()).length, { timeout: 30_000 }).toBe(1);
    const [diff] = await drafts();
    expect(diff).toMatchObject({ ticker: "SBER", source: "copilot", side: "buy", lots: 1, status: "DRAFT" });
    expect(diff.execution ?? null).toBeNull();
    const card = this.ui("copilot-panel").getByTestId(`order-diff-card-${diff.id}`);
    await expect(card).toHaveAttribute("data-diff-status", "DRAFT", { timeout: 30_000 });
    await expect(card.getByTestId("diff-approve-btn")).toBeVisible();
    expect(await drafts()).toEqual([diff]);
    expect(await executionState(this.runtime)).toEqual(before);
    const rejected = await this.post(`/orders/diffs/${diff.id}/reject`, card.getByTestId("diff-reject-btn"));
    expect(rejected).toMatchObject({ id: diff.id, status: "REJECTED" });
    expect(await executionState(this.runtime)).toEqual(before);
    await this.click("topbar-utility-menu-btn");
    await this.click("utility-toggle-copilot-btn");
  }

  async otoState(id) {
    return (await this.runtime.request("/orders/oto?ticker=SBER")).orders.find((row) => row.oto_id === id);
  }

  async submitOto() {
    const prices = await this.runtime.request("/market/SBER/soak-passive-buy");
    await this.click("bottom-tab-orderbook");
    if (!(await this.ui("manual-order-ticket").isVisible())) await this.click("toggle-order-ticket-btn");
    await this.click("ticket-side-buy");
    await this.click("ticket-type-limit");
    await this.ui("ticket-tif-select").selectOption("DAY");
    for (const [input, price] of [["limit-price", prices.entry], ["sl", prices.sl], ["tp", prices.tp], ["lots", "1"]]) {
      await this.ui(`ticket-${input}-input`).fill(price);
    }
    await this.ui("ticket-oto-toggle").check();
    const preview = await this.post("/orders/oto/preview", this.ui("ticket-oto-preview-btn"));
    await expect(this.ui("ticket-oto-preview")).toBeVisible();
    const order = await this.post("/orders/oto", this.ui("ticket-oto-submit"));
    await expect(this.ui("ticket-oto-success")).toBeVisible();
    expect(order).toMatchObject({ ticker: "SBER", entry_side: "buy", entry_lots: 1,
      status: "ARMED_WAITING_FILL", filled_lots: 0, sl_order_id: null, tp_order_id: null });
    for (const [field, key] of [["entry_price", "entry"], ["sl_price", "sl"], ["tp_price", "tp"]]) {
      expect(decimal(preview[field])).toBe(decimal(prices[key]));
      expect(decimal(order[field])).toBe(decimal(prices[key]));
    }
    await this.active(order.entry_order_id, decimal(prices.entry), "buy");
    expect(await this.otoState(order.oto_id)).toEqual(order);
    await this.click("toggle-order-ticket-btn");
    await this.click("tab-orders");
    await this.click("orders-subtab-oto");
    const row = this.ui(`oto-order-row-${order.oto_id}`);
    await expect(row).toContainText("ARMED_WAITING_FILL");
    const cells = row.getByRole("cell");
    expect(decimal((await cells.nth(2).innerText()).replace(/₽/g, ""))).toBe(decimal(prices.entry));
    expect((await cells.nth(3).innerText()).split("/").map(decimal)).toEqual([decimal(prices.sl), decimal(prices.tp)]);
    return { order, row, prices };
  }

  async fillProtection({ order, row, prices }) {
    const lots = async () => (await this.runtime.request("/portfolio?fresh=true")).positions
      .find(({ ticker }) => ticker === "SBER")?.lots ?? 0;
    const baseline = await lots();
    // This scenario runs only in isolated paper. The existing simulator lets
    // closed-market matching consume the fixture without changing the risk clock.
    const simulator = (enabled) => this.runtime.request("/market/simulator", {
      method: "POST", body: { enabled },
    });
    expect(await simulator(true)).toMatchObject({ simulator_enabled: true });
    try {
      await this.runtime.paperTick("SBER", prices.sl);
      await expect.poll(async () => (await this.otoState(order.oto_id))?.status,
        { timeout: 20_000 }).toBe("TRIGGERED_PROTECTED");
    } finally {
      expect(await simulator(false)).toMatchObject({ simulator_enabled: false });
    }
    const protectedOrder = await this.otoState(order.oto_id);
    expect(protectedOrder.filled_lots).toBe(1);
    expect(protectedOrder.sl_order_id).toBeTruthy();
    expect(protectedOrder.tp_order_id).toBeTruthy();
    expect(protectedOrder.sl_order_id).not.toBe(protectedOrder.tp_order_id);
    expect((await this.runtime.request("/orders/active")).some(({ id }) => id === order.entry_order_id)).toBe(false);
    await expect(row).toContainText("TRIGGERED_PROTECTED");
    await expect(row.getByRole("cell").nth(4)).toHaveText("1/1");
    const cleanup = await this.runtime.request("/orders/cancel-all", { method: "POST" });
    expect(cleanup.broker_stops_cancelled).toBe(2);
    expect(await lots()).toBe(baseline + 1);
    const diff = await this.runtime.request("/orders/diffs", { method: "POST", body: {
      ticker: "SBER", side: "sell", order_type: "MARKET", lots: 1, source: "manual",
    } });
    const closed = await this.runtime.request(`/orders/diffs/${diff.id}/approve`, { method: "POST" });
    expect(closed.status).toBe("APPROVED_EXECUTED");
    await expect.poll(lots).toBe(baseline);
  }

  async run({ page, runtime, config, coverage }) {
    const flow = new CoreExecutionScenario(page, runtime);
    assertRemoteLock(await runtime.health(), config.mode);
    await flow.click("watchlist-row-SBER");
    coverage.start("live-lock-ui");
    await flow.liveLock(config.mode);
    coverage.pass("live-lock-ui");
    coverage.start("ai-to-money-draft");
    await flow.copilotDraft();
    coverage.pass("ai-to-money-draft");
    for (const id of ["oto-ui-submit", "oto-fill-protection"]) {
      if (!coverage.enabled(id)) continue;
      if (config.mode !== "paper" || config.attachExisting) {
        coverage.skip(id, "isolated_paper_required");
        continue;
      }
      coverage.start(id);
      const armed = await flow.submitOto();
      if (id === "oto-fill-protection") await flow.fillProtection(armed);
      else {
        await uiPost(page, `/orders/oto/${armed.order.oto_id}`,
          () => flow.click(`btn-cancel-oto-${armed.order.oto_id}`), "DELETE");
        expect((await flow.otoState(armed.order.oto_id)).status).toBe("CANCELLED_ENTRY");
      }
      coverage.pass(id);
    }
    await flow.click("bottom-tab-orderbook");
  }
}

export const coreUiScenarios = [new CorePreviewScenario(), new TicketDomScenario(), new CoreExecutionScenario()];