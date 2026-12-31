import { randomUUID } from "node:crypto";
import { expect } from "@playwright/test";

const sdkIds = ["create", "edit", "enable", "run", "disable"].map((action) => `sdk-${action}`);
const tabs = ["storage", "proxy", "diagnostics", "mcp"];
const moduleConfig = ({ modules, active_profile }) => ({
  active_profile, enabled: modules.filter((mod) => mod.enabled).map(({ id }) => id).sort(),
});

class SdkExtensions {
  constructor({ page, runtime, coverage }) {
    Object.assign(this, { page, runtime, coverage });
  }

  ui(id) { return this.page.getByTestId(id); }
  get(path) { return this.runtime.request(path); }
  tab(name) { return this.ui(`ext-tab-${name}`).click(); }

  async response(path, trigger, method = "GET") {
    const [res] = await Promise.all([
      this.page.waitForResponse((r) => new URL(r.url()).pathname === `/api/v1${path}` &&
        r.request().method() === method, { timeout: 15_000 }),
      trigger(),
    ]);
    expect(res.ok(), `${method} ${path}: HTTP ${res.status()}`).toBe(true);
    return res;
  }

  async json(path, trigger, method) { return (await this.response(path, trigger, method)).json(); }

  async layout() {
    const { workspaces } = await this.get("/workspaces");
    const { layout, layout_version } = workspaces.find(({ id }) => id === "ws_trading");
    return { layout, layout_version };
  }

  async guarded(flow) {
    const problems = [];
    const listeners = {
      console: (msg) => { if (msg.type() === "error") problems.push(`console.error: ${msg.text()}`); },
      pageerror: (err) => problems.push(`pageerror: ${err.message}`),
      response: (res) => { if (res.status() >= 500) problems.push(`HTTP ${res.status()}: ${new URL(res.url()).pathname}`); },
    };
    for (const [event, listener] of Object.entries(listeners)) this.page.on(event, listener);
    try {
      const original = await this.layout();
      await this.ui("topbar-modules-btn").click();
      try {
        await flow();
      } finally {
        try {
          if (await this.ui("extensions-hub-modal").isVisible()) await this.ui("extensions-hub-close-btn").click();
        } finally {
          expect(await this.layout()).toEqual(original);
          expect(problems).toEqual([]);
        }
      }
    } finally {
      for (const [event, listener] of Object.entries(listeners)) this.page.off(event, listener);
    }
  }

  async money() {
    const [portfolio, orders, trades, diffs] = await Promise.all([
      this.get("/portfolio?fresh=true"), this.get("/orders/active"), this.get("/trades"),
      this.get("/orders/diffs?limit=200"),
    ]);
    const { cash_rub, positions } = portfolio;
    expect(cash_rub).toBeDefined();
    return { cash_rub, positions: positions.map(({ ticker, quantity }) => [ticker, quantity]).sort(), orders, trades, diffs };
  }

  async sdk() {
    const id = `qa_sdk_${randomUUID().replaceAll("-", "")}`;
    const base = `/plugins/${id}`;
    const modulePath = "/modules/python_sdk/toggle";
    const status = async () => moduleConfig(await this.get("/modules/status"));
    const original = await status();
    const initiallyEnabled = original.enabled.includes("python_sdk");
    const summary = async () => (await this.get("/plugins")).plugins.find((p) => p.id === id);
    const item = this.ui(`plugin-item-${id}`);
    const editor = this.ui("sdk-code-editor");
    const marker = `SDK read-only ${id}`;
    const source = `from src.plugins.sdk import PluginContext, PluginMeta\n\nMETA = PluginMeta(id="${id}", name="${id}", version="2.0.0", author="QA", description="${marker}", permissions=("read_market",))\n\ndef run(ctx: PluginContext, ticker: str = "SBER") -> None:\n    ctx.log("${marker}")\n`;
    const toggle = async (enabled) => {
      const button = this.ui(`sdk-toggle-plugin-${id}`);
      const result = await this.json(`${base}/toggle`, () => button.click(), "POST");
      expect(result).toMatchObject({ id, enabled });
      await expect(button).toHaveText(enabled ? "Вкл" : "Выкл");
      expect(await summary()).toMatchObject({ id, enabled });
    };
    const start = (index) => { if (this.coverage.enabled(sdkIds[index])) this.coverage.start(sdkIds[index]); };
    expect(await summary()).toBeUndefined();
    try {
      start(0);
      if (!initiallyEnabled) {
        await this.tab("modules");
        const button = this.ui("toggle-module-python_sdk");
        await this.response(modulePath, () => button.click(), "POST");
        await expect(button).toHaveAttribute("aria-checked", "true");
        expect((await status()).enabled).toContain("python_sdk");
      }
      await this.response("/plugins", () => this.tab("sdk"));
      await this.ui("sdk-create-plugin-btn").click();
      const input = this.ui("sdk-new-plugin-input");
      await input.fill(id);
      const created = await this.json("/plugins/create", () => input.press("Enter"), "POST");
      expect(created).toMatchObject({ id, ast_valid: true });
      await expect(item).toContainText(`${id}.py`);
      expect(await summary()).toEqual(created.plugin);

      start(1);
      await editor.fill(source);
      const updated = await this.json(`${base}/source`, () => this.ui("save-plugin-source-btn").click(), "PUT");
      expect(updated).toMatchObject({ ast_valid: true, validation_errors: [] });
      await expect(item).toContainText(marker);
      expect(await summary()).toMatchObject({ description: marker, version: "2.0.0" });
      expect(await this.get(`${base}/source`)).toMatchObject({ source, ast_valid: true });
      await this.response(`${base}/source`, () => item.click());
      await expect(editor).toHaveValue(source);

      start(2);
      if ((await summary()).enabled) await toggle(false);
      await toggle(true);

      start(3);
      const before = await this.money();
      const result = await this.json(`${base}/run`, () => this.ui(`run-plugin-${id}`).click(), "POST");
      expect(result, result.error ?? "SDK execution").toMatchObject({ status: "OK", overlays: [], badges: [] });
      expect(result.logs.join("\n")).toContain(marker);
      const console = this.ui("sdk-output-console");
      await expect(console).toContainText("OK");
      await expect(console).toContainText(marker);
      expect((await summary()).last_result).toEqual(result);
      expect(await this.money()).toEqual(before);

      start(4);
      await toggle(false);
    } finally {
      try {
        if (await summary()) await this.runtime.request(base, { method: "DELETE", expected: [204] });
        expect(await summary()).toBeUndefined();
      } finally {
        if (!initiallyEnabled && (await status()).enabled.includes("python_sdk")) {
          await this.runtime.request(modulePath, { method: "POST", body: { enabled: false } });
        }
        expect(await status()).toEqual(original);
      }
    }
  }

