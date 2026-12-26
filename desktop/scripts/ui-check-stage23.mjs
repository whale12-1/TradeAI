/**
 * Stage 23-QA — live E2E & visual acceptance for Autonomous Modular Workspace
 * (Dockview Widget OS), Chart Drawing Tools (trendline / channel / rectangle /
 * Fibonacci with server-computed Decimal levels), and core Stage 22 regressions.
 *
 * Runs against a real local FastAPI backend in `paper` mode + Vite dev server.
 * Screenshots are written to the gitignored `screenshots/stage23/` folder
 * (disable with `QA_SHOTS=0`).
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const APP_URL = process.env.QA_URL || "http://127.0.0.1:1420";
const API_URL = process.env.QA_API_URL || "http://127.0.0.1:8765";
const OUT_DIR = process.env.QA_OUT_DIR || path.resolve(__dirname, "../../screenshots/stage23");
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
    const transport = document.querySelector('[data-testid="transport-status"]');
    const toolbar = document.querySelector('[data-testid="modular-workspace-toolbar"]');
    return {
      header: rectOf(header),
      headerOverflowX: header ? header.scrollWidth - header.clientWidth : null,
      status: rectOf(status),
      statusOverflowX: status ? status.scrollWidth - status.clientWidth : null,
      transport: rectOf(transport),
      toolbar: rectOf(toolbar),
      viewportWidth: window.innerWidth,
      viewportHeight: window.innerHeight,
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
  if (!metrics.transport || metrics.transport.width <= 0 || metrics.transport.height <= 0) {
    problems.push(`Transport indicator missing @ ${label}`);
  } else if (metrics.status && metrics.transport.bottom > metrics.status.bottom + 1) {
    problems.push(`Transport indicator escapes StatusBar @ ${label}`);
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
  await page.waitForFunction(
    () => {
      const el = document.querySelector('[data-testid="ohlcv-readout"]');
      return el && el.textContent && !el.textContent.includes("OHLCV —");
    },
    { timeout: 30000 },
  );
  await page.waitForSelector('[data-testid="transport-status"]', { timeout: 30000 });
  await page.waitForTimeout(500);
}

async function assertViewport(page, label, shotName) {
  await page.waitForTimeout(350);
  const overflow = await checkOverflow(page, label);
  const chrome = await measureChrome(page, label);
  if (shotName) await snapshot(page, shotName);
  return { label, overflow, chrome };
}

async function runModularPresetsFlow(page, report) {
  // Classic -> Scalping
  await page.locator('[data-testid="layout-preset-btn"]').click();
  await page.locator('[data-testid="layout-preset-scalping"]').click();
  await page.waitForSelector('[data-testid="widget-tab-dom-scalp-1"]', { timeout: 15000 });
  await page.waitForSelector('[data-testid="widget-tab-dom-scalp-2"]', { timeout: 15000 });
  await page.waitForTimeout(400);
  await assertViewport(page, "scalping-1440x900", "stage23_scalping_1440.png");

  // Scalping -> Quad Charts
  await page.locator('[data-testid="layout-preset-btn"]').click();
  await page.locator('[data-testid="layout-preset-quad_charts"]').click();
  await page.waitForSelector('[data-testid="widget-tab-chart-q1"]', { timeout: 15000 });
  await page.waitForSelector('[data-testid="widget-tab-chart-q4"]', { timeout: 15000 });
  await page.waitForTimeout(400);
  await assertViewport(page, "quad-charts-1440x900", "stage23_quad_charts_1440.png");

  // Quad Charts -> Classic
  await page.locator('[data-testid="layout-preset-btn"]').click();
  await page.locator('[data-testid="layout-preset-classic"]').click();
  await page.waitForSelector('[data-testid="widget-tab-chart-main"]', { timeout: 15000 });
  await page.waitForTimeout(400);

  report.presets = { ok: true, checked: ["classic", "scalping", "quad_charts", "classic"] };
}

async function runWidgetCatalogAndPersistenceFlow(page, report) {
  // Open catalog and add ai_widget
  await page.locator('[data-testid="add-widget-btn"]').click();
  await page.waitForSelector('[data-testid="widget-catalog-drawer"]', { timeout: 10000 });
  await page.locator('[data-testid="add-catalog-widget-ai_widget"]').click();
  const aiCard = page.locator('[data-testid^="ai-widget-card-"]').first();
  await aiCard.waitFor({ state: "visible", timeout: 10000 });
  const addedTestId = await aiCard.getAttribute("data-testid");
  const addedId = addedTestId.replace("ai-widget-card-", "");

  // Change link_group on chart-main (blue -> green -> blue)
  const chartLinkSelect = page.locator('[data-testid="widget-link-chart-main"] select');
  await chartLinkSelect.selectOption("green");
  await chartLinkSelect.selectOption("blue");

  // Close the newly added ai_widget
  await page.locator(`[data-testid="widget-close-${addedId}"]`).click();
  await aiCard.waitFor({ state: "hidden", timeout: 10000 });

  // Add ai_widget again and wait for debounced PATCH save
  const patchPromise = page.waitForResponse(
    (res) =>
      res.url().includes("/api/v1/workspaces/ws_trading") &&
      res.request().method() === "PATCH",
    { timeout: 15000 },
  );
  await page.locator('[data-testid="add-widget-btn"]').click();
  await page.waitForSelector('[data-testid="widget-catalog-drawer"]', { timeout: 10000 });
  await page.locator('[data-testid="add-catalog-widget-ai_widget"]').click();
  const patchRes = await patchPromise;
  if (patchRes.status() !== 200) {
    const errText = await patchRes.text();
    throw new Error(`PATCH workspace layout returned HTTP ${patchRes.status()}: ${errText}`);
  }
  const persistedTestId = await page
    .locator('[data-testid^="ai-widget-card-"]')
    .first()
    .getAttribute("data-testid");

  // Reload and assert persisted modular layout restored
  await page.reload({ waitUntil: "domcontentloaded" });
  await waitForAppReady(page);
  await page.waitForSelector(`[data-testid="${persistedTestId}"]`, { timeout: 15000 });
  await snapshot(page, "stage23_persisted_reload_1440.png");

  // Reset layout via backend POST .../reset-layout
  const resetPromise = page.waitForResponse(
    (res) =>
      res.url().includes("/api/v1/workspaces/ws_trading/reset-layout") &&
      res.request().method() === "POST",
    { timeout: 15000 },
  );
  await page.locator('[data-testid="layout-preset-btn"]').click();
  await page.locator('[data-testid="layout-reset-btn"]').click();
  const resetRes = await resetPromise;
  if (resetRes.status() !== 200) {
    throw new Error(`POST reset-layout returned HTTP ${resetRes.status()}`);
  }
  await page.waitForFunction(
    (tid) => !document.querySelector(`[data-testid="${tid}"]`),
    persistedTestId,
    { timeout: 10000 },
  );

  report.catalogPersistence = { ok: true, persistedTestId, resetStatus: resetRes.status() };
}

async function runChartDrawingToolsFlow(page, report) {
  await page.waitForSelector('[data-testid="chart-tools-btn"]', { timeout: 15000 });
  await page.locator('[data-testid="chart-tools-btn"]').click();
  await page.waitForSelector('[data-testid="chart-tools-layer"]', { timeout: 15000 });

  // Draw Trendline (2 clicks)
  const createTrendPromise = page.waitForResponse(
    (res) => res.url().includes("/api/v1/chart/annotations") && res.request().method() === "POST",
    { timeout: 15000 },
  );
  await page.locator('[data-testid="draw-tool-trendline"]').click();
  const capture = page.locator('[data-testid="chart-drawing-capture"]');
  await capture.waitFor({ state: "visible", timeout: 10000 });
  const box = await capture.boundingBox();
  if (!box || box.width < 100 || box.height < 80) {
    throw new Error(`Chart drawing capture area too small: ${JSON.stringify(box)}`);
  }
  await page.mouse.click(box.x + box.width * 0.25, box.y + box.height * 0.65);
  await page.mouse.move(box.x + box.width * 0.6, box.y + box.height * 0.3);
  await page.mouse.click(box.x + box.width * 0.6, box.y + box.height * 0.3);
  const trendRes = await createTrendPromise;
  if (trendRes.status() !== 200 && trendRes.status() !== 201) {
    throw new Error(`Trendline create returned HTTP ${trendRes.status()}`);
  }
  const trendBody = await trendRes.json();
  const trendId = trendBody.id;

  // Draw Fibonacci Retracement (2 clicks)
  await page.locator('[data-testid="chart-tools-btn"]').click();
  await page.waitForSelector('[data-testid="chart-tools-layer"]', { timeout: 10000 });
  const createFibPromise = page.waitForResponse(
    (res) => res.url().includes("/api/v1/chart/annotations") && res.request().method() === "POST",
    { timeout: 15000 },
  );
  await page.locator('[data-testid="draw-tool-fib_retracement"]').click();
  await capture.waitFor({ state: "visible", timeout: 10000 });
  await page.mouse.click(box.x + box.width * 0.35, box.y + box.height * 0.72);
  await page.mouse.move(box.x + box.width * 0.72, box.y + box.height * 0.22);
  await page.mouse.click(box.x + box.width * 0.72, box.y + box.height * 0.22);
  const fibRes = await createFibPromise;
  if (fibRes.status() !== 200 && fibRes.status() !== 201) {
    throw new Error(`Fib create returned HTTP ${fibRes.status()}`);
  }
  const fibBody = await fibRes.json();
  const fibId = fibBody.id;
  if (!Array.isArray(fibBody.levels) || fibBody.levels.length !== 7) {
    throw new Error(`Expected 7 server Decimal Fib levels, got: ${JSON.stringify(fibBody.levels)}`);
  }

  // Assert Fibonacci overlay levels render
  await page.waitForSelector(`[data-testid="fib-level-${fibId}-0.618"]`, { timeout: 10000 });
  await snapshot(page, "stage23_drawings_fib_1440.png");

  // Arm tool and press Escape to confirm clean disarm
  await page.locator('[data-testid="chart-tools-btn"]').click();
  await page.waitForSelector('[data-testid="chart-tools-layer"]', { timeout: 10000 });
  await page.locator('[data-testid="draw-tool-rectangle"]').click();
  await capture.waitFor({ state: "visible", timeout: 10000 });
  await page.keyboard.press("Escape");
  await capture.waitFor({ state: "hidden", timeout: 10000 });

  // Clean up test annotations via UI buttons
  await page.locator('[data-testid="chart-tools-btn"]').click();
  await page.waitForSelector('[data-testid="chart-tools-layer"]', { timeout: 10000 });
  for (const id of [fibId, trendId]) {
    const delBtn = page.locator(`[data-testid="annotation-delete-${id}"]`);
    if ((await delBtn.count()) > 0) {
      await delBtn.click();
      await page.waitForTimeout(150);
    }
  }
  await page.keyboard.press("Escape");

  report.drawings = { ok: true, trendId, fibId, fibLevelCount: fibBody.levels.length };
}

async function runStage22RegressionsFlow(page, report) {
  // 1) DOM Pro ladder visible with non-zero height
  await page.locator('[data-testid="bottom-tab-orderbook"]').click();
  const domToggle = page.locator('[data-testid="toggle-dom-pro-btn"]');
  await domToggle.click();
  await page.waitForSelector('[data-testid="dom-pro-panel"]', { timeout: 15000 });
  await page.waitForSelector('[data-testid="dom-pro-ladder"]', { timeout: 15000 });
  const ladderBox = await page.locator('[data-testid="dom-pro-ladder"]').boundingBox();
  if (!ladderBox || ladderBox.height <= 0) {
    throw new Error(`DOM Pro ladder collapsed: ${JSON.stringify(ladderBox)}`);
  }
  await domToggle.click();

  // 2) Transaction Pocket stage + validate + cleanup
  await page.locator('[data-testid="toggle-order-ticket-btn"]').click();
  await page.waitForSelector('[data-testid="manual-order-ticket"]', { timeout: 10000 });
  await page.locator('[data-testid="ticket-stage-pocket"]').click();
  await page.waitForTimeout(300);
  await page.locator('[data-testid="bottom-tab-pocket"]').click();
  await page.waitForSelector('[data-testid="transaction-pocket-panel"]', { timeout: 10000 });
  const validateBtn = page.locator('[data-testid="transaction-pocket-panel"] button:has-text("Проверить")');
  if (!(await validateBtn.isDisabled())) {
    await validateBtn.click();
    await page.waitForSelector('[data-testid="pocket-validation"]', { timeout: 10000 });
  }
  const removeBtn = page.locator('[data-testid="transaction-pocket-panel"] button:has-text("Удалить")').first();
  if ((await removeBtn.count()) > 0) {
    await removeBtn.click();
    await page.waitForTimeout(250);
  }
  await page.locator('[data-testid="bottom-tab-orderbook"]').click();

  // 3) Anti-Tilt toggle OFF -> verify badge -> toggle ON restore
  await page.locator('[data-testid="bottom-tab-journal"]').click();
  await page.waitForSelector('[data-testid="antitilt-toggle"]', { timeout: 10000 });
  await page.locator('[data-testid="antitilt-toggle"]').click();
  await page.waitForSelector('[data-testid="antitilt-off-badge"]', { timeout: 10000 });
  await page.locator('[data-testid="antitilt-toggle"]').click();
  await page.waitForFunction(
    () => !document.querySelector('[data-testid="antitilt-off-badge"]'),
    undefined,
    { timeout: 10000 },
  );

  // 4) Screener formula filter change_pct > 0
  await page.locator('[data-testid="workspace-tab-ws_quik_table"]').click();
  await page.waitForSelector('[data-testid="screener-table"]', { timeout: 20000 });
  await page.locator('[data-testid="screener-filter-expr-input"]').fill("change_pct > 0");
  const filterResPromise = page.waitForResponse(
    (res) =>
      res.url().includes("/api/v1/quik/screener?") &&
      res.url().includes("filter_expr=") &&
      res.request().method() === "GET",
    { timeout: 20000 },
  );
  await page.locator('[data-testid="screener-filter-apply-btn"]').click();
  const filterRes = await filterResPromise;
  if (filterRes.status() !== 200) {
    throw new Error(`Screener filter returned HTTP ${filterRes.status()}`);
  }
  await page.locator('[data-testid="workspace-tab-ws_trading"]').click();
  await page.waitForSelector('[data-testid="watchlist-row-SBER"]', { timeout: 15000 });

  report.stage22Regressions = { ok: true, domLadderHeight: Math.round(ladderBox.height) };
}

async function main() {
  const healthRes = await fetch(`${API_URL}/api/v1/health`);
  if (!healthRes.ok) {
    throw new Error(`Backend health check failed: HTTP ${healthRes.status}`);
  }
  const health = await healthRes.json();
  if (health.broker_mode !== "paper") {
    throw new Error(`Refusing to run QA outside paper mode (got ${health.broker_mode})`);
  }

  const browser = await chromium.launch({
    headless: true,
    channel: process.env.PLAYWRIGHT_CHANNEL || "chrome",
  });
  const consoleErrors = [];
  const pageErrors = [];
  const badResponses = [];
  const report = { brokerMode: health.broker_mode, viewports: [] };

  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const page = await context.newPage();

    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });
    page.on("pageerror", (err) => pageErrors.push(err.message));
    page.on("response", (res) => {
      const status = res.status();
      if (status >= 500 || status >= 400) {
        badResponses.push({ status, method: res.request().method(), url: res.url() });
      }
    });

    await page.goto(APP_URL, { waitUntil: "domcontentloaded" });
    await waitForAppReady(page);
    await snapshot(page, "stage23_classic_1440.png");

    await runModularPresetsFlow(page, report);
    await runWidgetCatalogAndPersistenceFlow(page, report);
    await runChartDrawingToolsFlow(page, report);
    await runStage22RegressionsFlow(page, report);

    // Viewport matrix: trading + screener
    for (const vp of VIEWPORTS) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.locator('[data-testid="workspace-tab-ws_trading"]').click();
      await waitForAppReady(page);
      const tradingMetrics = await assertViewport(page, `trading-${vp.label}`, `stage23_trading_${vp.label}.png`);

      await page.locator('[data-testid="workspace-tab-ws_quik_table"]').click();
      await page.waitForSelector('[data-testid="screener-table"]', { timeout: 15000 });
      const screenerMetrics = await assertViewport(page, `screener-${vp.label}`, `stage23_screener_${vp.label}.png`);

      report.viewports.push({
        label: vp.label,
        tradingTopBar: tradingMetrics.chrome.header.height,
        tradingStatusBar: tradingMetrics.chrome.status.height,
        tradingOverflow: tradingMetrics.overflow,
        screenerTopBar: screenerMetrics.chrome.header.height,
        screenerStatusBar: screenerMetrics.chrome.status.height,
        screenerOverflow: screenerMetrics.overflow,
      });
    }

    if (consoleErrors.length > 0) {
      throw new Error(`Console errors: ${JSON.stringify(consoleErrors)}`);
    }
    if (pageErrors.length > 0) {
      throw new Error(`Page errors: ${JSON.stringify(pageErrors)}`);
    }
    if (badResponses.length > 0) {
      throw new Error(`Unexpected HTTP 4xx/5xx: ${JSON.stringify(badResponses)}`);
    }

    console.log(JSON.stringify({ ok: true, report }, null, 2));
  } finally {
    await browser.close();
  }
}

main().catch((err) => {
  console.error("Stage 23 QA FAILED:", err);
  process.exit(1);
});
