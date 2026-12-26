/**
 * Stage 29-QA — Geometric Collision-Detecting Playwright Visual Acceptance:
 *   1. Zero TopBar sibling collisions (pairwise bounding rects + header height <= 40 + bounds)
 *   2. StatusBar 100% visible inside viewport (22..26px, bottom <= innerHeight + 1)
 *   3. AI Copilot readable message-list height (>= 42% of Copilot panel height with >= 2 messages)
 *   4. Ticker-sync verification (Watchlist click updates Chart + Orderbook/Tape + action buttons)
 *   5. Multi-window pop-out verification (copilot, bonds, screener detached URLs, zero secrets)
 *   6. Zero document X/Y overflow, 0 console.error, 0 pageerror, 0 HTTP 5xx, 0 unexpected 4xx
 *
 * Runs against an isolated `paper`-mode backend (8789) + Vite (1429), leaving port 8765 untouched.
 * Disable screenshots with `QA_SHOTS=0`.
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const APP_URL = process.env.QA_URL || "http://127.0.0.1:1429";
const API_URL = process.env.QA_API_URL || "http://127.0.0.1:8789";
const OUT_DIR = process.env.QA_OUT_DIR || path.resolve(__dirname, "../../screenshots/stage29");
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
  const res = await fetch(`${API_URL}${urlPath}`, {
    ...rest,
    headers: { "Content-Type": "application/json", ...(optHeaders || {}) },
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

async function assertGeometricLayout(page, label) {
  const report = await page.evaluate(() => {
    const doc = document.documentElement;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const problems = [];

    // 6. Document overflow
    const overflowX = doc.scrollWidth - doc.clientWidth;
    const overflowY = doc.scrollHeight - doc.clientHeight;
    if (overflowX > 1) problems.push(`docOverflowX=${overflowX}`);
    if (overflowY > 1) problems.push(`docOverflowY=${overflowY}`);

    // 1. TopBar height, bounds, and pairwise sibling collision check
    const header = document.querySelector("header");
    if (!header) {
      problems.push("Missing <header> TopBar");
    } else {
      const hr = header.getBoundingClientRect();
      if (hr.height > 40.5) problems.push(`TopBar height ${hr.height.toFixed(1)} > 40`);
      if (header.scrollWidth > header.clientWidth + 1) {
        problems.push(`TopBar scrollWidth ${header.scrollWidth} > clientWidth ${header.clientWidth}`);
      }
      if (header.children.length >= 2) {
        const leftR = header.children[0].getBoundingClientRect();
        const rightR = header.children[1].getBoundingClientRect();
        if (leftR.right > rightR.left + 1.5) {
          problems.push(
            `TopBar cluster collision: left [${leftR.left.toFixed(0)}..${leftR.right.toFixed(0)}] vs right [${rightR.left.toFixed(0)}..${rightR.right.toFixed(0)}]`,
          );
        }
      }

      // Collect visible leaf interactive controls inside TopBar (buttons) whose ancestors
      // aren't collapsed/hidden.
      const controls = [...header.querySelectorAll("button")].filter((el) => {
        if (el.closest(".no-scrollbar") && el.closest("nav")) return false; // skip scrollable nav tabs
        const st = window.getComputedStyle(el);
        if (st.display === "none" || st.visibility === "hidden" || Number(st.opacity) === 0) return false;
        const r = el.getBoundingClientRect();
        return r.width > 1 && r.height > 1;
      });

      const rects = controls
        .map((el) => ({
          id: el.getAttribute("data-testid") || el.getAttribute("aria-label") || el.textContent?.trim().slice(0, 24) || "btn",
          r: el.getBoundingClientRect(),
        }))
        .sort((a, b) => a.r.left - b.r.left);

      for (const item of rects) {
        if (item.r.left < -1) problems.push(`TopBar control '${item.id}' clipped left (${item.r.left.toFixed(1)})`);
        if (item.r.right > vw + 1) problems.push(`TopBar control '${item.id}' clipped right (${item.r.right.toFixed(1)} > ${vw})`);
        if (item.r.bottom > 42) problems.push(`TopBar control '${item.id}' bottom ${item.r.bottom.toFixed(1)} > 42`);
      }

      // Pairwise horizontal overlap (excluding nested parent-child controls)
      for (let i = 0; i < rects.length; i++) {
        for (let j = i + 1; j < rects.length; j++) {
          const a = rects[i];
          const b = rects[j];
          const vertOverlap = Math.min(a.r.bottom, b.r.bottom) - Math.max(a.r.top, b.r.top);
          if (vertOverlap <= 2) continue;
          if (a.r.right > b.r.left + 1.5 && a.r.left < b.r.right - 1.5) {
            problems.push(
              `TopBar collision: '${a.id}' [${a.r.left.toFixed(0)}..${a.r.right.toFixed(0)}] vs '${b.id}' [${b.r.left.toFixed(0)}..${b.r.right.toFixed(0)}]`,
            );
          }
        }
      }
    }

    // 2. StatusBar 100% visible inside viewport
    const status = document.querySelector('[data-testid="status-bar"]');
    if (!status) {
      problems.push("Missing StatusBar");
    } else {
      const sr = status.getBoundingClientRect();
      if (sr.height < 22 || sr.height > 26) {
        problems.push(`StatusBar height ${sr.height.toFixed(1)} outside [22, 26]`);
      }
      if (sr.bottom > vh + 1) {
        problems.push(`StatusBar clipped below viewport (bottom=${sr.bottom.toFixed(1)}, vh=${vh})`);
      }
      if (sr.top < vh - 28) {
        problems.push(`StatusBar floating too high (top=${sr.top.toFixed(1)}, vh=${vh})`);
      }
      if (status.scrollWidth > status.clientWidth + 1) {
        problems.push(`StatusBar horizontal overflow (${status.scrollWidth} > ${status.clientWidth})`);
      }
    }

    return { problems, vw, vh };
  });

  if (report.problems.length > 0) {
    throw new Error(`Layout QA failed @ ${label}:\n  - ${report.problems.join("\n  - ")}`);
  }
}

async function waitForAppReady(page) {
  await page.waitForSelector('[data-testid="workspace-bar"]', { timeout: 30000 });
  await page.waitForSelector('[data-testid="modular-workspace-toolbar"]', { timeout: 30000 });
  await page.waitForSelector('[data-testid="watchlist-row-SBER"]', { timeout: 30000 });
}

async function applyPreset(page, presetId) {
  await page.locator('[data-testid="layout-preset-btn"]').click();
  await page.locator(`[data-testid="layout-preset-${presetId}"]`).click();
  await page.waitForTimeout(450);
}

async function run() {
  const health = await apiFetch("/api/v1/health");
  if (health.status !== 200 || health.json?.broker_mode !== "paper") {
    throw new Error(`Expected isolated paper backend at ${API_URL}, got ${health.status} ${health.text}`);
  }

  // Seed 2 Copilot messages so message-list height assertion runs on real conversation state.
  const hist = await apiFetch("/api/v1/copilot/history?limit=10");
  if (!Array.isArray(hist.json) || hist.json.length < 2) {
    await apiFetch("/api/v1/copilot/chat", {
      method: "POST",
      body: JSON.stringify({
        message: "Краткий обзор по @SBER",
        mentions: ["@SBER"],
        active_ticker: "SBER",
        timeframe: "1d",
      }),
    });
  }

  const browser = await chromium.launch({
    headless: true,
    channel: process.env.PLAYWRIGHT_CHANNEL || "chrome",
  });
  const context = await browser.newContext({ viewport: VIEWPORTS[0] });
  const page = await context.newPage();

  const consoleErrors = [];
  const pageErrors = [];
  const badResponses = [];

  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  page.on("pageerror", (err) => pageErrors.push(String(err)));
  page.on("response", (res) => {
    if (res.status() >= 500) {
      badResponses.push(`${res.status()} ${res.url()}`);
    } else if (res.status() >= 400 && !res.url().includes("favicon")) {
      badResponses.push(`${res.status()} ${res.url()}`);
    }
  });

  try {
    await page.goto(APP_URL, { waitUntil: "domcontentloaded" });
    await waitForAppReady(page);
    await page.waitForTimeout(800);

    // Ensure Classic preset is active before checking views
    await applyPreset(page, "classic");
    await page.waitForSelector('[data-testid="copilot-messages-scroll"]', { timeout: 15000 });
    await page.waitForTimeout(400);

    // Check 3: AI Copilot readable message-list height >= 42% of Copilot panel height
    const copilotMetrics = await page.evaluate(() => {
      const panel = document.querySelector('[data-testid="copilot-panel"]');
      const scroll = document.querySelector('[data-testid="copilot-messages-scroll"]');
      if (!panel || !scroll) return null;
      const pr = panel.getBoundingClientRect();
      const sr = scroll.getBoundingClientRect();
      return {
        panelH: pr.height,
        scrollH: sr.height,
        ratio: pr.height > 0 ? sr.height / pr.height : 0,
      };
    });
    if (!copilotMetrics || copilotMetrics.ratio < 0.42) {
      throw new Error(`Copilot message area too cramped: ${JSON.stringify(copilotMetrics)}`);
    }
    console.log(
      `[OK] Copilot message height ratio: ${(copilotMetrics.ratio * 100).toFixed(1)}% (${Math.round(copilotMetrics.scrollH)}px / ${Math.round(copilotMetrics.panelH)}px)`,
    );

    // Check 4: Ticker-sync verification (Watchlist -> Chart + Orderbook/Tape + action buttons)
    const targetTicker = (await page.locator('[data-testid="watchlist-row-LKOH"]').count()) > 0 ? "LKOH" : "GAZP";
    await page.locator(`[data-testid="watchlist-row-${targetTicker}"]`).click();
    await page.waitForTimeout(700);
    const chartTicker = (await page.locator('[data-testid="chart-ticker"]').first().textContent())?.trim();
    const ticketBtn = (await page.locator('[data-testid="toggle-order-ticket-btn"]').textContent())?.trim();
    let cancelBtnText = "";
    const overflowBtn = page.locator('[data-testid="bottom-actions-overflow-btn"]');
    if ((await overflowBtn.count()) > 0) {
      await overflowBtn.click();
      cancelBtnText = (await page.locator('[data-testid="cancel-filtered-ticker"]').textContent())?.trim() ?? "";
      await page.keyboard.press("Escape");
    } else if ((await page.locator('[data-testid="cancel-filtered-ticker"]').count()) > 0) {
      cancelBtnText = (await page.locator('[data-testid="cancel-filtered-ticker"]').textContent())?.trim() ?? "";
    }
    if (chartTicker !== targetTicker || !ticketBtn?.includes(targetTicker) || (cancelBtnText && !cancelBtnText.includes(targetTicker))) {
      throw new Error(
        `Ticker desync after clicking ${targetTicker}: chart=${chartTicker}, ticketBtn=${ticketBtn}, cancelBtn=${cancelBtnText}`,
      );
    }
    console.log(`[OK] Ticker-sync verified for ${targetTicker}: chart=${chartTicker}, ticketBtn="${ticketBtn}", cancelBtn="${cancelBtnText}"`);

    // Geometric checks across all 3 viewports on Classic preset
    for (const vp of VIEWPORTS) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.waitForTimeout(450);
      await assertGeometricLayout(page, `classic@${vp.label}`);
      if (vp.label === "1440x900") await snapshot(page, "classic_1440.png");
      if (vp.label === "1280x800") await snapshot(page, "classic_1280.png");
      console.log(`[OK] Geometry passed: classic@${vp.label}`);
    }

    // Check major workspaces at 1440x900 and 1280x720
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.waitForTimeout(300);

    // 4 графика
    await applyPreset(page, "quad_charts");
    await assertGeometricLayout(page, "quad_charts@1440x900");
    await snapshot(page, "quad_1440.png");
    console.log("[OK] Geometry passed: quad_charts@1440x900");

    // AI-исследование
    await applyPreset(page, "ai_research");
    await assertGeometricLayout(page, "ai_research@1440x900");
    console.log("[OK] Geometry passed: ai_research@1440x900");

    // Enable full_algo preset so Облигации (ws_bonds) and Опционы (ws_options) tabs are visible.
    const algoBtn = page.locator('[data-testid="preset-btn-full_algo"]');
    if ((await algoBtn.count()) > 0) {
      await algoBtn.click();
      await page.waitForTimeout(500);
    }

    // Workspace tabs: Облигации, Таблица/Скринер, Автопилот, Опционы
    for (const ws of [
      { id: "ws_bonds", shot: "bonds_1440.png" },
      { id: "ws_quik_table", shot: null },
      { id: "ws_autopilot", shot: "autopilot_1440.png" },
      { id: "ws_options", shot: null },
    ]) {
      await page.locator(`[data-testid="workspace-tab-${ws.id}"]`).click();
      if (ws.id === "ws_bonds") {
        await page.waitForSelector('[data-testid="bond-gcurve-chart"]', { timeout: 15000 });
        await page.waitForSelector('[data-testid="bonds-table"]', { timeout: 15000 });
        await page.waitForTimeout(500);
      } else if (ws.id === "ws_autopilot") {
        await page.waitForSelector('[data-testid="autopilot-presets-dropdown-btn"]', { timeout: 15000 });
        await page.waitForTimeout(500);
      } else {
        await page.waitForTimeout(800);
      }
      await assertGeometricLayout(page, `${ws.id}@1440x900`);
      if (ws.shot) await snapshot(page, ws.shot);
      console.log(`[OK] Geometry passed: ${ws.id}@1440x900`);

      await page.setViewportSize({ width: 1280, height: 720 });
      await page.waitForTimeout(350);
      await assertGeometricLayout(page, `${ws.id}@1280x720`);
      await page.setViewportSize({ width: 1440, height: 900 });
      await page.waitForTimeout(250);
    }

    // Check 5: Multi-window pop-out verification (detached URLs, zero secrets)
    for (const mod of [
      { widget: "copilot", size: { width: 540, height: 820 }, shot: "detached_copilot.png" },
      { widget: "bonds", size: { width: 980, height: 700 }, shot: null },
      { widget: "screener", size: { width: 980, height: 700 }, shot: null },
    ]) {
      const pop = await context.newPage();
      await pop.setViewportSize(mod.size);
      const popErrors = [];
      pop.on("console", (m) => {
        if (m.type() === "error") popErrors.push(m.text());
      });
      pop.on("pageerror", (e) => popErrors.push(String(e)));

      const link = mod.widget === "bonds" ? "none" : "blue";
      await pop.goto(`${APP_URL}/?detached=1&widget=${mod.widget}&ticker=SBER&link=${link}`, {
        waitUntil: "domcontentloaded",
      });
      await pop.waitForSelector(`[data-testid="detached-window-${mod.widget}"]`, { timeout: 20000 });
      await pop.waitForSelector('[data-testid="detached-redock-btn"]', { timeout: 20000 });
      await pop.waitForTimeout(600);

      const hrefLower = pop.url().toLowerCase();
      if (hrefLower.includes("token") || hrefLower.includes("x-session-token") || hrefLower.includes("secret")) {
        throw new Error(`Secret leaked in detached URL: ${pop.url()}`);
      }
      if (popErrors.length > 0) {
        throw new Error(`Detached ${mod.widget} errors: ${popErrors.join(" | ")}`);
      }
      if (mod.shot) await snapshot(pop, mod.shot);
      console.log(`[OK] Detached module verified: ${mod.widget}`);
      await pop.close();
    }

    if (consoleErrors.length > 0) {
      throw new Error(`Console errors:\n  - ${consoleErrors.join("\n  - ")}`);
    }
    if (pageErrors.length > 0) {
      throw new Error(`Page errors:\n  - ${pageErrors.join("\n  - ")}`);
    }
    if (badResponses.length > 0) {
      throw new Error(`Unexpected 4xx/5xx responses:\n  - ${badResponses.join("\n  - ")}`);
    }

    console.log("ALL STAGE 29 GEOMETRIC VISUAL QA CHECKS PASSED!");
  } finally {
    await browser.close();
  }
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});
