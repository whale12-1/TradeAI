import { expect } from "@playwright/test";

const flows = {
  "config-settings": "settings",
  "config-hotkeys": "hotkeys",
  "config-margin": "margin",
  "config-calendar": "calendar",
  "config-daily_brief": "dailyBrief",
  "config-model_hub": "modelHub",
  "config-journal": "journal",
  "config-notification_center": "notificationCenter",
};

class SettingsDialogs {
  constructor({ page, runtime, coverage }) {
    Object.assign(this, { page, runtime, coverage });
  }

  ui(id) { return this.page.getByTestId(id); }

  async response(path, trigger, method = "GET", query = () => true) {
    const [response] = await Promise.all([
      this.page.waitForResponse((res) => {
        const url = new URL(res.url());
        return url.pathname === `/api/v1${path}` && res.request().method() === method && query(url.searchParams);
      }, { timeout: 20_000 }),
      trigger(),
    ]);
    expect(response.ok(), `${method} ${path}: ${response.status()}`).toBe(true);
    return response.json();
  }

  async close(id, panel = id) {
    await this.ui(id).click();
    await expect(this.ui(panel)).toHaveCount(0);
  }

  async openSettings() {
    await this.ui("topbar-utility-menu-btn").click();
    await this.ui("settings-open-btn").click();
  }

  async restore(path, original, update, read = (value) => value) {
    if (JSON.stringify(read(await this.runtime.request(path))) !== JSON.stringify(original)) {
      await this.runtime.request(path, { method: "PUT", body: update });
    }
    expect(read(await this.runtime.request(path))).toEqual(original);
  }

  async settings() {
    const path = "/notification-settings";
    const original = await this.runtime.request(path);
    const quiet = this.page.getByRole("checkbox", { name: "Тихий режим", exact: true });
    const check = async (value) => {
      await expect(quiet).toBeVisible();
      await expect(quiet).toBeChecked({ checked: value });
    };
    try {
      await this.openSettings();
      await this.ui("settings-tab-hotkeys").click();
      await expect(this.ui("settings-hotkeys-save-btn")).toBeVisible();
      await this.ui("settings-tab-config").click();
      await expect(this.page.getByRole("button", { name: "Экспортировать конфиг" })).toBeVisible();
      await this.ui("settings-tab-notifications").click();
      await check(original.quiet_mode);
      const quiet_mode = !original.quiet_mode;
      await quiet.setChecked(quiet_mode);
      const saved = await this.response(path, () => this.ui("settings-save-btn").click(), "PUT");
      expect(saved).toEqual({ ...original, quiet_mode });
      expect(await this.runtime.request(path)).toEqual(saved);
      await this.close("settings-close-btn");
      await this.openSettings();
      await check(quiet_mode);
      await quiet.setChecked(original.quiet_mode);
      expect(await this.response(path, () => this.ui("settings-save-btn").click(), "PUT")).toEqual(original);
    } finally {
      await this.restore(path, original, { quiet_mode: original.quiet_mode });
      if (await this.ui("settings-close-btn").isVisible()) await this.close("settings-close-btn");
    }
  }

  async hotkeys() {
    const path = "/hotkeys";
    const original = await this.runtime.request(path);
    const key = [..."JKLMNPQUVWYZ"].find((letter) => !Object.values(original.bindings).includes(`Key${letter}`));
    expect(key).toBeDefined();
    const expected = { bindings: { ...original.bindings, focusPanel: `Key${key}` } };
    const open = () => this.ui("topbar-hotkeys-btn").click();
    try {
      await open();
      await this.ui("hotkeys-edit-btn").click();
      const binding = this.page.getByText("Фокус нижней панели", { exact: true }).locator("..").getByRole("button");
      await binding.click();
      await binding.press(`Key${key}`);
      await expect(binding).toHaveText(key);
      expect(await this.response(path, () => this.ui("settings-hotkeys-save-btn").click(), "PUT")).toEqual(expected);
      expect(await this.runtime.request(path)).toEqual(expected);
      await this.close("settings-close-btn");
      await open();
      await expect(this.ui("hotkey-bind-focusPanel")).toHaveText(key);
      await this.close("hotkeys-close-btn", "hotkeys-modal");
    } finally {
      await this.restore(path, original, original);
      if (await this.ui("settings-close-btn").isVisible()) await this.close("settings-close-btn");
      if (await this.ui("hotkeys-close-btn").isVisible()) await this.close("hotkeys-close-btn", "hotkeys-modal");
      // Refresh the in-memory bindings as well as the persisted configuration.
      await this.page.reload();
      await expect(this.ui("topbar-hotkeys-btn")).toBeVisible();
    }
  }

