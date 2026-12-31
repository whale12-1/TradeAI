import { expect } from "@playwright/test";
import { randomUUID } from "node:crypto";

const tools = { horizontal_level: 1, trendline: 2, parallel_channel: 3, rectangle: 2, fib_retracement: 2 };
const actions = ["create", "read", "update", "reload", "delete"];
const ids = Object.keys(tools).flatMap((tool) => actions.map((action) => `${tool}-${action}`));
const endpoint = "/chart/annotations";
const fields = ["ticker", "type", "price", "price_end", "price_channel", "ts_start", "ts_end", "ts_channel"];

function coordinates(row) {
  return Object.fromEntries(fields.map((key) => {
    const value = row[key];
    if (value == null) return [key, null];
    if (key.startsWith("ts_")) return [key, new Date(value).toISOString()];
    if (!key.startsWith("price")) return [key, value];
    const [, whole, fraction = ""] = /^(\d+)(?:\.(\d+))?$/.exec(String(value));
    return [key, `${BigInt(whole)}.${fraction.replace(/0+$/, "")}`];
  }));
}

class ChartDrawings {
  constructor({ page, runtime, coverage }) {
    Object.assign(this, { page, runtime, coverage });
    this.name = `QA drawings ${randomUUID()}`;
    this.workspace = page.locator('[data-testid^="workspace-tab-"]').filter({ hasText: this.name });
    this.created = new Set();
  }

  test(id) { return this.page.getByTestId(id); }
  start(tool, action) { this.coverage.start(`${tool}-${action}`); }
  rows() { return this.runtime.request(`${endpoint}?ticker=${encodeURIComponent(this.ticker)}`); }
  shape(id) { return this.page.locator(`[data-annotation-id="${id}"]`); }

  async mutation(method, suffix, gesture) {
    const [response] = await Promise.all([
      this.page.waitForResponse((res) => res.request().method() === method &&
        new URL(res.url()).pathname === `/api/v1${endpoint}${suffix}`),
      gesture(),
    ]);
    if (!response.ok()) throw new Error(`${method} ${response.url()}: ${response.status()} ${await response.text()}`);
    return method === "DELETE" ? null : response.json();
  }

  async verify(row) {
    const shape = this.shape(row.id);
    await expect(shape).toBeVisible();
    await expect.poll(async () => coordinates(JSON.parse(await shape.getAttribute("data-annotation-anchors"))))
      .toEqual(coordinates(row));
    expect((await this.rows()).find(({ id }) => id === row.id)).toEqual(row);
    await expect(this.test("chart-drawing-error")).toHaveCount(0);
  }

  async openTools() {
    if (!await this.test("chart-tools-btn").isVisible()) await this.test("chart-tools-overflow-btn").click();
    await this.test("chart-tools-btn").click();
  }

  async create(tool, count) {
    await this.openTools();
    await this.test(`draw-tool-${tool}`).click();
    const capture = this.test("chart-drawing-capture");
    await expect(capture).toBeVisible();
    const { width, height } = await capture.boundingBox();
    const points = [[0.32, 0.39], [0.66, 0.54], [0.45, 0.27]].slice(0, count);
    const click = ([x, y]) => capture.click({ position: { x: width * x, y: height * y } });
    const row = await this.mutation("POST", "", async () => {
      for (const point of points) await click(point);
    });
    this.created.add(row.id);
    expect(row).toMatchObject({ type: tool, ticker: this.ticker });
    for (const [index, suffix] of ["", "_end", "_channel"].entries()) {
      if (index < count) expect(coordinates(row)[`price${suffix}`]).toMatch(/^\d+\.\d*$/);
      else expect(row[`price${suffix}`]).toBeNull();
      if (count > 1 && index < count) expect(Date.parse(row[`ts_${["start", "end", "channel"][index]}`])).not.toBeNaN();
    }
    if (count > 1) expect(row.ts_start).not.toEqual(row.ts_end);
    await expect(this.shape(row.id)).toBeVisible();
    return row;
  }

