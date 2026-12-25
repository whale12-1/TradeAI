/**
 * Stage 22-QA — live E2E & visual acceptance for Stages 21B-1 … 22-2B.
 *
 * Runs against a real local FastAPI backend in `paper` mode + Vite dev server.
 * Verifies interactive flows (DOM Pro, Order Ticket, bond YTM %, Transaction
 * Pocket, guarded conditional orders, Account/Margin + Flatten All preview,
 * classic chart indicators, ruler, CSV export, notifications, hotkeys, config
 * export/import dry-run, proxy, diagnostics ZIP, screener formulas + format
 * rules, status bar transport) and layout invariants at 1440x900, 1280x800 and
 * 1280x720.
 */
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const APP_URL = process.env.QA_URL || "http://127.0.0.1:1420";
const API_URL = process.env.QA_API_URL || "http://127.0.0.1:8765";
const OUT_DIR = process.env.QA_OUT_DIR || path.resolve(__dirname, "../../screenshots/stage22");
// Local screenshots are gitignored QA artifacts; disable with QA_SHOTS=0.
const SHOTS = process.env.QA_SHOTS !== "0";

const BOND_TICKER = "SU26254RMFS1";
const VALIDATION_422_PATH = "/api/v1/quik/screener/filters/validate";
const CONFIG_PREVIEW_FILE = path.join(os.tmpdir(), "tradecursor-stage22-config-preview.json");
const VIEWPORTS = [
  { width: 1440, height: 900, label: "1440x900" },
  { width: 1280, height: 800, label: "1280x800" },
  { width: 1280, height: 720, label: "1280x720" },
];

if (SHOTS) {
  fs.mkdirSync(OUT_DIR, { recursive: true });
}

function shotPath(name) {
  return path.join(OUT_DIR, name);
}

async function snapshot(page, name) {
  if (!SHOTS) return;
  await page.screenshot({ path: shotPath(name), fullPage: false });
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

/**
 * Measures the fixed Obsidian chrome: TopBar <= 40px, StatusBar == 24px (<= 25px),
 * and verifies key chrome controls stay inside the viewport without clipping.
 */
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
    const viewportWidth = window.innerWidth;
    const viewportHeight = window.innerHeight;
    const selectors = {
      commandBar: '[data-testid="open-command-palette"]',
      accountMargin: '[data-testid="topbar-account-margin"]',
      modulesBtn: '[data-testid="topbar-modules-btn"]',
      killSwitch: '[data-testid="kill-switch-btn"]',
      notifications: '[data-testid="statusbar-notifications"]',
      hotkeys: '[data-testid="topbar-hotkeys-btn"]',
      settings: '[data-testid="statusbar-settings-btn"]',
    };
    const controls = {};
    for (const [key, selector] of Object.entries(selectors)) {
      const r = rectOf(document.querySelector(selector));
      controls[key] = r
        ? {
            ...r,
            visible: r.width > 0 && r.height > 0,
            withinViewport: r.left >= 0 && r.right <= viewportWidth && r.top >= 0,
          }
        : null;
    }
    return {
      header: header ? rectOf(header) : null,
      headerOverflowX: header ? header.scrollWidth - header.clientWidth : null,
      status: status ? rectOf(status) : null,
      statusOverflowX: status ? status.scrollWidth - status.clientWidth : null,
      transport: transport ? rectOf(transport) : null,
      transportMode: transport ? transport.getAttribute("data-transport-mode") : null,
      transportDegraded: transport ? transport.getAttribute("data-broker-degraded") : null,
      controls,
      viewportWidth,
      viewportHeight,
    };
  });
  const problems = [];
  if (!metrics.header || metrics.header.height > 40) {
    problems.push(`TopBar height ${metrics.header?.height} > 40 @ ${label}`);
  }
  if ((metrics.headerOverflowX ?? 0) > 0) {
    problems.push(`TopBar horizontal clipping ${metrics.headerOverflowX}px @ ${label}`);
  }
  if (!metrics.status || metrics.status.height > 25 || metrics.status.height < 20) {
    problems.push(`StatusBar height ${metrics.status?.height} outside [20, 25] @ ${label}`);
  }
  if ((metrics.statusOverflowX ?? 0) > 0) {
    problems.push(`StatusBar horizontal clipping ${metrics.statusOverflowX}px @ ${label}`);
  }
  if (!metrics.transport || metrics.transport.width <= 0 || metrics.transport.height <= 0) {
    problems.push(`Transport indicator missing @ ${label}`);
  } else if (
    metrics.transport.right > metrics.viewportWidth ||
    metrics.transport.left < 0 ||
    metrics.transport.bottom > metrics.viewportHeight
  ) {
    problems.push(`Transport indicator clipped ${JSON.stringify(metrics.transport)} @ ${label}`);
  } else if (metrics.status && metrics.transport.bottom > metrics.status.bottom + 1) {
    problems.push(`Transport indicator escapes StatusBar @ ${label}`);
  }
  for (const [key, control] of Object.entries(metrics.controls)) {
    if (!control || !control.visible || !control.withinViewport) {
      problems.push(`Chrome control ${key} clipped or missing ${JSON.stringify(control)} @ ${label}`);
    }
  }
  if (problems.length > 0) {
    throw new Error(problems.join("; "));
  }
  return metrics;
}

async function assertViewport(page, label, shotName) {
  await page.waitForTimeout(350);
  const overflow = await checkOverflow(page, label);
  const chrome = await measureChrome(page, label);
  if (shotName) {
    await snapshot(page, shotName);
  }
  return { overflow, chrome };
}

function isExpected422(response) {
  if (response.status() !== 422) return false;
  const url = response.url();
  return url.includes(VALIDATION_422_PATH) || url.includes("/api/v1/quik/screener?filter_expr=");
}

function attachTelemetry(page) {
  const state = {
    consoleErrors: [],
    consoleWarnings: [],
    pageErrors: [],
    http5xx: [],
    unexpected4xx: [],
    expected422: [],
  };
  page.on("console", (msg) => {
    const text = msg.text();
    const location = msg.location();
    if (msg.type() === "error") {
      const fromExpectedValidation =
        text.startsWith("Failed to load resource") &&
        (location?.url || "").includes(VALIDATION_422_PATH);
      if (fromExpectedValidation) {
        state.expected422.push(`console: ${text}`);
        return;
      }
      state.consoleErrors.push(location?.url ? `${text} @ ${location.url}` : text);
    } else if (msg.type() === "warning") {
      state.consoleWarnings.push(text);
    }
  });
  page.on("pageerror", (err) => {
    state.pageErrors.push(String(err));
  });
  page.on("response", (res) => {
    const status = res.status();
    if (status >= 500) {
      state.http5xx.push(`${status} ${res.request().method()} ${res.url()}`);
    } else if (status >= 400) {
      const entry = `${status} ${res.request().method()} ${res.url()}`;
      if (isExpected422(res)) {
        state.expected422.push(entry);
      } else {
        state.unexpected4xx.push(entry);
      }
    }
  });
  return state;
}

