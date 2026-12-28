import { expect } from "@playwright/test";
import { assertRemoteLock } from "../safety.mjs";

const uiPost = async (page, path, gesture) => {
  const [response] = await Promise.all([
    page.waitForResponse((res) => res.request().method() === "POST" &&
      new URL(res.url()).pathname === `/api/v1${path}`, { timeout: 15_000 }),
    gesture(),
  ]);
  expect(response.ok(), `POST ${path}: HTTP ${response.status()}`).toBe(true);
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
  ids = ["ticket-submit", "dom-preview", "dom-one-click", "drag-replace"];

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
    await this.dismissNews();
  }

  async dismissNews() {
    const dismiss = this.ui("news-shock-banner").getByRole("button");
    for (let i = 0; i < 10 && await dismiss.isVisible(); i += 1) {
      await dismiss.click({ timeout: 5_000 });
    }
  }

  async domClick(index, executed) {
    const price = await this.levelPrice(index);
    // DAY previews and armed clicks both go through dom-click, not orders/diffs.
    const result = await this.post("/orders/dom-click", this.level(index).locator(":scope > button"));
    expect(result.executed, JSON.stringify({ price, verdict: result.diff?.verdict,
      checks: result.diff?.checks?.filter(({ severity }) => severity !== "OK").map(({ code }) => code),
      blocked_reason: result.blocked_reason })).toBe(executed);
    const { diff } = result;
    expect(diff).toMatchObject({ ticker: "SBER", source: "dom_pro", side: "sell", lots: 1,
      status: executed ? "APPROVED_EXECUTED" : "DRAFT" });
    expect(decimal(diff.limit_price)).toBe(price);
    return { diff, price };
  }

  async preview() {
    const before = await executionState(this.runtime);
    const { diff } = await this.domClick(0, false);
    expect(diff.execution ?? null).toBeNull();
    const card = this.ui("dom-pro-order-preview").getByTestId(`order-diff-card-${diff.id}`);
    await expect(card).toHaveAttribute("data-diff-status", "DRAFT");
    // News toasts can cover the preview sidebar; dismiss them as a user would.
    await this.dismissNews();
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
    await this.post(`/orders/${next}/cancel`, this.badge(next));
    await expect(this.badge(next)).toHaveCount(0);
    return next;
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
    const { diff, price } = await flow.domClick(1, true);
    const id = diff.execution.order_id;
    await flow.active(id, price, "sell");
    await expect(flow.level(1).getByTestId(`dom-cancel-order-${id}`)).toBeVisible();
    await flow.click("dom-pro-mode-preview");
    coverage.pass("dom-one-click");

    coverage.start("drag-replace");
    await flow.replace(id);
    expect(await executionState(runtime)).toEqual(before);
    await flow.click("toggle-dom-pro-btn");
    coverage.pass("drag-replace");
  }
}

export const coreUiScenarios = [new CorePreviewScenario(), new TicketDomScenario()];