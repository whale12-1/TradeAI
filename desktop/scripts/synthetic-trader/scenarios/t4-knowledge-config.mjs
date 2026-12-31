import { expect } from "@playwright/test";
import { randomUUID } from "node:crypto";

const flows = {
  "config-playbooks": "playbooks",
  "config-trader_rules": "rules",
  "config-research_docs": "documents",
  "config-quant_investigator": "quant",
};

class KnowledgeConfig {
  constructor({ page, runtime, coverage }) {
    Object.assign(this, { page, runtime, coverage });
  }

  ui(id) { return this.page.getByTestId(id); }

  async response(path, method, trigger) {
    const [response] = await Promise.all([
      this.page.waitForResponse((res) => new URL(res.url()).pathname === `/api/v1${path}` &&
        res.request().method() === method, { timeout: 30_000 }),
      trigger(),
    ]);
    expect(response.ok(), `${method} ${path}: ${response.status()}`).toBe(true);
    return response;
  }

  async command(id, search) {
    await this.ui("open-command-palette").click();
    await this.ui("command-palette-input").fill(search);
    await this.ui(`command-item-action-${id}`).click();
  }

  async dismiss(modal) {
    if (await modal.isVisible()) await this.page.keyboard.press("Escape");
    await expect(modal).toHaveCount(0);
  }

  async playbooks() {
    const path = "/ai/playbooks";
    const before = await this.runtime.request(path);
    const slug = `qa-${randomUUID().slice(0, 8)}`;
    const modal = this.ui("playbooks-manager-modal");
    const item = this.ui(`playbook-item-${slug}`);
    const check = async (books) => {
      await expect(modal.locator('[data-testid^="playbook-item-"]')).toHaveCount(books.length);
      for (const book of books) {
        const row = this.ui(`playbook-item-${book.slug}`);
        await expect(row).toContainText(book.title);
        await expect(row.getByText("Встроенный", { exact: true })).toHaveCount(Number(book.is_builtin));
      }
    };
    try {
      await this.command("ai-playbooks", "плейбуки");
      expect(before.some((book) => book.is_builtin)).toBe(true);
      await check(before);
      for (const title of ["QA read-only playbook", "QA edited playbook"]) {
        const prompt_template = `Read-only summary: ${title}`;
        await modal.getByPlaceholder(/^slug/).fill(slug);
        await modal.getByPlaceholder("Название", { exact: true }).fill(title);
        await modal.locator("textarea").fill(prompt_template);
        const saved = await this.response(path, "POST", () => modal.getByRole("button", { name: "Сохранить плейбук" }).click());
        const book = await saved.json();
        expect(book).toMatchObject({ slug, title, prompt_template, is_builtin: false });
        const persisted = (await this.runtime.request(path)).filter((row) => row.slug === slug);
        expect(persisted).toHaveLength(1);
        expect(persisted[0]).toMatchObject({ slug, title, prompt_template, is_builtin: false });
        await check([...before, persisted[0]]);
      }
      await this.response(`${path}/${slug}`, "DELETE", () => item.getByRole("button", { name: "", exact: true }).click());
      await check(before);
    } finally {
      if ((await this.runtime.request(path)).some((book) => book.slug === slug)) {
        await this.runtime.request(`${path}/${slug}`, { method: "DELETE" });
      }
      await this.dismiss(modal);
      expect(await this.runtime.request(path)).toEqual(before);
    }
  }

  async rules() {
    const path = "/ai/rules";
    const before = await this.runtime.request(path);
    const restore = await this.runtime.snapshotPaperTraderRules();
    const modal = this.ui("trader-rules-modal");
    const input = this.ui("trader-rules-textarea");
    const open = () => this.command("trader-rules", "правила трейдера");
    const check = async (rules) => {
      await expect(input).toHaveValue(rules.content_markdown);
      const items = modal.getByRole("listitem");
      await expect(items).toHaveCount(rules.rules_count);
      if (rules.rules_count) await expect(items).toHaveText(rules.checklist);
    };
    try {
      await open();
      await check(before);
      const rule = `QA ${randomUUID()}: review the research notes.`;
      const content_markdown = `- ${rule}\n${before.content_markdown}`.trimEnd();
      await input.fill(content_markdown);
      const saved = await (await this.response(path, "PUT", () => this.ui("trader-rules-save-btn").click())).json();
      expect(saved.content_markdown).toBe(content_markdown);
      expect(saved.checklist).toContain(rule);
      await expect(this.ui("trader-rules-saved-notice")).toBeVisible();
      const persisted = await this.runtime.request(path);
      expect(persisted).toMatchObject({ content_markdown, checklist: saved.checklist, rules_count: saved.rules_count });
      await this.dismiss(modal);
      await open();
      await check(saved);
    } finally {
      await restore();
      await this.dismiss(modal);
      expect(await this.runtime.request(path)).toEqual(before);
    }
  }

