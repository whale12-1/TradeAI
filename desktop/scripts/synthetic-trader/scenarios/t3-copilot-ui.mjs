import { expect } from "@playwright/test";
import { randomUUID } from "node:crypto";

const flows = [
  { id: "copilot-send", prompt: "Опиши текущую ситуацию по SBER без торговых действий." },
  ...Object.entries({ morning: "утро", review: "разбор-дня", screener: "скринер", quant: "квант", tactical: "тактика", alpha: "альфа" })
    .map(([name, slug]) => ({ id: `copilot-slash-${name}`, prompt: `/${slug}`, slug })),
];

const contextFlows = {
  "copilot-custom-slash": "customSlash",
  "copilot-mentions": "mentions",
  "copilot-visibility": "visibility",
  "copilot-citations": "citations",
  "copilot-pin": "pin",
  "copilot-feedback": "feedback",
};
const ids = [...flows.map(({ id }) => id), ...Object.keys(contextFlows)];

class CopilotUi {
  constructor({ page, runtime, coverage }) {
    Object.assign(this, { page, runtime, coverage });
    this.name = `QA Copilot ${randomUUID()}`;
    this.workspace = page.locator('[data-testid^="workspace-tab-"]').filter({ hasText: this.name });
  }

  ui(id) { return this.page.getByTestId(id); }

  async money() {
    const [portfolio, orders, trades] = await Promise.all([
      this.runtime.request("/portfolio?fresh=true"), this.runtime.request("/orders/active"), this.runtime.request("/trades"),
    ]);
    return {
      account: portfolio.account_id,
      cash: portfolio.cash_rub,
      positions: portfolio.positions.map(({ ticker, quantity, lots, avg_price }) => [ticker, quantity, lots, avg_price]).sort(),
      orders: orders.sort((a, b) => String(a.id).localeCompare(String(b.id))),
      trades: trades.sort((a, b) => String(a.id).localeCompare(String(b.id))),
    };
  }

  async layout() {
    const { workspaces } = await this.runtime.request("/workspaces");
    const { layout, layout_version } = workspaces.find(({ id }) => id === "ws_trading");
    return { layout, layout_version };
  }