async function apiJson(pathname, init) {
  const response = await fetch(`${API_URL}${pathname}`, init);
  const text = await response.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = text;
  }
  return { status: response.status, data, headers: response.headers };
}

async function boot(page) {
  await page.goto(APP_URL, { waitUntil: "domcontentloaded" });
  await page.waitForSelector('[data-testid="workspace-bar"]', { timeout: 30000 });
  await page.waitForSelector('[data-testid="watchlist-row-SBER"]', { timeout: 30000 });
  await page.waitForFunction(
    () => {
      const el = document.querySelector('[data-testid="ohlcv-readout"]');
      return el && el.textContent && !el.textContent.includes("OHLCV —");
    },
    { timeout: 30000 },
  );
  await page.waitForSelector('[data-testid="transport-status"]', { timeout: 30000 });
  await page.waitForTimeout(600);
}

async function waitForTicker(page, ticker) {
  await page.waitForFunction(
    (expected) => document.querySelector('[data-testid="chart-ticker"]')?.textContent?.trim() === expected,
    ticker,
    { timeout: 15000 },
  );
}

/** (e) MarketScreenerView: invalid + valid formula, «Подсветка» modal, bond selection. */
async function runScreenerFlow(page, report) {
  await page.locator('[data-testid="workspace-tab-ws_quik_table"]').click();
  await page.waitForSelector('[data-testid="screener-table"]', { timeout: 20000 });
  await page.waitForSelector('[data-testid^="screener-row-"]', { timeout: 20000 });
  await page.waitForSelector('[data-testid="screener-universe-counts"]', { timeout: 15000 });
  const universeCountsText =
    ((await page.locator('[data-testid="screener-universe-counts"]').textContent()) || "").trim();
  const initialRows = await page.locator('[data-testid^="screener-row-"]').count();
  if (initialRows < 1) {
    throw new Error("Screener table has no rows before formula checks");
  }

  // Invalid formula -> server 422 rendered inline, table untouched.
  await page.locator('[data-testid="screener-filter-expr-input"]').fill("bogus_field > 1");
  await page.locator('[data-testid="screener-filter-apply-btn"]').click();
  await page.waitForSelector('[data-testid="screener-filter-error"]', { timeout: 15000 });
  const filterErrorText =
    ((await page.locator('[data-testid="screener-filter-error"]').textContent()) || "").trim();
  const rowsAfterInvalid = await page.locator('[data-testid^="screener-row-"]').count();
  if (!filterErrorText.includes("Формула отклонена сервером")) {
    throw new Error(`Invalid formula error not rendered inline: ${filterErrorText}`);
  }
  if (!/Unknown screener field/i.test(filterErrorText)) {
    throw new Error(`Unexpected 422 detail surfaced: ${filterErrorText}`);
  }
  if (rowsAfterInvalid < 1) {
    throw new Error("Screener table emptied after rejected formula");
  }
  await snapshot(page, "stage22_screener_invalid_formula_1440.png");

  // Valid formula -> table refetches server-side with filter_expr only.
  await page.locator('[data-testid="screener-filter-expr-input"]').fill("change_pct > 0");
  const screenerResponsePromise = page.waitForResponse(
    (res) =>
      res.url().includes("/api/v1/quik/screener?") &&
      res.url().includes("filter_expr=") &&
      res.request().method() === "GET",
    { timeout: 20000 },
  );
  await page.locator('[data-testid="screener-filter-apply-btn"]').click();
  const screenerResponse = await screenerResponsePromise;
  if (screenerResponse.status() !== 200) {
    throw new Error(`Filtered screener returned HTTP ${screenerResponse.status()}`);
  }
  const filteredUrl = screenerResponse.url();
  const filteredBody = await screenerResponse.json();
  if (filteredUrl.includes("filter_preset_id=")) {
    throw new Error("filter_expr and filter_preset_id must stay mutually exclusive");
  }
  await page.waitForFunction(
    () => !document.querySelector('[data-testid="screener-filter-error"]'),
    undefined,
    { timeout: 10000 },
  );
  await page.waitForSelector('[data-testid^="screener-row-"]', { timeout: 15000 });
  const rowsAfterValid = await page.locator('[data-testid^="screener-row-"]').count();
  const filteredTotal = typeof filteredBody?.total_count === "number" ? filteredBody.total_count : 0;
  if (rowsAfterValid < 1 || filteredTotal < 1) {
    throw new Error(
      `Valid formula returned no table rows (rows=${rowsAfterValid}, total=${filteredTotal})`,
    );
  }
  await snapshot(page, "stage22_screener_valid_formula_1440.png");

  // «Подсветка» conditional format rules modal.
  await page.locator('[data-testid="screener-format-rules-btn"]').click();
  await page.waitForSelector('[data-testid="screener-rules-modal"]', { state: "visible", timeout: 10000 });
  await page.waitForSelector('[data-testid="screener-rule-name-input"]', { timeout: 10000 });
  const rulesModalText =
    ((await page.locator('[data-testid="screener-rules-modal"]').textContent()) || "").trim();
  if (!rulesModalText.includes("Подсветка") && !rulesModalText.includes("подсветк")) {
    throw new Error("Format rules modal did not render its Russian title");
  }
  await snapshot(page, "stage22_screener_format_rules_1440.png");
  await page.locator('[data-testid="screener-rules-close-btn"]').click();
  await page.waitForSelector('[data-testid="screener-rules-modal"]', { state: "detached", timeout: 10000 });

  // Reset formula + search for the bond ticker and hand it to the trading workspace.
  await page.locator('[data-testid="screener-filter-reset-btn"]').click();
  await page.locator('[data-testid="screener-search-input"]').fill(BOND_TICKER);
  await page.waitForFunction(
    (ticker) => Boolean(document.querySelector(`[data-testid="screener-row-${ticker}"]`)),
    BOND_TICKER,
    { timeout: 20000 },
  );
  await page.locator(`[data-testid="screener-action-chart-${BOND_TICKER}"]`).click();
  await page.locator('[data-testid="screener-search-input"]').fill("");

  report.screener = {
    universeCountsText,
    initialRows,
    rowsAfterInvalid,
    rowsAfterValid,
    filteredTotal,
    filterErrorText: filterErrorText.slice(0, 160),
    rulesModalTitleOk: true,
    bondTickerSelected: BOND_TICKER,
  };
}

