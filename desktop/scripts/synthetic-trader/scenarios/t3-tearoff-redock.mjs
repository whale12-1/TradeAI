import { expect } from "@playwright/test";

// Detached chrome capabilities are separate from the Dockview tab catalog.
const widgets = [
  ["chart", true, true], ["dom_pro", true, true], ["orderbook_tape", true, true],
  ["watchlist", false, true], ["portfolio"], ["screener", false, true],
  ["bonds"], ["options", true, true], ["orders_stops", true, true],
  ["pocket"], ["journal"], ["news", true], ["autopilot"],
  ["copilot", true, true], ["ai_widget"],
];
const prefix = "widget-tab-";
const timeout = 15_000;

class TearOffLifecycle {
  constructor({ page, runtime, coverage }) {
    Object.assign(this, { page, runtime, coverage });
    this.context = page.context();
    this.tabs = page.locator(`[data-testid^="${prefix}"]`);
  }

  test(id) { return this.page.getByTestId(id); }

  async panelIds() {
    return this.tabs.evaluateAll((tabs) => tabs.map(({ dataset }) => dataset.testid).sort());
  }

  async tradingLayout() {
    const { workspaces: rows } = await this.runtime.request("/workspaces");
    const { layout, layout_version } = rows.find(({ id }) => id === "ws_trading");
    return { layout, layout_version };
  }

  async runWidget([type, ticker, link]) {
    const previous = await this.panelIds();
    const tear = `${type}-widget-tear-off`;
    const redock = `${type}-widget-redock`;
    this.coverage.start(tear);
    await this.test("add-widget-btn").click();
    await this.test(`add-catalog-widget-${type}`).click();
    const added = this.page.locator(`[data-testid^="${prefix}${type}-"]${previous.map((id) => `:not([data-testid="${id}"])`).join("")}`);
    await expect(added).toBeVisible();
    const id = (await added.getAttribute("data-testid")).slice(prefix.length);
    const issues = [];
    const onConsole = (msg) => {
      if (msg.type() === "error" && msg.page() !== this.page) issues.push(msg.text());
    };
    const onPageError = (event) => { if (event.page() !== this.page) issues.push(event.error().message); };
    const onResponse = (response) => {
      if (response.status() >= 500 && response.request().frame().page() !== this.page) {
        issues.push(`HTTP ${response.status()} ${new URL(response.url()).pathname}`);
      }
    };
    this.context.on("console", onConsole);
    this.context.on("weberror", onPageError);
    this.context.on("response", onResponse);
    try {
      const [popup] = await Promise.all([
        this.page.waitForEvent("popup", { timeout }), this.test(`widget-tearoff-${id}`).click(),
      ]);
      await expect(popup.getByTestId(`detached-window-${type}`)).toBeVisible({ timeout });
      await expect(added).toHaveCount(0);
      const tickerInput = popup.getByTestId("detached-ticker-input");
      const linkPicker = popup.getByTestId("detached-link-picker").locator("select");
      if (ticker) await expect(tickerInput).toHaveValue(/^[A-Z0-9_.-]+$/);
      else await expect(tickerInput).toHaveCount(0);
      if (link) {
        await linkPicker.selectOption("green");
        await expect(linkPicker).toHaveValue("green");
      } else await expect(linkPicker).toHaveCount(0);
      expect(issues, `${type} detached diagnostics`).toEqual([]);
      this.coverage.pass(tear);

      this.coverage.start(redock);
      await Promise.all([
        popup.waitForEvent("close", { timeout }), popup.getByTestId("detached-redock-btn").click(),
      ]);
      await expect(this.test(`${prefix}${id}`)).toBeVisible();
      if (link && ["chart", "dom_pro", "orderbook_tape", "orders_stops"].includes(type)) {
        await expect(this.test(`widget-link-${id}`).locator("select")).toHaveValue("green");
      }
      expect(issues, `${type} redock diagnostics`).toEqual([]);
      await this.test(`widget-close-${id}`).click();
      await expect.poll(() => this.panelIds()).toEqual(previous);
      this.coverage.pass(redock);
    } finally {
      this.context.off("console", onConsole);
      this.context.off("weberror", onPageError);
      this.context.off("response", onResponse);
    }
  }

  async run() {
    const originalPages = new Set(this.context.pages());
    const layout = await this.tradingLayout();
    const tradingTabs = await this.panelIds();
    const name = `QA tear-off ${Date.now()}`;
    const temporary = this.page.locator('[data-testid^="workspace-tab-"]').filter({ hasText: name });
    try {
      await this.test("workspace-add-btn").click();
      await this.test("workspace-name-input").fill(name);
      await this.test("workspace-create-submit").click();
      await expect(temporary).toHaveAttribute("aria-current", "page");
      await expect(this.test(`${prefix}chart-main`)).toBeVisible();
      for (const widget of widgets) await this.runWidget(widget);
    } finally {
      try {
        await Promise.all(this.context.pages().filter((page) => !originalPages.has(page)).map((page) => page.close()));
      } finally {
        if (await temporary.count()) {
          const id = (await temporary.getAttribute("data-testid")).slice("workspace-tab-".length);
          await this.test(`workspace-delete-${id}`).click();
          await expect(temporary).toHaveCount(0);
        }
        await this.test("workspace-tab-ws_trading").click();
        await expect.poll(() => this.panelIds()).toEqual(tradingTabs);
        expect(await this.tradingLayout()).toEqual(layout);
      }
    }
  }
}

export const tearOffRedockScenario = {
  name: "tearoff_redock",
  ids: widgets.flatMap(([type]) => [`${type}-widget-tear-off`, `${type}-widget-redock`]),
  run: (context) => new TearOffLifecycle(context).run(),
};