  async storage() {
    const path = "/storage/usage";
    const retention = ({ modules }) => modules.map(({ module_id, retention_days }) => [module_id, retention_days]);
    const original = retention(await this.get(path));
    try {
      const usage = await this.json(path, () => this.tab("storage"));
      await expect(this.ui("storage-total-formatted")).toContainText(usage.total_formatted);
      expect(usage.modules.length).toBeGreaterThan(0);
      for (const mod of usage.modules) {
        await expect(this.ui(`storage-row-${mod.module_id}`)).toContainText(mod.name_ru);
      }
    } finally {
      // Opening Storage is read-only. Never purge data or save retention in this check.
      expect(retention(await this.get(path))).toEqual(original);
    }
  }

  async proxy() {
    const path = "/settings/proxy";
    const original = await this.get(path);
    try {
      const settings = await this.json(path, () => this.tab("proxy"));
      await expect(this.ui("proxy-enabled-toggle")).toBeChecked({ checked: settings.enabled });
      await expect(this.ui("proxy-host-input")).toHaveValue(settings.host ?? "");
      await expect(this.ui("proxy-port-input")).toHaveValue(settings.port > 0 ? String(settings.port) : "");
    } finally {
      // Credentials are write-only; do not touch the form or probe external hosts.
      expect(await this.get(path)).toEqual(original);
    }
  }

  async diagnostics() {
    await this.tab("diagnostics");
    await expect(this.ui("diagnostics-section")).toBeVisible();
    const res = await this.response("/diagnostics/bundle.zip", () => this.ui("diagnostics-download-btn").click());
    expect(res.headers()["content-type"]).toContain("application/zip");
    expect((await res.body()).subarray(0, 4)).toEqual(Buffer.from([0x50, 0x4b, 3, 4]));
    await expect(this.ui("diagnostics-status")).toContainText(".zip");
    await expect(this.ui("diagnostics-error")).toHaveCount(0);
  }

  async mcp() {
    const path = "/mcp/info";
    const original = await this.get(path);
    try {
      const info = await this.json(path, () => this.tab("mcp"));
      await expect(this.ui("mcp-server-section")).toBeVisible();
      await expect(this.ui("mcp-readonly-badge")).toContainText("AI-to-Money Wall");
      await expect(this.ui("mcp-tools-count-badge")).toContainText(`${info.tools.length} RO`);
      await this.ui("mcp-mode-stdio").click();
      await expect(this.ui("mcp-stdio-snippet")).toBeVisible();
      await this.ui("mcp-mode-http").click();
      await expect(this.ui("mcp-config-snippet")).toContainText(info.endpoint_path);
    } finally {
      // HTTP/stdio buttons only change the displayed snippet.
      expect(await this.get(path)).toEqual(original);
    }
  }

  async run() {
    const sdk = sdkIds.filter((id) => this.coverage.enabled(id));
    if (sdk.length) {
      await this.guarded(() => this.sdk());
      for (const id of sdk) this.coverage.pass(id);
    }
    for (const tab of tabs) {
      const id = `extensions-${tab}`;
      if (!this.coverage.enabled(id)) continue;
      this.coverage.start(id);
      await this.guarded(() => this[tab]());
      this.coverage.pass(id);
    }
  }
}

export const sdkExtensionsScenario = {
  name: "sdk_extensions",
  ids: [...sdkIds, ...tabs.map((tab) => `extensions-${tab}`)],
  run: (context) => new SdkExtensions(context).run(),
};