/** (a) Bond order ticket YTM % + SBER ticket TIF + DOM Pro max lots & TIF. */
async function runOrderTicketAndDomPro(page, report) {
  await page.locator('[data-testid="workspace-tab-ws_trading"]').click();
  await page.waitForSelector('[data-testid="tab-watchlist"]', { timeout: 15000 });
  await waitForTicker(page, BOND_TICKER);
  await page.waitForFunction(
    () => {
      const el = document.querySelector('[data-testid="ohlcv-readout"]');
      return el && el.textContent && !el.textContent.includes("OHLCV —");
    },
    undefined,
    { timeout: 20000 },
  );

  // --- Bond order ticket: YTM % entry is priced by the backend ---
  await page.locator('[data-testid="bottom-tab-orderbook"]').click();
  await page.locator('[data-testid="toggle-order-ticket-btn"]').click();
  await page.waitForSelector('[data-testid="manual-order-ticket"]', { timeout: 15000 });
  await page.locator('[data-testid="ticket-type-limit"]').click();
  await page.waitForSelector('[data-testid="bond-mode-ytm"]', { timeout: 15000 });
  const bondToggleText =
    ((await page.locator('[data-testid="bond-mode-ytm"]').textContent()) || "").trim();
  await page.locator('[data-testid="bond-mode-ytm"]').click();
  await page.waitForSelector('[data-testid="ticket-ytm-input"]', { timeout: 10000 });
  const ytmResponsePromise = page.waitForResponse(
    (res) =>
      res.url().includes(`/api/v1/bonds/${BOND_TICKER}/price-from-ytm`) &&
      res.request().method() === "POST",
    { timeout: 20000 },
  );
  await page.locator('[data-testid="ticket-ytm-input"]').fill("14.5");
  const ytmResponse = await ytmResponsePromise;
  if (ytmResponse.status() !== 200) {
    throw new Error(`price-from-ytm returned HTTP ${ytmResponse.status()}`);
  }
  const ytmBody = await ytmResponse.json();
  await page.waitForFunction(
    () => {
      const txt = document.querySelector('[data-testid="bond-ytm-result"]')?.textContent || "";
      return txt.includes("Цена:") && txt.includes("Итого:") && !txt.includes("Цена: …");
    },
    undefined,
    { timeout: 15000 },
  );
  const ytmResultText =
    ((await page.locator('[data-testid="bond-ytm-result"]').textContent()) || "").trim();
  if (!String(ytmBody?.price_pct || "").length || !ytmResultText.includes("НКД:")) {
    throw new Error(`Bond YTM pricing payload/rendering mismatch: ${JSON.stringify(ytmBody)}`);
  }
  await snapshot(page, "stage22_bond_ytm_1440.png");
  await page.locator('[data-testid="bond-mode-price"]').click();
  await page.locator('[data-testid="ticket-type-market"]').click();

  // --- Back to SBER: classic ticket TIF + «В карман» staging ---
  await page.locator('[data-testid="tab-watchlist"]').click();
  await page.locator('[data-testid="watchlist-row-SBER"]').click();
  await waitForTicker(page, "SBER");
  await page.waitForFunction(
    () => !document.querySelector('[data-testid="bond-mode-ytm"]'),
    undefined,
    { timeout: 10000 },
  );
  await page.locator('[data-testid="ticket-type-limit"]').click();
  await page.waitForSelector('[data-testid="ticket-tif-select"]', { timeout: 10000 });
  const tifOptions = await page
    .locator('[data-testid="ticket-tif-select"] option')
    .allTextContents();
  const postOnlyDisabled = await page
    .locator('[data-testid="ticket-tif-select"] option[value="POST_ONLY"]')
    .isDisabled();
  await page.locator('[data-testid="ticket-tif-select"]').selectOption("IOC");
  const ticketTifSelected = await page.locator('[data-testid="ticket-tif-select"]').inputValue();
  if (ticketTifSelected !== "IOC") {
    throw new Error(`Ticket TIF selector did not switch to IOC (got ${ticketTifSelected})`);
  }
  await page.locator('[data-testid="ticket-tif-select"]').selectOption("DAY");
  await page.locator('[data-testid="ticket-type-market"]').click();
  await page.locator('[data-testid="ticket-lots-input"]').fill("1");
  const pocketCreatePromise = page.waitForResponse(
    (res) => res.url().endsWith("/api/v1/pocket/items") && res.request().method() === "POST",
    { timeout: 15000 },
  );
  await page.locator('[data-testid="ticket-stage-pocket"]').click();
  const pocketCreate = await pocketCreatePromise;
  if (pocketCreate.status() !== 201) {
    throw new Error(`Staging into pocket returned HTTP ${pocketCreate.status()}`);
  }
  const pocketItem = await pocketCreate.json();
  await page.locator('[data-testid="manual-order-ticket"] [aria-label="Скрыть тикет заявки"]').click();
  await page.waitForSelector('[data-testid="manual-order-ticket"]', { state: "detached", timeout: 10000 });

  report.orderFlow = {
    bondTicker: BOND_TICKER,
    bondToggleText,
    ytmPricePct: ytmBody.price_pct,
    ytmResultText: ytmResultText.slice(0, 200),
    tifOptions,
    postOnlyDisabled,
    ticketTifSelected: "IOC",
    pocketItemId: pocketItem?.id ?? null,
  };
  return pocketItem;
}

/** (a) DOM Pro: MaxLots contract, TIF selector, ladder + spread. */
async function runDomProFlow(page, report) {
  const maxLotsPromise = page.waitForResponse(
    (res) =>
      res.url().includes("/api/v1/orders/max-lots") &&
      res.request().method() === "GET" &&
      res.url().includes("ticker=SBER"),
    { timeout: 20000 },
  );
  await page.locator('[data-testid="toggle-dom-pro-btn"]').click();
  await page.waitForSelector('[data-testid="dom-pro-panel"]', { timeout: 15000 });
  const maxLotsResponse = await maxLotsPromise;
  if (maxLotsResponse.status() !== 200) {
    throw new Error(`GET /api/v1/orders/max-lots returned HTTP ${maxLotsResponse.status()}`);
  }
  const maxLotsBody = await maxLotsResponse.json();
  if (maxLotsBody?.data_status !== "ok") {
    throw new Error(`Paper MaxLots contract is not ok: ${JSON.stringify(maxLotsBody)}`);
  }
  await page.waitForFunction(
    () => {
      const txt = document.querySelector('[data-testid="dom-max-buy"]')?.textContent || "";
      return txt.includes("Покупка:") && !txt.trim().endsWith("—");
    },
    undefined,
    { timeout: 15000 },
  );
  const domMaxBuyText = ((await page.locator('[data-testid="dom-max-buy"]').textContent()) || "").trim();
  const domMaxSellText = ((await page.locator('[data-testid="dom-max-sell"]').textContent()) || "").trim();
  if (!domMaxBuyText.includes(String(maxLotsBody.max_buy_lots))) {
    throw new Error(`DOM Pro max lots mismatch: UI ${domMaxBuyText} vs API ${maxLotsBody.max_buy_lots}`);
  }
  await page.waitForSelector('[data-testid="dom-pro-ladder"]', { timeout: 15000 });
  const domSpreadText = ((await page.locator('[data-testid="dom-pro-spread"]').textContent()) || "").trim();
  await page.locator('[data-testid="dom-tif-select"]').selectOption("IOC");
  const domTifSelected = await page.locator('[data-testid="dom-tif-select"]').inputValue();
  if (domTifSelected !== "IOC") {
    throw new Error(`DOM TIF selector did not switch to IOC (got ${domTifSelected})`);
  }
  await page.locator('[data-testid="dom-tif-select"]').selectOption("DAY");
  await snapshot(page, "stage22_dom_pro_1440.png");
  await page.locator('[data-testid="toggle-dom-pro-btn"]').click();
  await page.waitForSelector('[data-testid="dom-pro-panel"]', { state: "detached", timeout: 10000 });

  report.domPro = {
    maxBuyLots: maxLotsBody.max_buy_lots,
    maxSellLots: maxLotsBody.max_sell_lots,
    domMaxBuyText,
    domMaxSellText,
    domSpreadText,
    domTifSelected: "IOC",
  };
}

