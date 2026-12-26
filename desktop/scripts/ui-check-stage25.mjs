/**
 * Stage 25-QA — live E2E & visual acceptance for Agentic AI Layer (OpenBB Patterns + MCP 2026-07-28):
 *   - Phase 25A: SSE streaming (`/api/v1/ai/stream`), collapsible `ReasoningStepsTimeline`,
 *                `Доска (N)` secondary context badge, `ai_visible` toggle, Trader Rules modal,
 *                structured thumbs-down feedback
 *   - Phase 25B: Research Docs upload -> attach -> BM25 document citation & preview -> cleanup,
 *                `sendToAgent` row handoff from MarketScreenerView, `chart_spec` `ai_widget` SVG render
 *   - Phase 25C: Dual-Era MCP Settings (HTTP 2026-07-28 + stdio snippets, placeholders only) +
 *                live HTTP checks (`server/discover`, 13 sorted RO tools, prompts, resource templates,
 *                Origin 403 DNS-rebinding block, `-32020 HeaderMismatch`, `place_order` `-32601`)
 *
 * Runs against a real local FastAPI backend in `paper` mode + Vite dev server.
 * Disable screenshots with `QA_SHOTS=0`.
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const APP_URL = process.env.QA_URL || "http://127.0.0.1:1420";
const API_URL = process.env.QA_API_URL || "http://127.0.0.1:8765";
const OUT_DIR = process.env.QA_OUT_DIR || path.resolve(__dirname, "../../screenshots/stage25");
const SHOTS = process.env.QA_SHOTS !== "0";

const VIEWPORTS = [
  { width: 1440, height: 900, label: "1440x900" },
  { width: 1280, height: 800, label: "1280x800" },
  { width: 1280, height: 720, label: "1280x720" },
];

if (SHOTS) {
  fs.mkdirSync(OUT_DIR, { recursive: true });
}

async function snapshot(page, name) {
  if (!SHOTS) return;
  await page.screenshot({ path: path.join(OUT_DIR, name), fullPage: false });
}

async function checkOverflow(page, label) {
  const metrics = await page.evaluate(() => {
    const el = document.documentElement;
    return {
      scrollWidth: el.scrollWidth,
      clientWidth: el.clientWidth,
      scrollHeight: el.scrollHeight,
      clientHeight: el.clientHeight,
      overflowX: el.scrollWidth - el.clientWidth,
      overflowY: el.scrollHeight - el.clientHeight,
    };
  });
  if (metrics.overflowX > 0 || metrics.overflowY > 0) {
    throw new Error(`Document overflow at ${label}: ${JSON.stringify(metrics)}`);
  }
  return metrics;
}

async function measureChrome(page, label) {
  const metrics = await page.evaluate(() => {
    const rectOf = (el) => {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return {
        left: Math.round(r.left),
        right: Math.round(r.right),
        top: Math.round(r.top),
        bottom: Math.round(r.bottom),
        width: Math.round(r.width),
        height: Math.round(r.height),
      };
    };
    const header = document.querySelector("header");
    const status = document.querySelector('[data-testid="status-bar"]');
    const toolbar = document.querySelector('[data-testid="modular-workspace-toolbar"]');
    return {
      header: rectOf(header),
      headerOverflowX: header ? header.scrollWidth - header.clientWidth : null,
      status: rectOf(status),
      statusOverflowX: status ? status.scrollWidth - status.clientWidth : null,
      toolbar: rectOf(toolbar),
    };
  });
  const problems = [];
  if (!metrics.header || metrics.header.height > 40) {
    problems.push(`TopBar height ${metrics.header?.height} > 40 @ ${label}`);
  }
  if ((metrics.headerOverflowX ?? 0) > 0) {
    problems.push(`TopBar horizontal clipping ${metrics.headerOverflowX}px @ ${label}`);
  }
  if (!metrics.status || metrics.status.height < 20 || metrics.status.height > 25) {
    problems.push(`StatusBar height ${metrics.status?.height} outside [20, 25] @ ${label}`);
  }
  if ((metrics.statusOverflowX ?? 0) > 0) {
    problems.push(`StatusBar horizontal clipping ${metrics.statusOverflowX}px @ ${label}`);
  }
  if (!metrics.toolbar || metrics.toolbar.height <= 0 || metrics.toolbar.height > 32) {
    problems.push(`Modular workspace toolbar height invalid: ${metrics.toolbar?.height} @ ${label}`);
  }
  if (problems.length > 0) {
    throw new Error(problems.join("; "));
  }
  return metrics;
}

async function waitForAppReady(page) {
  await page.waitForSelector('[data-testid="workspace-bar"]', { timeout: 30000 });
  await page.waitForSelector('[data-testid="modular-workspace-toolbar"]', { timeout: 30000 });
  await page.waitForSelector('[data-testid="watchlist-row-SBER"]', { timeout: 30000 });
}

async function apiJson(urlPath, opts = {}) {
  const { headers: optHeaders, ...rest } = opts;
  const res = await fetch(`${API_URL}${urlPath}`, {
    ...rest,
    headers: { "Content-Type": "application/json", ...(optHeaders || {}) },
  });
  const text = await res.text();
  let json = null;
  try {
    json = text ? JSON.parse(text) : null;
  } catch {
    json = null;
  }
  return { status: res.status, json, text };
}

async function runMcpModernLiveChecks() {
  const info = await apiJson("/api/v1/mcp/info");
  if (info.status !== 200 || !info.json?.read_only || info.json.tools?.length !== 13) {
    throw new Error(`MCP /info failed: status=${info.status} tools=${info.json?.tools?.length}`);
  }
  if (
    !info.json.protocol_versions?.includes("2026-07-28") ||
    !info.json.protocol_versions?.includes("2025-11-25")
  ) {
    throw new Error(`MCP /info missing dual-era versions: ${info.text}`);
  }
  if (info.json.token_placeholder !== "<TRADECURSOR_SESSION_TOKEN>") {
    throw new Error(`Unexpected token placeholder: ${info.json.token_placeholder}`);
  }

  const disc = await apiJson("/api/v1/mcp", {
    method: "POST",
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "server/discover" }),
  });
  if (disc.status !== 200 || disc.json?.result?.serverInfo?.name !== "TradeCursor") {
    throw new Error(`MCP server/discover failed: ${disc.text}`);
  }

  const tools = await apiJson("/api/v1/mcp", {
    method: "POST",
    headers: { "MCP-Protocol-Version": "2026-07-28" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 2, method: "tools/list" }),
  });
  const toolList = tools.json?.result?.tools || [];
  if (tools.status !== 200 || toolList.length !== 13) {
    throw new Error(`MCP tools/list failed: ${tools.text}`);
  }
  if (!toolList.every((t) => t.annotations?.readOnlyHint === true)) {
    throw new Error("MCP tools missing readOnlyHint=true annotation");
  }

  const prompts = await apiJson("/api/v1/mcp", {
    method: "POST",
    body: JSON.stringify({ jsonrpc: "2.0", id: 3, method: "prompts/list" }),
  });
  if (prompts.status !== 200 || !(prompts.json?.result?.prompts || []).some((p) => p.name === "утро")) {
    throw new Error(`MCP prompts/list failed: ${prompts.text}`);
  }

  const tpls = await apiJson("/api/v1/mcp", {
    method: "POST",
    body: JSON.stringify({ jsonrpc: "2.0", id: 4, method: "resources/templates/list" }),
  });
  if (
    tpls.status !== 200 ||
    !(tpls.json?.result?.resourceTemplates || []).some((t) =>
      String(t.uriTemplate).includes("rules/trader"),
    )
  ) {
    throw new Error(`MCP resources/templates/list failed: ${tpls.text}`);
  }

  const evilOrigin = await apiJson("/api/v1/mcp", {
    method: "POST",
    headers: { Origin: "https://evil.example" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 5, method: "ping" }),
  });
  if (evilOrigin.status !== 403) {
    throw new Error(`MCP Origin DNS-rebinding check failed: expected 403, got ${evilOrigin.status}`);
  }

  const mismatch = await apiJson("/api/v1/mcp", {
    method: "POST",
    headers: { "Mcp-Method": "resources/list" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 6, method: "tools/list" }),
  });
  if (mismatch.status !== 200 || mismatch.json?.error?.code !== -32020) {
    throw new Error(`MCP HeaderMismatch check failed: ${mismatch.text}`);
  }

  const blocked = await apiJson("/api/v1/mcp", {
    method: "POST",
    body: JSON.stringify({
      jsonrpc: "2.0",
      id: 7,
      method: "tools/call",
      params: { name: "place_order", arguments: { ticker: "SBER" } },
    }),
  });
  if (blocked.status !== 200 || blocked.json?.error?.code !== -32601) {
    throw new Error(`MCP mutating tool was not rejected: ${blocked.text}`);
  }
  console.log(
    "  [OK] Live Dual-Era MCP 2026-07-28 (discover, 13 RO tools, prompts, templates, Origin 403, -32020, -32601)",
  );
}

async function main() {
  const health = await apiJson("/api/v1/health");
  if (health.status !== 200 || health.json?.broker_mode !== "paper") {
    throw new Error(
      `Stage 25 QA requires local backend in paper mode, got status=${health.status} mode=${health.json?.broker_mode}`,
    );
  }
  console.log(`Backend health OK (broker_mode=${health.json.broker_mode})`);

  // Snapshot existing state for clean restore
  const origRules = (await apiJson("/api/v1/ai/rules")).json?.content_markdown ?? "";
  const docsBeforeRaw = (await apiJson("/api/v1/ai/documents")).json;
  const beforeDocs = new Set((Array.isArray(docsBeforeRaw) ? docsBeforeRaw : []).map((d) => d.doc_id));
  const widgetsBeforeRaw = (await apiJson("/api/v1/ai/widgets")).json;
  const beforeWidgets = new Set(
    (Array.isArray(widgetsBeforeRaw) ? widgetsBeforeRaw : []).map((w) => w.widget_id),
  );

  await apiJson("/api/v1/copilot/history", { method: "DELETE" });
  const wsList = await apiJson("/api/v1/workspaces");
  const wsArr = Array.isArray(wsList.json) ? wsList.json : wsList.json?.workspaces || [];
  const tradingWs = wsArr.find((w) => w.id === "ws_trading") || wsArr[0];
  if (tradingWs) {
    await apiJson(`/api/v1/workspaces/${tradingWs.id}/reset-layout`, { method: "POST" });
  }

  await runMcpModernLiveChecks();

  const browser = await chromium.launch({
    headless: true,
    channel: process.env.PLAYWRIGHT_CHANNEL || "chrome",
  });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();

  const consoleErrors = [];
  const pageErrors = [];
  const badResponses = [];

  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  page.on("pageerror", (err) => {
    pageErrors.push(String(err));
  });
  page.on("response", (res) => {
    const status = res.status();
    const url = res.url();
    if (status >= 400 && !url.includes("favicon")) {
      badResponses.push(`${status} ${url}`);
    }
  });

  try {
    await page.goto(APP_URL, { waitUntil: "domcontentloaded" });
    await waitForAppReady(page);
    await measureChrome(page, "initial-1440x900");
    await checkOverflow(page, "initial-1440x900");

    // Ensure Copilot panel is mounted & active
    const copilotTab = page.locator('[data-testid^="widget-tab-copilot"]');
    if ((await copilotTab.count()) === 0) {
      await page.evaluate(() =>
        window.dispatchEvent(
          new CustomEvent("tradecursor:focus-widget", { detail: { widgetType: "copilot" } }),
        ),
      );
    } else {
      await copilotTab.first().click();
    }
    await page.waitForSelector('[data-testid="copilot-input"]', { timeout: 20000 });

    // --- 25A: Secondary context badge + ai_visible toggle ---
    const badge = page.locator('[data-testid="copilot-secondary-count"]');
    const beforeBadge = await badge.innerText();
    const beforeNum = Number((beforeBadge.match(/\d+/) || ["0"])[0]);
    const aiVisBtn = page.locator('[data-testid^="widget-ai-visible-"]').first();
    await aiVisBtn.click();
    await page.waitForTimeout(150);
    const afterBadge = await badge.innerText();
    const afterNum = Number((afterBadge.match(/\d+/) || ["0"])[0]);
    if (beforeNum > 0 && afterNum !== beforeNum - 1) {
      throw new Error(`ai_visible toggle did not reduce secondary count: ${beforeBadge} -> ${afterBadge}`);
    }
    await aiVisBtn.click();
    console.log(`  [OK] Phase 25A secondary context badge & ai_visible toggle (${beforeNum} -> ${afterNum})`);

    // --- 25A: Streaming SSE + collapsible ReasoningStepsTimeline ---
    const copilotInput = page.locator('[data-testid="copilot-input"]');
    await copilotInput.fill("Собери утренний брифинг перед сессией");
    await copilotInput.press("Enter");
    await page.waitForSelector('[data-testid="reasoning-steps-toggle"]', { timeout: 25000 });
    await page.waitForSelector('[data-testid="copilot-streaming-message"]', {
      state: "detached",
      timeout: 25000,
    });
    const rToggle = page.locator('[data-testid="reasoning-steps-toggle"]').first();
    if ((await rToggle.getAttribute("aria-expanded")) !== "true") {
      await rToggle.click();
    }
    await page.waitForSelector('[data-testid="reasoning-steps-list"]', { timeout: 10000 });
    await snapshot(page, "stage25-25a-streaming-reasoning.png");
    console.log("  [OK] Phase 25A SSE stream & collapsible ReasoningStepsTimeline");

    // --- 25A: Structured thumbs-down feedback ---
    await page.locator('[data-testid^="feedback-bad-"]').last().click();
    await page.locator('[data-testid^="feedback-tags-"] button').first().click();
    await page.locator('[data-testid^="feedback-save-"]').last().click();
    await page.waitForTimeout(300);
    console.log("  [OK] Phase 25A structured thumbs-down feedback submitted");

    // --- 25A: Trader Rules modal ---
    await page.locator('[data-testid="copilot-open-rules-btn"]').click();
    await page.waitForSelector('[data-testid="trader-rules-modal"]', { timeout: 10000 });
    await page.locator('[data-testid="trader-rules-textarea"]').fill("- Риск не более 1%\n- Всегда ставить стоп");
    await page.locator('[data-testid="trader-rules-save-btn"]').click();
    await page.waitForSelector('[data-testid="trader-rules-saved-notice"]', { timeout: 10000 });
    await snapshot(page, "stage25-25a-trader-rules.png");
    await page.locator('[data-testid="trader-rules-close-btn"]').click();
    await page.waitForSelector('[data-testid="trader-rules-modal"]', { state: "detached", timeout: 10000 });
    console.log("  [OK] Phase 25A Trader Rules modal loaded & saved");

    // --- 25B: Research Docs upload -> attach -> BM25 citation preview -> cleanup ---
    await page.locator('[data-testid="copilot-attach-docs-btn"]').click();
    await page.waitForSelector('[data-testid="research-docs-modal"]', { timeout: 10000 });
    await page.locator('[data-testid="research-docs-file-input"]').setInputFiles({
      name: "stage25_qa_report.md",
      mimeType: "text/markdown",
      buffer: Buffer.from(
        "# Отчёт SBER\nДивидендная политика Сбербанка предусматривает 50% прибыли.\nРентабельность капитала ROE высокая.\n",
        "utf-8",
      ),
    });
    await page.waitForSelector('[data-testid^="research-doc-row-"]', { timeout: 15000 });
    await snapshot(page, "stage25-25b-research-docs.png");
    await page.locator('[data-testid="research-docs-close-btn"]').click();
    await page.waitForSelector('[data-testid^="copilot-attached-doc-"]', { timeout: 10000 });

    await copilotInput.fill("Что сказано про дивидендную политику и ROE?");
    await copilotInput.press("Enter");
    await page.waitForSelector('[data-testid^="copilot-citation-doc-cit-"]', { timeout: 25000 });
    await page.locator('[data-testid^="copilot-citation-doc-cit-"]').last().click();
    await page.waitForSelector('[data-testid="doc-citation-preview"]', { timeout: 10000 });
    await snapshot(page, "stage25-25b-doc-citation.png");
    console.log("  [OK] Phase 25B document upload, BM25 RAG & citation preview");

    // --- 25B: Pin & render chart_spec ai_widget inside Dockview ---
    await page.evaluate(() => {
      window.dispatchEvent(
        new CustomEvent("tradecursor:pin-ai-widget", {
          detail: {
            spec: {
              widget_id: "aiw-qa-chart-25",
              title: "QA График SBER",
              renderer: "chart_spec",
              subtitle: "Read-only SVG",
              updated_at_utc: new Date().toISOString(),
              source_citations: [],
              payload: {
                chart_type: "area",
                x_label: "День",
                y_label: "₽",
                series: [
                  {
                    name: "Close",
                    tone: "accent",
                    points: [
                      { x: "Пн", y: "280.10" },
                      { x: "Вт", y: "282.45" },
                      { x: "Ср", y: "281.20" },
                      { x: "Чт", y: "284.00" },
                    ],
                  },
                ],
              },
            },
          },
        }),
      );
    });
    await page.waitForSelector('[data-testid="ai-widget-chart-aiw-qa-chart-25"]', { timeout: 15000 });
    await snapshot(page, "stage25-25b-chart-widget.png");
    console.log("  [OK] Phase 25B chart_spec SVG ai_widget pinned & rendered");

    // --- 25B: Row-level sendToAgent from MarketScreenerView ---
    await page.evaluate(() =>
      window.dispatchEvent(
        new CustomEvent("tradecursor:focus-widget", { detail: { widgetType: "screener" } }),
      ),
    );
    await page.waitForSelector('[data-testid^="screener-action-copilot-"]', { timeout: 20000 });
    await page.locator('[data-testid^="screener-action-copilot-"]').first().click();
    await page.waitForSelector('[data-testid="copilot-input"]', { timeout: 15000 });
    await page.waitForTimeout(300);
    console.log("  [OK] Phase 25B row-level sendToAgent from MarketScreenerView");

    // --- 25C: MCP Server dual-era HTTP + stdio settings tab ---
    await page.keyboard.press("Control+k");
    await page.waitForSelector('[data-testid="command-palette"]', { timeout: 10000 });
    await page.keyboard.type("расширени");
    await page.keyboard.press("Enter");
    await page.waitForSelector('[data-testid="ext-tab-mcp"]', { timeout: 15000 });
    await page.locator('[data-testid="ext-tab-mcp"]').click();
    await page.waitForSelector('[data-testid="mcp-server-section"]', { timeout: 15000 });
    const httpText = await page.locator('[data-testid="mcp-config-snippet"]').innerText();
    if (!httpText.includes("2026-07-28") || !httpText.includes("<TRADECURSOR_SESSION_TOKEN>")) {
      throw new Error(`HTTP snippet missing expected fields: ${httpText}`);
    }
    await page.locator('[data-testid="mcp-mode-stdio"]').click();
    const stdioText = await page.locator('[data-testid="mcp-stdio-snippet"]').innerText();
    if (!stdioText.includes("src.mcp.stdio_bridge") || !stdioText.includes("<TRADECURSOR_SESSION_TOKEN>")) {
      throw new Error(`stdio snippet missing expected fields: ${stdioText}`);
    }
    await snapshot(page, "stage25-25c-mcp-settings.png");
    await page.locator('[data-testid="extensions-hub-close-btn"]').click();
    console.log("  [OK] Phase 25C dual-era MCP HTTP + stdio settings rendered");

    // --- All 3 viewports layout acceptance ---
    for (const vp of VIEWPORTS) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.waitForTimeout(250);
      await checkOverflow(page, vp.label);
      await measureChrome(page, vp.label);
      await snapshot(page, `stage25-${vp.label}.png`);
      console.log(`  [OK] Viewport ${vp.label} — chrome & overflow clean`);
    }

    if (consoleErrors.length > 0) {
      throw new Error(`Console errors: ${consoleErrors.join(" | ")}`);
    }
    if (pageErrors.length > 0) {
      throw new Error(`Page errors: ${pageErrors.join(" | ")}`);
    }
    if (badResponses.length > 0) {
      throw new Error(`Unexpected 4xx/5xx responses: ${badResponses.join(" | ")}`);
    }
    console.log("ALL STAGE 25 PLAYWRIGHT QA CHECKS PASSED!");
  } finally {
    await browser.close();
    // Clean up uploaded docs, widgets, trader rules, chat history, and layout
    const afterDocsRaw = (await apiJson("/api/v1/ai/documents")).json;
    for (const d of Array.isArray(afterDocsRaw) ? afterDocsRaw : []) {
      if (!beforeDocs.has(d.doc_id)) {
        await apiJson(`/api/v1/ai/documents/${d.doc_id}`, { method: "DELETE" });
      }
    }
    const afterWidgetsRaw = (await apiJson("/api/v1/ai/widgets")).json;
    for (const w of Array.isArray(afterWidgetsRaw) ? afterWidgetsRaw : []) {
      if (!beforeWidgets.has(w.widget_id)) {
        await apiJson(`/api/v1/ai/widgets/${w.widget_id}`, { method: "DELETE" });
      }
    }
    await apiJson("/api/v1/ai/rules", {
      method: "PUT",
      body: JSON.stringify({ content_markdown: origRules }),
    });
    await apiJson("/api/v1/copilot/history", { method: "DELETE" });
    if (tradingWs) {
      await apiJson(`/api/v1/workspaces/${tradingWs.id}/reset-layout`, { method: "POST" });
    }
  }
}

main().catch((err) => {
  console.error("STAGE 25 QA FAILED:", err);
  process.exit(1);
});