  async update(row) {
    const horizontal = row.type === "horizontal_level";
    const handle = this.test(horizontal ? `annotation-drag-${row.id}` : `drawing-handle-start-${row.id}`);
    await expect(handle).toBeVisible();
    const { x, y, width, height } = await handle.boundingBox();
    const chart = await this.test("candle-chart-canvas").boundingBox();
    const updated = await this.mutation("PATCH", `/${row.id}`, async () => {
      await this.page.mouse.move(x + width / 2, y + height / 2);
      await this.page.mouse.down();
      try { await this.page.mouse.move(x + width / 2, y + height / 2 - chart.height * 0.12, { steps: 8 }); }
      finally { await this.page.mouse.up(); }
    });
    expect(coordinates(updated).price).not.toEqual(coordinates(row).price);
    expect(coordinates(updated)).toEqual({ ...coordinates(row), price: coordinates(updated).price });
    await this.verify(updated);
    return updated;
  }

  async tradingLayout() {
    const { workspaces } = await this.runtime.request("/workspaces");
    const { layout, layout_version } = workspaces.find(({ id }) => id === "ws_trading");
    return { layout, layout_version };
  }

  async ready() {
    await expect(this.test("candle-chart-canvas")).toBeVisible();
    const compact = this.test("tf-compact-select");
    if (await compact.isVisible()) await compact.selectOption("1h");
    else await this.test("tf-1h").click();
    await this.test("candle-chart-canvas").hover();
    await expect(this.test("ohlcv-readout")).toContainText(/O .+H .+L .+C /);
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
      await this.ready();
      this.ticker = await this.test("chart-ticker").innerText();
      const updated = [];
      for (const [tool, count] of Object.entries(tools)) {
        this.start(tool, "create");
        const row = await this.create(tool, count);
        this.start(tool, "read");
        await this.verify(row);
        this.start(tool, "update");
        updated.push(await this.update(row));
      }
      this.start(updated[0].type, "reload");
      await this.page.reload({ waitUntil: "domcontentloaded" });
      await expect(this.workspace).toBeVisible();
      if (await this.workspace.getAttribute("aria-current") !== "page") await this.workspace.click();
      await this.ready();
      for (const row of updated) {
        this.start(row.type, "reload");
        await this.verify(row);
      }
      await this.openTools();
      for (const row of updated) {
        this.start(row.type, "delete");
        const button = this.test(`annotation-delete-${row.id}`);
        await this.mutation("DELETE", `/${row.id}`, () => button.click());
        await expect(button).toHaveCount(0);
        await expect(this.shape(row.id)).toHaveCount(0);
        expect((await this.rows()).some(({ id }) => id === row.id)).toBe(false);
      }
    } catch (error) {
      throw new Error(`${error.message}\nDrawing diagnostics: ${issues.join(" | ")}`, { cause: error });
    } finally {
      try {
        if (this.created.size) {
          const leftovers = (await this.rows()).filter(({ id }) => this.created.has(id));
          await Promise.all(leftovers.map(({ id }) => this.runtime.request(`${endpoint}/${id}`, { method: "DELETE" })));
          expect((await this.rows()).filter(({ id }) => this.created.has(id))).toEqual([]);
        }
      } finally {
        try {
          if (await this.workspace.count()) {
            const id = (await this.workspace.getAttribute("data-testid")).slice("workspace-tab-".length);
            await this.test(`workspace-delete-${id}`).click();
            await expect(this.workspace).toHaveCount(0);
          }
          await this.test("workspace-tab-ws_trading").click();
          expect(await this.tradingLayout()).toEqual(layout);
        } finally {
          for (const [event, listener] of Object.entries(listeners)) this.page.off(event, listener);
        }
      }
    }
    expect(issues, "drawing console, uncaught errors and HTTP 5xx").toEqual([]);
    for (const id of ids) this.coverage.pass(id);
  }
}

export const chartDrawingsScenario = {
  name: "chart_drawings",
  ids,
  run: (context) => new ChartDrawings(context).run(),
};