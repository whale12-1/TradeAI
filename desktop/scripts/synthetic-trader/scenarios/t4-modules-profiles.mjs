import { expect } from "@playwright/test";

const modules = {
  intraday_micro: { feature: "sidebar-tab-scanner" },
  market_table: { feature: "workspace-tab-ws_quik_table" },
  bonds_yield: { feature: "workspace-tab-ws_bonds" },
  conditional_orders: { feature: "orders-subtab-conditional", tab: "tab-orders" },
  news_blackbox: { feature: "bottom-tab-news" },
  ml_xray: { feature: "bottom-tab-xray" },
  python_sdk: { read: /^\/api\/v1\/plugins\/overlays\// },
  bot_runner: { feature: "bottom-tab-bots" },
  execution_pro: { feature: "orderbook-bid-row", tab: "bottom-tab-orderbook", requires: "intraday_micro" },
  multi_chart: { feature: "chart-multichart-toggle" },
};
const profiles = ["intraday", "swing", "bonds_investor", "quik_pro"];
const checks = [
  ...Object.entries(modules).map(([key, spec]) => ({ id: `module-${key}`, key, spec })),
  ...profiles.map((key) => ({ id: `profile-${key}`, key })),
];
const statusPath = "/modules/status";
const enabled = (status) => status.modules.filter((mod) => mod.enabled).map(({ id }) => id).sort();
const config = (status) => ({ enabled: enabled(status), profile: status.active_profile });
const post = (path, body) => ({ path, options: { method: "POST", body } });
const toggle = (id, value) => post(`/modules/${id}/toggle`, { enabled: value });
const apply = (id) => post(`/modules/profile/${id}`);

class ModulesProfiles {
  constructor({ page, runtime, coverage }) {
    Object.assign(this, { page, runtime, coverage });
  }

  ui(id) { return this.page.getByTestId(id); }
  status() { return this.runtime.request(statusPath); }
  hub() { return this.ui("extensions-hub-modal"); }
  switch(id) { return this.hub().getByTestId(`toggle-module-${id}`); }
  async tab(name) {
    if (!(await this.hub().isVisible())) await this.ui("topbar-modules-btn").click();
    await this.ui(`ext-tab-${name}`).click();
  }
  async close() {
    if (await this.hub().isVisible()) await this.ui("extensions-hub-close-btn").click();
    await expect(this.hub()).toHaveCount(0);
  }
  async layout() {
    const { workspaces } = await this.runtime.request("/workspaces");
    const { layout, layout_version } = workspaces.find(({ id }) => id === "ws_trading");
    return { layout, layout_version };
  }
  async checkSwitches(status) {
    for (const { id, enabled: on } of status.modules) {
      await expect(this.switch(id)).toHaveAttribute("aria-checked", String(on));
    }
  }
  async checkShell(status) {
    await expect(this.ui("topbar-modules-btn")).toHaveAttribute("title",
      `Профиль и модули (${enabled(status).length}/${status.modules.length})`);
  }
  async mutate({ path, options }, button) {
    const [response] = await Promise.all([
      this.page.waitForResponse((res) => res.request().method() === "POST" &&
        new URL(res.url()).pathname === `/api/v1${path}`, { timeout: 15_000 }),
      button.click(),
    ]);
    expect(response.ok(), `${path}: HTTP ${response.status()}`).toBe(true);
    if (options.body) expect(response.request().postDataJSON()).toEqual(options.body);
    const result = await response.json();
    const persisted = await this.status();
    expect(config(persisted)).toEqual(config(result));
    await expect(button).toBeEnabled();
    await this.checkShell(persisted);
    return persisted;
  }

  async changeModule(key, on, spec = {}) {
    await this.tab("modules");
    const button = this.switch(key);
    await expect(button).toHaveAttribute("aria-checked", String(!on));
    const before = await this.status();
    const reads = [];
    const record = (req) => {
      if (req.method() === "GET" && spec.read?.test(new URL(req.url()).pathname)) reads.push(req);
    };
    this.page.on("request", record);
    try {
      const status = await this.mutate(toggle(key, on), button);
      expect(enabled(status)).toEqual(on ? [...enabled(before), key].sort() : enabled(before).filter((id) => id !== key));
      await this.checkSwitches(status);
      if (spec.read && on) {
        await expect.poll(() => reads.length).toBeGreaterThan(0);
        expect((await reads[0].response())?.ok()).toBe(true);
      } else if (spec.read) expect(reads).toEqual([]);
      await this.close();
      if (spec.tab) await this.ui(spec.tab).click();
      if (spec.feature) {
        const feature = this.ui(spec.feature).first();
        if (on) await expect(feature).toBeVisible();
        else await expect(feature).toHaveCount(0);
        if (key === "multi_chart" && !on) await expect(this.ui("multichart-view")).toHaveCount(0);
      }
    } finally {
      this.page.off("request", record);
    }
  }

  async module(key, spec, original) {
    const initial = enabled(original);
    if (spec.requires && !initial.includes(spec.requires)) await this.changeModule(spec.requires, true);
    if (!initial.includes(key)) await this.changeModule(key, true, spec);
    if (key === "multi_chart") {
      await this.ui(spec.feature).click();
      await expect(this.ui("multichart-view")).toBeVisible();
    }
    await this.changeModule(key, false, spec);
    await this.changeModule(key, true, spec);
    if (key === "multi_chart") await expect(this.ui(spec.feature)).toHaveAttribute("aria-pressed", "false");
    if (!initial.includes(key)) await this.changeModule(key, false, spec);
    if (spec.requires && !initial.includes(spec.requires)) await this.changeModule(spec.requires, false);
  }

  async profile(key, original) {
    const definition = original.profiles.find(({ id }) => id === key);
    await this.tab("profiles");
    const button = this.hub().getByTestId(`apply-profile-${key}`);
    const status = await this.mutate(apply(key), button);
    expect(config(status)).toEqual({ enabled: [...definition.enabled_modules].sort(), profile: key });
    await expect(button).toHaveText("Выбран");
    await expect(this.hub().getByText("Активен", { exact: true })).toHaveCount(1);
    await expect(this.ui("topbar-modules-btn")).toHaveText(definition.name_ru);
    await this.tab("modules");
    await this.checkSwitches(status);
  }

  async restore(original, layout) {
    const restoreActions = (current) => JSON.stringify(config(current)) === JSON.stringify(config(original)) ? [] :
      original.active_profile ? [apply(original.active_profile)] : original.modules
        .filter(({ id, enabled: on }) => current.modules.find((mod) => mod.id === id)?.enabled !== on)
        .map(({ id, enabled: on }) => toggle(id, on));
    try {
      for (const action of restoreActions(await this.status())) {
        if (original.active_profile) {
          await this.tab("profiles");
          await this.mutate(action, this.ui(`apply-profile-${original.active_profile}`));
        } else {
          await this.tab("modules");
          await this.mutate(action, this.switch(action.path.split("/")[2]));
        }
      }
    } catch (error) {
      // Restore persisted config even if the browser cannot drive the cleanup.
      for (const { path, options } of restoreActions(await this.status())) await this.runtime.request(path, options);
      expect(config(await this.status())).toEqual(config(original));
      expect(await this.layout()).toEqual(layout);
      throw error;
    }
    const restored = await this.status();
    expect(config(restored), "exact original module set and active profile").toEqual(config(original));
    await this.tab("modules");
    await this.checkSwitches(restored);
    await this.close();
    await this.checkShell(restored);
    expect(await this.layout(), "ws_trading layout and layout_version unchanged").toEqual(layout);
  }

  async run() {
    for (const { id, key, spec } of checks) {
      if (!this.coverage.enabled(id)) continue;
      this.coverage.start(id);
      const issues = [];
      const listeners = {
        console: (msg) => { if (msg.type() === "error") issues.push(`console.error: ${msg.text()}`); },
        pageerror: (error) => issues.push(`pageerror: ${error.message}`),
        response: (res) => { if (res.status() >= 500) issues.push(`HTTP ${res.status()}: ${new URL(res.url()).pathname}`); },
      };
      for (const [event, listener] of Object.entries(listeners)) this.page.on(event, listener);
      try {
        const [original, layout] = await Promise.all([this.status(), this.layout()]);
        try {
          if (spec) await this.module(key, spec, original);
          else await this.profile(key, original);
          expect(await this.layout(), `${id}: layout before restoration`).toEqual(layout);
        } finally {
          await this.restore(original, layout);
        }
      } finally {
        for (const [event, listener] of Object.entries(listeners)) this.page.off(event, listener);
      }
      expect(issues, id).toEqual([]);
      this.coverage.pass(id);
    }
  }
}

export const modulesProfilesScenario = {
  name: "modules_profiles",
  ids: checks.map(({ id }) => id),
  run: (context) => new ModulesProfiles(context).run(),
};