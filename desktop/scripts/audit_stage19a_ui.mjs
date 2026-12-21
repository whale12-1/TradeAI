/**
 * Stage 19A Live Playwright UI/Runtime Audit across all 6 workspaces.
 *
 * Checks:
 * - Both 1280x720 and 1440x900 viewports across:
 *   ws_trading, ws_quik_table, ws_bonds, ws_analytics, ws_autopilot, ws_options
 * - 0 console.error, 0 pageerror, 0 HTTP 5xx
 * - 0 horizontal overflow (scrollWidth > clientWidth + 2)
 * - 20 rapid workspace switches + Options underlying switching stress test
 * - CDP Heap / DOM node delta before & after GC
 */
import { chromium } from "@playwright/test";

const APP_URL = process.env.QA_URL || "http://127.0.0.1:1420";
const WORKSPACES = [
  "ws_trading",
  "ws_quik_table",
  "ws_bonds",
  "ws_analytics",
  "ws_autopilot",
  "ws_options",
];
const VIEWPORTS = [
  { width: 1280, height: 720, label: "1280x720" },
  { width: 1440, height: 900, label: "1440x900" },
];

async function collectCdpMetrics(cdp) {
  try {
    await cdp.send("HeapProfiler.collectGarbage");
  } catch {
    // ignore if unavailable
  }
  const { metrics } = await cdp.send("Performance.getMetrics");
  const map = Object.fromEntries(metrics.map((m) => [m.name, m.value]));
  return {
    jsHeapUsedMb: Number(((map.JSHeapUsedSize || 0) / (1024 * 1024)).toFixed(2)),
    nodes: Math.round(map.Nodes || 0),
    jsEventListeners: Math.round(map.JSEventListeners || 0),
  };
}

async function main() {
  const consoleErrors = [];
  const pageErrors = [];
  const http5xx = [];
  const overflows = [];

  let browser;
  try {
    browser = await chromium.launch({ headless: true });
  } catch {
    browser = await chromium.launch({ headless: true, channel: "msedge" });
  }

  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const page = await context.newPage();
    const cdp = await context.newCDPSession(page);
    await cdp.send("Performance.enable");
    await cdp.send("HeapProfiler.enable");

    page.on("console", (msg) => {
      if (msg.type() === "error") {
        consoleErrors.push(msg.text());
      }
    });
    page.on("pageerror", (err) => {
      pageErrors.push(String(err));
    });
    page.on("response", (res) => {
      if (res.status() >= 500) {
        http5xx.push(`${res.status()} ${res.url()}`);
      }
    });

    await page.goto(APP_URL, { waitUntil: "domcontentloaded", timeout: 25000 });
    await page.waitForSelector('[data-testid="workspace-bar"]', { timeout: 20000 });
    await page.waitForTimeout(1500);

    // 1. Check all 6 workspaces at both viewports
    for (const vp of VIEWPORTS) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.waitForTimeout(250);
      for (const wsId of WORKSPACES) {
        const tab = page.getByTestId(`workspace-tab-${wsId}`);
        const count = await tab.count();
        if (count === 0) {
          console.log(`[SKIP] ${vp.label} missing tab ${wsId}`);
          continue;
        }
        await tab.click();
        await page.waitForTimeout(400);
        const m = await page.evaluate(() => {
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
        const ok = m.overflowX <= 2 && m.overflowY <= 2;
        console.log(
          `[${ok ? "OK" : "OVERFLOW"}] ${vp.label} ${wsId}: ` +
            `x=${m.overflowX}px (${m.scrollWidth}/${m.clientWidth}) ` +
            `y=${m.overflowY}px (${m.scrollHeight}/${m.clientHeight})`,
        );
        if (!ok) {
          overflows.push({ viewport: vp.label, workspace: wsId, ...m });
        }
      }
    }

    // 2. Stress test: warmup 1 full loop so lazy data finishes loading, then measure plateau
    await page.setViewportSize({ width: 1440, height: 900 });
    const optUnderlyings = ["Si", "RI", "BR", "GD", "SBER"];
    for (let i = 0; i < WORKSPACES.length; i++) {
      const wsId = WORKSPACES[i];
      const tab = page.getByTestId(`workspace-tab-${wsId}`);
      if ((await tab.count()) > 0) {
        await tab.click();
        await page.waitForTimeout(250);
      }
    }
    await page.getByTestId("workspace-tab-ws_trading").click();
    await page.waitForTimeout(800);
    const before = await collectCdpMetrics(cdp);
    const domBefore = await page.evaluate(() => document.querySelectorAll("*").length);

    let mid = before;
    let domMid = domBefore;
    for (let i = 0; i < 20; i++) {
      const wsId = WORKSPACES[i % WORKSPACES.length];
      const tab = page.getByTestId(`workspace-tab-${wsId}`);
      if ((await tab.count()) > 0) {
        await tab.click();
        await page.waitForTimeout(120);
        if (wsId === "ws_options") {
          const u = optUnderlyings[i % optUnderlyings.length];
          const btn = page.getByTestId(`underlying-tab-${u}`);
          if ((await btn.count()) > 0) {
            await btn.click();
            await page.waitForTimeout(80);
          }
        }
      }
      if (i === 9) {
        await page.getByTestId("workspace-tab-ws_trading").click();
        await page.waitForTimeout(500);
        mid = await collectCdpMetrics(cdp);
        domMid = await page.evaluate(() => document.querySelectorAll("*").length);
      }
    }

    await page.getByTestId("workspace-tab-ws_trading").click();
    await page.waitForTimeout(800);
    const after = await collectCdpMetrics(cdp);
    const domAfter = await page.evaluate(() => document.querySelectorAll("*").length);

    console.log("\n=== Stage 19A UI Stress Metrics (warmup -> 10 -> 20 switches) ===");
    console.log(
      `JS Heap (MB): ${before.jsHeapUsedMb} -> ${mid.jsHeapUsedMb} -> ${after.jsHeapUsedMb} ` +
        `(delta=${(after.jsHeapUsedMb - before.jsHeapUsedMb).toFixed(2)} MB)`,
    );
    console.log(
      `CDP Nodes   : ${before.nodes} -> ${mid.nodes} -> ${after.nodes} ` +
        `(delta=${after.nodes - before.nodes})`,
    );
    console.log(
      `Live DOM    : ${domBefore} -> ${domMid} -> ${domAfter} ` +
        `(delta=${domAfter - domBefore})`,
    );
    console.log(
      `Listeners   : ${before.jsEventListeners} -> ${mid.jsEventListeners} -> ${after.jsEventListeners} ` +
        `(delta=${after.jsEventListeners - before.jsEventListeners})`,
    );
    console.log(`console.error: ${consoleErrors.length}`);
    consoleErrors.forEach((e) => console.log("  CONSOLE:", e));
    console.log(`pageerror    : ${pageErrors.length}`);
    pageErrors.forEach((e) => console.log("  PAGEERR:", e));
    console.log(`HTTP 5xx     : ${http5xx.length}`);
    http5xx.forEach((e) => console.log("  5XX:", e));
    console.log(`Overflows    : ${overflows.length}`);

    if (consoleErrors.length > 0 || pageErrors.length > 0 || http5xx.length > 0 || overflows.length > 0) {
      process.exitCode = 1;
    }
  } finally {
    await browser.close();
  }
}

main().catch((err) => {
  console.error("AUDIT FAILED:", err);
  process.exit(1);
});
