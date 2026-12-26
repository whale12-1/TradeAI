/**
 * Stage 24-QA — live E2E & visual acceptance for Mature AI Layer ("Cursor for Traders"):
 *   - Phase 24A: AI Operator artifact cards (screener_filter apply + cleanup, python_plugin_draft)
 *   - Phase 24B: Widget `+ В ИИ` context chip, `/утро` playbook, clickable citations,
 *                live pinned `ai_widget` persisting across `page.reload()`
 *   - Phase 24C: Quant Investigator modal, MCP-Server settings tab (12 RO tools, placeholder only),
 *                live JSON-RPC 2.0 `POST /api/v1/mcp` verification + mutating tool rejection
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
const OUT_DIR = process.env.QA_OUT_DIR || path.resolve(__dirname, "../../screenshots/stage24");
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
  const res = await fetch(`${API_URL}${urlPath}`, {
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts,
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

async function runMcpLiveChecks() {
  const info = await apiJson("/api/v1/mcp/info");
  if (info.status !== 200 || !info.json?.read_only || info.json.tools?.length !== 12) {
    throw new Error(`MCP /info failed: status=${info.status} body=${info.text.slice(0, 240)}`);
  }
  if (info.json.token_placeholder !== "<TRADECURSOR_SESSION_TOKEN>") {
    throw new Error(`Unexpected token placeholder: ${info.json.token_placeholder}`);
  }

  const init = await apiJson("/api/v1/mcp", {
    method: "POST",
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "initialize", params: {} }),
  });
  if (init.status !== 200 || init.json?.result?.serverInfo?.name !== "tradecursor-mcp-readonly") {
    throw new Error(`MCP initialize failed: ${init.text}`);
  }

  const tools = await apiJson("/api/v1/mcp", {
    method: "POST",
    body: JSON.stringify({ jsonrpc: "2.0", id: 2, method: "tools/list" }),
  });
  if (tools.status !== 200 || tools.json?.result?.tools?.length !== 12) {
    throw new Error(`MCP tools/list failed: ${tools.text}`);
  }

  const callStatus = await apiJson("/api/v1/mcp", {
    method: "POST",
    body: JSON.stringify({
      jsonrpc: "2.0",
      id: 3,
      method: "tools/call",
      params: { name: "get_market_status", arguments: {} },
    }),
  });
  if (callStatus.status !== 200 || callStatus.json?.result?.isError !== false) {
    throw new Error(`MCP get_market_status failed: ${callStatus.text}`);
  }

  const callFormula = await apiJson("/api/v1/mcp", {
    method: "POST",
    body: JSON.stringify({
      jsonrpc: "2.0",
      id: 4,
      method: "tools/call",
      params: {
        name: "validate_screener_formula",
        arguments: { expr: "rvol >= 1.5 AND change_pct > 0" },
      },
    }),
  });
  if (
    callFormula.status !== 200 ||
    callFormula.json?.result?.structuredContent?.valid !== true
  ) {
    throw new Error(`MCP validate_screener_formula failed: ${callFormula.text}`);
  }

  const badCall = await apiJson("/api/v1/mcp", {
    method: "POST",
    body: JSON.stringify({
      jsonrpc: "2.0",
      id: 5,
      method: "tools/call",
      params: { name: "place_order", arguments: { ticker: "SBER" } },
    }),
  });
  if (badCall.status !== 200 || badCall.json?.error?.code !== -32601) {
    throw new Error(`MCP mutating tool was not rejected: ${badCall.text}`);
  }
  console.log("  [OK] Live MCP JSON-RPC 2.0 (info, initialize, 12 tools, calls, place_order blocked)");
}

async function main() {
  const health = await apiJson("/api/v1/health");
  if (health.status !== 200 || health.json?.broker_mode !== "paper") {
    throw new Error(
      `Stage 24 QA requires local backend in paper mode, got status=${health.status} mode=${health.json?.broker_mode}`,
    );
  }
  console.log(`Backend health OK (broker_mode=${health.json.broker_mode})`);

  // Ensure clean starting layout & chat history for deterministic QA
  await apiJson("/api/v1/copilot/history", { method: "DELETE" });
  const wsList = await apiJson("/api/v1/workspaces");
  const wsArr = Array.isArray(wsList.json) ? wsList.json : wsList.json?.workspaces || [];
  const tradingWs = wsArr.find((w) => w.id === "ws_trading") || wsArr[0];
  if (tradingWs) {
    await apiJson(`/api/v1/workspaces/${tradingWs.id}/reset-layout`, { method: "POST" });
  }

  // Snapshot existing screener filter presets & ai widgets for cleanup
  const fpRes = (await apiJson("/api/v1/quik/screener/filters")).json;
  const fpArr = Array.isArray(fpRes) ? fpRes : fpRes?.presets || fpRes?.items || [];
  const beforePresets = new Set(fpArr.map((p) => p.id));
  const awRes = (await apiJson("/api/v1/ai/widgets")).json;
  const awArr = Array.isArray(awRes) ? awRes : awRes?.widgets || awRes?.items || [];
  const beforeWidgets = new Set(awArr.map((w) => w.widget_id));

  await runMcpLiveChecks();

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

    // Ensure Copilot panel is mounted & active (never blindly toggle off while Suspense loads)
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
    const copilotInput = page.locator('[data-testid="copilot-input"]');

    // --- 24A: AI Operator screener filter artifact + explicit human apply ---
    await copilotInput.fill("Отфильтруй скринер rvol >= 1.5");
    await copilotInput.press("Enter");
    await page.waitForSelector('[data-testid="ai-artifact-card-screener_filter"]', { timeout: 20000 });
    const applyBtn = page.locator('[data-testid="ai-artifact-card-screener_filter"] [data-testid="ai-artifact-apply-btn"]');
    await applyBtn.click();
    await page.waitForSelector('[data-testid="ai-artifact-applied-notice"]', { timeout: 15000 });
    console.log("  [OK] Phase 24A screener_filter proposed & explicitly applied");

    // --- 24A: Python plugin draft (AST + spawn sandbox dry-run) ---
    await copilotInput.fill("Напиши python плагин для SBER");
    await copilotInput.press("Enter");
    await page.waitForSelector('[data-testid="ai-artifact-card-python_plugin_draft"]', { timeout: 25000 });
    const plgCardText = await page.locator('[data-testid="ai-artifact-card-python_plugin_draft"]').innerText();
    if (!plgCardText.includes("AST: OK") || !plgCardText.includes("Sandbox: OK")) {
      throw new Error(`Plugin draft card missing AST/Sandbox OK badges: ${plgCardText}`);
    }
    await snapshot(page, "stage24-24a-artifacts.png");
    console.log("  [OK] Phase 24A python_plugin_draft AST + Sandbox OK");

    // --- 24B: `+ В ИИ` widget context chip + `/утро` playbook + citations + pin `ai_widget` ---
    const attachBtns = page.locator('[data-testid^="widget-attach-ai-"]');
    const attachCount = await attachBtns.count();
    if (attachCount === 0) {
      throw new Error("No `+ В ИИ` widget attach buttons found in WidgetTabHeader");
    }
    await attachBtns.first().click();
    await page.waitForSelector('[data-testid^="copilot-attached-widget-"]', { timeout: 10000 });
    console.log("  [OK] Phase 24B `+ В ИИ` attached context chip");

    await copilotInput.fill("/");
    await page.waitForSelector('[data-testid="playbook-autocomplete"]', { timeout: 10000 });
    await page.locator('[data-testid="playbook-option-утро"]').dispatchEvent("mousedown");
    await page.waitForSelector('[data-testid="copilot-citations-row"] [data-testid^="copilot-citation-"]', {
      timeout: 20000,
    });
    await page.locator('[data-testid="copilot-citations-row"] [data-testid^="copilot-citation-"]').first().click();
    console.log("  [OK] Phase 24B `/утро` playbook executed & clickable citation verified");

    // Pin the latest message's `pinnable_widget` and wait for workspace PATCH persistence
    const patchPromise = page.waitForResponse(
      (res) => res.url().includes("/api/v1/workspaces/") && res.request().method() === "PATCH",
      { timeout: 15000 },
    );
    await page.locator('[data-testid="copilot-pin-widget-btn"]').last().click();
    await patchPromise;
    await page.waitForSelector('[data-testid^="ai-widget-card-aiw-"]', { timeout: 15000 });
    await snapshot(page, "stage24-24b-pinned-widget.png");

    // Reload and verify pinned `ai_widget` survives reload!
    await page.reload({ waitUntil: "domcontentloaded" });
    await waitForAppReady(page);
    await page.waitForSelector('[data-testid^="ai-widget-card-aiw-"]', { timeout: 20000 });
    console.log("  [OK] Phase 24B live pinned `ai_widget` survived page.reload()");

    // --- 24C: Quant Investigator modal + MCP Server tab ---
    await page.evaluate(() => window.dispatchEvent(new Event("tradecursor:open-quant-investigator")));
    await page.waitForSelector('[data-testid="quant-investigator-modal"]', { timeout: 15000 });
    await checkOverflow(page, "quant-modal-1440x900");
    await snapshot(page, "stage24-24c-quant-modal.png");
    await page.keyboard.press("Escape");
    await page.waitForSelector('[data-testid="quant-investigator-modal"]', { state: "detached", timeout: 10000 });
    console.log("  [OK] Phase 24C Quant Investigator modal rendered & dismissed");

    // Open ExtensionsHub via CommandPalette -> MCP-сервер tab
    await page.keyboard.press("Control+k");
    await page.waitForSelector('[data-testid="command-palette"]', { timeout: 10000 });
    await page.keyboard.type("расширени");
    await page.keyboard.press("Enter");
    await page.waitForSelector('[data-testid="ext-tab-mcp"]', { timeout: 15000 });
    await page.locator('[data-testid="ext-tab-mcp"]').click();
    await page.waitForSelector('[data-testid="mcp-server-section"]', { timeout: 15000 });
    const mcpText = await page.locator('[data-testid="mcp-config-snippet"]').innerText();
    if (!mcpText.includes("<TRADECURSOR_SESSION_TOKEN>")) {
      throw new Error(`MCP config snippet missing placeholder: ${mcpText}`);
    }
    await snapshot(page, "stage24-24c-mcp-settings.png");
    await page.locator('[data-testid="extensions-hub-close-btn"]').click();
    console.log("  [OK] Phase 24C MCP Server settings tab rendered cleanly");

    // --- All 3 viewports layout acceptance ---
    for (const vp of VIEWPORTS) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.waitForTimeout(250);
      await checkOverflow(page, vp.label);
      await measureChrome(page, vp.label);
      await snapshot(page, `stage24-${vp.label}.png`);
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
    console.log("ALL STAGE 24 PLAYWRIGHT QA CHECKS PASSED!");
  } finally {
    await browser.close();
    // Clean up presets, widgets, chat history, and reset workspace layout
    const afterPresetsRaw = (await apiJson("/api/v1/quik/screener/filters")).json;
    const afterPresets = Array.isArray(afterPresetsRaw)
      ? afterPresetsRaw
      : afterPresetsRaw?.presets || afterPresetsRaw?.items || [];
    for (const p of afterPresets) {
      if (!beforePresets.has(p.id)) {
        await apiJson(`/api/v1/quik/screener/filters/${p.id}`, { method: "DELETE" });
      }
    }
    const afterWidgetsRaw = (await apiJson("/api/v1/ai/widgets")).json;
    const afterWidgets = Array.isArray(afterWidgetsRaw)
      ? afterWidgetsRaw
      : afterWidgetsRaw?.widgets || afterWidgetsRaw?.items || [];
    for (const w of afterWidgets) {
      if (!beforeWidgets.has(w.widget_id)) {
        await apiJson(`/api/v1/ai/widgets/${w.widget_id}`, { method: "DELETE" });
      }
    }
    await apiJson("/api/v1/copilot/history", { method: "DELETE" });
    if (tradingWs) {
      await apiJson(`/api/v1/workspaces/${tradingWs.id}/reset-layout`, { method: "POST" });
    }
  }
}

main().catch((err) => {
  console.error("STAGE 24 QA FAILED:", err);
  process.exit(1);
});
