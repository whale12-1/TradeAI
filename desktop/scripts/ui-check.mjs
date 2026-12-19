import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const APP_URL = process.env.QA_URL || "http://127.0.0.1:1420";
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

    await page.goto(APP_URL, { waitUntil: "networkidle" });

    // Wait for candles, watchlist, and orderbook to populate from FastAPI
    await page.waitForSelector('[data-testid="watchlist-row-SBER"]', { timeout: 15000 });
    await page.waitForFunction(
      () => {
        const el = document.querySelector('[data-testid="ohlcv-readout"]');
        return el && el.textContent && !el.textContent.includes("OHLCV —");
      },
      { timeout: 15000 },
    );
    await page.waitForFunction(
      () => {
        const ob = document.querySelector('[data-testid="orderbook-panel"]');
        return ob && ob.textContent && !ob.textContent.includes("Ожидание стакана");
      },
      { timeout: 15000 },
    );

    const canvasBox = await page.locator('[data-testid="candle-chart-canvas"] canvas').first().boundingBox();
    if (!canvasBox || canvasBox.width < 200 || canvasBox.height < 150) {
      throw new Error(`Chart canvas missing or collapsed: ${JSON.stringify(canvasBox)}`);
    }

    // 1440x900 overflow check + screenshot
    const overflow1440 = await checkOverflow(page, "1440x900");
    await page.screenshot({ path: path.join(OUT_DIR, "desktop_1440.png"), fullPage: false });

    // Ticker switching
    for (const ticker of ["LKOH", "T", "YDEX", "SBER"]) {
      await page.getByTestId(`watchlist-row-${ticker}`).click();
      await page.waitForFunction(
        (expected) => {
          const t = document.querySelector('[data-testid="chart-ticker"]');
          return t && t.textContent?.trim() === expected;
        },
        ticker,
        { timeout: 10000 },
      );
      await page.waitForFunction(
        () => {
          const el = document.querySelector('[data-testid="ohlcv-readout"]');
          return el && el.textContent && !el.textContent.includes("OHLCV —");
        },
        { timeout: 10000 },
      );
    }

    // Timeframe switching
    await page.getByTestId("tf-btn-1h").click();
    await page.waitForFunction(
      () => {
        const el = document.querySelector('[data-testid="ohlcv-readout"]');
        return el && el.textContent && !el.textContent.includes("OHLCV —");
      },
      { timeout: 10000 },
    );
    await page.getByTestId("tf-btn-1d").click();

    // Open & close T-Invest modal
    await page.getByTestId("connect-broker-btn").click();
    await page.waitForSelector('[data-testid="connect-broker-modal"]', { state: "visible" });
    await page.screenshot({ path: path.join(OUT_DIR, "modal_tinvest.png"), fullPage: false });
    await page.getByTestId("modal-close-btn").click();
    await page.waitForSelector('[data-testid="connect-broker-modal"]', { state: "detached" });

    // Toggle Kill Switch on and back off
    const ksBtn = page.getByTestId("kill-switch-btn");
    const initialPressed = await ksBtn.getAttribute("aria-pressed");
    await ksBtn.click();
    await page.waitForFunction(
      (prev) => {
        const el = document.querySelector('[data-testid="kill-switch-btn"]');
        return el && el.getAttribute("aria-pressed") !== prev;
      },
      initialPressed,
      { timeout: 10000 },
    );
    await ksBtn.click();
    await page.waitForFunction(
      (prev) => {
        const el = document.querySelector('[data-testid="kill-switch-btn"]');
        return el && el.getAttribute("aria-pressed") === prev;
      },
      initialPressed,
      { timeout: 10000 },
    );

    // Stage 2: Reset copilot history for clean deterministic QA
    const apiBase = new URL(APP_URL).origin;
    await page.evaluate(async (base) => {
      await fetch(`${base}/api/v1/copilot/history`, { method: "DELETE" });
    }, apiBase);
    await page.reload({ waitUntil: "networkidle" });
    await page.waitForSelector('[data-testid="watchlist-row-SBER"]', { timeout: 15000 });
    await page.waitForFunction(
      () => {
        const el = document.querySelector('[data-testid="ohlcv-readout"]');
        return el && el.textContent && !el.textContent.includes("OHLCV —");
      },
      { timeout: 15000 },
    );

    // Stage 2: Send Copilot order draft command
    const input = page.getByTestId("copilot-input");
    await input.fill("@SBER купи с риском 1% и стопом 240 и тейком 340");
    await page.getByTestId("copilot-send-btn").click();
    await page.waitForSelector('[data-testid="tool-trace-toggle"]', { timeout: 15000 });
    const diffCard = page.locator('[data-testid^="order-diff-card-"]').first();
    await diffCard.waitFor({ state: "visible", timeout: 15000 });

    // Check chart price-line badge appears on SBER
    await page.waitForSelector('[data-testid="chart-diff-badge"]', { timeout: 10000 });
    await page.screenshot({ path: path.join(OUT_DIR, "stage2_copilot_diff_1440.png"), fullPage: false });

    // Verify Kill Switch disables Approve button on draft
    await page.getByTestId("kill-switch-btn").click();
    await page.waitForSelector('[data-testid="halted-banner"]', { timeout: 10000 });
    const approveDisabledDuringKs = await diffCard.getByTestId("diff-approve-btn").isDisabled();
    if (!approveDisabledDuringKs) {
      throw new Error("Approve button must be disabled when Kill Switch is active");
    }
    await page.getByTestId("kill-switch-btn").click();
    await page.waitForSelector('[data-testid="halted-banner"]', { state: "detached", timeout: 10000 });

    // Chart capture button attaches screenshot preview
    await page.getByTestId("chart-capture-btn").click();
    await page.waitForSelector('[data-testid="copilot-attachment-preview"]', { timeout: 10000 });

    // Approve & execute draft if RiskEngine verdict permits
    const canApprove = !(await diffCard.getByTestId("diff-approve-btn").isDisabled());
    if (canApprove) {
      await diffCard.getByTestId("diff-approve-btn").click();
      await page.waitForFunction(
        () => {
          const card = document.querySelector('[data-testid^="order-diff-card-"]');
          return card && card.getAttribute("data-diff-status") === "APPROVED_EXECUTED";
        },
        { timeout: 15000 },
      );
    }

    // Open Журнал и Лимиты tab
    await page.getByTestId("bottom-tab-journal").click();
    await page.waitForSelector('[data-testid="risk-limits-save-btn"]', { timeout: 10000 });
    await page.screenshot({ path: path.join(OUT_DIR, "stage2_journal_1440.png"), fullPage: false });

    // Open Model Hub modal & switch tabs
    await page.getByTestId("hardware-pill").click();
    await page.waitForSelector('[data-testid="model-hub-modal"]', { state: "visible", timeout: 10000 });
    await page.waitForSelector('[data-testid="model-slot-status"]', { timeout: 10000 });
    await page.getByText("Оптимально (Vulkan/DDR5)").first().waitFor({ state: "visible", timeout: 15000 });
    await page.screenshot({ path: path.join(OUT_DIR, "stage2_modelhub.png"), fullPage: false });
    await page.getByTestId("model-tab-local").click();
    await page.waitForSelector('[data-testid="register-local-form"]', { timeout: 5000 });
    await page.getByTestId("model-tab-cloud").click();
    await page.waitForSelector('[data-testid="cloud-api-key-input"]', { timeout: 5000 });
    await page.getByTestId("model-hub-close-btn").click();
    await page.waitForSelector('[data-testid="model-hub-modal"]', { state: "detached", timeout: 5000 });

    // 1280x800 overflow check + screenshot
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.waitForTimeout(350);
    const overflow1280 = await checkOverflow(page, "1280x800");
    await page.screenshot({ path: path.join(OUT_DIR, "desktop_1280.png"), fullPage: false });

    const summary = {
      ok: consoleErrors.length === 0 && pageErrors.length === 0 && failedRequests.length === 0,
      appUrl: APP_URL,
      outDir: OUT_DIR,
      canvasBox,
      overflow1440,
      overflow1280,
      approveDisabledDuringKs,
      approvedExecuted: canApprove,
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
  console.error("UI QA failed:", err);
  process.exit(1);
});