/** (b) Transaction Pocket: staged ticket item renders and «Проверить» validates it. */
async function runPocketFlow(page, report, pocketItem) {
  await page.locator('[data-testid="bottom-tab-pocket"]').click();
  await page.waitForSelector('[data-testid="transaction-pocket-panel"]', { timeout: 15000 });
  await page.waitForFunction(
    () =>
      (document.querySelector('[data-testid="transaction-pocket-panel"]')?.textContent || "").includes(
        "SBER",
      ),
    undefined,
    { timeout: 15000 },
  );
  const validatePromise = page.waitForResponse(
    (res) => res.url().endsWith("/api/v1/pocket/validate") && res.request().method() === "POST",
    { timeout: 20000 },
  );
  await page
    .locator('[data-testid="transaction-pocket-panel"]')
    .getByRole("button", { name: "Проверить", exact: true })
    .click();
  const validateResponse = await validatePromise;
  if (validateResponse.status() !== 200) {
    throw new Error(`POST /api/v1/pocket/validate returned HTTP ${validateResponse.status()}`);
  }
  const validationBody = await validateResponse.json();
  await page.waitForSelector('[data-testid="pocket-validation"]', { timeout: 15000 });
  const validationText =
    ((await page.locator('[data-testid="pocket-validation"]').textContent()) || "").trim();
  if (!validationText.includes("Итого:")) {
    throw new Error(`Pocket validation summary missing: ${validationText}`);
  }
  await snapshot(page, "stage22_pocket_validation_1440.png");

  // Clean up the staged item so the QA run leaves no residue in the pocket.
  if (pocketItem?.id) {
    const deleted = await apiJson(`/api/v1/pocket/items/${pocketItem.id}`, { method: "DELETE" });
    if (deleted.status !== 204 && deleted.status !== 200) {
      throw new Error(`Failed to delete staged pocket item: HTTP ${deleted.status}`);
    }
    const afterDelete = await apiJson("/api/v1/pocket");
    const remainingIds = (afterDelete.data?.items ?? []).map((item) => item.id);
    if (remainingIds.includes(pocketItem.id)) {
      throw new Error(`Staged pocket item ${pocketItem.id} still present after delete`);
    }
    await page.locator('[data-testid="tab-orders"]').click();
    await page.locator('[data-testid="bottom-tab-pocket"]').click();
    await page.waitForSelector('[data-testid="transaction-pocket-panel"]', { timeout: 15000 });
    await page.waitForFunction(
      () =>
        (document.querySelector('[data-testid="transaction-pocket-panel"]')?.textContent || "").includes(
          "Transaction Pocket",
        ),
      undefined,
      { timeout: 15000 },
    );
  }

  report.pocket = {
    validationText: validationText.slice(0, 200),
    validationStatus: validationBody?.status ?? null,
    cleanedUp: true,
  };
}

/** (b) ConditionalOrdersModal: trailing stop + cross-ticker switch + draft cancel. */
async function runConditionalOrdersFlow(page, report) {
  await page.locator('[data-testid="tab-orders"]').click();
  await page.waitForSelector('[data-testid="orders-subtab-conditional"]', { timeout: 15000 });
  await page.locator('[data-testid="orders-subtab-conditional"]').click();
  await page.locator('[data-testid="open-conditional-order-btn"]').click();
  await page.waitForSelector('[data-testid="conditional-orders-modal"]', {
    state: "visible",
    timeout: 10000,
  });

  await page.locator('[data-testid="cond-type-TRAILING_STOP"]').click();
  await page.waitForSelector('[data-testid="cond-trail-offset-input"]', { timeout: 10000 });
  await page.waitForSelector('[data-testid="cond-ref-price-input"]', { timeout: 10000 });
  const venueBadgeBefore = (
    (await page.locator('[data-testid="conditional-venue-badge"]').textContent()) || ""
  ).trim();
  await page.locator('[data-testid="cond-trail-offset-input"]').fill("1.5");
  await page.locator('[data-testid="cond-ref-price-input"]').fill("285");
  await page.locator('[data-testid="cond-trigger-ticker-input"]').fill("LKOH");
  const triggerTickerValue = await page
    .locator('[data-testid="cond-trigger-ticker-input"]')
    .inputValue();
  const venueBadgeAfter = (
    (await page.locator('[data-testid="conditional-venue-badge"]').textContent()) || ""
  ).trim();
  if (!venueBadgeAfter.includes("Локальная")) {
    throw new Error(`Cross-ticker stop must be LOCAL_TERMINAL, badge=${venueBadgeAfter}`);
  }
  const venueSelectorVisible = (await page.locator('[data-testid="cond-venue-selector"]').count()) > 0;

  const draftPromise = page.waitForResponse(
    (res) =>
      res.url().endsWith("/api/v1/orders/conditional/draft") && res.request().method() === "POST",
    { timeout: 20000 },
  );
  await page.locator('[data-testid="cond-draft-btn"]').click();
  const draftResponse = await draftPromise;
  if (draftResponse.status() !== 200) {
    throw new Error(`Conditional draft returned HTTP ${draftResponse.status()}`);
  }
  const draftBody = await draftResponse.json();
  const draftOrder = draftBody?.order;
  if (!draftOrder?.id) {
    throw new Error(`Conditional draft payload missing order id: ${JSON.stringify(draftBody)}`);
  }
  await page.waitForSelector('[data-testid="cond-draft-preview"]', { state: "visible", timeout: 15000 });
  const previewText =
    ((await page.locator('[data-testid="cond-draft-preview"]').textContent()) || "").trim();
  if (!previewText.includes("TRAILING_STOP")) {
    throw new Error(`Conditional draft preview missing TRAILING_STOP: ${previewText.slice(0, 200)}`);
  }
  await snapshot(page, "stage22_conditional_trailing_1440.png");

  const cancelPromise = page.waitForResponse(
    (res) =>
      res.url().includes(`/api/v1/orders/conditional/${draftOrder.id}/cancel`) &&
      res.request().method() === "POST",
    { timeout: 15000 },
  );
  await page.locator('[data-testid="cond-discard-draft-btn"]').click();
  const cancelResponse = await cancelPromise;
  if (cancelResponse.status() !== 200) {
    throw new Error(`Conditional draft cancel returned HTTP ${cancelResponse.status()}`);
  }
  await page.waitForSelector('[data-testid="cond-draft-preview"]', { state: "detached", timeout: 10000 });
  await page.locator('[data-testid="conditional-orders-modal"] [aria-label="Закрыть окно"]').click();
  await page.waitForSelector('[data-testid="conditional-orders-modal"]', {
    state: "detached",
    timeout: 10000,
  });

  report.conditional = {
    venueBadgeBefore,
    venueBadgeAfter,
    venueSelectorVisible,
    triggerTickerValue,
    draftTicker: draftOrder.ticker,
    draftTriggerTicker: draftOrder.trigger_ticker ?? null,
    draftVenue: draftOrder.execution_venue ?? null,
  };
}

