import fs from "node:fs";
import path from "node:path";
import { chromium } from "@playwright/test";

const APP_URL = process.env.QA_URL || "http://127.0.0.1:1420";
const API_URL = process.env.QA_API_URL || "http://127.0.0.1:8765";
const OUT_DIR =
  process.env.QA_OUT_DIR ||
  "C:\\Users\\Lenovo\\.gemini\\antigravity\\brain\\428830e1-9a7a-4f9b-8d56-1c9c85c51f8c";

fs.mkdirSync(OUT_DIR, { recursive: true });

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

async function measureApiLatencies() {
  // Warm call first
  const coldStart = performance.now();
  const coldBoot = await fetch(`${API_URL}/api/v1/bootstrap`);
  const coldMs = Number((performance.now() - coldStart).toFixed(1));
  if (!coldBoot.ok) {
    throw new Error(`GET /api/v1/bootstrap failed: ${coldBoot.status}`);
  }
  const bootJson = await coldBoot.json();

  const warmSamples = [];
  for (let i = 0; i < 3; i += 1) {
    const t0 = performance.now();
    const res = await fetch(`${API_URL}/api/v1/bootstrap`);
    await res.json();
    warmSamples.push(Number((performance.now() - t0).toFixed(1)));
  }
  warmSamples.sort((a, b) => a - b);
  const warmBootstrapMs = warmSamples[Math.floor(warmSamples.length / 2)];

  const searchT0 = performance.now();
  const searchRes = await fetch(`${API_URL}/api/v1/market/search?q=AFLT&limit=10`);
  const searchJson = await searchRes.json();
  const searchMs = Number((performance.now() - searchT0).toFixed(1));

  return {
    coldBootstrapMs: coldMs,
    warmBootstrapMedianMs: warmBootstrapMs,
    searchAfltMs: searchMs,
    universeCounts: bootJson?.tickers_summary?.universe_counts ?? searchJson?.universe_counts ?? null,
    searchCount: searchJson?.count ?? 0,
    topSearchHit: searchJson?.items?.[0]?.ticker ?? null,
  };
}

