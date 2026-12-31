import { expect } from "@playwright/test";
import { randomUUID } from "node:crypto";

const presets = "/chart/indicator-presets";
const ids = ["chart-timeframe", "chart-pan", "chart-zoom", "chart-replay", "chart-multi-chart",
  ...["create", "read", "update", "delete"].map((action) => `indicator-preset-${action}`)];

class ChartControls {
  constructor({ page, runtime, coverage }) {
    Object.assign(this, { page, runtime, coverage });
    this.name = `QA chart ${randomUUID()}`;
    this.workspace = page.locator('[data-testid^="workspace-tab-"]').filter({ hasText: this.name });
  }

  test(id) { return this.page.getByTestId(id); }
  canvas() { return this.test("candle-chart-canvas").first(); }
  async check(id, action) {
    this.coverage.start(id);
    await action();
  }

  async selectTimeframe(tf) {
    const compact = this.test("tf-compact-select").first();
    if (await compact.isVisible()) {
      await compact.selectOption(tf);
      await expect(compact).toHaveValue(tf);
    } else {
      const button = this.test(`tf-${tf}`).first();
      await button.click();
      await expect(button).toHaveAttribute("aria-pressed", "true");
    }
  }

  async timeframe() {
    const ticker = await this.test("chart-ticker").first().innerText();
    const [response] = await Promise.all([
      this.page.waitForResponse((res) => {
        const url = new URL(res.url());
        return url.pathname.endsWith(`/market/${ticker}/candles`) && url.searchParams.get("timeframe") === "1h";
      }),
      this.selectTimeframe("1h"),
    ]);
    expect(response.ok()).toBe(true);
    const data = await response.json();
    expect((data.candles ?? data).length).toBeGreaterThan(1);
    await expect(this.test("ohlcv-readout").first()).toContainText(/O .+H .+L .+C /);
  }

  range() {
    return this.canvas().evaluate(({ dataset }) => ({ from: Number(dataset.visibleFrom), to: Number(dataset.visibleTo) }));
  }

  async pan() {
    await this.test("zoom-1d").first().click();
    await expect.poll(async () => (await this.range()).from).not.toBeNaN();
    const before = await this.range();
    const { x, y, width, height } = await this.canvas().boundingBox();
    await this.page.mouse.move(x + width * 0.4, y + height * 0.5);
    await this.page.mouse.down();
    try { await this.page.mouse.move(x + width * 0.7, y + height * 0.5, { steps: 12 }); }
    finally { await this.page.mouse.up(); }
    await expect.poll(async () => Math.abs((await this.range()).from - before.from)).toBeGreaterThan(1);
    const after = await this.range();
    expect(after.to - after.from).toBeCloseTo(before.to - before.from, 0);
  }

  async zoom() {
    const width = async () => { const { from, to } = await this.range(); return to - from; };
    const before = await width();
    await this.test("zoom-all").first().click();
    await expect.poll(width).toBeGreaterThan(before + 1);
  }

  async toolbar(button) {
    if (!await this.test(button).isVisible()) await this.test("chart-tools-overflow-btn").click();
    await this.test(button).click();
  }

  async closeReplay() {
    if (await this.test("replay-close-btn").isVisible()) await this.test("replay-close-btn").click();
    await expect(this.test("bar-replay-bar")).toHaveCount(0);
  }

  async replay() {
    await this.toolbar("chart-replay-btn");
    try {
      await this.test("replay-tf-select").selectOption("1h");
      await this.test("replay-start-btn").click();
      const counter = this.test("replay-bar-counter");
      await expect(counter).toBeVisible();
      const before = await counter.innerText();
      await this.test("replay-step-btn").click();
      await expect(counter).not.toHaveText(before);
      await expect(this.test("replay-error-banner")).toHaveCount(0);
    } finally { await this.closeReplay(); }
  }

  async closeMulti() {
    const toggle = this.test("chart-multichart-toggle");
    if (await toggle.getAttribute("aria-pressed") === "true") await toggle.click();
    await expect(this.test("multichart-view")).toHaveCount(0);
    await expect(this.test("candle-chart-canvas")).toHaveCount(1);
  }

  async multiChart() {
    await this.test("chart-multichart-toggle").click();
    try {
      const chart = this.test("multichart-view");
      await expect(chart).toBeVisible();
      await expect(chart.getByTestId("candle-chart-canvas")).toHaveCount(2);
      const companion = this.test("multichart-companion-select");
      for (const symbol of ["IMOEXF", "CNY"]) {
        await companion.selectOption(symbol);
        await expect(this.test("multichart-companion-ticker")).toContainText(symbol);
        const pane = this.test("multichart-companion");
        await expect(pane.getByTestId("candle-chart-canvas")).toBeVisible();
        await expect(pane.getByTestId("ohlcv-readout")).toContainText(/O .+H .+L .+C /);
      }
    } finally { await this.closeMulti(); }
  }

  async openPresets() {
    if (!await this.test("chart-tools-layer").isVisible()) await this.toolbar("chart-tools-btn");
    await expect(this.test("indicator-selector").getByRole("button", { name: "EMA", exact: true })).toBeVisible();
  }