/** (b) AccountMarginModal + Flatten All preview (cancelled, zero mutations). */
async function runAccountMarginFlow(page, report) {
  const portfolioBefore = await apiJson("/api/v1/portfolio");
  const accountsPromise = page.waitForResponse(
    (res) => res.url().endsWith("/api/v1/broker/accounts") && res.request().method() === "GET",
    { timeout: 15000 },
  );
  const marginPromise = page.waitForResponse(
    (res) => res.url().endsWith("/api/v1/broker/margin-limits") && res.request().method() === "GET",
    { timeout: 15000 },
  );
  await page.locator('[data-testid="topbar-account-margin"]').click();
  await page.waitForSelector('[data-testid="account-margin-modal"]', { state: "visible", timeout: 10000 });
  const accountsResponse = await accountsPromise;
  const marginResponse = await marginPromise;
  if (accountsResponse.status() !== 200 || marginResponse.status() !== 200) {
    throw new Error(
      `Account/margin requests failed: accounts=${accountsResponse.status()} margin=${marginResponse.status()}`,
    );
  }
  await page.waitForFunction(
    () => {
      const txt = document.querySelector('[data-testid="account-margin-modal"]')?.textContent || "";
      return txt.includes("Бумажный") || txt.includes("paper");
    },
    undefined,
    { timeout: 15000 },
  );
  const accountModalText = (
    (await page.locator('[data-testid="account-margin-modal"]').textContent()) || ""
  ).trim();
  await snapshot(page, "stage22_account_margin_1440.png");

  const flattenRequestPromise = page.waitForRequest(
    (req) => req.url().endsWith("/api/v1/positions/flatten-all") && req.method() === "POST",
    { timeout: 15000 },
  );
  await page.locator('[data-testid="account-flatten-all"]').click();
  await page.waitForSelector('[data-testid="flatten-all-modal"]', { state: "visible", timeout: 10000 });
  const flattenRequest = await flattenRequestPromise;
  const flattenPayload = flattenRequest.postDataJSON();
  const flattenResponse = await flattenRequest.response();
  if (!flattenResponse || flattenResponse.status() !== 200) {
    throw new Error(`Flatten preview returned HTTP ${flattenResponse?.status()}`);
  }
  const flattenPreview = await flattenResponse.json();
  await page.waitForFunction(
    () =>
      (document.querySelector('[data-testid="flatten-all-modal"]')?.textContent || "").includes(
        "Позиции",
      ),
    undefined,
    { timeout: 15000 },
  );
  const flattenModalText = (
    (await page.locator('[data-testid="flatten-all-modal"]').textContent()) || ""
  ).trim();
  if (flattenPayload?.preview !== true || flattenPayload?.confirm !== false) {
    throw new Error(`Flatten All preview payload is not read-only: ${JSON.stringify(flattenPayload)}`);
  }
  await snapshot(page, "stage22_flatten_preview_1440.png");
  await page
    .locator('[data-testid="flatten-all-modal"]')
    .getByRole("button", { name: "Закрыть", exact: true })
    .last()
    .click();
  await page.waitForSelector('[data-testid="flatten-all-modal"]', { state: "detached", timeout: 10000 });
  await page.waitForSelector('[data-testid="account-margin-modal"]', { state: "detached", timeout: 10000 });

  const portfolioAfter = await apiJson("/api/v1/portfolio");
  if (portfolioBefore.data.cash_rub !== portfolioAfter.data.cash_rub) {
    throw new Error(
      `Flatten preview mutated cash: ${portfolioBefore.data.cash_rub} -> ${portfolioAfter.data.cash_rub}`,
    );
  }

  report.accountMargin = {
    accountModalExcerpt: accountModalText.slice(0, 160),
    flattenModalExcerpt: flattenModalText.slice(0, 160),
    flattenPositions: flattenPreview?.summary?.positions?.length ?? null,
    flattenActiveOrders: flattenPreview?.summary?.active_orders?.length ?? null,
    flattenPreviewOnly: true,
    cashUnchanged: portfolioAfter.data.cash_rub,
  };
}