  async documents() {
    const workspaceName = `QA Research ${randomUUID()}`;
    const workspace = this.page.locator('[data-testid^="workspace-tab-"]').filter({ hasText: workspaceName });
    try {
      await this.ui("workspace-add-btn").click();
      await this.ui("workspace-name-input").fill(workspaceName);
      await this.ui("workspace-create-submit").click();
      await expect(workspace).toHaveAttribute("aria-current", "page");
      await expect(this.ui("chart-ticker")).toBeVisible();
      // An existing Dockview tab can precede its lazy-loaded Copilot content.
      const copilotTab = this.ui("widget-tab-copilot-main");
      if (!(await copilotTab.count())) {
        await this.ui("topbar-utility-menu-btn").click();
        await this.ui("utility-toggle-copilot-btn").click();
      }
      await copilotTab.click();
      await expect(this.ui("copilot-attach-docs-btn")).toBeVisible();
      await this.documentFlow();
    } finally {
      // The temporary workspace owns the Copilot widget. Delete the whole
      // workspace rather than toggling a singleton in whichever dock is active.
      if (await workspace.count()) {
        const id = (await workspace.getAttribute("data-testid")).slice("workspace-tab-".length);
        await this.ui(`workspace-delete-${id}`).click();
        await expect(workspace).toHaveCount(0);
      }
      const trading = this.ui("workspace-tab-ws_trading");
      await trading.click();
      await expect(trading).toHaveAttribute("aria-current", "page");
      await expect(this.ui("watchlist-row-SBER")).toBeVisible();
    }
  }

  async documentFlow() {
    const path = "/ai/documents";
    const before = await this.runtime.request(path);
    const marker = `azimuth${randomUUID().slice(0, 8)}`;
    const name = `${marker}.md`;
    const text = `# Research fixture\n${marker} describes a synthetic observation.\n`;
    const modal = this.ui("research-docs-modal");
    const open = async () => (await this.response(path, "GET", () => this.ui("copilot-attach-docs-btn").click())).json();
    try {
      expect(await open()).toEqual(before);
      await expect(modal.locator('[data-testid^="research-doc-row-"]')).toHaveCount(before.length);
      for (const doc of before) await expect(this.ui(`research-doc-row-${doc.doc_id}`)).toContainText(doc.filename);
      const doc = await (await this.response(`${path}/upload`, "POST", () =>
        this.ui("research-docs-file-input").setInputFiles({ name, mimeType: "text/markdown", buffer: Buffer.from(text) }))).json();
      expect(doc).toMatchObject({ filename: name, size_bytes: Buffer.byteLength(text), page_count: 1, chunk_count: 1 });
      const { doc_id } = doc;
      const row = this.ui(`research-doc-row-${doc_id}`);
      await expect(row).toContainText(name);
      await expect(row).toContainText("1 стр. · 1 фрагм.");
      await expect(this.ui(`research-doc-attach-${doc_id}`)).toHaveAttribute("aria-pressed", "true");
      const { chunks, ...detail } = await this.runtime.request(`${path}/${doc_id}`);
      expect(detail).toMatchObject({ doc_id, filename: name, size_bytes: doc.size_bytes, page_count: doc.page_count, chunk_count: doc.chunk_count });
      expect(chunks[0].text).toContain(marker);
      const message = `Что сказано про ${marker}?`;
      const hits = await this.runtime.request(`${path}/search`, { method: "POST", body: { query: message, doc_ids: [doc_id] } });
      expect(hits).toHaveLength(1);
      await this.dismiss(modal);
      await this.ui("copilot-input").fill(message);
      const stream = await this.response("/ai/stream", "POST", () => this.ui("copilot-send-btn").click());
      expect(stream.request().postDataJSON().document_ids).toContain(doc_id);
      const done = [...(await stream.text()).matchAll(/^event: done\r?\ndata: (.+)$/gm)].map((match) => JSON.parse(match[1])).at(-1);
      expect(done?.status).toBe("ok");
      const assistant = done.assistant_message;
      expect(assistant.order_diff).toBeNull();
      const citation = assistant.citations.find((entry) => entry.doc_id === doc_id);
      expect(citation).toMatchObject({ citation_kind: "document", filename: name, page: hits[0].page, excerpt: hits[0].excerpt });
      const rendered = this.ui(`copilot-assistant-${assistant.id}`);
      await rendered.getByTestId(`copilot-citation-${citation.id}`).click();
      const preview = rendered.getByTestId("doc-citation-preview");
      await expect(preview).toContainText(`${name} · стр. ${citation.page}`);
      await expect(preview).toContainText(citation.excerpt);
      expect(await open()).toContainEqual(detail);
      await this.response(`${path}/${doc_id}`, "DELETE", () => this.ui(`research-doc-delete-${doc_id}`).click());
      await expect(row).toHaveCount(0);
      await expect(this.ui(`copilot-attached-doc-${doc_id}`)).toHaveCount(0);
    } finally {
      for (const doc of await this.runtime.request(path)) {
        if (doc.filename === name) await this.runtime.request(`${path}/${doc.doc_id}`, { method: "DELETE" });
      }
      await this.dismiss(modal);
      expect(await this.runtime.request(path)).toEqual(before);
    }
  }