  async preset() { return (await this.runtime.request(presets)).find(({ name }) => name === this.name) ?? null; }
  presetSelect() { return this.test("chart-indicator-preset-select"); }
  indicator(kind) { return this.test("indicator-selector").getByRole("button", { name: kind, exact: true }); }

  async readPreset(kinds) {
    await this.page.reload();
    await this.workspace.click();
    await expect(this.workspace).toHaveAttribute("aria-current", "page");
    await this.openPresets();
    const row = await this.preset();
    expect(row.id).toBe(this.presetId);
    expect(row.indicators.map(({ kind }) => kind)).toEqual(kinds);
    await this.presetSelect().selectOption(row.id);
    for (const kind of kinds) await expect(this.indicator(kind)).toHaveAttribute("aria-pressed", "true");
  }

  async presetLifecycle() {
    await this.check("indicator-preset-create", async () => {
      await this.openPresets();
      await this.indicator("EMA").click();
      await this.test("chart-indicator-preset-name").fill(this.name);
      await this.test("chart-indicator-preset-save-btn").click();
      await expect(this.presetSelect().locator("option").filter({ hasText: this.name })).toHaveCount(1);
      const row = await this.preset();
      this.presetId = row.id;
      expect(row.indicators.map(({ kind }) => kind)).toEqual(["EMA"]);
    });
    await this.check("indicator-preset-read", () => this.readPreset(["EMA"]));
    await this.check("indicator-preset-update", async () => {
      await this.indicator("SMA").click();
      const [res] = await Promise.all([
        this.page.waitForResponse((r) => r.request().method() === "PATCH" && r.url().endsWith(`${presets}/${this.presetId}`)),
        this.test("chart-indicator-preset-update-btn").click(),
      ]);
      expect(res.ok()).toBe(true);
      await this.readPreset(["EMA", "SMA"]);
    });
    await this.check("indicator-preset-delete", async () => {
      await this.test("chart-indicator-preset-delete-btn").click();
      await expect(this.presetSelect().locator("option").filter({ hasText: this.name })).toHaveCount(0);
      expect(await this.preset()).toBeNull();
    });
  }

  async tradingLayout() {
    const { workspaces } = await this.runtime.request("/workspaces");
    const { layout, layout_version } = workspaces.find(({ id }) => id === "ws_trading");
    return { layout, layout_version };
  }

  async cleanup(layout) {
    try {
      const row = await this.preset();
      if (row) {
        await this.runtime.request(`${presets}/${row.id}`, { method: "DELETE" });
        expect(await this.preset()).toBeNull();
      }
    } finally {
      try {
        if (await this.workspace.count()) {
          await this.closeReplay();
          await this.closeMulti();
          if (await this.test("chart-tools-layer").isVisible()) await this.test("chart-tools-layer").getByRole("button", { name: "Закрыть", exact: true }).click();
          await this.selectTimeframe("1d");
        }
      } finally {
        if (await this.workspace.count()) {
          const id = (await this.workspace.getAttribute("data-testid")).slice("workspace-tab-".length);
          await this.test(`workspace-delete-${id}`).click();
          await expect(this.workspace).toHaveCount(0);
        }
        await this.test("workspace-tab-ws_trading").click();
        expect(await this.tradingLayout()).toEqual(layout);
      }
    }
  }

  async run() {
    const layout = await this.tradingLayout();
    const issues = [];
    const listeners = {
      console: (message) => { if (message.type() === "error") issues.push(message.text()); },
      pageerror: (error) => issues.push(error.message),
      response: (res) => { if (res.status() >= 500) issues.push(`HTTP ${res.status()} ${new URL(res.url()).pathname}`); },
    };
    for (const [event, listener] of Object.entries(listeners)) this.page.on(event, listener);
    try {
      await this.test("workspace-add-btn").click();
      await this.test("workspace-name-input").fill(this.name);
      await this.test("workspace-create-submit").click();
      await expect(this.workspace).toHaveAttribute("aria-current", "page");
      await expect(this.canvas()).toBeVisible();
      await this.check("chart-timeframe", () => this.timeframe());
      await this.check("chart-pan", () => this.pan());
      await this.check("chart-zoom", () => this.zoom());
      await this.check("chart-replay", () => this.replay());
      await this.check("chart-multi-chart", () => this.multiChart());
      await this.presetLifecycle();
    } catch (error) {
      throw new Error(`${error.message}
Chart diagnostics: ${issues.join(" | ")}`, { cause: error });
    } finally {
      try { await this.cleanup(layout); }
      catch (error) { throw new Error(`${error.message}
Cleanup diagnostics: ${issues.join(" | ")}`, { cause: error }); }
      finally { for (const [event, listener] of Object.entries(listeners)) this.page.off(event, listener); }
    }
    expect(issues, "chart console, uncaught errors and HTTP 5xx").toEqual([]);
    for (const id of ids) this.coverage.pass(id);
  }
}

export const chartControlsScenario = {
  name: "chart_controls",
  ids,
  run: (context) => new ChartControls(context).run(),
};
