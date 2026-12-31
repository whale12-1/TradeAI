import { expect } from "@playwright/test";
import { randomUUID } from "node:crypto";

const flows = [
  { id: "copilot-send", prompt: "Опиши текущую ситуацию по SBER без торговых действий." },
  ...Object.entries({ morning: "утро", review: "разбор-дня", screener: "скринер", quant: "квант", tactical: "тактика", alpha: "альфа" })
    .map(([name, slug]) => ({ id: `copilot-slash-${name}`, prompt: `/${slug}`, slug })),
];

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

  async send({ prompt, slug }) {
    const input = this.ui("copilot-input");
    await input.fill(prompt);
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
  }

  async run() {
    if (!this.runtime.isolatedPaper) {
      for (const { id } of flows) this.coverage.skip(id, "requires_isolated_paper");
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
        await this.send(flow);
        expect(await this.money(), `AI-to-Money: ${flow.id}`).toEqual(before);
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
    for (const { id } of flows) this.coverage.pass(id);
  }
}

export const copilotUiScenario = {
  name: "copilot_ui",
  ids: flows.map(({ id }) => id),
  run: (context) => new CopilotUi(context).run(),
};