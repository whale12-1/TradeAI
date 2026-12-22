/** Stage 19B/19C live acceptance. Starts missing local servers and always stops owned processes. */
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const DESKTOP = path.resolve(HERE, "..");
const ROOT = path.resolve(DESKTOP, "..");
const BACKEND = path.join(ROOT, "backend");
const APP_URL = process.env.QA_URL || "http://127.0.0.1:1420";
const VIEWPORTS = [{ width: 1280, height: 720 }, { width: 1440, height: 900 }];

const owned = [];
const failures = { console: [], page: [], http5xx: [], overflow: [] };
const logFiles = [];
let originalBrokerMode = null;

function portOpen(port) {
  return new Promise((resolve) => {
    const socket = net.createConnection({ host: "127.0.0.1", port });
    socket.setTimeout(400);
    socket.once("connect", () => { socket.destroy(); resolve(true); });
    socket.once("error", () => resolve(false));
    socket.once("timeout", () => { socket.destroy(); resolve(false); });
  });
}

async function waitFor(url, timeoutMs = 45_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try { if ((await fetch(url)).ok) return; } catch { /* wait */ }
    await new Promise((resolve) => setTimeout(resolve, 400));
  }
  throw new Error(`Timed out waiting for ${url}`);
}

function start(command, args, cwd) {
  const logPath = path.join(DESKTOP, `.audit-${owned.length}.log`);
  const output = fs.openSync(logPath, "w");
  logFiles.push(logPath);
  const child = spawn(command, args, { cwd, windowsHide: true, stdio: ["ignore", output, output] });
  fs.closeSync(output);
  owned.push(child);
  return child;
}

function stopOwned() {
  for (const child of owned.reverse()) {
    if (child.pid && child.exitCode === null) {
      spawnSync("taskkill", ["/PID", String(child.pid), "/T", "/F"], { windowsHide: true, stdio: "ignore" });
    }
  }
  for (const logPath of logFiles) {
    try { fs.unlinkSync(logPath); } catch { /* already removed */ }
  }
}

async function ensureServers() {
  if (!(await portOpen(8765))) {
    start("uv", ["run", "uvicorn", "src.api.app:app", "--host", "127.0.0.1", "--port", "8765"], BACKEND);
  }
  await waitFor("http://127.0.0.1:8765/api/v1/health");
  if (!(await portOpen(1420))) start("cmd.exe", ["/d", "/s", "/c", "npm.cmd", "run", "dev"], DESKTOP);
  await waitFor(APP_URL);
}

async function setBrokerMode(mode) {
  const response = await fetch("http://127.0.0.1:8765/api/v1/broker/mode", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ mode }),
  });
  if (!response.ok) throw new Error(`Broker mode ${mode} failed: ${response.status} ${await response.text()}`);
}

async function assertNoOverflow(page, locator, label) {
  const metrics = await locator.evaluate((el) => ({
    x: el.scrollWidth - el.clientWidth,
    y: el.scrollHeight - el.clientHeight,
  }));
  if (metrics.x > 0) failures.overflow.push(`${label}: x=${metrics.x}px y=${metrics.y}px`);
}

async function openTrading(page) {
  await page.getByTestId("workspace-tab-ws_trading").click();
  await page.getByTestId("bottom-tab-orderbook").click();
}

async function checkDomAndCoach(page, label) {
  await openTrading(page);
  const killSwitch = page.getByTestId("kill-switch-btn");
  if ((await killSwitch.getAttribute("aria-pressed")) === "true") {
    await killSwitch.click();
    await page.waitForFunction(() => document.querySelector('[data-testid="kill-switch-btn"]')?.getAttribute("aria-pressed") === "false");
  }
  await page.getByTestId("toggle-dom-pro-btn").click();
  await page.getByTestId("dom-pro-panel").waitFor();
  await page.getByTestId("dom-pro-mode-preview").click();
  await page.getByTestId("dom-settings-btn").click();
  const simulator = page.getByTestId("orderbook-simulator-toggle");
  if ((await simulator.count()) > 0 && (await simulator.getAttribute("aria-pressed")) !== "true") {
    await simulator.click();
  }
  await page.waitForTimeout(2500);
  if (await page.getByTestId("dom-settings-popover").isVisible()) await page.getByTestId("dom-settings-btn").click();
  const row = page.getByTestId("dom-bid-row-0");
  await row.waitFor({ timeout: 15_000 });
  let response = null;
  for (let attempt = 0; attempt < 3 && response === null; attempt += 1) {
    try {
      [response] = await Promise.all([
        page.waitForResponse((res) => res.url().includes("/api/v1/orders/dom-click"), { timeout: 15_000 }),
        row.click({ position: { x: 8, y: 11 } }),
      ]);
    } catch (error) {
      if (attempt === 2) throw error;
      await page.waitForTimeout(300);
    }
  }
  if (!response) throw new Error(`${label} DOM preview did not send a request`);
  if (!response.ok()) throw new Error(`${label} DOM preview failed: ${response.status()} ${await response.text()}`);
  const coach = page.getByTestId("pre-trade-coach-banner").last();
  await coach.waitFor({ timeout: 15_000 });
  const reject = page.getByTestId("diff-reject-btn").last();
  await reject.waitFor({ timeout: 10_000 });
  await assertNoOverflow(page, coach.locator("xpath=.."), `${label} DOM preview card`);
  await reject.click();
  await page.waitForTimeout(250);
  console.log(`[OK] ${label} DOM Pro preview + PreTradeCoachBanner + reject`);
}