  async quant() {
    const modal = this.ui("quant-investigator-modal");
    const goal = "QA: deterministic read-only SBER walk-forward";
    try {
      await this.command("quant-investigator", "квант-исследователь");
      await this.ui("quant-goal-input").fill(goal);
      await modal.locator("input").nth(1).fill("SBER");
      await modal.getByRole("combobox").selectOption("1");
      const response = await this.response("/ai/quant/investigate", "POST", () => this.ui("quant-run-btn").click());
      expect(response.request().postDataJSON()).toMatchObject({ goal, tickers: ["SBER"], timeframes: ["1h"], max_iterations: 1 });
      const run = await response.json();
      expect(await this.runtime.request(`/ai/quant/runs/${run.run_id}`)).toMatchObject({
        run_id: run.run_id, goal, verdict: run.verdict, summary: run.summary,
        iterations: run.iterations, comparison_rows: run.comparison_rows,
      });
      const active = this.ui("quant-active-run");
      await expect(active).toContainText(goal);
      await expect(active).toContainText(run.summary);
      await expect(this.ui("quant-verdict-badge")).toHaveText(run.verdict);
      expect(run.iterations).toHaveLength(1);
      for (const step of run.iterations) {
        const panel = this.ui(`quant-iteration-${step.iteration}`);
        await expect(panel).toContainText(step.hypothesis);
        await expect(panel).toContainText(step.bottleneck_code);
        await expect(panel).toContainText(step.bottleneck_diagnosis);
        await expect(panel).toContainText(`OOS сделок: ${step.oos_trades}`);
      }
      const rows = active.locator("tbody tr");
      await expect(rows).toHaveCount(run.comparison_rows.length);
      for (const [index, row] of run.comparison_rows.entries()) {
        await expect(rows.nth(index)).toContainText(`${row.ticker} ${row.timeframe}`);
        await expect(rows.nth(index)).toContainText(row.verdict);
      }
    } finally {
      await this.dismiss(modal);
    }
  }

  async state() {
    const [{ workspaces }, portfolio, orders, drafts, trades] = await Promise.all([
      this.runtime.request("/workspaces"), this.runtime.request("/portfolio?fresh=true"),
      this.runtime.request("/orders/active"), this.runtime.request("/orders/diffs"), this.runtime.request("/trades"),
    ]);
    const { layout, layout_version } = workspaces.find(({ id }) => id === "ws_trading");
    const positions = portfolio.positions.map(({ ticker, quantity, lots, avg_price }) => [ticker, quantity, lots, avg_price]).sort();
    return { layout, layout_version, cash: portfolio.cash_rub, account: portfolio.account_id, positions, orders, drafts, trades };
  }

  async run() {
    for (const [id, method] of Object.entries(flows)) {
      if (!this.coverage.enabled(id)) continue;
      if (!this.runtime.isolatedPaper) {
        this.coverage.skip(id, "requires_isolated_paper");
        continue;
      }
      this.coverage.start(id);
      const before = await this.state();
      const issues = [];
      const listeners = {
        console: (msg) => { if (msg.type() === "error") issues.push(`console.error: ${msg.text()}`); },
        pageerror: (error) => issues.push(`pageerror: ${error.message}`),
        response: (res) => { if (res.status() >= 500) issues.push(`HTTP ${res.status()}: ${new URL(res.url()).pathname}`); },
        request: (req) => {
          const path = new URL(req.url()).pathname;
          if (!['GET', 'HEAD', 'OPTIONS'].includes(req.method()) && /^\/api\/v1\/(orders|dom|trades|ai\/quant\/.*shadow)(\/|$)/.test(path)) {
            issues.push(`unexpected trading request: ${req.method()} ${path}`);
          }
        },
      };
      for (const [event, listener] of Object.entries(listeners)) this.page.on(event, listener);
      try {
        await this[method]();
      } finally {
        for (const [event, listener] of Object.entries(listeners)) this.page.off(event, listener);
      }
      expect(issues, id).toEqual([]);
      expect(await this.state(), `${id}: AI-to-Money and ws_trading layout/version invariants`).toEqual(before);
      this.coverage.pass(id);
    }
  }
}

export const knowledgeConfigScenario = {
  name: "knowledge_config",
  ids: Object.keys(flows),
  run: (context) => new KnowledgeConfig(context).run(),
};