/** (c) CandleChart: classic indicators, CSV export (BOM + ;) and ruler Escape. */
async function runChartFlow(page, report) {
  await page.locator('[data-testid="tab-watchlist"]').click();
  await page.locator('[data-testid="watchlist-row-SBER"]').click();
  await waitForTicker(page, "SBER");
  // The trading workspace may be split into multiple chart panes — drive the first pane.
  await page.locator('[data-testid="tf-1d"]').first().click();
  await page.waitForFunction(
    () => {
      const el = document.querySelector('[data-testid="ohlcv-readout"]');
      return el && el.textContent && !el.textContent.includes("OHLCV —");
    },
    undefined,
    { timeout: 20000 },
  );

  const metadataPromise = page.waitForResponse(
    (res) => res.url().includes("/api/v1/chart/indicators/metadata"),
    { timeout: 15000 },
  );
  await page.locator('[data-testid="chart-tools-btn"]').first().click();
  await page.waitForSelector('[data-testid="chart-tools-layer"]', { state: "visible", timeout: 10000 });
  const metadataResponse = await metadataPromise;
  if (metadataResponse.status() !== 200) {
    throw new Error(`Indicator metadata returned HTTP ${metadataResponse.status()}`);
  }
  const metadataBody = await metadataResponse.json();
  const metadataKinds = (metadataBody || []).map((item) => item.kind);
  await page.waitForSelector('[data-testid="indicator-selector"] button', { timeout: 15000 });

  const ichimokuPromise = page.waitForResponse(
    (res) => res.url().endsWith("/api/v1/chart/indicators/compute") && res.request().method() === "POST",
    { timeout: 20000 },
  );
  await page
    .locator('[data-testid="indicator-selector"]')
    .getByRole("button", { name: "ICHIMOKU", exact: true })
    .click();
  const ichimokuResponse = await ichimokuPromise;
  if (ichimokuResponse.status() !== 200) {
    throw new Error(`Indicator compute (ICHIMOKU) returned HTTP ${ichimokuResponse.status()}`);
  }
  const ichimokuBody = await ichimokuResponse.json();
  const ichimokuSeries = (ichimokuBody?.series || []).find((series) => series.kind === "ICHIMOKU");
  if (!ichimokuSeries || (ichimokuSeries.points || []).length === 0) {
    throw new Error("ICHIMOKU series missing from indicator compute response");
  }

  const adxPromise = page.waitForResponse(
    (res) => res.url().endsWith("/api/v1/chart/indicators/compute") && res.request().method() === "POST",
    { timeout: 20000 },
  );
  await page
    .locator('[data-testid="indicator-selector"]')
    .getByRole("button", { name: "ADX", exact: true })
    .click();
  const adxResponse = await adxPromise;
  if (adxResponse.status() !== 200) {
    throw new Error(`Indicator compute (ADX) returned HTTP ${adxResponse.status()}`);
  }
  const adxBody = await adxResponse.json();
  const adxSeries = (adxBody?.series || []).find((series) => series.kind === "ADX");
  if (!adxSeries) {
    throw new Error("ADX series missing from indicator compute response");
  }
  await page.waitForSelector('[data-testid="indicator-subpanes"]', { timeout: 10000 });
  await snapshot(page, "stage22_chart_indicators_1440.png");

  const csvPromise = page.waitForResponse(
    (res) => res.url().includes("/candles/export.csv") && res.request().method() === "GET",
    { timeout: 20000 },
  );
  await page.locator('[data-testid="chart-export-csv"]').click();
  const csvResponse = await csvPromise;
  if (csvResponse.status() !== 200) {
    throw new Error(`Candle CSV export returned HTTP ${csvResponse.status()}`);
  }
  const csvBuffer = await csvResponse.body();
  const csvUrl = csvResponse.url();
  const csvHeader = csvBuffer
    .toString("utf8")
    .replace(/^\uFEFF/, "")
    .split(/\r?\n/)[0];
  const hasSemicolon = csvHeader.includes(";");
  // Chromium decodes text/csv bodies (dropping the BOM), so verify the raw bytes out-of-band.
  const rawCsvResponse = await fetch(csvUrl);
  const rawCsvBytes = Buffer.from(await rawCsvResponse.arrayBuffer());
  const hasBom =
    rawCsvBytes.length > 3 &&
    rawCsvBytes[0] === 0xef &&
    rawCsvBytes[1] === 0xbb &&
    rawCsvBytes[2] === 0xbf;
  if (!hasBom || !hasSemicolon) {
    throw new Error(`CSV export missing BOM/semicolon: bom=${hasBom} semicolon=${hasSemicolon}`);
  }
  if (!csvUrl.includes("indicators=")) {
    throw new Error(`CSV export did not request selected indicators: ${csvUrl}`);
  }

  await page.locator('[data-testid="chart-tools-layer"]').getByRole("button", { name: "Закрыть", exact: true }).click();
  await page.waitForSelector('[data-testid="chart-tools-layer"]', { state: "detached", timeout: 10000 });

  await page.locator('[data-testid="chart-ruler-btn"]').first().click();
  await page.waitForSelector('[data-testid="chart-ruler-overlay"]', { timeout: 5000 });
  const rulerPressed = await page
    .locator('[data-testid="chart-ruler-btn"]')
    .first()
    .getAttribute("aria-pressed");
  if (rulerPressed !== "true") {
    throw new Error(`Ruler toggle did not activate (aria-pressed=${rulerPressed})`);
  }
  await page.keyboard.press("Escape");
  await page.waitForFunction(
    () => document.querySelector('[data-testid="chart-ruler-btn"]')?.getAttribute("aria-pressed") === "false",
    undefined,
    { timeout: 5000 },
  );
  await page.waitForSelector('[data-testid="chart-ruler-overlay"]', { state: "detached", timeout: 5000 });

  // Clear the demo indicators so later viewport screenshots stay clean.
  await page.locator('[data-testid="chart-tools-btn"]').first().click();
  await page.waitForSelector('[data-testid="chart-tools-layer"]', { state: "visible", timeout: 10000 });
  const clearAdxPromise = page.waitForResponse(
    (res) => res.url().endsWith("/api/v1/chart/indicators/compute") && res.request().method() === "POST",
    { timeout: 20000 },
  );
  await page
    .locator('[data-testid="indicator-selector"]')
    .getByRole("button", { name: "ADX", exact: true })
    .click();
  await clearAdxPromise;
  await page
    .locator('[data-testid="indicator-selector"]')
    .getByRole("button", { name: "ICHIMOKU", exact: true })
    .click();
  await page.waitForSelector('[data-testid="indicator-subpanes"]', { state: "detached", timeout: 10000 });
  await page.locator('[data-testid="chart-tools-layer"]').getByRole("button", { name: "Закрыть", exact: true }).click();
  await page.waitForSelector('[data-testid="chart-tools-layer"]', { state: "detached", timeout: 10000 });

  report.chart = {
    metadataKinds: metadataKinds.slice(0, 20),
    ichimokuPoints: (ichimokuSeries.points || []).length,
    adxPoints: (adxSeries.points || []).length,
    csvBytes: csvBuffer.length,
    csvHeader: csvHeader.slice(0, 120),
    csvBom: hasBom,
    csvSemicolon: hasSemicolon,
    rulerExitedViaEscape: true,
  };
}

/** (d) Unified notification history in the Alerts popover. */
async function runNotificationsFlow(page, report) {
  const notifications = await apiJson("/api/v1/notifications");
  if (notifications.status !== 200) {
    throw new Error(`GET /api/v1/notifications returned HTTP ${notifications.status}`);
  }
  const firstTitle = Array.isArray(notifications.data)
    ? String(notifications.data[0]?.title || "")
    : "";

  await page.locator('[data-testid="statusbar-notifications"]').click();
  await page.waitForSelector('[data-testid="alerts-popover-panel"]', { state: "visible", timeout: 10000 });
  await page
    .locator('[data-testid="alerts-popover-panel"]')
    .getByRole("button", { name: /События/ })
    .click();
  await page.waitForFunction(
    (title) => {
      const txt = document.querySelector('[data-testid="alerts-popover-panel"]')?.textContent || "";
      return txt.includes("Все категории") && (txt.includes("Нет событий") || !title || txt.includes(title));
    },
    firstTitle,
    { timeout: 10000 },
  );
  const historyText = (
    (await page.locator('[data-testid="alerts-popover-panel"]').textContent()) || ""
  ).trim();
  await snapshot(page, "stage22_notifications_1440.png");
  await page.locator('[data-testid="topbar-alerts-btn"]').click();
  await page.waitForSelector('[data-testid="alerts-popover-panel"]', { state: "detached", timeout: 10000 });

  report.notifications = {
    apiCount: Array.isArray(notifications.data) ? notifications.data.length : 0,
    historyExcerpt: historyText.slice(0, 180),
  };
}

