import { expect } from "@playwright/test";

const builtIns = ["trading", "quik_table", "bonds", "analytics", "autopilot", "options"];
const widgets = [
  ["chart", true], ["dom_pro", true], ["orderbook_tape", true], ["watchlist"],
  ["portfolio"], ["screener"], ["bonds"], ["options"], ["orders_stops", true],
  ["pocket"], ["journal"], ["news"], ["autopilot"], ["copilot"], ["ai_widget"],
];
const presets = {
  scalping: ["chart-scalp-1", "dom-scalp-1", "chart-scalp-2", "dom-scalp-2", "orders-scalp", "pocket-scalp"],
  quad_charts: ["chart-q1", "chart-q2", "chart-q3", "chart-q4", "watchlist-quad"],
  ai_research: ["chart-ai", "screener-ai", "news-ai", "copilot-ai", "ai-widget-1"],
  bonds: ["bonds-main", "chart-bonds", "portfolio-bonds", "pocket-bonds"],
};
const tabPrefix = "widget-tab-";

class WorkspaceLifecycle {
  constructor(page, coverage) {
    this.page = page;
    this.coverage = coverage;
    this.tabs = page.locator(`[data-testid^="${tabPrefix}"]`);
  }

  test(id) { return this.page.getByTestId(id); }

  async check(id, action) {
    this.coverage.start(id);
    await action();
    this.coverage.pass(id);
  }

  async switchTo(id) {
    const tab = this.test(`workspace-tab-${id}`);
    await tab.click();
    await expect(tab).toHaveAttribute("aria-current", "page");
  }

  async panelIds() {
    return this.tabs.evaluateAll((tabs, prefix) => tabs.map((tab) => tab.dataset.testid.slice(prefix.length)).sort(), tabPrefix);
  }

  async expectPanels(ids) {
    await expect.poll(() => this.panelIds()).toEqual([...ids].sort());
  }

  async preset(id) {
    await this.test("layout-preset-btn").click();
    await this.test(`layout-preset-${id}`).click();
  }

  async workspaceMutation(method, suffix, action) {
    const path = `/api/v1/workspaces/${this.customId}${suffix}`;
    const [response] = await Promise.all([
      this.page.waitForResponse((res) => new URL(res.url()).pathname === path && res.request().method() === method),
      action(),
    ]);
    expect(response.ok(), `${method} ${path}: HTTP ${response.status()}`).toBe(true);
    await response.finished();
  }

  async create() {
    await this.test("workspace-add-btn").click();
    await this.test("workspace-name-input").fill("QA Dockview lifecycle");
    await this.test("workspace-create-submit").click();
    const tab = this.page.locator('[data-testid^="workspace-tab-"]').filter({ hasText: "QA Dockview lifecycle" });
    await expect(tab).toBeVisible();
    this.customId = (await tab.getAttribute("data-testid")).slice("workspace-tab-".length);
    await this.switchTo(this.customId);
    await expect(this.test(`${tabPrefix}chart-main`)).toBeVisible();
  }

  async remove() {
    if (!this.customId) return;
    await this.workspaceMutation("DELETE", "", () => this.test(`workspace-delete-${this.customId}`).click());
    await expect(this.test(`workspace-tab-${this.customId}`)).toHaveCount(0);
    this.customId = undefined;
  }

