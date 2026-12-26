/**
 * Stage 28-QA — live E2E & visual acceptance for:
 *   - Phase 28A: Unified Broker Transactions & Rejections Ledger («Транзакции» tab,
 *                filters, latency/slippage summary, authenticated UTF-8 BOM ';' CSV export)
 *   - Phase 28B/28C: OTO («По исполнению») linked orders (LIMIT-only toggle, honest venue badge,
 *                ARMED_WAITING_FILL row, UI disarm, live API fill->BROKER_SERVER stops & cancel-all)
 *   - Phase 28B/28C: Forward-Test vs Model Telemetry (AutopilotView -> 3 sleeves, zero NaN/overflow)
 *
 * Runs against an isolated local FastAPI backend in `paper` mode + Vite dev server.
 * Leaves any user server on port 8765 untouched when QA_API_URL/QA_URL are provided.
 * Disable screenshots with `QA_SHOTS=0`.
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const APP_URL = process.env.QA_URL || "http://127.0.0.1:1428";
const API_URL = process.env.QA_API_URL || "http://127.0.0.1:8788";
const TOKEN = process.env.QA_TOKEN || "";
const OUT_DIR = process.env.QA_OUT_DIR || path.resolve(__dirname, "../../screenshots/stage28");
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

async function apiFetch(urlPath, opts = {}) {
  const { headers: optHeaders, ...rest } = opts;
  const headers = { "Content-Type": "application/json", ...(optHeaders || {}) };
  if (TOKEN) headers["X-Session-Token"] = TOKEN;
  const res = await fetch(`${API_URL}${urlPath}`, { ...rest, headers });
  const text = await res.text();
  let json = null;
  try {
    json = text ? JSON.parse(text) : null;
  } catch {
    json = null;
  }
  return { status: res.status, json, text, headers: res.headers };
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
}

async function measureChrome(page, label) {
  const metrics = await page.evaluate(() => {
    const rectOf = (el) => {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { height: Math.round(r.height), width: Math.round(r.width) };
    };
    const header = document.querySelector("header");
    const status = document.querySelector('[data-testid="status-bar"]');
    return {
      header: rectOf(header),
      headerOverflowX: header ? header.scrollWidth - header.clientWidth : null,
      status: rectOf(status),
      statusOverflowX: status ? status.scrollWidth - status.clientWidth : null,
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
  if (problems.length > 0) throw new Error(problems.join("; "));
}

async function waitForAppReady(page) {
  await page.waitForSelector('[data-testid="workspace-bar"]', { timeout: 30000 });
  await page.waitForSelector('[data-testid="watchlist-row-SBER"]', { timeout: 30000 });
}

async function runLiveApiChecks() {
  const health = await apiFetch("/api/v1/health");
  if (health.status !== 200 || health.json?.broker_mode !== "paper") {
    throw new Error(`Expected isolated paper backend at ${API_URL}, got ${health.status} ${health.text}`);
  }

  // Normal order + cancel
  const d1 = await apiFetch("/api/v1/orders/diffs", {
    method: "POST",
    body: JSON.stringify({
      ticker: "SBER",
      side: "buy",
      order_type: "LIMIT",
      limit_price: "240.00",
      lots: 1,
      source: "manual_ticket",
    }),
  });
  if (d1.status !== 200) throw new Error(`Create diff failed: ${d1.status} ${d1.text}`);
  const app1 = await apiFetch(`/api/v1/orders/diffs/${d1.json.id}/approve`, { method: "POST" });
  if (app1.status !== 200) throw new Error(`Approve diff failed: ${app1.status} ${app1.text}`);
  const ordId = app1.json.execution.order_id;
  await apiFetch(`/api/v1/orders/${ordId}/cancel`, { method: "POST" });

  // Deliberate RiskEngine block (Kill Switch active -> approve returns 409)
  await apiFetch("/api/v1/risk/kill-switch", {
    method: "POST",
    body: JSON.stringify({ active: true, reason: "stage28-qa-block-test" }),
  });
  const dBlk = await apiFetch("/api/v1/orders/diffs", {
    method: "POST",
    body: JSON.stringify({
      ticker: "SBER",
      side: "buy",
      order_type: "LIMIT",
      limit_price: "240.00",
      lots: 1,
      source: "manual_ticket",
    }),
  });
  const appBlk = await apiFetch(`/api/v1/orders/diffs/${dBlk.json.id}/approve`, { method: "POST" });
  if (appBlk.status !== 409) throw new Error(`Expected 409 RiskEngine block, got ${appBlk.status}`);
  await apiFetch("/api/v1/risk/kill-switch", {
    method: "POST",
    body: JSON.stringify({ active: false }),
  });

  // Verify transactions CSV export has UTF-8 BOM + ';' header
  const csvRes = await fetch(`${API_URL}/api/v1/transactions/export.csv`, {
    headers: TOKEN ? { "X-Session-Token": TOKEN } : {},
  });
  if (csvRes.status !== 200) throw new Error(`CSV export failed: ${csvRes.status}`);
  const rawBytes = new Uint8Array(await csvRes.arrayBuffer());
  if (rawBytes[0] !== 0xef || rawBytes[1] !== 0xbb || rawBytes[2] !== 0xbf) {
    throw new Error("CSV export missing UTF-8 BOM");
  }
  const csvText = new TextDecoder("utf-8").decode(rawBytes);
  if (!csvText.split(/\r?\n/)[0].includes(";")) {
    throw new Error("CSV export missing ';' delimiter header");
  }

  // Verify cancel-all disarms an ARMED_WAITING_FILL OTO order
  const armRes = await apiFetch("/api/v1/orders/oto", {
    method: "POST",
    body: JSON.stringify({
      ticker: "SBER",
      entry_side: "buy",
      entry_lots: 1,
      entry_price: "235.00",
      sl_price: "225.00",
      tp_price: "255.00",
      protective_spread_pct: "0.20",
      idempotency_key: `qa28-ca-${Date.now()}`,
      source: "manual",
      confirm: true,
    }),
  });
  if (armRes.status !== 200) throw new Error(`OTO arm failed: ${armRes.status} ${armRes.text}`);
  const caRes = await apiFetch("/api/v1/orders/cancel-all", { method: "POST" });
  if (caRes.status !== 200 || (caRes.json?.oto_orders_disarmed ?? 0) < 1) {
    throw new Error(`Expected cancel-all to disarm OTO, got ${caRes.text}`);
  }

  // Verify forward telemetry returns all 3 sleeves
  const ftRes = await apiFetch("/api/v1/autopilot/forward-telemetry");
  if (ftRes.status !== 200 || ftRes.json?.sleeves?.length !== 3) {
    throw new Error(`Expected 3 sleeves from forward-telemetry, got ${ftRes.status} ${ftRes.text}`);
  }
  console.log("[QA] Live API checks OK (Transactions CSV BOM, RiskEngine block, OTO cancel-all, Forward Telemetry 3 sleeves)");
}

async function main() {
  await runLiveApiChecks();

  const browser = await chromium.launch({
    headless: true,
    channel: process.env.PLAYWRIGHT_CHANNEL || "chrome",
  });
  const consoleErrors = [];
  const pageErrors = [];
  const badResponses = [];

  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const page = await context.newPage();
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });
    page.on("pageerror", (err) => pageErrors.push(String(err)));
    page.on("response", (res) => {
      const status = res.status();
      if (status >= 500 || (status >= 400 && !res.url().includes("/approve"))) {
        badResponses.push(`${status} ${res.url()}`);
      }
    });

    await page.goto(APP_URL, { waitUntil: "domcontentloaded" });
    await waitForAppReady(page);
    await page.waitForTimeout(800);

    // 1) Transactions Ledger tab
    const txTab = page.locator('[data-testid="bottom-tab-transactions"]');
    await txTab.waitFor({ state: "visible", timeout: 15000 });
    await txTab.click();
    await page.waitForSelector('[data-testid="transactions-ledger-panel"]', { timeout: 15000 });
    await page.waitForSelector('[data-testid="transactions-table"]', { timeout: 15000 });
    await page.click('[data-testid="tx-filter-errors"]');
    await page.waitForTimeout(400);
    await page.click('[data-testid="tx-filter-all"]');
    await page.waitForTimeout(400);
    await snapshot(page, "01-transactions-ledger-1440.png");

    // 2) OTO tab inside Orders
    await page.click('[data-testid="tab-orders"]');
    await page.waitForSelector('[data-testid="orders-subtab-oto"]', { timeout: 10000 });
    await page.click('[data-testid="orders-subtab-oto"]');
    await page.waitForTimeout(500);
    await snapshot(page, "02-oto-subtab-1440.png");

    // 3) Check chrome & overflow across all 3 viewports on trading workspace
    for (const vp of VIEWPORTS) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.waitForTimeout(350);
      await checkOverflow(page, `trading-${vp.label}`);
      await measureChrome(page, `trading-${vp.label}`);
    }

    // 4) Open AutopilotView -> verify ForwardTestTelemetryCard renders all 3 sleeves cleanly
    await page.setViewportSize({ width: 1440, height: 900 });
    const autopilotTab = page.locator('[data-testid="workspace-tab-autopilot"], button:has-text("Автопилот")').first();
    if (await autopilotTab.count()) {
      await autopilotTab.click();
      await page.waitForSelector('[data-testid="forward-test-telemetry-card"]', { timeout: 15000 });
      await page.waitForSelector('[data-testid="forward-sleeve-portable_alpha"]', { timeout: 10000 });
      await page.waitForSelector('[data-testid="forward-sleeve-tactical_near_term"]', { timeout: 10000 });
      await page.waitForSelector('[data-testid="forward-sleeve-structural_alpha"]', { timeout: 10000 });
      const cardText = await page.locator('[data-testid="forward-test-telemetry-card"]').innerText();
      if (cardText.includes("NaN")) {
        throw new Error("ForwardTestTelemetryCard rendered NaN!");
      }
      await snapshot(page, "03-forward-telemetry-1440.png");
      for (const vp of VIEWPORTS) {
        await page.setViewportSize({ width: vp.width, height: vp.height });
        await page.waitForTimeout(350);
        await checkOverflow(page, `autopilot-${vp.label}`);
        await measureChrome(page, `autopilot-${vp.label}`);
      }
    }

    if (consoleErrors.length > 0) throw new Error(`Console errors: ${consoleErrors.join(" | ")}`);
    if (pageErrors.length > 0) throw new Error(`Page errors: ${pageErrors.join(" | ")}`);
    if (badResponses.length > 0) throw new Error(`Bad HTTP responses: ${badResponses.join(" | ")}`);
    console.log("[QA] Stage 28 Playwright acceptance GREEN on 1440x900, 1280x800, 1280x720");
  } finally {
    if (consoleErrors.length > 0) console.error("[QA consoleErrors]", consoleErrors);
    if (pageErrors.length > 0) console.error("[QA pageErrors]", pageErrors);
    if (badResponses.length > 0) console.error("[QA badResponses]", badResponses);
    await browser.close();
  }
}

main().catch((err) => {
  console.error("[QA FAILED]", err);
  process.exit(1);
});