/** (d) Hotkey editor, Config JSON export/dry-run preview, proxy and diagnostics. */
async function runPreferencesProxyDiagnosticsFlow(page, report) {
  await page.locator('[data-testid="topbar-hotkeys-btn"]').click();
  await page.waitForSelector('[data-testid="hotkeys-modal"]', { state: "visible", timeout: 10000 });
  const hotkeyBindings = {};
  for (const action of ["orderTicket", "flatten", "tf1h", "focusPanel"]) {
    const binding = page.locator(`[data-testid="hotkey-bind-${action}"]`);
    await binding.waitFor({ state: "visible", timeout: 10000 });
    hotkeyBindings[action] = ((await binding.textContent()) || "").trim();
  }
  await snapshot(page, "stage22_hotkeys_1440.png");
  await page.locator('[data-testid="hotkeys-modal"]').getByRole("button", { name: /Открыть редактор и настройки/ }).click();
  await page.waitForSelector('[data-testid="hotkeys-modal"]', { state: "detached", timeout: 10000 });
  const prefsDialog = page.getByRole("dialog").filter({ hasText: "Настройки терминала" });
  await prefsDialog.waitFor({ state: "visible", timeout: 10000 });
  await prefsDialog.getByRole("button", { name: "Конфигурация (JSON)" }).click();

  const exportPromise = page.waitForResponse(
    (res) => res.url().endsWith("/api/v1/config/export") && res.request().method() === "GET",
    { timeout: 15000 },
  );
  await prefsDialog.getByRole("button", { name: /Экспортировать конфиг/ }).click();
  const exportResponse = await exportPromise;
  if (exportResponse.status() !== 200) {
    throw new Error(`Config export returned HTTP ${exportResponse.status()}`);
  }
  const exportedConfig = await exportResponse.json();
  const configKeys = Object.keys(exportedConfig || {});
  if (
    exportedConfig?.schema_version !== 1 ||
    !configKeys.includes("screener_filter_presets") ||
    !configKeys.includes("screener_format_rules")
  ) {
    throw new Error(`Config export missing schema v1 sections: ${JSON.stringify(configKeys)}`);
  }

  fs.writeFileSync(CONFIG_PREVIEW_FILE, JSON.stringify(exportedConfig), "utf8");
  const importPromise = page.waitForResponse(
    (res) => res.url().endsWith("/api/v1/config/import") && res.request().method() === "POST",
    { timeout: 15000 },
  );
  await prefsDialog.locator('input[type="file"]').setInputFiles(CONFIG_PREVIEW_FILE);
  const importResponse = await importPromise;
  if (importResponse.status() !== 200) {
    throw new Error(`Config import dry-run returned HTTP ${importResponse.status()}`);
  }
  const importRequest = importResponse.request().postDataJSON();
  if (importRequest?.dry_run !== true) {
    throw new Error(`Config preview must be dry_run only: ${JSON.stringify(importRequest)}`);
  }
  const previewLocator = prefsDialog.locator('[data-testid="config-import-preview"]');
  await previewLocator.waitFor({ state: "visible", timeout: 15000 });
  const previewText = ((await previewLocator.textContent()) || "").trim();
  if (!previewText.includes("modules") && !previewText.includes("hotkeys")) {
    throw new Error(`Config dry-run preview did not render section diffs: ${previewText}`);
  }
  await snapshot(page, "stage22_config_preview_1440.png");
  await prefsDialog.locator("header button").first().click();
  await prefsDialog.waitFor({ state: "detached", timeout: 10000 });

  report.preferences = {
    hotkeyBindings,
    configKeys,
    configPreviewExcerpt: previewText.replace(/\s+/g, " ").slice(0, 180),
    configDryRunOnly: true,
  };
}

/** (d) «Сеть и прокси» + «Диагностика» inside ExtensionsHubModal. */
async function runProxyAndDiagnosticsFlow(page, report) {
  const proxyView = await apiJson("/api/v1/settings/proxy");
  if (proxyView.status !== 200) {
    throw new Error(`GET /api/v1/settings/proxy returned HTTP ${proxyView.status}`);
  }
  await page.locator('[data-testid="topbar-modules-btn"]').click();
  await page.waitForSelector('[data-testid="extensions-hub-modal"]', { state: "visible", timeout: 10000 });

  const proxyLoadPromise = page.waitForResponse(
    (res) => res.url().endsWith("/api/v1/settings/proxy") && res.request().method() === "GET",
    { timeout: 15000 },
  );
  await page.locator('[data-testid="ext-tab-proxy"]').click();
  await page.waitForSelector('[data-testid="proxy-username-input"]', { timeout: 15000 });
  await proxyLoadPromise;
  await page.waitForFunction(
    () => {
      const txt = document.querySelector('[data-testid="proxy-status-masked"]')?.textContent || "";
      return txt.includes("Учётные данные");
    },
    undefined,
    { timeout: 15000 },
  );
  const proxyUsername = await page.locator('[data-testid="proxy-username-input"]').inputValue();
  const proxyPassword = await page.locator('[data-testid="proxy-password-input"]').inputValue();
  const proxyStatusText = (
    (await page.locator('[data-testid="proxy-status-masked"]').textContent()) || ""
  ).trim();
  const storageLeak = await page.evaluate(() => {
    const dump = (storage) => {
      const hits = [];
      for (let i = 0; i < storage.length; i += 1) {
        const key = storage.key(i) || "";
        if (/proxy/i.test(key)) {
          hits.push(key);
        }
      }
      return hits;
    };
    return { local: dump(window.localStorage), session: dump(window.sessionStorage) };
  });
  if (proxyUsername !== "" || proxyPassword !== "") {
    throw new Error(`Proxy credential inputs must stay empty (write-only): ${proxyUsername}/${proxyPassword}`);
  }
  if (proxyView.data?.has_credentials === false && !proxyStatusText.includes("не заданы")) {
    throw new Error(`Proxy credentials flag not surfaced as masked: ${proxyStatusText}`);
  }
  if (storageLeak.local.length > 0 || storageLeak.session.length > 0) {
    throw new Error(`Proxy data leaked into browser storage: ${JSON.stringify(storageLeak)}`);
  }
  if (proxyView.data?.socks5_supported === false) {
    await page.waitForSelector('[data-testid="proxy-socks5-hint"]', { timeout: 10000 });
  }
  await snapshot(page, "stage22_proxy_settings_1440.png");

  await page.locator('[data-testid="ext-tab-diagnostics"]').click();
  await page.waitForSelector('[data-testid="diagnostics-download-btn"]', { timeout: 15000 });
  const diagnosticsResponsePromise = page.waitForResponse(
    (res) => res.url().endsWith("/api/v1/diagnostics/bundle.zip") && res.request().method() === "GET",
    { timeout: 20000 },
  );
  await page.locator('[data-testid="diagnostics-download-btn"]').click();
  const diagnosticsResponse = await diagnosticsResponsePromise;
  if (diagnosticsResponse.status() !== 200) {
    throw new Error(`Diagnostics ZIP returned HTTP ${diagnosticsResponse.status()}`);
  }
  const zipBuffer = await diagnosticsResponse.body();
  const zipSignature = zipBuffer.subarray(0, 2).toString("ascii");
  if (zipSignature !== "PK" || zipBuffer.length === 0) {
    throw new Error(`Diagnostics bundle is not a valid ZIP (signature=${zipSignature}, bytes=${zipBuffer.length})`);
  }
  const zipText = zipBuffer.toString("latin1");
  for (const entry of ["manifest.json", "config_sanitized.json", "logs_tail.txt"]) {
    if (!zipText.includes(entry)) {
      throw new Error(`Diagnostics ZIP missing ${entry}`);
    }
  }
  await page.waitForSelector('[data-testid="diagnostics-status"]', { timeout: 15000 });
  const diagnosticsStatusText = (
    (await page.locator('[data-testid="diagnostics-status"]').textContent()) || ""
  ).trim();
  if (!diagnosticsStatusText.includes(".zip")) {
    throw new Error(`Diagnostics UI did not confirm archive filename: ${diagnosticsStatusText}`);
  }
  await snapshot(page, "stage22_diagnostics_1440.png");
  await page.locator('[data-testid="extensions-hub-close-btn"]').click();
  await page.waitForSelector('[data-testid="extensions-hub-modal"]', { state: "detached", timeout: 10000 });

  const directZip = await fetch(`${API_URL}/api/v1/diagnostics/bundle.zip`);
  const directBuffer = Buffer.from(await directZip.arrayBuffer());
  const disposition = directZip.headers.get("content-disposition") || "";

  report.proxyAndDiagnostics = {
    proxyHasCredentials: proxyView.data?.has_credentials ?? null,
    proxyRedactedUrl: proxyView.data?.proxy_url_redacted ?? null,
    socks5Supported: proxyView.data?.socks5_supported ?? null,
    proxyStatusText: proxyStatusText.slice(0, 160),
    proxyStorageLeak: storageLeak,
    zipBytes: zipBuffer.length,
    zipEntriesVerified: ["manifest.json", "config_sanitized.json", "logs_tail.txt"],
    diagnosticsStatusText,
    directZipStatus: directZip.status,
    directZipDisposition: disposition,
    directZipBytes: directBuffer.length,
  };
}