  async margin() {
    const modal = this.ui("account-margin-modal");
    await this.ui("topbar-account-margin").click();
    const refresh = this.ui("account-margin-refresh-btn");
    await expect(refresh).toBeEnabled();
    const [accounts, margin] = await Promise.all([
      this.response("/broker/accounts", () => refresh.click()),
      this.response("/broker/margin-limits", () => Promise.resolve()),
    ]);
    const account = accounts.find(({ is_active }) => is_active);
    expect(account).toBeDefined();
    expect(margin.account_id).toBe(account.account_id);
    await expect(modal.getByText(account.name, { exact: true })).toBeVisible();
    await expect(modal).toContainText(`${account.account_type} · ${account.status} · ${account.access_level}`);
    const status = { NORMAL: "Норма", CAUTION: "Внимание", MARGIN_CALL: "Маржин-колл", UNAVAILABLE: "Недоступно" };
    await expect(modal.getByText(status[margin.margin_status], { exact: true })).toBeVisible();
    for (const issue of margin.data_issues) await expect(modal.getByText(issue, { exact: true })).toBeVisible();
    await expect(modal.getByRole("alert")).toHaveCount(0);
    await this.close("account-margin-close-btn", "account-margin-modal");
  }

  async calendar() {
    const modal = this.ui("portfolio-calendar-modal");
    const opener = this.ui("open-calendar-btn");
    if (await opener.isVisible()) await opener.click();
    else {
      await this.ui("open-command-palette").click();
      await this.ui("command-palette-input").fill("календарь");
      await this.ui("command-item-action-calendar").click();
    }
    const refresh = this.ui("calendar-refresh-btn");
    await expect(refresh).toHaveText("Обновить");
    const data = await this.response("/calendar/events", () => refresh.click(), "GET", (query) =>
      query.get("scope") === "portfolio" && query.get("days_ahead") === "30");
    await expect(refresh).toHaveText("Обновить");
    await expect(modal.getByRole("alert")).toHaveCount(0);
    const rows = modal.locator("tbody tr");
    await expect(rows).toHaveCount(data.events.length);
    for (const [i, event] of data.events.entries()) {
      await expect(rows.nth(i).getByRole("button", { name: event.ticker, exact: true })).toBeVisible();
      await expect(rows.nth(i).locator("td").nth(2)).toHaveText(event.title);
    }
    const issues = this.ui("calendar-data-issues").locator(":scope > div");
    if (data.data_issues.length) await expect(issues).toHaveText(data.data_issues.map(({ source, message }) => `${source}: ${message}`));
    else await expect(issues).toHaveCount(0);
    await this.close("calendar-close-btn", "portfolio-calendar-modal");
  }

  async dailyBrief() {
    await this.ui("open-command-palette").click();
    const command = this.ui("command-item-action-daily-brief");
    if (!(await command.isVisible())) await this.ui("command-palette-input").fill("бриф");
    const data = await this.response("/ai/daily-brief", () => command.click());
    const modal = this.ui("daily-brief-modal");
    await expect(modal).toContainText(data.summary);
    await expect(modal).toContainText(`Kill Switch ${data.terminal.kill_switch_active ? "ON" : "OFF"}`);
    if (data.forward_test) await expect(modal).toContainText(`Forward ${data.forward_test.active_trading_days}/${data.forward_test.target_days}`);
    await this.close("daily-brief-close-btn", "daily-brief-modal");
  }