async function run() {
  const consoleErrors = [];
  const pageErrors = [];
  const failedRequests = [];

  const apiMetrics = await measureApiLatencies();

  let browser;
  try {
    browser = await chromium.launch({ headless: true });
  } catch {
    browser = await chromium.launch({ headless: true, channel: "msedge" });
  }

  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const page = await context.newPage();

    page.on("console", (msg) => {
      if (msg.type() === "error") {
        consoleErrors.push(msg.text());
      }
    });
    page.on("pageerror", (err) => {
      pageErrors.push(String(err));
    });
    page.on("response", (res) => {
      if (res.status() >= 400) {
        failedRequests.push(`${res.status()} ${res.url()}`);
      }
    });

    await page.goto(APP_URL, { waitUntil: "domcontentloaded" });

    // 1. Wait for main redesigned trading shell to populate
    await page.waitForSelector('[data-testid="open-command-palette"]', { timeout: 20000 });
    await page.waitForSelector('[data-testid="watchlist-row-SBER"]', { timeout: 20000 });
    await page.waitForFunction(
      () => {
        const el = document.querySelector('[data-testid="ohlcv-readout"]');
        return el && el.textContent && !el.textContent.includes("OHLCV —");
      },
      { timeout: 20000 },
    );
    await page.waitForTimeout(600);

    const overflow1440 = await checkOverflow(page, "1440x900-trading");
    const headerHeight1440 = await page.evaluate(() => {
      const h = document.querySelector("header");
      return h ? Math.round(h.getBoundingClientRect().height) : -1;
    });
    await page.screenshot({ path: path.join(OUT_DIR, "stage9_trading_1440.png"), fullPage: false });

    // 2. Open Chart Layers glass popover
    await page.getByTestId("chart-layers-btn").click();
    await page.waitForSelector('[data-testid="chart-layers-popover"]', { state: "visible", timeout: 5000 });
    await page.waitForTimeout(250);
    await checkOverflow(page, "1440x900-layers-popover");
    await page.screenshot({ path: path.join(OUT_DIR, "stage9_layers_popover_1440.png"), fullPage: false });
    await page.keyboard.press("Escape");
    await page.waitForSelector('[data-testid="chart-layers-popover"]', { state: "detached", timeout: 5000 });

    // 3. Check «В игре» full-market scanner coverage badge
    await page.getByTestId("sidebar-tab-scanner").click();
    await page.waitForSelector('[data-testid="scanner-coverage-badge"]', { state: "visible", timeout: 10000 });
    const scannerCoverageText = (await page.getByTestId("scanner-coverage-badge").textContent())?.trim() || "";
    const scannerRowCount = await page.locator('[data-testid^="scanner-row-"]').count();
    await page.getByTestId("tab-watchlist").click();

    // 4. Open Spotlight CommandPalette via central command bar and search 2nd-tier stock AFLT
    await page.getByTestId("open-command-palette").click();
    await page.waitForSelector('[data-testid="command-palette"]', { state: "visible", timeout: 5000 });
    await page.getByTestId("command-palette-input").fill("AFLT");
    await page.waitForTimeout(450);
    await page.screenshot({ path: path.join(OUT_DIR, "stage9_palette_moex_1440.png"), fullPage: false });

    const afltItem = page.locator('[data-testid="command-item-ticker-AFLT"], [data-testid^="command-item-wide-AFLT"]').first();
    let lazyLoadedAflt = false;
    if ((await afltItem.count()) > 0) {
      await afltItem.click();
      await page.waitForFunction(
        () => document.querySelector('[data-testid="chart-ticker"]')?.textContent?.trim() === "AFLT",
        { timeout: 10000 },
      );
      await page.waitForTimeout(1200);
      lazyLoadedAflt = true;
    } else {
      await page.keyboard.press("Escape");
    }

    // 5. Switch to QUIK MarketScreenerView (full market table + universe_counts + pagination)
    await page.getByTestId("workspace-tab-ws_quik_table").click();
    await page.waitForSelector('[data-testid="screener-universe-counts"]', { state: "visible", timeout: 15000 });
    await page.waitForTimeout(500);
    const screenerCountsText = (await page.getByTestId("screener-universe-counts").textContent())?.trim() || "";
    await checkOverflow(page, "1440x900-screener");
    await page.screenshot({ path: path.join(OUT_DIR, "stage9_screener_1440.png"), fullPage: false });

    // 6. Switch to BondsScreenerView
    await page.getByTestId("workspace-tab-ws_bonds").click();
    await page.waitForTimeout(700);
    await checkOverflow(page, "1440x900-bonds");
    await page.screenshot({ path: path.join(OUT_DIR, "stage9_bonds_1440.png"), fullPage: false });

    // 7. Open ExtensionsHubModal
    await page.getByTestId("topbar-modules-btn").click();
    await page.waitForSelector('[data-testid="extensions-hub-modal"]', { state: "visible", timeout: 5000 });
    await page.waitForTimeout(300);
    await page.screenshot({ path: path.join(OUT_DIR, "stage9_extensions_1440.png"), fullPage: false });
    await page.getByTestId("extensions-hub-close-btn").click();
    await page.waitForSelector('[data-testid="extensions-hub-modal"]', { state: "detached", timeout: 5000 });

    // 8. Return to Trading view & verify 1280x800 layout with ZERO clipping/overflow
    await page.getByTestId("workspace-tab-ws_trading").click();
    await page.getByTestId("watchlist-row-SBER").click();
    await page.waitForTimeout(500);
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.waitForTimeout(450);

    const overflow1280 = await checkOverflow(page, "1280x800-trading");
    const headerBounds1280 = await page.evaluate(() => {
      const header = document.querySelector("header");
      const headerRect = header ? header.getBoundingClientRect() : null;
      const check = (sel) => {
        const el = document.querySelector(sel);
        if (!el) return null;
        const r = el.getBoundingClientRect();
        return {
          left: Math.round(r.left),
          right: Math.round(r.right),
          width: Math.round(r.width),
          visible: r.width > 0 && r.height > 0 && r.right <= 1280,
        };
      };
      return {
        headerHeight: headerRect ? Math.round(headerRect.height) : -1,
        headerOverflowX: header ? header.scrollWidth - header.clientWidth : -1,
        commandBar: check('[data-testid="open-command-palette"]'),
        modulesBtn: check('[data-testid="topbar-modules-btn"]'),
        brokerBtn: check('[data-testid="connect-broker-btn"]'),
        killSwitch: check('[data-testid="kill-switch-btn"]'),
      };
    });
    await page.screenshot({ path: path.join(OUT_DIR, "stage9_trading_1280.png"), fullPage: false });

    const summary = {
      ok:
        consoleErrors.length === 0 &&
        pageErrors.length === 0 &&
        failedRequests.length === 0 &&
        Boolean(headerBounds1280.modulesBtn?.visible) &&
        Boolean(headerBounds1280.brokerBtn?.visible) &&
        Boolean(headerBounds1280.killSwitch?.visible),
      apiMetrics,
      headerHeight1440,
      headerBounds1280,
      overflow1440,
      overflow1280,
      scannerCoverageText,
      scannerRowCount,
      lazyLoadedAflt,
      screenerCountsText,
      consoleErrors,
      pageErrors,
      failedRequests,
    };

    console.log(JSON.stringify(summary, null, 2));
    if (!summary.ok) {
      process.exitCode = 1;
    }
  } finally {
    await browser.close();
  }
}

run().catch((err) => {
  console.error("Stage 9 UI QA failed:", err);
  process.exit(1);
});
