import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const APP_URL = process.env.QA_URL || "http://127.0.0.1:1420";
const API_URL = process.env.QA_API_URL || "http://127.0.0.1:8765";
const OUT_DIR = process.env.QA_OUT_DIR || path.resolve(__dirname, "../../screenshots");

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

async function run() {
  const consoleErrors = [];
  const pageErrors = [];
  const failedRequests = [];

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
    await page.waitForSelector('[data-testid="workspace-bar"]', { timeout: 30000 });
    await page.waitForFunction(
      () => {
        const el = document.querySelector('[data-testid="topbar-modules-btn"]');
        return el && el.textContent && /\d+\/\d+/.test(el.textContent);
      },
      { timeout: 30000 },
    );
    await page.waitForSelector('[data-testid="watchlist-row-SBER"]', { timeout: 30000 });
    await page.waitForFunction(
      () => {
        const el = document.querySelector('[data-testid="ohlcv-readout"]');
        return el && el.textContent && !el.textContent.includes("OHLCV —");
      },
      { timeout: 30000 },
    );

    // 1. Open Modules Hub & test profile switching: bonds_investor -> quik_pro
    await page.getByTestId("topbar-modules-btn").click();
    await page.waitForSelector('[data-testid="extensions-hub-modal"]', { state: "visible" });
    await page.getByTestId("ext-tab-profiles").click();
    await page.waitForSelector('[data-testid="apply-profile-quik_pro"]', { state: "visible" });

    // First switch to bonds_investor
    await page.getByTestId("apply-profile-bonds_investor").click();
    await page.waitForFunction(() => {
      const badge = document.querySelector('[data-testid="ext-hub-copilot-budget"]');
      return badge && badge.textContent && badge.textContent.includes("Модулей: 3/10");
    }, { timeout: 10000 });
    const bondsBudgetText = (await page.getByTestId("ext-hub-copilot-budget").textContent())?.trim() || "";
    const bondsToolsMatch = bondsBudgetText.match(/(\d+)\s*\/\s*(\d+)/);
    const bondsToolsActive = bondsToolsMatch ? Number(bondsToolsMatch[1]) : -1;

    await page.getByTestId("extensions-hub-close-btn").click();
    await page.waitForSelector('[data-testid="extensions-hub-modal"]', { state: "detached" });

    // Verify disabled tabs are hidden under bonds_investor
    const hiddenCheck = await page.evaluate(() => ({
      orderbookVisible: Boolean(document.querySelector('[data-testid="bottom-tab-orderbook"]')),
      mlVisible: Boolean(document.querySelector('[data-testid="bottom-tab-ml"]')),
      backtestVisible: Boolean(document.querySelector('[data-testid="bottom-tab-backtest"]')),
      xrayVisible: Boolean(document.querySelector('[data-testid="bottom-tab-xray"]')),
      scannerVisible: Boolean(document.querySelector('[data-testid="sidebar-tab-scanner"]')),
      copilotBadge: document.querySelector('[data-testid="copilot-tools-budget-badge"]')?.textContent?.trim() || "",
    }));
    if (
      hiddenCheck.orderbookVisible ||
      hiddenCheck.mlVisible ||
      hiddenCheck.backtestVisible ||
      hiddenCheck.xrayVisible ||
      hiddenCheck.scannerVisible
    ) {
      throw new Error(`Expected intraday/ml tabs hidden under bonds_investor: ${JSON.stringify(hiddenCheck)}`);
    }

    // 2. Switch to QUIK Pro (all 7 modules enabled)
    await page.getByTestId("topbar-modules-btn").click();
    await page.waitForSelector('[data-testid="extensions-hub-modal"]', { state: "visible" });
    await page.getByTestId("ext-tab-profiles").click();
    await page.getByTestId("apply-profile-quik_pro").click();
    await page.waitForFunction(() => {
      const badge = document.querySelector('[data-testid="ext-hub-copilot-budget"]');
      return badge && badge.textContent && badge.textContent.includes("Модулей: 10/10");
    }, { timeout: 10000 });
    const quikBudgetText = (await page.getByTestId("ext-hub-copilot-budget").textContent())?.trim() || "";
    const quikToolsMatch = quikBudgetText.match(/(\d+)\s*\/\s*(\d+)/);
    const quikToolsActive = quikToolsMatch ? Number(quikToolsMatch[1]) : -1;
    if (!(quikToolsActive > bondsToolsActive)) {
      throw new Error(`Expected quik_pro tool count (${quikToolsActive}) > bonds_investor (${bondsToolsActive})`);
    }

    // 3. Check Storage & Quotas tab (real sizes on disk)
    await page.getByTestId("ext-tab-storage").click();
    await page.waitForSelector('[data-testid="storage-total-formatted"]', { state: "visible", timeout: 10000 });
    const storageTotalText = (await page.getByTestId("storage-total-formatted").textContent())?.trim() || "";
    const storageModules = await page.evaluate(() => {
      const rows = Array.from(document.querySelectorAll('[data-testid^="storage-row-"]'));
      return rows.map((r) => r.textContent?.replace(/\s+/g, " ").trim() || "");
    });

    // 4. Open Python SDK tab, run vwap_zscore_monitor, screenshot Extensions Hub
    await page.getByTestId("ext-tab-sdk").click();
    await page.waitForSelector('[data-testid="run-plugin-vwap_zscore_monitor"]', { state: "visible", timeout: 10000 });
    await page.getByTestId("run-plugin-vwap_zscore_monitor").click();
    await page.waitForFunction(() => {
      const c = document.querySelector('[data-testid="sdk-output-console"]');
      return c && c.textContent && c.textContent.includes("Статус: OK");
    }, { timeout: 10000 });
    const sdkConsoleText = (await page.getByTestId("sdk-output-console").textContent())?.trim() || "";
    const sdkMsMatch = sdkConsoleText.match(/(\d+(?:\.\d+)?)\s*мс/);
    const sdkElapsedMs = sdkMsMatch ? Number(sdkMsMatch[1]) : -1;
    if (sdkElapsedMs >= 500 || sdkElapsedMs < 0) {
      throw new Error(`Unexpected SDK elapsed ms: ${sdkConsoleText}`);
    }

    await checkOverflow(page, "1440x900-extensions-hub");
    await page.screenshot({ path: path.join(OUT_DIR, "stage8_extensions_hub_1440.png"), fullPage: false });

    // Verify AST validator rejects dangerous code directly via API (no browser console noise)
    const astResp = await fetch(`${API_URL}/api/v1/plugins/create`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: "unsafe_probe", source: "import subprocess\nsubprocess.run(['id'])\n" }),
    });
    const astBlockedOk = astResp.status === 400;
    const astRespBody = await astResp.json().catch(() => ({}));
    if (!astBlockedOk) {
      throw new Error(`Expected AST validator 400, got ${astResp.status}: ${JSON.stringify(astRespBody)}`);
    }

    // Also run orb_volume_alert and bond_keyrate_spread to report real results
    const orbRun = await (await fetch(`${API_URL}/api/v1/plugins/orb_volume_alert/run?ticker=SBER`, { method: "POST" })).json();
    const bondRun = await (await fetch(`${API_URL}/api/v1/plugins/bond_keyrate_spread/run?ticker=SBER`, { method: "POST" })).json();

    // Close modal & screenshot updated Trading workspace (QUIK Pro)
    await page.getByTestId("extensions-hub-close-btn").click();
    await page.waitForSelector('[data-testid="extensions-hub-modal"]', { state: "detached" });
    await page.waitForTimeout(300);

    // Confirm tabs returned under quik_pro
    const restoredCheck = await page.evaluate(() => ({
      orderbookVisible: Boolean(document.querySelector('[data-testid="bottom-tab-orderbook"]')),
      mlVisible: Boolean(document.querySelector('[data-testid="bottom-tab-ml"]')),
      backtestVisible: Boolean(document.querySelector('[data-testid="bottom-tab-backtest"]')),
      xrayVisible: Boolean(document.querySelector('[data-testid="bottom-tab-xray"]')),
      scannerVisible: Boolean(document.querySelector('[data-testid="sidebar-tab-scanner"]')),
      copilotBadge: document.querySelector('[data-testid="copilot-tools-budget-badge"]')?.textContent?.trim() || "",
    }));
    if (
      !restoredCheck.orderbookVisible ||
      !restoredCheck.mlVisible ||
      !restoredCheck.backtestVisible ||
      !restoredCheck.xrayVisible ||
      !restoredCheck.scannerVisible
    ) {
      throw new Error(`Expected all tabs restored under quik_pro: ${JSON.stringify(restoredCheck)}`);
    }

    await checkOverflow(page, "1440x900-quik-pro");
    await page.screenshot({ path: path.join(OUT_DIR, "stage8_quik_pro_1440.png"), fullPage: false });

    // 5. Switch workspace to Таблица торгов (QUIK Screener)
    await page.getByTestId("workspace-tab-ws_quik_table").click();
    await page.waitForSelector('[data-testid="screener-table"]', { state: "visible", timeout: 10000 });
    await page.waitForTimeout(300);
    const screenerRowsCount = await page.locator('[data-testid^="screener-row-"]').count();
    if (screenerRowsCount < 5) {
      throw new Error(`Expected screener rows >= 5, got ${screenerRowsCount}`);
    }

    // Sort by change_pct and toggle a column
    await page.getByTestId("screener-th-change_pct").click();
    await page.getByTestId("screener-columns-btn").click();
    await page.waitForSelector('[data-testid="screener-columns-popover"]', { state: "visible" });
    await page.getByTestId("screener-col-toggle-spread_bps").click();
    await page.waitForTimeout(150);
    const spreadHidden = (await page.locator('[data-testid="screener-th-spread_bps"]').count()) === 0;
    if (!spreadHidden) {
      throw new Error("Expected spread_bps column hidden after toggle");
    }
    await page.getByTestId("screener-col-toggle-spread_bps").click();
    await page.getByTestId("screener-columns-btn").click();

    await checkOverflow(page, "1440x900-market-table");
    await page.screenshot({ path: path.join(OUT_DIR, "stage8_market_table_1440.png"), fullPage: false });

    // 6. Switch workspace to Облигации (Bonds OFZ/VDO Screener + Calculator)
    await page.getByTestId("workspace-tab-ws_bonds").click();
    await page.waitForSelector('[data-testid="bonds-table"]', { state: "visible", timeout: 10000 });
    await page.waitForTimeout(300);
    const bondsRowsCount = await page.locator('[data-testid^="bond-row-"]').count();
    if (bondsRowsCount < 10) {
      throw new Error(`Expected bonds rows >= 10, got ${bondsRowsCount}`);
    }
    // Click first bond row & verify calculator
    const firstBondRow = page.locator('[data-testid^="bond-row-"]').first();
    const firstBondTestId = await firstBondRow.getAttribute("data-testid");
    const firstBondSecid = firstBondTestId ? firstBondTestId.replace("bond-row-", "") : "";
    await firstBondRow.click();
    await page.getByTestId("bond-calc-lots-input").fill("10");
    await page.getByTestId("bond-calc-submit-btn").click();
    await page.waitForSelector('[data-testid="bond-calc-result"]', { state: "visible", timeout: 10000 });
    const bondCalcTotal = (await page.getByTestId("bond-calc-total-debit").textContent())?.trim() || "";

    await checkOverflow(page, "1440x900-bonds-screener");
    await page.screenshot({ path: path.join(OUT_DIR, "stage8_bonds_screener_1440.png"), fullPage: false });

    // 7. Return to Торговый -> conditional order STOP_LIMIT DRAFT -> Approve -> Cancel
    await page.getByTestId("workspace-tab-ws_trading").click();
    await page.waitForSelector('[data-testid="tab-orders"]', { state: "visible" });
    await page.getByTestId("tab-orders").click();
    await page.getByTestId("orders-subtab-conditional").click();
    await page.getByTestId("open-conditional-order-btn").click();
    await page.waitForSelector('[data-testid="conditional-orders-modal"]', { state: "visible" });
    await page.getByTestId("cond-type-STOP_LIMIT").click();
    await page.getByTestId("cond-lots-input").fill("2");
    await page.getByTestId("cond-trigger-price-input").fill("280");
    await page.getByTestId("cond-spread-input").fill("0.30");
    await page.getByTestId("cond-draft-btn").click();
    await page.waitForSelector('[data-testid="cond-draft-preview"]', { state: "visible", timeout: 10000 });
    const previewLimitPrice = (await page.getByTestId("cond-preview-limit-price").textContent())?.trim() || "";
    await page.getByTestId("cond-approve-btn").click();
    await page.waitForSelector('[data-testid="conditional-orders-modal"]', { state: "detached", timeout: 10000 });
    await page.waitForSelector('[data-testid="conditional-orders-table"]', { state: "visible", timeout: 10000 });
    const condRowCountBefore = await page.locator('[data-testid^="conditional-order-row-"]').count();
    if (condRowCountBefore < 1) {
      throw new Error("Expected at least 1 active conditional order after approve");
    }
    const cancelBtn = page.locator('[data-testid^="btn-cancel-conditional-"]').first();
    await cancelBtn.click();
    await page.waitForTimeout(400);

    // 8. Custom workspace creation (+ Стол) & deletion, plus Ctrl+P CommandPalette
    await page.getByTestId("workspace-add-btn").click();
    await page.waitForSelector('[data-testid="workspace-create-popover"]', { state: "visible" });
    await page.getByTestId("workspace-name-input").fill("Мой QA Стол");
    await page.getByTestId("workspace-create-submit").click();
    await page.waitForFunction(() => {
      const bar = document.querySelector('[data-testid="workspace-bar"]');
      return bar && bar.textContent && bar.textContent.includes("Мой QA Стол");
    }, { timeout: 10000 });
    // Delete the custom workspace cleanly
    const delBtn = page.locator('[data-testid^="workspace-delete-"]').last();
    await delBtn.click();
    await page.waitForTimeout(300);

    // Ctrl+P Command Palette check
    await page.keyboard.press("Control+p");
    await page.waitForSelector('[data-testid="command-palette"]', { state: "visible", timeout: 5000 });
    await page.keyboard.press("Escape");
    await page.waitForSelector('[data-testid="command-palette"]', { state: "detached", timeout: 5000 });

    // 9. Switch to 1280x800 & verify strict viewport bounds + screenshot
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.getByTestId("bottom-tab-orderbook").click();
    await page.waitForTimeout(350);
    const overflow1280 = await checkOverflow(page, "1280x800");
    const bounds1280 = await page.evaluate(() => {
      const rect = (sel) => {
        const el = document.querySelector(sel);
        if (!el) return null;
        const r = el.getBoundingClientRect();
        return { left: Math.round(r.left), right: Math.round(r.right), top: Math.round(r.top), bottom: Math.round(r.bottom), width: Math.round(r.width) };
      };
      return {
        models: rect('[data-testid="topbar-models-btn"]'),
        modules: rect('[data-testid="topbar-modules-btn"]'),
        killSwitch: rect('[data-testid="kill-switch-btn"]'),
        workspaceBar: rect('[data-testid="workspace-bar"]'),
        profileBadge: rect('[data-testid="workspace-profile-badge"]'),
      };
    });
    for (const key of ["models", "modules", "killSwitch", "workspaceBar", "profileBadge"]) {
      const r = bounds1280[key];
      if (!r || r.width <= 0 || r.right > 1280) {
        throw new Error(`Element ${key} clipped or missing at 1280x800: ${JSON.stringify(bounds1280)}`);
      }
    }
    await page.screenshot({ path: path.join(OUT_DIR, "stage8_desktop_1280.png"), fullPage: false });

    // Restore clean summary metrics from backend API
    const modulesStatusFinal = await (await fetch(`${API_URL}/api/v1/modules/status`)).json();
    const bondsSample = await (await fetch(`${API_URL}/api/v1/bonds`)).json();

    const summary = {
      ok: consoleErrors.length === 0 && pageErrors.length === 0 && failedRequests.length === 0,
      bondsBudgetText,
      quikBudgetText,
      hiddenCheck,
      restoredCheck,
      storageTotalText,
      storageModules,
      sdk: {
        vwapElapsedMs: sdkElapsedMs,
        vwapConsoleSnippet: sdkConsoleText.slice(0, 220),
        orbStatus: orbRun.status,
        orbElapsedMs: orbRun.elapsed_ms,
        bondSpreadStatus: bondRun.status,
        bondSpreadElapsedMs: bondRun.elapsed_ms,
        astBlockedOk,
        astRespStatus: astResp.status,
      },
      screenerRowsCount,
      bonds: {
        rowsCount: bondsRowsCount,
        totalFromApi: bondsSample.count,
        sampleSecid: firstBondSecid,
        calcTotal10Lots: bondCalcTotal,
      },
      conditionalOrder: {
        previewLimitPrice,
        condRowCountBefore,
      },
      overflow1280,
      bounds1280,
      totalCopilotTools: modulesStatusFinal.total_copilot_tools_count,
      consoleErrors,
      pageErrors,
      failedRequests,
    };
    console.log(JSON.stringify(summary, null, 2));
    if (!summary.ok) {
      process.exitCode = 1;
    }
  } catch (err) {
    console.error("Diagnostics:", { consoleErrors, pageErrors, failedRequests });
    throw err;
  } finally {
    await browser.close();
  }
}

run().catch((err) => {
  console.error("Stage 8 UI QA failed:", err);
  process.exit(1);
});