  async widget(type, linked, baseline) {
    let id;
    let panel;
    const checkpoint = (action, fn) => this.check(`${type}-widget-${action}`, fn);
    await checkpoint("add", async () => {
      await this.test("add-widget-btn").click();
      await expect(this.test("widget-catalog-drawer")).toBeVisible();
      const add = () => this.test(`add-catalog-widget-${type}`).click();
      if (type === "chart") await this.workspaceMutation("PATCH", "", add);
      else await add();
      await expect(this.test("widget-catalog-drawer")).toHaveCount(0);
      const tab = this.page.locator(`[data-testid^="${tabPrefix}${type}-"]`).and(
        this.page.locator(baseline.map((key) => `:not([data-testid="${tabPrefix}${key}"])`).join("")),
      );
      await expect(tab).toBeVisible();
      id = (await tab.getAttribute("data-testid")).slice(tabPrefix.length);
      panel = this.page.locator(".dv-groupview").filter({ has: this.test(`${tabPrefix}${id}`) })
        .locator(".dv-content-container > *");
      await expect(panel.first()).toBeVisible();
      await this.expectPanels([...baseline, id]);
      if (type === "chart") {
        await this.page.reload({ waitUntil: "domcontentloaded" });
        await this.switchTo(this.customId);
        await this.expectPanels([...baseline, id]);
        await expect(panel.first()).toBeVisible();
      }
    });

    await checkpoint("maximize", async () => {
      const button = this.test(`widget-maximize-${id}`);
      const group = this.page.locator(".dv-groupview").filter({ has: button });
      const width = async () => (await group.boundingBox())?.width ?? 0;
      const original = await width();
      const label = await button.getAttribute("aria-label");
      await button.click();
      await expect(button).not.toHaveAttribute("aria-label", label);
      await expect.poll(width).toBeGreaterThan(original);
      await expect(panel.first()).toBeVisible();
      await button.click();
      await expect(button).toHaveAttribute("aria-label", label);
      await expect.poll(async () => Math.abs(await width() - original)).toBeLessThan(2);
    });

    const link = this.test(`widget-link-${id}`);
    if (linked) {
      await checkpoint("link", async () => {
        const picker = link.locator("select");
        await expect(picker).toHaveValue("blue");
        await this.test("watchlist-row-SBER").click();
        await expect(this.test(`${tabPrefix}${id}`)).toContainText("SBER");
        await picker.selectOption("green");
        await expect(picker).toHaveValue("green");
        await this.test("watchlist-row-GAZP").click();
        await expect(this.test(`${tabPrefix}chart-main`)).toContainText("GAZP");
        await expect(this.test(`${tabPrefix}${id}`)).toContainText("SBER");
        await picker.selectOption("blue");
        await expect(picker).toHaveValue("blue");
        await this.test("watchlist-row-SBER").click();
        await this.workspaceMutation("PATCH", "", () => this.test("watchlist-row-GAZP").click());
        await expect(this.test(`${tabPrefix}${id}`)).toContainText("GAZP");
        await this.test("watchlist-row-SBER").click();
      });
    } else {
      await expect(link).toHaveCount(0);
    }

    await checkpoint("close", async () => {
      await this.workspaceMutation("PATCH", "", () => this.test(`widget-close-${id}`).click());
      await expect(this.test(`${tabPrefix}${id}`)).toHaveCount(0);
      await expect(panel).toHaveCount(0);
      await this.expectPanels(baseline);
    });
  }

  async run() {
    await this.switchTo("ws_trading");
    await expect(this.test("watchlist-row-SBER")).toBeVisible();
    const trading = await this.panelIds();
    try {
      for (const name of builtIns) await this.check(`ws_${name}-open`, () => this.switchTo(`ws_${name}`));
      this.coverage.start("workspace-create");
      await this.create();
      // The matrix groups creation and deletion into one workspace checkpoint.
      await this.remove();
      this.coverage.pass("workspace-create");
      await this.create();
      const baseline = await this.panelIds();
      await this.check("workspace-preset", async () => {
        await this.workspaceMutation("PATCH", "", () => this.preset("classic"));
        await this.expectPanels([...new Set([...baseline, "copilot-main"])]);
        for (const [name, ids] of Object.entries(presets)) {
          await this.workspaceMutation("PATCH", "", () => this.preset(name));
          await this.expectPanels(ids);
        }
        await this.page.reload({ waitUntil: "domcontentloaded" });
        await this.switchTo(this.customId);
        await this.expectPanels(presets.bonds);
        await expect(this.test(`${tabPrefix}bonds-main`)).toBeVisible();
      });
      await this.check("workspace-reset", async () => {
        await this.test("layout-preset-btn").click();
        await this.workspaceMutation("POST", "/reset-layout", () => this.test("layout-reset-btn").click());
        await this.expectPanels(baseline);
        await this.page.reload({ waitUntil: "domcontentloaded" });
        await this.switchTo(this.customId);
        await this.expectPanels(baseline);
      });
      for (const [type, linked] of widgets) await this.widget(type, linked, baseline);
    } finally {
      await this.remove();
      await this.switchTo("ws_trading");
      await this.expectPanels(trading);
      await expect(this.test("watchlist-row-SBER")).toBeVisible();
      await this.test("watchlist-row-SBER").click();
    }
  }
}

export const workspaceDockviewScenario = {
  name: "workspaces_dockview",
  ids: [
    ...builtIns.map((name) => `ws_${name}-open`),
    "workspace-create", "workspace-preset", "workspace-reset",
    ...widgets.flatMap(([type, linked]) => ["add", "maximize", "close", ...(linked ? ["link"] : [])]
      .map((action) => `${type}-widget-${action}`)),
  ],
  run: ({ page, coverage }) => new WorkspaceLifecycle(page, coverage).run(),
};