  async send({ prompt, slug, composed = false }) {
    const input = this.ui("copilot-input");
    if (!composed) await input.fill(prompt);
    if (slug) await expect(this.ui("playbook-autocomplete").getByTestId(`playbook-option-${slug}`)).toBeVisible();
    const [response] = await Promise.all([
      this.page.waitForResponse((res) => new URL(res.url()).pathname === "/api/v1/ai/stream" &&
        res.request().method() === "POST" && res.request().postDataJSON().message === prompt, { timeout: 15_000 }),
      this.ui("copilot-send-btn").click(),
    ]);
    expect(response.ok()).toBe(true);
    expect(response.headers()["content-type"]).toContain("text/event-stream");
    const events = [...(await response.text()).matchAll(/^event: (.+)\r?\ndata: (.+)$/gm)]
      .map(([, event, data]) => [event, JSON.parse(data)]);
    const [event, done] = events.at(-1);
    expect(event).toBe("done");
    expect(done.status, done.error).toBe("ok");
    const message = done.assistant_message;
    expect(message).toMatchObject({ role: "assistant", provider: slug ? "deterministic" : "fallback_deterministic", order_diff: null });
    if (slug) expect(message.active_skill).toBe(slug);
    expect(message.content.trim()).not.toBe("");
    expect(events.filter(([kind]) => kind === "message_chunk").map(([, { delta }]) => delta).join("")).toBe(message.content);
    const rendered = this.ui(`copilot-assistant-${message.id}`);
    await expect(rendered).toBeVisible();
    const firstLine = message.content.trim().split("\n")[0].replace(/\*\*|`/g, "");
    await expect(rendered).toContainText(firstLine);
    await expect(this.ui("copilot-streaming-message")).toHaveCount(0);
    await expect(input).toHaveValue("");
    return { message, rendered, payload: response.request().postDataJSON() };
  }

  async action(path, method, button) {
    const [response] = await Promise.all([
      this.page.waitForResponse((res) => new URL(res.url()).pathname === `/api/v1${path}` &&
        res.request().method() === method, { timeout: 15_000 }),
      button.click(),
    ]);
    expect(response.ok(), `${method} ${path}: ${response.status()}`).toBe(true);
    return response;
  }

  async customSlash() {
    const slug = `qa-${randomUUID().slice(0, 8)}`;
    const title = `QA playbook ${slug}`;
    const template = "Read-only QA board summary.";
    const manager = this.ui("playbooks-manager-modal");
    const item = this.ui(`playbook-item-${slug}`);
    const close = () => manager.getByRole("button").first().click();
    const open = () => this.ui("copilot-open-playbooks-btn").click();
    const exists = async () => (await this.runtime.request("/ai/playbooks")).some((pb) => pb.slug === slug);
    try {
      await open();
      await manager.getByPlaceholder(/^slug/).fill(slug);
      await manager.getByPlaceholder("Название", { exact: true }).fill(title);
      await manager.locator("textarea").fill(template);
      const created = await this.action("/ai/playbooks", "POST", manager.getByRole("button", { name: "Сохранить плейбук" }));
      expect(await created.json()).toMatchObject({ slug, title, is_builtin: false });
      await expect(item).toBeVisible();
      await close();
      await this.ui("copilot-input").fill(`/${slug}`);
      await expect(this.ui(`playbook-option-${slug}`)).toBeVisible();
      const response = await this.action(`/ai/playbooks/${slug}/run`, "POST", this.ui("copilot-send-btn"));
      expect(await response.json()).toMatchObject({ slug, title, provider: "deterministic", artifacts: [] });
      const rendered = this.page.locator('[data-testid^="copilot-assistant-"]').filter({ hasText: title });
      await expect(rendered).toBeVisible();
      await expect(rendered).toContainText(template);
      await expect(this.ui("copilot-input")).toHaveValue("");
    } finally {
      try {
        if (await exists()) {
          if (!await manager.isVisible()) await open();
          await this.action(`/ai/playbooks/${slug}`, "DELETE", item.getByRole("button", { name: "", exact: true }));
          await expect(item).toHaveCount(0);
        }
      } finally {
        if (await exists()) await this.runtime.request(`/ai/playbooks/${slug}`, { method: "DELETE" });
        if (await manager.isVisible()) await close();
        expect(await exists()).toBe(false);
      }
    }
  }

  async mentions() {
    const input = this.ui("copilot-input");
    await input.fill("Summarize @port");
    await this.ui("copilot-mention-option-portfolio").click();
    await expect(input).toHaveValue(/^Summarize @portfolio\s*$/);
    const { payload } = await this.send({ prompt: "Summarize @portfolio", composed: true });
    expect(payload.mentions).toContain("@portfolio");
  }

  async visibility() {
    const prompt = "Summarize the current board without trading.";
    const { payload: visible } = await this.send({ prompt });
    const chart = visible.secondary_widgets.find((widget) => widget.widget_type === "chart");
    expect(chart).toMatchObject({ ai_visible: true });
    const toggle = this.ui(`widget-ai-visible-${chart.instance_id}`);
    await expect(toggle).toHaveAttribute("aria-pressed", "true");
    try {
      await toggle.click();
      await expect(toggle).toHaveAttribute("aria-pressed", "false");
      const { payload: hidden } = await this.send({ prompt });
      expect(hidden.secondary_widgets).toEqual(visible.secondary_widgets.filter((widget) => widget.instance_id !== chart.instance_id));
      for (const field of ["primary_widgets", "attached_widgets"]) {
        expect(hidden[field].map((widget) => widget.instance_id)).not.toContain(chart.instance_id);
      }
    } finally {
      if (await toggle.getAttribute("aria-pressed") === "false") await toggle.click();
      await expect(toggle).toHaveAttribute("aria-pressed", "true");
    }
  }

  async citations() {
    const { message, rendered } = this.morning;
    const citation = message.citations.find((item) => item.widget_type === "portfolio");
    expect(citation).toBeDefined();
    const chip = rendered.getByTestId(`copilot-citation-${citation.id}`);
    await expect(chip).toHaveText(`[${citation.label}]`);
    await chip.click();
    await expect(this.page.locator('[data-testid^="widget-ai-visible-"]').filter({ visible: true })
      .and(this.page.locator('[data-testid*="portfolio"]')).first()).toBeVisible();
  }

  async pin() {
    const { message, rendered } = this.morning;
    const spec = message.pinnable_widget;
    expect(spec).toBeTruthy();
    const instance = `aiw-${spec.widget_id.replace(/[^A-Za-z0-9._:-]/g, "").slice(0, 48)}`;
    const card = this.page.locator(".dv-dockview").getByTestId(`ai-widget-card-${instance}`);
    const close = this.ui(`widget-close-${instance}`);
    const exists = async () => (await this.runtime.request("/ai/widgets")).some((widget) => widget.widget_id === spec.widget_id);
    expect(await exists()).toBe(false);
    try {
      const response = await this.action("/ai/widgets", "POST", rendered.getByTestId("copilot-pin-widget-btn"));
      expect(await response.json()).toMatchObject({ widget_id: spec.widget_id, title: spec.title });
      await expect(card).toHaveAttribute("data-ai-widget-id", spec.widget_id);
      await expect(card).toBeVisible();
      await expect(card).toContainText(spec.title);
    } finally {
      try {
        if (await close.count()) await close.click();
        await expect(card).toHaveCount(0);
      } finally {
        if (await exists()) await this.runtime.request(`/ai/widgets/${encodeURIComponent(spec.widget_id)}`, { method: "DELETE" });
        expect(await exists()).toBe(false);
      }
    }
  }

  async feedback() {
    const { message } = this.morning;
    const id = message.id;
    const correction = "Include the timestamp for the portfolio snapshot.";
    const note = "Synthetic QA feedback";
    const bad = this.ui(`feedback-bad-${id}`);
    await bad.click();
    await this.ui(`feedback-correction-${id}`).fill(correction);
    await this.ui(`feedback-note-${id}`).fill(note);
    // Offline playbook responses have no inference trace and use message feedback.
    expect(message.trace_id ?? null).toBeNull();
    const response = await this.action(`/copilot/messages/${encodeURIComponent(id)}/feedback`, "POST", this.ui(`feedback-save-${id}`));
    const expected = { rating: "bad", corrected_answer: correction, note };
    expect(response.request().postDataJSON()).toMatchObject(expected);
    expect(await response.json()).toMatchObject({ message_id: id, ...expected });
    await expect(bad).toHaveAttribute("aria-pressed", "true");
    await expect(this.ui(`feedback-editor-${id}`)).toHaveCount(0);
  }

  async run() {
    if (!this.runtime.isolatedPaper) {
      for (const id of ids) this.coverage.skip(id, "requires_isolated_paper");
      return;
    }
    const before = await this.money();
    const layout = await this.layout();
    const issues = [];
    const listeners = {
      console: (msg) => { if (msg.type() === "error") issues.push(`console.error: ${msg.text()}`); },
      pageerror: (error) => issues.push(`pageerror: ${error.message}`),
      response: (res) => { if (res.status() >= 500) issues.push(`HTTP ${res.status()} ${new URL(res.url()).pathname}`); },
    };
    for (const [event, listener] of Object.entries(listeners)) this.page.on(event, listener);
    try {
      await this.ui("workspace-add-btn").click();
      await this.ui("workspace-name-input").fill(this.name);
      await this.ui("workspace-create-submit").click();
      await expect(this.workspace).toHaveAttribute("aria-current", "page");
      await expect(this.ui("chart-ticker")).toBeVisible();
      if (!await this.ui("copilot-input").isVisible()) {
        await this.ui("topbar-utility-menu-btn").click();
        await this.ui("utility-toggle-copilot-btn").click();
      }
      for (const flow of flows) {
        this.coverage.start(flow.id);
        const result = await this.send(flow);
        if (flow.id === "copilot-slash-morning") this.morning = result;
        expect(await this.money(), `AI-to-Money: ${flow.id}`).toEqual(before);
      }
      for (const [id, method] of Object.entries(contextFlows)) {
        this.coverage.start(id);
        await this[method]();
        expect(await this.money(), `AI-to-Money: ${id}`).toEqual(before);
      }
    } finally {
      try {
        try {
          if (await this.ui("copilot-clear-history-btn").isEnabled({ timeout: 1000 }).catch(() => false)) {
            const [cleared] = await Promise.all([
              this.page.waitForResponse((res) => new URL(res.url()).pathname === "/api/v1/copilot/history" &&
                res.request().method() === "DELETE", { timeout: 10_000 }),
              this.ui("copilot-clear-history-btn").click(),
            ]);
            expect(cleared.ok()).toBe(true);
          }
        } finally {
          // Also covers a failed send that persisted a response before the UI saw it.
          if ((await this.runtime.request("/copilot/history")).length) {
            await this.runtime.request("/copilot/history", { method: "DELETE" });
          }
          expect(await this.runtime.request("/copilot/history")).toEqual([]);
        }
      } finally {
        try {
          if (await this.workspace.count()) {
            const id = (await this.workspace.getAttribute("data-testid")).slice("workspace-tab-".length);
            await this.ui(`workspace-delete-${id}`).click();
            await expect(this.workspace).toHaveCount(0);
          }
          await this.ui("workspace-tab-ws_trading").click();
          expect(await this.layout()).toEqual(layout);
          expect(await this.money(), "AI-to-Money after cleanup").toEqual(before);
        } finally {
          for (const [event, listener] of Object.entries(listeners)) this.page.off(event, listener);
        }
      }
    }
    expect(issues, "Copilot console.error, pageerror and HTTP 5xx").toEqual([]);
    for (const id of ids) this.coverage.pass(id);
  }
}

export const copilotUiScenario = {
  name: "copilot_ui",
  ids,
  run: (context) => new CopilotUi(context).run(),
};