  async notificationCenter() {
    const path = "/notifications/preferences";
    const values = ({ dnd_enabled, categories }) => ({ dnd_enabled, categories });
    const original = values(await this.runtime.request(path));
    const dnd = this.ui("notif-dnd-toggle");
    const open = () => this.ui("topbar-notifications-btn").click();
    const close = () => this.close("notif-drawer-close-btn", "notification-center-drawer");
    try {
      await open();
      await expect(dnd).toHaveAttribute("aria-pressed", String(original.dnd_enabled));
      const category = "execution";
      const { items } = await this.response("/notifications/inbox", () => this.ui(`notif-filter-${category}`).click(), "GET", (query) => query.get("category") === category);
      const rows = this.ui("notif-inbox-item");
      expect(items.every((item) => item.category === category)).toBe(true);
      await expect(rows).toHaveCount(items.length);
      for (const [i, item] of items.entries()) await expect(rows.nth(i)).toContainText(item.title);
      if (!items.length) await expect(this.ui("notif-empty-state")).toBeVisible();
      const dnd_enabled = !original.dnd_enabled;
      expect(values(await this.response(path, () => dnd.click(), "PUT"))).toEqual({ ...original, dnd_enabled });
      expect(values(await this.runtime.request(path))).toEqual({ ...original, dnd_enabled });
      await close();
      await open();
      await expect(dnd).toHaveAttribute("aria-pressed", String(dnd_enabled));
      expect(values(await this.response(path, () => dnd.click(), "PUT"))).toEqual(original);
    } finally {
      await this.restore(path, original, { dnd_enabled: original.dnd_enabled }, values);
      if (await this.ui("notif-drawer-close-btn").isVisible()) await close();
    }
  }

  async modelHub() {
    const [status, catalog] = await Promise.all([
      this.response("/models/status", () => this.ui("model-hub-card").click()),
      this.response("/models/catalog", () => Promise.resolve()),
    ]);
    const labels = { fallback: "Не загружена / Fallback", local_gguf: "Локальная GGUF (Vulkan)", ollama: "Ollama", cloud_byok: "Cloud BYOK" };
    const slot = this.ui("model-slot-status");
    await expect(slot.getByText(labels[status.active_mode], { exact: true })).toBeVisible();
    if (status.active_model_name) await expect(slot).toContainText(status.active_model_name);
    expect(catalog.length).toBeGreaterThan(0);
    const modal = this.ui("model-hub-modal");
    for (const { name, compatibility_label } of catalog) {
      const label = modal.getByText(name, { exact: true });
      await expect(label).toBeVisible();
      await expect(label.locator("..")).toContainText(compatibility_label);
    }
    await this.close("model-hub-close-btn", "model-hub-modal");
  }

  async journal() {
    const { items, summary } = await this.response("/journal/trades", () => this.page.keyboard.press("Alt+j"));
    expect(items.length).toBeGreaterThan(0);
    const panel = this.ui("unified-journal-panel");
    await expect(panel.getByText("Сделок:", { exact: true }).locator("..")).toHaveText(`Сделок: ${summary.total_trades}`);
    await expect(panel.locator('[data-testid^="journal-row-"]')).toHaveCount(items.length);
    for (const { id, ticker } of items) await expect(this.ui(`journal-row-${id}`)).toContainText(ticker);
    await this.close("journal-close-btn", "unified-journal-panel");
  }

  async layout() {
    const { workspaces } = await this.runtime.request("/workspaces");
    const { layout, layout_version } = workspaces.find(({ id }) => id === "ws_trading");
    return { layout, layout_version };
  }

  async run() {
    for (const [id, method] of Object.entries(flows)) {
      if (!this.coverage.enabled(id)) continue;
      this.coverage.start(id);
      const layout = await this.layout();
      const issues = [];
      const listeners = {
        console: (msg) => { if (msg.type() === "error") issues.push(`console.error: ${msg.text()}`); },
        pageerror: (error) => issues.push(`pageerror: ${error.message}`),
        response: (res) => { if (res.status() >= 500) issues.push(`HTTP ${res.status()}: ${new URL(res.url()).pathname}`); },
      };
      for (const [event, listener] of Object.entries(listeners)) this.page.on(event, listener);
      try {
        await this[method]();
      } finally {
        for (const [event, listener] of Object.entries(listeners)) this.page.off(event, listener);
      }
      expect(issues, id).toEqual([]);
      expect(await this.layout(), `${id}: ws_trading layout and version`).toEqual(layout);
      this.coverage.pass(id);
    }
  }
}

export const settingsDialogsScenario = {
  name: "settings_dialogs",
  ids: Object.keys(flows),
  run: (context) => new SettingsDialogs(context).run(),
};