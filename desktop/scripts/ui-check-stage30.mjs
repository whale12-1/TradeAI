/**
 * Stage 30-QA — Live Geometric & E2E Playwright Acceptance:
 *   1. TopBar cleanliness (no Чистый/AI/Алго, no AI Бриф), zero collisions,
 *      `Опционы` tab 100% unclipped at 1440x900, 1280x800, 1280x720,
 *      StatusBar in viewport (22..26px), docOverflow === 0.
 *   2. Notification Center live flow (RiskEngine/Kill Switch -> badge -> drawer ->
 *      category filter & DND -> mark-all-read -> badge clears -> Escape close).
 *   3. News Intelligence live flow (seed-demo -> verified + rumor stories ->
 *      credibility/impact/Скрыть слухи/Источники panel).
 *   4. Autopilot cleanup (no standalone Neo/ОФЗ/FORTS buttons; all inside Presets dropdown)
 *      + Forward-Test days bugfix (shows 0 days unchecked when 0 active bots / 0 trades).
 *   5. Zero console.error, zero pageerror, zero HTTP 5xx, zero unexpected 4xx.
 *
 * Runs against isolated `paper` backend (8790) + Vite (1430), leaving 8765 untouched.
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const APP_URL = process.env.QA_URL || "http://127.0.0.1:1430";
const API_URL = process.env.QA_API_URL || "http://127.0.0.1:8790";
const OUT_DIR = process.env.QA_OUT_DIR || path.resolve(__dirname, "../../screenshots/stage30");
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

async function assertTopBarAndLayout(page, label) {
  const report = await page.evaluate(() => {
    const doc = document.documentElement;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const problems = [];

    if (doc.scrollWidth - doc.clientWidth > 1) {
      problems.push(`docOverflowX=${doc.scrollWidth - doc.clientWidth}`);
    }
    if (doc.scrollHeight - doc.clientHeight > 1) {
      problems.push(`docOverflowY=${doc.scrollHeight - doc.clientHeight}`);
    }

    // Removed legacy controls must stay absent
    if (document.querySelector('[data-testid="terminal-preset-switcher"]')) {
      problems.push("terminal-preset-switcher (Чистый/AI/Алго) is still present in DOM");
    }
    if (document.querySelector('[data-testid="open-daily-brief"]')) {
      problems.push("open-daily-brief (AI Бриф) is still present in DOM");
    }

    const header = document.querySelector("header");
    if (!header) {
      problems.push("Missing <header> TopBar");
    } else {
      const hr = header.getBoundingClientRect();
      if (hr.height > 40.5) problems.push(`TopBar height ${hr.height.toFixed(1)} > 40`);
      if (header.children.length >= 2) {
        const leftR = header.children[0].getBoundingClientRect();
        const rightR = header.children[1].getBoundingClientRect();
        if (leftR.right > rightR.left + 1.5) {
          problems.push(
            `TopBar cluster collision: left [${leftR.left.toFixed(0)}..${leftR.right.toFixed(0)}] vs right [${rightR.left.toFixed(0)}..${rightR.right.toFixed(0)}]`,
          );
        }
      }

      const controls = [...header.querySelectorAll("button")].filter((el) => {
        if (el.closest(".no-scrollbar") && el.closest("nav")) return false;
        const st = window.getComputedStyle(el);
        if (st.display === "none" || st.visibility === "hidden" || Number(st.opacity) === 0) return false;
        const r = el.getBoundingClientRect();
        return r.width > 1 && r.height > 1;
      });
      const rects = controls
        .map((el) => ({
          id: el.getAttribute("data-testid") || el.getAttribute("aria-label") || "btn",
          r: el.getBoundingClientRect(),
        }))
        .sort((a, b) => a.r.left - b.r.left);
      for (const item of rects) {
        if (item.r.left < -1) problems.push(`TopBar '${item.id}' clipped left`);
        if (item.r.right > vw + 1) problems.push(`TopBar '${item.id}' clipped right`);
      }
      for (let i = 0; i < rects.length; i++) {
        for (let j = i + 1; j < rects.length; j++) {
          const a = rects[i];
          const b = rects[j];
          const v = Math.min(a.r.bottom, b.r.bottom) - Math.max(a.r.top, b.r.top);
          if (v <= 2) continue;
          if (a.r.right > b.r.left + 1.5 && a.r.left < b.r.right - 1.5) {
            problems.push(`TopBar collision: '${a.id}' vs '${b.id}'`);
          }
        }
      }

      // Assert Опционы tab is 100% visible & unclipped inside workspace nav
      const nav = header.querySelector("nav");
      const optionsTab = header.querySelector('[data-testid="workspace-tab-ws_options"]');
      if (!nav) {
        problems.push("Missing workspace <nav>");
      } else {
        const navRect = nav.getBoundingClientRect();
        if (nav.scrollWidth > nav.clientWidth + 1) {
          problems.push(`Workspace nav clipped/scrolled: scrollWidth=${nav.scrollWidth} > clientWidth=${nav.clientWidth}`);
        }
        if (optionsTab) {
          const optRect = optionsTab.getBoundingClientRect();
          if (optRect.right > navRect.right + 1) {
            problems.push(`Опционы tab clipped right: ${optRect.right.toFixed(1)} > nav.right=${navRect.right.toFixed(1)}`);
          }
          if (optRect.width < 55) {
            problems.push(`Опционы tab too narrow (${optRect.width.toFixed(1)}px)`);
          }
        } else {
          problems.push("Опционы tab (workspace-tab-ws_options) not found");
        }
      }
    }

    const status = document.querySelector('[data-testid="status-bar"]');
    if (!status) {
      problems.push("Missing StatusBar");
    } else {
      const sr = status.getBoundingClientRect();
      if (sr.height < 22 || sr.height > 26) {
        problems.push(`StatusBar height ${sr.height.toFixed(1)} outside [22, 26]`);
      }
      if (sr.bottom > vh + 1) {
        problems.push(`StatusBar clipped below viewport: bottom=${sr.bottom.toFixed(1)} > vh=${vh}`);
      }
    }

    return problems;
  });

  if (report.length > 0) {
    throw new Error(`Layout QA failed @ ${label}:\n  - ${report.join("\n  - ")}`);
  }
}

async function run() {
  const health = await apiFetch("/api/v1/health");
  if (health.status !== 200 || health.json?.broker_mode !== "paper") {
    throw new Error(`Expected isolated paper backend at ${API_URL}, got ${health.status} ${health.text}`);
  }

  // Trigger a real Kill Switch toggle notification + restore OFF so paper trading works normally.
  await apiFetch("/api/v1/risk/kill-switch", {
    method: "POST",
    body: JSON.stringify({ active: true, reason: "Stage 30 QA notification test" }),
  });
  await apiFetch("/api/v1/risk/kill-switch", {
    method: "POST",
    body: JSON.stringify({ active: false, reason: "Stage 30 QA reset" }),
  });

  // Seed multi-tier News Intelligence stories
  const seedRes = await apiFetch("/api/v1/news/seed-demo", { method: "POST" });
  if (seedRes.status !== 200) {
    throw new Error(`seed-demo failed: ${seedRes.status} ${seedRes.text}`);
  }
  const allStories = await apiFetch("/api/v1/news/stories?limit=20");
  const cleanStories = await apiFetch("/api/v1/news/stories?hide_rumors=true&limit=20");
  if (allStories.json.total_count <= cleanStories.json.total_count) {
    throw new Error("Expected hide_rumors=true to filter out seeded RUMOR_OR_OPINION story");
  }

  let browser;
  try {
    browser = await chromium.launch({ headless: true });
  } catch {
    browser = await chromium.launch({ headless: true, channel: "chrome" });
  }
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
      if (status >= 400) {
        badResponses.push(`${status} ${res.url()}`);
      }
    });

    await page.goto(APP_URL, { waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-testid="workspace-bar"]', { timeout: 30000 });
    await page.waitForSelector('[data-testid="topbar-notifications-btn"]', { timeout: 30000 });
    await page.waitForTimeout(800);

    // 1. Check all 3 viewports for TopBar cleanliness & unclipped Опционы
    for (const vp of VIEWPORTS) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.waitForTimeout(350);
      await assertTopBarAndLayout(page, vp.label);
      if (vp.width === 1280 && vp.height === 800) {
        await snapshot(page, "topbar_1280.png");
      }
    }

    // Switch back to 1440x900 for interactive flows
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.waitForTimeout(350);

    // 2. Notification Center live flow
    await page.waitForSelector('[data-testid="topbar-notifications-badge"]', { timeout: 10000 });
    const badgeBefore = (await page.locator('[data-testid="topbar-notifications-badge"]').innerText()).trim();
    if (Number(badgeBefore) < 1) {
      throw new Error(`Expected unread notification badge >= 1, got '${badgeBefore}'`);
    }

    await page.locator('[data-testid="topbar-notifications-btn"]').click();
    await page.waitForSelector('[data-testid="notification-center-drawer"]', { timeout: 5000 });
    await page.waitForSelector('[data-testid="notif-inbox-item"]', { timeout: 5000 });
    await page.waitForTimeout(250);
    await snapshot(page, "notif_drawer_1440.png");

    // Category filter + DND toggle
    await page.locator('[data-testid="notif-filter-execution"]').click();
    await page.waitForTimeout(200);
    await page.locator('[data-testid="notif-dnd-toggle"]').click();
    await page.waitForTimeout(200);
    const dndPressed = await page.locator('[data-testid="notif-dnd-toggle"]').getAttribute("aria-pressed");
    if (dndPressed !== "true") throw new Error("DND toggle did not switch to aria-pressed=true");
    // Toggle DND back off
    await page.locator('[data-testid="notif-dnd-toggle"]').click();
    await page.waitForTimeout(150);

    // Mark all read -> badge disappears
    await page.locator('[data-testid="notif-mark-all-read-btn"]').click();
    await page.waitForTimeout(350);
    const badgeAfterCount = await page.locator('[data-testid="topbar-notifications-badge"]').count();
    if (badgeAfterCount !== 0) {
      throw new Error("Expected notification badge to clear after mark-all-read");
    }

    // Close drawer with Escape
    await page.keyboard.press("Escape");
    await page.waitForTimeout(200);
    if ((await page.locator('[data-testid="notification-center-drawer"]').count()) !== 0) {
      throw new Error("NotificationCenterDrawer did not close on Escape");
    }

    // 3. News Intelligence live flow
    await page.locator('[data-testid="bottom-tab-news"]').click();
    await page.waitForSelector('[data-testid="news-intelligence-panel"]', { timeout: 8000 });
    await page.waitForSelector('[data-testid="news-story-card"]', { timeout: 8000 });
    const countHidden = await page.locator('[data-testid="news-story-card"]').count();
    await page.locator('[data-testid="news-hide-rumors-toggle"]').click();
    await page.waitForTimeout(400);
    const countShown = await page.locator('[data-testid="news-story-card"]').count();
    if (countShown <= countHidden) {
      throw new Error(`Expected toggling Скрыть слухи off to increase stories (${countHidden} -> ${countShown})`);
    }
    await page.locator('[data-testid="news-hide-rumors-toggle"]').click();
    await page.waitForTimeout(300);
    await snapshot(page, "news_intel_stories_1440.png");
    await page.locator('[data-testid="news-sources-toggle-btn"]').click();
    await page.waitForSelector('[data-testid="news-sources-panel"]', { timeout: 5000 });
    await page.waitForTimeout(250);
    await snapshot(page, "news_intel_1440.png");

    // 4. Autopilot cleanup & Forward-Test days bugfix
    await page.locator('[data-testid="workspace-tab-ws_autopilot"]').click();
    await page.waitForSelector('[data-testid="autopilot-view"]', { timeout: 10000 });
    await page.waitForSelector('[data-testid="forward-test-telemetry-card"]', { timeout: 10000 });
    await page.waitForTimeout(400);

    // Ensure duplicate preset buttons are NOT visible standalone
    for (const id of [
      "autopilot-deploy-neo-preset-btn",
      "autopilot-deploy-bonds-preset-btn",
      "autopilot-deploy-preset-btn",
    ]) {
      if ((await page.locator(`[data-testid="${id}"]`).count()) !== 0) {
        throw new Error(`Duplicate preset button '${id}' is still rendered standalone in AutopilotView`);
      }
    }

    // Verify Forward-Test shows 0 days (fact: 0)
    const checklistText = await page.locator('[data-testid="forward-readiness-checklist"]').innerText();
    if (!checklistText.includes("факт: 0")) {
      throw new Error(`Expected Forward-Test checklist to show 'факт: 0', got: ${checklistText}`);
    }

    await snapshot(page, "autopilot_clean_1440.png");

    // Open Presets dropdown and verify all 3 legacy presets live inside
    await page.locator('[data-testid="autopilot-presets-dropdown-btn"]').click();
    await page.waitForSelector('[data-testid="autopilot-presets-menu"]', { timeout: 5000 });
    for (const id of [
      "autopilot-deploy-neo-preset-btn",
      "autopilot-deploy-bonds-preset-btn",
      "autopilot-deploy-preset-btn",
    ]) {
      if ((await page.locator(`[data-testid="${id}"]`).count()) !== 1) {
        throw new Error(`Preset '${id}' missing inside Presets dropdown`);
      }
    }

    if (consoleErrors.length > 0) {
      throw new Error(`Console errors detected:\n  - ${consoleErrors.join("\n  - ")}`);
    }
    if (pageErrors.length > 0) {
      throw new Error(`Page errors detected:\n  - ${pageErrors.join("\n  - ")}`);
    }
    if (badResponses.length > 0) {
      throw new Error(`HTTP 4xx/5xx detected:\n  - ${badResponses.join("\n  - ")}`);
    }

    console.log("Stage 30 Playwright QA PASSED across 1440x900, 1280x800, 1280x720!");
  } finally {
    await browser.close();
  }
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});