/** Layout acceptance at 1440x900, 1280x800 and 1280x720 (trading + screener). */
async function runViewportChecks(page, report) {
  const results = {};
  await page.locator('[data-testid="workspace-tab-ws_trading"]').click();
  await page.waitForSelector('[data-testid="tab-watchlist"]', { timeout: 15000 });
  await page.locator('[data-testid="bottom-tab-orderbook"]').click();
  await page.waitForSelector('[data-testid="transport-status"]', { timeout: 15000 });
  results["1440x900"] = await assertViewport(page, "1440x900", "stage22_trading_1440.png");
  await page.locator('[data-testid="workspace-tab-ws_quik_table"]').click();
  await page.waitForSelector('[data-testid="screener-table"]', { timeout: 20000 });
  results["1440x900-screener"] = await assertViewport(
    page,
    "1440x900-screener",
    "stage22_screener_1440x900.png",
  );

  for (const vp of VIEWPORTS.slice(1)) {
    await page.setViewportSize({ width: vp.width, height: vp.height });
    await page.locator('[data-testid="workspace-tab-ws_trading"]').click();
    await page.waitForSelector('[data-testid="tab-watchlist"]', { timeout: 15000 });
    await page.waitForSelector('[data-testid="transport-status"]', { timeout: 15000 });
    await page.waitForTimeout(450);
    results[vp.label] = await assertViewport(
      page,
      vp.label,
      `stage22_trading_${vp.width}x${vp.height}.png`,
    );
    await page.locator('[data-testid="workspace-tab-ws_quik_table"]').click();
    await page.waitForSelector('[data-testid="screener-table"]', { timeout: 20000 });
    await page.waitForTimeout(400);
    results[`${vp.label}-screener`] = await assertViewport(
      page,
      `${vp.label}-screener`,
      `stage22_screener_${vp.width}x${vp.height}.png`,
    );
  }
  report.viewportSummaries = Object.fromEntries(
    Object.entries(results).map(([label, value]) => [
      label,
      {
        docOverflowX: value.overflow.overflowX,
        docOverflowY: value.overflow.overflowY,
        topBarHeight: value.chrome.header?.height ?? null,
        statusBarHeight: value.chrome.status?.height ?? null,
        transportMode: value.chrome.transportMode,
        transportRight: value.chrome.transport?.right ?? null,
      },
    ]),
  );
  return Object.keys(results);
}

async function run() {
  const report = { ok: false };
  let telemetry = null;
  let browser;
  try {
    browser = await chromium.launch({ headless: true });
  } catch {
    browser = await chromium.launch({ headless: true, channel: "msedge" });
  }

  try {
    const context = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      acceptDownloads: true,
    });
    const page = await context.newPage();
    telemetry = attachTelemetry(page);

    const health = await apiJson("/api/v1/health");
    report.brokerMode = health.data?.broker_mode ?? null;
    if (report.brokerMode !== "paper") {
      throw new Error(
        `Stage 22 QA must run against a paper backend, got: ${String(report.brokerMode)}`,
      );
    }

    await boot(page);
    await assertViewport(page, "1440x900-boot", "stage22_boot_1440.png");

    await runScreenerFlow(page, report);
    const pocketItem = await runOrderTicketAndDomPro(page, report);
    await runDomProFlow(page, report);
    await runPocketFlow(page, report, pocketItem);
    await runConditionalOrdersFlow(page, report);
    await runAccountMarginFlow(page, report);
    await runChartFlow(page, report);
    await runNotificationsFlow(page, report);
    await runPreferencesProxyDiagnosticsFlow(page, report);
    await runProxyAndDiagnosticsFlow(page, report);
    report.viewportChecks = await runViewportChecks(page, report);

    report.telemetry = telemetry;
    report.ok =
      telemetry.consoleErrors.length === 0 &&
      telemetry.pageErrors.length === 0 &&
      telemetry.http5xx.length === 0 &&
      telemetry.unexpected4xx.length === 0;

    console.log(JSON.stringify(report, null, 2));
    if (!report.ok) {
      process.exitCode = 1;
    }
  } catch (err) {
    console.error("Stage 22 UI QA failed:", err instanceof Error ? err.message : err);
    if (telemetry) {
      console.error("Telemetry:", JSON.stringify(telemetry, null, 2));
    }
    console.log(JSON.stringify({ ...report, ok: false, telemetry }, null, 2));
    process.exitCode = 1;
  } finally {
    fs.rmSync(CONFIG_PREVIEW_FILE, { force: true });
    await browser.close();
  }
}

run().catch((err) => {
  console.error("Stage 22 UI QA failed:", err);
  process.exit(1);
});