async function checkBonds(page, label) {
  await page.getByTestId("workspace-tab-ws_bonds").click();
  await page.getByTestId("bonds-screener-view").waitFor({ timeout: 20_000 });
  await page.getByTestId("bond-gcurve-chart").waitFor();
  await page.getByTestId("bond-calculator-panel").waitFor();
  const dot = page.locator('[data-testid^="gcurve-dot-"]').first();
  const row = page.locator('[data-testid^="bond-row-"]').first();
  if ((await dot.count()) > 0) await dot.click(); else await row.click();
  await page.getByTestId("bond-calc-submit-btn").click();
  await page.getByTestId("bond-calc-result").waitFor({ timeout: 15_000 });
  await assertNoOverflow(page, page.getByTestId("bonds-screener-view"), `${label} bonds`);
  console.log(`[OK] ${label} G-Curve + BondCalculatorDrawer`);
}

async function checkOverlays(page, label) {
  await page.getByTestId("topbar-alerts-btn").click();
  await page.getByTestId("alerts-popover-panel").waitFor();
  await assertNoOverflow(page, page.getByTestId("alerts-popover-panel"), `${label} alerts`);
  await page.getByTestId("topbar-alerts-btn").click();

  await page.keyboard.press("Alt+J");
  const journal = page.getByTestId("unified-journal-panel");
  await journal.waitFor({ timeout: 15_000 });
  await page.getByTestId("journal-ai-review-card").waitFor();
  await assertNoOverflow(page, journal, `${label} journal`);
  await page.getByTestId("journal-close-btn").click();

  await page.keyboard.press("Alt+B");
  const brief = page.getByTestId("daily-brief-modal");
  await brief.waitFor({ timeout: 15_000 });
  await page.getByText("Утренний AI-бриф").waitFor();
  await assertNoOverflow(page, brief, `${label} daily brief`);
  const panel = brief.locator(":scope > div");
  const box = await panel.boundingBox();
  if (!box || box.width < 500 || box.height < 180) throw new Error(`${label} DailyBriefModal is cramped`);
  await page.keyboard.press("Escape");
  if (await brief.isVisible()) await brief.getByRole("button").first().click();
  console.log(`[OK] ${label} Alerts + Journal AI + Daily Brief`);
}

async function main() {
  let browser;
  try {
    await ensureServers();
    const brokerStatus = await (await fetch("http://127.0.0.1:8765/api/v1/broker/status")).json();
    originalBrokerMode = brokerStatus.mode;
    if (originalBrokerMode !== "paper") await setBrokerMode("paper");
    try { browser = await chromium.launch({ headless: true }); }
    catch { browser = await chromium.launch({ headless: true, channel: "msedge" }); }
    for (const viewport of VIEWPORTS) {
      const label = `${viewport.width}x${viewport.height}`;
      const context = await browser.newContext({ viewport });
      const page = await context.newPage();
      page.on("console", (msg) => { if (msg.type() === "error") failures.console.push(`${label}: ${msg.text()}`); });
      page.on("pageerror", (error) => failures.page.push(`${label}: ${error.stack || String(error)}`));
      page.on("response", (response) => { if (response.status() >= 500) failures.http5xx.push(`${label}: ${response.status()} ${response.url()}`); });
      await page.goto(APP_URL, { waitUntil: "domcontentloaded", timeout: 30_000 });
      await page.getByTestId("workspace-bar").waitFor({ timeout: 30_000 });
      await page.waitForTimeout(1200);
      await checkDomAndCoach(page, label);
      await checkBonds(page, label);
      await checkOverlays(page, label);
      await assertNoOverflow(page, page.locator("html"), `${label} document`);
      await context.close();
    }
    console.log(JSON.stringify(failures, null, 2));
    if (Object.values(failures).some((items) => items.length > 0)) process.exitCode = 1;
  } finally {
    if (browser) await browser.close();
    if (originalBrokerMode && originalBrokerMode !== "paper" && originalBrokerMode !== "tinvest_live") {
      try { await setBrokerMode(originalBrokerMode); }
      catch (error) { console.error(`Failed to restore broker mode ${originalBrokerMode}:`, error); }
    }
    stopOwned();
  }
}

main().catch((error) => { console.error("AUDIT FAILED:", error); process.exitCode = 1; stopOwned(); });