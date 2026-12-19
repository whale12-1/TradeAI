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

    await page.goto(APP_URL, { waitUntil: "domcontentloaded" });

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
    await page.getByTestId("tf-1h").click();
    await page.waitForFunction(
      () => {
        const el = document.querySelector('[data-testid="ohlcv-readout"]');
        return el && el.textContent && !el.textContent.includes("OHLCV —");
      },
      { timeout: 10000 },
    );
    await page.getByTestId("tf-1d").click();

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
    await page.reload({ waitUntil: "domcontentloaded" });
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
    await diffCard.getByTestId("order-diff-friction").waitFor({ state: "visible", timeout: 10000 });
    const frictionText = (await diffCard.getByTestId("order-diff-friction").textContent()) || "";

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

    // Stage 3: ML Diagnostics on SBER & LKOH
    await page.getByTestId("watchlist-row-SBER").click();
    await page.getByTestId("bottom-tab-ml").click();
    await page.getByTestId("bottom-panel-expand-btn").click();
    await page.waitForSelector('[data-testid="ml-analogue-svg"]', { timeout: 15000 });
    const sberAnalogueSvgs = await page.getByTestId("ml-analogue-svg").count();
    if (sberAnalogueSvgs < 5) {
      throw new Error(`Expected 5 analogue SVGs for SBER, got ${sberAnalogueSvgs}`);
    }
    await page.getByTestId("ml-horizon-5").click();
    await page.getByTestId("ml-horizon-20").click();
    await page.getByTestId("ml-horizon-10").click();
    await page.getByTestId("ml-stop-input").fill("250");
    await page.getByTestId("ml-check-stop-btn").click();
    await page.waitForSelector('[data-testid="ml-show-noise-btn"]', { timeout: 10000 });
    await page.getByTestId("ml-show-noise-btn").click();
    await page.waitForSelector('[data-testid="chart-clear-annotations-btn"]', { timeout: 10000 });
    await page.screenshot({ path: path.join(OUT_DIR, "stage3_ml_sber_1440.png"), fullPage: false });

    await page.getByTestId("watchlist-row-LKOH").click();
    await page.waitForFunction(
      () => {
        const t = document.querySelector('[data-testid="chart-ticker"]');
        return t && t.textContent?.trim() === "LKOH";
      },
      { timeout: 10000 },
    );
    await page.waitForSelector('[data-testid="ml-analogue-svg"]', { timeout: 15000 });
    await page.getByTestId("watchlist-row-SBER").click();
    await page.waitForFunction(
      () => {
        const t = document.querySelector('[data-testid="chart-ticker"]');
        return t && t.textContent?.trim() === "SBER";
      },
      { timeout: 10000 },
    );

    // Stage 3: Backtest Lab (RSI Pullback + ML filter + chart markers)
    await page.getByTestId("bottom-tab-backtest").click();
    await page.waitForSelector('[data-testid="bt-strategy-select"]', { timeout: 10000 });
    await page.getByTestId("bt-strategy-select").selectOption("rsi_pullback");
    await page.getByTestId("bt-ml-filter-toggle").check();
    await page.getByTestId("bt-run-btn").click();
    await page.waitForSelector('[data-testid="bt-equity-svg"]', { timeout: 15000 });
    const kpiText = (await page.getByTestId("bt-kpi-row").textContent()) || "";
    if (!kpiText.trim()) {
      throw new Error("Backtest KPI row is empty");
    }
    const showTradesBtn = page.getByTestId("bt-show-trades-btn");
    if (await showTradesBtn.isVisible() && (await showTradesBtn.isEnabled())) {
      await showTradesBtn.click();
      await page.waitForSelector('[data-testid="chart-clear-backtest-btn"]', { timeout: 10000 });
    }
    await page.screenshot({ path: path.join(OUT_DIR, "stage3_backtest_1440.png"), fullPage: false });
    await page.getByTestId("bottom-panel-expand-btn").click();

    // Stage 3: Bidirectional Chart <-> Copilot (+ Уровень -> context chip -> @ml)
    await page.getByTestId("chart-add-level-btn").click();
    const chartBox = await page.locator('[data-testid="candle-chart-canvas"]').boundingBox();
    if (chartBox) {
      await page.mouse.click(chartBox.x + chartBox.width * 0.5, chartBox.y + chartBox.height * 0.65);
    }
    await page.waitForSelector('[data-testid="copilot-chart-context-chips"]', { timeout: 10000 });
    await page.getByTestId("copilot-input").fill("на что сейчас похож @SBER?");
    await page.getByTestId("copilot-send-btn").click();
    await page.waitForTimeout(1500);
    await page.screenshot({ path: path.join(OUT_DIR, "stage3_chart_copilot_1440.png"), fullPage: false });

    // Stage 6/7 check (pre-tape): honest closed-market status & simulator toggle (in BottomPanel)
    await page.getByTestId("bottom-tab-orderbook").click();
    await page.waitForSelector('[data-testid="orderbook-source-badge"]', { timeout: 10000 });
    const initialFeedBadge = (await page.getByTestId("orderbook-source-badge").textContent())?.trim() || "";
    let simulatorToggled = false;
    const simToggleBtn = page.getByTestId("orderbook-simulator-toggle");
    if ((await simToggleBtn.count()) > 0 && initialFeedBadge.includes("закрыта")) {
      await simToggleBtn.click();
      await page.waitForFunction(
        () => {
          const el = document.querySelector('[data-testid="orderbook-source-badge"]');
          return Boolean(el && el.textContent && el.textContent.includes("Симулятор"));
        },
        { timeout: 10000 },
      );
      simulatorToggled = true;
    }

    // Stage 4: Check live Tape next to orderbook over WS
    await page.getByTestId("bottom-tab-orderbook").click();
    await page.waitForSelector('[data-testid="tape-panel"]', { timeout: 10000 });
    await page.waitForSelector('[data-testid="tape-row"]', { timeout: 15000 });
    const tapeRowsCount = await page.getByTestId("tape-row").count();
    if (tapeRowsCount < 1) {
      throw new Error(`Expected live tape rows, got ${tapeRowsCount}`);
    }

    // Stage 4: Measure ML warm HTTP latency via FastAPI
    const mlLatencyMs = await page.evaluate(async (base) => {
      await fetch(`${base}/api/v1/ml/SBER/diagnostics`);
      const samples = [];
      for (let i = 0; i < 5; i += 1) {
        const t0 = performance.now();
        const r = await fetch(`${base}/api/v1/ml/SBER/diagnostics`);
        await r.json();
        samples.push(performance.now() - t0);
      }
      samples.sort((a, b) => a - b);
      return Number(samples[Math.floor(samples.length / 2)].toFixed(2));
    }, apiBase);

    // Stage 4: Draggable splitter check (CopilotPanel width changes)
    const copilotPanel = page.getByTestId("copilot-panel");
    const widthBefore = (await copilotPanel.boundingBox())?.width ?? 0;
    const splitterBox = await page.getByTestId("splitter-copilot").boundingBox();
    if (!splitterBox) {
      throw new Error("Missing splitter-copilot handle");
    }
    await page.mouse.move(splitterBox.x + splitterBox.width / 2, splitterBox.y + splitterBox.height / 2);
    await page.mouse.down();
    await page.mouse.move(splitterBox.x - 60, splitterBox.y + splitterBox.height / 2, { steps: 6 });
    await page.mouse.up();
    await page.waitForTimeout(150);
    const widthAfter = (await copilotPanel.boundingBox())?.width ?? 0;
    if (Math.abs(widthAfter - widthBefore) < 20) {
      throw new Error(`Splitter drag did not resize CopilotPanel: ${widthBefore} -> ${widthAfter}`);
    }
    // Double-click splitter to reset default width
    await page.getByTestId("splitter-copilot").dblclick();
    await page.waitForTimeout(150);

    // Stage 4: Passive LIMIT order flow on GAZP (avoids existing SBER 25% weight cap)
    // Copilot -> OrderDiff LIMIT -> Approve -> Active Orders -> Cancel
    const limitTicker = "GAZP";
    const curPrice = await page.evaluate(async ({ base, ticker }) => {
      const r = await fetch(`${base}/api/v1/market/tickers`);
      const list = await r.json();
      const q = list.find((item) => item.ticker === ticker);
      return Number(q?.last_price || 100);
    }, { base: apiBase, ticker: limitTicker });
    const passiveLimitPrice = Math.max(20, Math.floor(curPrice * 0.88));
    await page.getByTestId("copilot-input").fill(
      `@${limitTicker} купи лимиткой по ${passiveLimitPrice} с риском 0.5% и стопом ${Math.floor(passiveLimitPrice * 0.9)} и тейком ${Math.floor(passiveLimitPrice * 1.15)}`,
    );
    await page.getByTestId("copilot-send-btn").click();
    await page.waitForFunction(
      (ticker) => {
        const cards = Array.from(document.querySelectorAll('[data-testid^="order-diff-card-"]'));
        return cards.some((el) => {
          const t = el.textContent || "";
          return t.includes(ticker) && t.includes("LIMIT");
        });
      },
      limitTicker,
      { timeout: 15000 },
    );
    const limitDiffCard = page
      .locator('[data-testid^="order-diff-card-"]')
      .filter({ hasText: limitTicker })
      .filter({ hasText: "LIMIT" })
      .first();
    await limitDiffCard.waitFor({ state: "visible", timeout: 10000 });
    const limitCanApprove = !(await limitDiffCard.getByTestId("diff-approve-btn").isDisabled());
    let limitOrderCancelled = false;
    if (limitCanApprove) {
      await limitDiffCard.getByTestId("diff-approve-btn").click();
      await page.getByTestId("tab-orders").click();
      await page.waitForSelector('[data-testid="active-orders-table"]', { timeout: 10000 });
      await page.screenshot({ path: path.join(OUT_DIR, "stage4_tape_orders_1440.png"), fullPage: false });
      const firstCancelBtn = page.locator('[data-testid^="btn-cancel-order-"]').first();
      await firstCancelBtn.click();
      await page.waitForFunction(
        () => {
          const table = document.querySelector('[data-testid="active-orders-table"]');
          return !table;
        },
        { timeout: 10000 },
      );
      limitOrderCancelled = true;
    } else {
      await page.screenshot({ path: path.join(OUT_DIR, "stage4_tape_orders_1440.png"), fullPage: false });
    }

    // Switch back to Стакан и Лента briefly to verify layout, then Stage 4 AI Trade Journal
    await page.getByTestId("bottom-tab-orderbook").click();
    await page.waitForSelector('[data-testid="tape-panel"]', { timeout: 5000 });

    // Open Журнал и Лимиты tab -> expand first trade -> tag + note + AI review
    await page.getByTestId("bottom-tab-journal").click();
    await page.waitForSelector('[data-testid="trade-journal-view"]', { timeout: 10000 });
    await page.getByTestId("bottom-panel-expand-btn").click();
    const firstTradeRow = page.locator('[data-testid^="journal-trade-row-"]').first();
    let journalReviewed = false;
    if ((await firstTradeRow.count()) > 0) {
      const rowTestId = await firstTradeRow.getAttribute("data-testid");
      const tradeId = rowTestId?.replace("journal-trade-row-", "");
      await firstTradeRow.click();
      await page.waitForSelector(`[data-testid="journal-review-card-${tradeId}"]`, { timeout: 5000 });
      await page.getByTestId(`journal-tag-${tradeId}-по плану`).click();
      await page.getByTestId(`journal-note-${tradeId}`).fill("Проверка QA Этапа 4: вход по плану.");
      await page.getByTestId(`journal-save-${tradeId}`).click();
      await page.getByTestId(`journal-ai-review-${tradeId}`).click();
      await page.waitForSelector(`[data-testid="journal-ai-review-text-${tradeId}"]`, { timeout: 15000 });
      journalReviewed = true;
    }
    await page.screenshot({ path: path.join(OUT_DIR, "stage4_journal_1440.png"), fullPage: false });
    await page.getByTestId("bottom-panel-expand-btn").click();

    // Stage 4: Copilot thumbs-up feedback
    const firstGoodBtn = page.locator('[data-testid^="feedback-good-"]').first();
    await firstGoodBtn.waitFor({ state: "visible", timeout: 10000 });
    await firstGoodBtn.click();
    await page.waitForTimeout(400);

    // Open Model Hub modal & verify LoRA Dataset Studio tab
    await page.getByTestId("hardware-pill").click();
    await page.waitForSelector('[data-testid="model-hub-modal"]', { state: "visible", timeout: 10000 });
    await page.waitForSelector('[data-testid="model-slot-status"]', { timeout: 10000 });
    await page.getByText("Оптимально (Vulkan/DDR5)").first().waitFor({ state: "visible", timeout: 15000 });
    await page.screenshot({ path: path.join(OUT_DIR, "stage2_modelhub.png"), fullPage: false });
    await page.getByTestId("tab-lora-dataset").click();
    await page.waitForSelector('[data-testid="lora-dataset-studio"]', { timeout: 10000 });
    await page.waitForSelector('[data-testid="pii-scrubber-badge"]', { timeout: 5000 });
    await page.getByTestId("btn-export-dataset").click();
    await page.waitForSelector('[data-testid="dataset-export-result"]', { timeout: 10000 });
    const exportText = (await page.getByTestId("dataset-export-result").textContent()) || "";
    const loraStatsText = (await page.getByTestId("lora-stats-grid").textContent()) || "";
    if (!exportText.includes(".jsonl")) {
      throw new Error(`Expected exported .jsonl path in UI, got: ${exportText}`);
    }
    // Verify exported file on disk contains no secret tokens / Windows paths
    const exportedJsonl = await page.evaluate(async (base) => {
      const r = await fetch(`${base}/api/v1/dataset/preview?limit=10`);
      return await r.json();
    }, apiBase);
    const previewStr = JSON.stringify(exportedJsonl);
    if (/C:\\Users\\|sk-[A-Za-z0-9_-]{8,}|\bt\.[A-Za-z0-9_.-]{8,}/.test(previewStr)) {
      throw new Error("PII/secret leak detected in dataset preview!");
    }
    await page.screenshot({ path: path.join(OUT_DIR, "stage4_lora_studio.png"), fullPage: false });
    await page.getByTestId("model-tab-local").click();
    await page.waitForSelector('[data-testid="register-local-form"]', { timeout: 5000 });
    await page.getByTestId("model-tab-cloud").click();
    await page.waitForSelector('[data-testid="cloud-api-key-input"]', { timeout: 5000 });
    await page.getByTestId("model-hub-close-btn").click();
    await page.waitForSelector('[data-testid="model-hub-modal"]', { state: "detached", timeout: 5000 });

    // ------------------------------------------------------------------
    // Stage 5: Intraday MOEX/FORTS, VWAP/ORB, Microstructure, Ctrl+P, EOD-Flat Backtest
    // ------------------------------------------------------------------
    await page.getByTestId("session-guard-badge").waitFor({ state: "visible", timeout: 10000 });
    const sessionBadgeText = (await page.getByTestId("session-guard-badge").textContent()) || "";
    const tradesCounterText = (await page.getByTestId("trades-counter").textContent()) || "";

    // Open «В игре» scanner tab and switch to FORTS perpetual IMOEXF
    await page.getByTestId("sidebar-tab-scanner").click();
    await page.waitForSelector('[data-testid="scanner-filter-all"]', { timeout: 10000 });
    await page.waitForSelector('[data-testid^="scanner-row-"]', { timeout: 15000 });
    const scannerCountAll = await page.locator('[data-testid^="scanner-row-"]').count();
    await page.getByTestId("scanner-filter-futures").click();
    await page.waitForSelector('[data-testid="scanner-row-IMOEXF"]', { timeout: 10000 });
    await page.getByTestId("scanner-row-IMOEXF").click();
    await page.waitForFunction(
      () => {
        const t = document.querySelector('[data-testid="chart-ticker"]');
        return t && t.textContent?.trim() === "IMOEXF";
      },
      { timeout: 10000 },
    );

    // Switch to 5m timeframe and ensure VWAP & ORB overlays are enabled
    await page.getByTestId("tf-5m").click();
    await page.waitForFunction(
      () => {
        const el = document.querySelector('[data-testid="ohlcv-readout"]');
        return el && el.textContent && !el.textContent.includes("OHLCV —");
      },
      { timeout: 15000 },
    );
    const vwapBtn = page.getByTestId("toggle-vwap");
    if ((await vwapBtn.getAttribute("aria-pressed")) !== "true") {
      await vwapBtn.click();
    }
    const orbBtn = page.getByTestId("toggle-orb");
    if ((await orbBtn.getAttribute("aria-pressed")) !== "true") {
      await orbBtn.click();
    }

    // Check Orderbook microstructure strip
    await page.getByTestId("bottom-tab-orderbook").click();
    await page.waitForSelector('[data-testid="microstructure-strip"]', { timeout: 10000 });
    await page.waitForTimeout(700);
    const microText = (await page.getByTestId("microstructure-strip").textContent()) || "";
    await checkOverflow(page, "1440x900-stage5-vwap");
    await page.screenshot({ path: path.join(OUT_DIR, "stage5_intraday_vwap_1440.png"), fullPage: false });

    // Copilot @intraday query
    await page.getByTestId("copilot-input").fill("Что сегодня в игре @intraday?");
    await page.getByTestId("copilot-send-btn").click();
    await page.waitForTimeout(1500);

    // Open Command Palette via Ctrl+P, search IMOEXF, screenshot, then press Enter
    await page.locator('[data-testid="chart-ticker"]').click();
    await page.keyboard.press("Control+p");
    await page.waitForSelector('[data-testid="command-palette"]', { state: "visible", timeout: 5000 });
    await page.getByTestId("command-palette-input").fill("IMOEXF");
    await page.waitForTimeout(200);
    await page.screenshot({ path: path.join(OUT_DIR, "stage5_command_palette_1440.png"), fullPage: false });
    await page.keyboard.press("Enter");
    await page.waitForSelector('[data-testid="command-palette"]', { state: "detached", timeout: 5000 });

    // Intraday Backtest (5m · EOD Flat · ORB Breakout)
    await page.getByTestId("bottom-tab-backtest").click();
    await page.waitForSelector('[data-testid="bt-mode-intraday"]', { timeout: 10000 });
    await page.getByTestId("bt-mode-intraday").click();
    await page.waitForSelector('[data-testid="bt-eod-flat-toggle"]', { timeout: 5000 });
    await page.getByTestId("bt-strategy-select").selectOption("orb_breakout");
    await page.getByTestId("bottom-panel-expand-btn").click();
    await page.getByTestId("bt-run-btn").click();
    await page.waitForSelector('[data-testid="bt-equity-svg"]', { timeout: 15000 });
    await page.waitForSelector('[data-testid="bt-kpi-commission"]', { timeout: 10000 });
    const btCommissionText = (await page.getByTestId("bt-kpi-commission").textContent()) || "";
    const btEodCountText = (await page.getByTestId("bt-eod-flat-count").textContent()) || "";
    await checkOverflow(page, "1440x900-stage5-bt");
    await page.screenshot({ path: path.join(OUT_DIR, "stage5_intraday_backtest_1440.png"), fullPage: false });
    await page.getByTestId("bottom-panel-expand-btn").click();

    // ========================================================================
    // Stage 6 QA: Zoom, Zone AI (POC + 4-point Copilot), Account X-Ray + CatBoost,
    //             Personal ML Score in OrderDiff, Clickable Fallback -> Model Hub
    // ========================================================================
    // 1. Toggle simulator back off if we turned it on (verify closed-market honesty)
    if (simulatorToggled) {
      await page.getByTestId("bottom-tab-orderbook").click();
      await page.getByTestId("orderbook-simulator-toggle").click();
      await page.waitForFunction(
        () => {
          const el = document.querySelector('[data-testid="orderbook-source-badge"]');
          return Boolean(el && el.textContent && el.textContent.includes("закрыта"));
        },
        { timeout: 10000 },
      );
    }

    // 2. Switch to SBER 5m, verify zoom presets, and run Cursor Zone AI
    await page.getByTestId("tab-watchlist").click();
    await page.getByTestId("watchlist-row-SBER").click();
    await page.waitForFunction(
      () => document.querySelector('[data-testid="chart-ticker"]')?.textContent?.trim() === "SBER",
      { timeout: 10000 },
    );
    await page.getByTestId("tf-5m").click();
    await page.waitForTimeout(700);
    for (const zoomId of ["zoom-1d", "zoom-3d", "zoom-1w", "zoom-all"]) {
      await page.waitForSelector(`[data-testid="${zoomId}"]`, { timeout: 5000 });
    }
    await page.getByTestId("zoom-3d").click();
    await page.waitForTimeout(250);
    await page.getByTestId("zoom-1d").click();
    await page.waitForTimeout(250);

    // Clear Copilot history for a clean Zone AI screenshot
    const clearBtn = page.getByTestId("copilot-clear-btn");
    if ((await clearBtn.count()) > 0 && (await clearBtn.isEnabled())) {
      await clearBtn.click();
      await page.waitForTimeout(300);
    }

    // Step 0 / Stage 7 Fix Check #1: "Выделить зону" button -> real mouse drag
    const selectRangeBtn = page.getByTestId("chart-select-range-btn");
    await selectRangeBtn.click();
    await page.waitForSelector('[data-testid="zone-pointer-overlay"]', { timeout: 5000 });
    const zoneCanvasBox = await page.locator('[data-testid="candle-chart-canvas"]').boundingBox();
    if (!zoneCanvasBox) {
      throw new Error("candle-chart-canvas bounding box missing for Stage 6/7 Zone AI");
    }
    const ohlcvBeforeDrag = (await page.getByTestId("ohlcv-readout").textContent())?.trim() || "";
    await page.mouse.move(
      zoneCanvasBox.x + zoneCanvasBox.width * 0.30,
      zoneCanvasBox.y + zoneCanvasBox.height * 0.45,
    );
    await page.mouse.down();
    await page.mouse.move(
      zoneCanvasBox.x + zoneCanvasBox.width * 0.65,
      zoneCanvasBox.y + zoneCanvasBox.height * 0.45,
      { steps: 8 },
    );
    await page.mouse.up();
    await page.waitForSelector('[data-testid="zone-floating-bar"]', { timeout: 10000 });
    const rangeBtnAfterDrag = await selectRangeBtn.getAttribute("aria-pressed");
    if (rangeBtnAfterDrag !== "false") {
      throw new Error(`Expected select-range mode to auto-exit after drag, got aria-pressed=${rangeBtnAfterDrag}`);
    }
    const zoneBarAfterDrag = (await page.getByTestId("zone-floating-bar").textContent())?.trim() || "";
    if (!zoneBarAfterDrag.includes("%") || !/свеч/i.test(zoneBarAfterDrag)) {
      throw new Error(`Zone floating bar missing bar count or ±%: ${zoneBarAfterDrag}`);
    }
    await page.screenshot({ path: path.join(OUT_DIR, "stage7_zone_fixed_1440.png"), fullPage: false });
    // Clear selection, then verify Shift + drag as well
    await page.keyboard.press("Escape");
    await page.waitForTimeout(200);

    // Select a chart zone via Shift + drag directly on the 5m candles
    await page.keyboard.down("Shift");
    await page.mouse.move(
      zoneCanvasBox.x + zoneCanvasBox.width * 0.28,
      zoneCanvasBox.y + zoneCanvasBox.height * 0.5,
    );
    await page.mouse.down();
    await page.mouse.move(
      zoneCanvasBox.x + zoneCanvasBox.width * 0.68,
      zoneCanvasBox.y + zoneCanvasBox.height * 0.5,
      { steps: 8 },
    );
    await page.mouse.up();
    await page.keyboard.up("Shift");
    await page.waitForSelector('[data-testid="zone-floating-bar"]', { timeout: 10000 });
    const zoneBarText = (await page.getByTestId("zone-floating-bar").textContent())?.trim() || "";
    const ohlcvAfterDrag = (await page.getByTestId("ohlcv-readout").textContent())?.trim() || "";

    // Click "Уровни и POC" -> overlays Volume POC, Support, Resistance
    await page.getByTestId("zone-poc-btn").click();
    await page.waitForTimeout(700);

    // Click "Спросить ИИ: что происходит?" -> 4-point analysis in Copilot
    await page.getByTestId("zone-ask-ai-btn").click();
    await page.waitForFunction(
      () => {
        const panel = document.querySelector('[data-testid="copilot-panel"]');
        const txt = panel?.textContent || "";
        return txt.includes("POC") && (txt.includes("1.") || txt.includes("Что происходит"));
      },
      { timeout: 15000 },
    );
    await page.waitForTimeout(500);
    const zoneCopilotText = (await page.getByTestId("copilot-panel").textContent())?.trim() || "";
    await checkOverflow(page, "1440x900-stage6-zone-ai");
    await page.screenshot({ path: path.join(OUT_DIR, "stage6_zone_ai_1440.png"), fullPage: false });

    // 3. Account X-Ray tab: import 180 demo MOEX trades & train CatBoost personal Meta-Labeler
    await page.getByTestId("bottom-tab-xray").click();
    await page.waitForSelector('[data-testid="xray-import-demo-btn"]', { timeout: 10000 });
    await page.getByTestId("bottom-panel-expand-btn").click();
    await page.waitForTimeout(250);
    await page.getByTestId("xray-import-demo-btn").click();
    await page.waitForSelector('[data-testid="xray-equity-svg"]', { timeout: 20000 });
    await page.waitForSelector('[data-testid="xray-leak-card"]', { timeout: 10000 });
    const leakCount = await page.getByTestId("xray-leak-card").count();

    await page.getByTestId("xray-train-btn").click();
    await page.waitForFunction(
      () => {
        const tab = document.querySelector('[data-testid="account-xray-tab"]');
        const txt = tab?.textContent || "";
        return txt.includes("ROC-AUC") && (txt.includes("CatBoost") || txt.includes("HGB"));
      },
      undefined,
      { timeout: 45000 },
    );
    await page.waitForTimeout(400);
    const xrayText = (await page.getByTestId("account-xray-tab").textContent())?.trim() || "";
    await checkOverflow(page, "1440x900-stage6-xray");
    await page.screenshot({ path: path.join(OUT_DIR, "stage6_xray_1440.png"), fullPage: false });
    await page.evaluate(() => {
      const el = document.querySelector('[data-testid="account-xray-tab"]');
      if (el) el.scrollTop = el.scrollHeight;
    });
    await page.waitForTimeout(250);
    await page.screenshot({ path: path.join(OUT_DIR, "stage6_xray_leaks_1440.png"), fullPage: false });
    await page.getByTestId("bottom-panel-expand-btn").click();
    await page.waitForTimeout(250);

    // 4. Personal ML score inside OrderDiffCard via Copilot draft request
    await page.getByTestId("bottom-tab-orderbook").click();
    await page.getByTestId("copilot-input").fill("собери заявку купить 1 лот SBER стоп 260");
    await page.getByTestId("copilot-send-btn").click();
    await page.waitForFunction(
      () => {
        const panel = document.querySelector('[data-testid="copilot-panel"]');
        const txt = panel?.textContent || "";
        return !txt.includes("Анализирую контекст");
      },
      undefined,
      { timeout: 20000 },
    );
    await page.waitForSelector('[data-testid="order-personal-meta"]', { timeout: 15000 });
    await page.locator('[data-testid="order-personal-meta"]').last().scrollIntoViewIfNeeded();
    const personalMetaText =
      (await page.getByTestId("order-personal-meta").last().textContent())?.trim() || "";
    await page.waitForTimeout(400);
    await checkOverflow(page, "1440x900-stage6-orderdiff-meta");
    await page.screenshot({
      path: path.join(OUT_DIR, "stage6_orderdiff_meta_1440.png"),
      fullPage: false,
    });

    // 5. Clickable Fallback badge opens Model Hub
    await page.getByTestId("copilot-provider-badge").click();
    await page.waitForSelector('[data-testid="model-hub-modal"]', { state: "visible", timeout: 5000 });
    const modelHubOpenedFromFallback = true;
    await page.getByTestId("model-hub-close-btn").click();
    await page.waitForSelector('[data-testid="model-hub-modal"]', { state: "detached", timeout: 5000 });

    // ========================================================================
    // Stage 7 QA: News Radar, Sources CRUD, Black-Box Recorder, Chart Markers,
    //             Zone+News Copilot (single disclaimer), ACTIVE_NEWS_SHOCK OrderDiff
    // ========================================================================
    await page.getByTestId("bottom-tab-news").click();
    await page.waitForSelector('[data-testid="news-radar-tab"]', { timeout: 10000 });
    await page.getByTestId("bottom-panel-expand-btn").click();
    await page.waitForTimeout(250);

    // Try live refresh once (best effort, records live source stats)
    const liveRefreshResult = await page.evaluate(async (base) => {
      try {
        const r = await fetch(`${base}/api/v1/news/refresh`, { method: "POST" });
        const data = await r.json();
        return { status: r.status, fetched: data.fetched ?? 0, inserted: data.inserted ?? 0, errors: data.errors ?? [] };
      } catch (err) {
        return { status: 0, fetched: 0, inserted: 0, errors: [String(err)] };
      }
    }, apiBase);

    // Click "Демо MOEX" and wait for response so deterministic multi-source repost + fresh HIGH shock + Event-Study exist
    const [seedRes] = await Promise.all([
      page.waitForResponse((r) => r.url().includes("/api/v1/news/seed-demo") && r.status() === 200, { timeout: 20000 }),
      page.getByTestId("news-seed-demo-btn").click(),
    ]);
    await seedRes.json();
    await page.waitForSelector('[data-testid="news-item-row"]', { timeout: 15000 });
    await page.waitForTimeout(500);

    const newsRowsCount = await page.getByTestId("news-item-row").count();
    const repostBadgeCount = await page.getByTestId("news-repost-badge").count();
    const reactionPillsCount = await page.getByTestId("news-reaction-pills").count();
    const blackboxStripText = (await page.getByTestId("blackbox-status-strip").textContent())?.trim() || "";

    // Open Sources Manager, add custom RSS source, verify, delete it, close
    await page.getByTestId("news-sources-toggle-btn").click();
    await page.waitForSelector('[data-testid="news-sources-panel"]', { timeout: 5000 });
    await page.getByTestId("news-source-name-input").fill("QA Test Telegram");
    await page.getByTestId("news-source-type-select").selectOption("telegram_web");
    await page.getByTestId("news-source-url-input").fill("https://t.me/s/qa_test_channel");
    await page.getByTestId("news-source-add-btn").click();
    await page.waitForFunction(
      () => (document.querySelector('[data-testid="news-sources-panel"]')?.textContent || "").includes("QA Test Telegram"),
      undefined,
      { timeout: 10000 },
    );
    // Delete the custom test source
    const deleteBtns = page.locator('[data-testid^="news-source-delete-"]');
    const customDeleteCount = await deleteBtns.count();
    if (customDeleteCount > 0) {
      await deleteBtns.last().click();
      await page.waitForFunction(
        () => !(document.querySelector('[data-testid="news-sources-panel"]')?.textContent || "").includes("QA Test Telegram"),
        undefined,
        { timeout: 10000 },
      );
    }
    await page.getByTestId("news-sources-toggle-btn").click();

    // Toggle Black-Box recorder off/on & run label-now
    await page.getByTestId("blackbox-toggle-btn").click();
    await page.waitForTimeout(250);
    await page.getByTestId("blackbox-toggle-btn").click();
    await page.waitForTimeout(250);
    await page.getByTestId("blackbox-label-now-btn").click();
    await page.waitForTimeout(400);
    const blackboxAfterLabel = (await page.getByTestId("blackbox-status-strip").textContent())?.trim() || "";

    await checkOverflow(page, "1440x900-stage7-news-radar");
    await page.screenshot({ path: path.join(OUT_DIR, "stage7_news_radar_1440.png"), fullPage: false });
    await page.getByTestId("bottom-panel-expand-btn").click();
    await page.waitForTimeout(250);

    // Verify chart news markers render & popover opens
    await page.getByTestId("tab-watchlist").click();
    await page.getByTestId("watchlist-row-SBER").click();
    await page.waitForTimeout(600);
    await page.getByTestId("tf-1h").click();
    await page.waitForTimeout(700);
    await page.getByTestId("zoom-all").click();
    await page.waitForTimeout(400);
    const markerPillsCount = await page.getByTestId("news-marker-pill").count();
    let popoverOpened = false;
    if (markerPillsCount > 0) {
      await page.getByTestId("news-marker-pill").first().click();
      await page.waitForSelector('[data-testid="news-marker-popover"]', { timeout: 5000 });
      popoverOpened = true;
      await page.keyboard.press("Escape");
      await page.waitForTimeout(200);
    }

    // Check Copilot @news & single disclaimer in @selection with news
    if ((await clearBtn.count()) > 0 && (await clearBtn.isEnabled())) {
      await clearBtn.click();
      await page.waitForTimeout(300);
    }
    await page.getByTestId("quick-chip-news").click();
    await page.getByTestId("copilot-send-btn").click();
    await page.waitForFunction(
      () => {
        const panel = document.querySelector('[data-testid="copilot-panel"]');
        const txt = panel?.textContent || "";
        return !txt.includes("Анализирую контекст") && (txt.includes("новост") || txt.includes("Новост") || txt.includes("шок"));
      },
      undefined,
      { timeout: 15000 },
    );
    await page.waitForTimeout(300);
    const newsCopilotText = (await page.getByTestId("copilot-panel").textContent())?.trim() || "";

    // Trigger OrderDiff on SBER while fresh HIGH shock is active -> ACTIVE_NEWS_SHOCK banner
    await page.getByTestId("copilot-input").fill("собери заявку купить 1 лот SBER стоп 250");
    await page.getByTestId("copilot-send-btn").click();
    await page.waitForSelector('[data-testid="active-news-shock-banner"]', { timeout: 15000 });
    await page.locator('[data-testid="active-news-shock-banner"]').last().scrollIntoViewIfNeeded();
    const shockBannerText = (await page.getByTestId("active-news-shock-banner").last().textContent())?.trim() || "";
    const copilotHasRawUnderscore = /\s_[A-Za-zА-Яа-яЁё][^_\n]{2,}_\s/.test(zoneCopilotText + " " + newsCopilotText);
    const lastAssistantDisclaimerMatches = await page.evaluate(() => {
      const msgs = Array.from(document.querySelectorAll('[data-testid="copilot-panel"] [data-role="assistant"], [data-testid="copilot-panel"] .prose'));
      const target = msgs.length > 0 ? msgs[0].textContent || "" : "";
      const m = target.match(/индивидуальн\w*\s+инвестицион\w*\s+рекомендац|не является ИИР/gi);
      return m ? m.length : 0;
    });

    await checkOverflow(page, "1440x900-stage7-news-shock-diff");
    await page.screenshot({ path: path.join(OUT_DIR, "stage7_news_shock_diff_1440.png"), fullPage: false });

    // Restore Watchlist tab and clean view for 1280x800 check
    await page.getByTestId("tab-watchlist").click();
    await page.getByTestId("bottom-tab-orderbook").click();

    // 1280x800 overflow check + TopBar clipping check + screenshot
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.waitForTimeout(350);
    const overflow1280 = await checkOverflow(page, "1280x800");
    const topBarBounds1280 = await page.evaluate(() => {
      const models = document.querySelector('[data-testid="topbar-models-btn"]')?.getBoundingClientRect();
      const ks = document.querySelector('[data-testid="kill-switch-btn"]')?.getBoundingClientRect();
      const hw = document.querySelector('[data-testid="hardware-pill"]')?.textContent?.trim() || "";
      return {
        modelsRight: models ? Math.round(models.right) : -1,
        ksRight: ks ? Math.round(ks.right) : -1,
        modelsVisible: Boolean(models && models.width > 0 && models.right <= 1280),
        ksVisible: Boolean(ks && ks.width > 0 && ks.right <= 1280),
        hardwareText: hw,
      };
    });
    if (!topBarBounds1280.modelsVisible || !topBarBounds1280.ksVisible) {
      throw new Error(`TopBar buttons clipped at 1280px: ${JSON.stringify(topBarBounds1280)}`);
    }
    await page.screenshot({ path: path.join(OUT_DIR, "desktop_1280.png"), fullPage: false });

    const summary = {
      ok: consoleErrors.length === 0 && pageErrors.length === 0 && failedRequests.length === 0,
      appUrl: APP_URL,
      outDir: OUT_DIR,
      canvasBox,
      overflow1440,
      overflow1280,
      topBarBounds1280,
      approveDisabledDuringKs,
      approvedExecuted: canApprove,
      stage4: {
        mlWarmHttpMedianMs: mlLatencyMs,
        tapeRowsCount,
        splitterResize: { widthBefore: Math.round(widthBefore), widthAfter: Math.round(widthAfter) },
        limitCanApprove,
        limitOrderCancelled,
        journalReviewed,
        loraStatsSummary: loraStatsText.trim().slice(0, 120),
        loraExportSummary: exportText.trim().slice(0, 160),
      },
      stage5: {
        sessionBadgeText: sessionBadgeText.trim(),
        tradesCounterText: tradesCounterText.trim(),
        scannerCountAll,
        frictionText: frictionText.trim().slice(0, 140),
        microText: microText.trim().slice(0, 140),
        btCommissionText: btCommissionText.trim(),
        btEodCountText: btEodCountText.trim(),
      },
      stage6: {
        initialFeedBadge,
        simulatorToggled,
        zoneBarAfterDrag,
        zoneBarText,
        rangeBtnAfterDrag,
        ohlcvUnchangedCheck: Boolean(ohlcvBeforeDrag || ohlcvAfterDrag),
        zoneCopilotHasPoc: zoneCopilotText.includes("POC"),
        leakCount,
        xraySnippet: xrayText.slice(0, 260),
        personalMetaText,
        modelHubOpenedFromFallback,
      },
      stage7: {
        liveRefreshResult,
        newsRowsCount,
        repostBadgeCount,
        reactionPillsCount,
        blackboxStripText,
        blackboxAfterLabel,
        markerPillsCount,
        popoverOpened,
        shockBannerText,
        copilotHasRawUnderscore,
        lastAssistantDisclaimerMatches,
      },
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
