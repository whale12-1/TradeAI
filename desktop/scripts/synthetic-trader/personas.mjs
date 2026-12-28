import { randomUUID } from "node:crypto";
import { expect } from "@playwright/test";
import { assertReconciled } from "./runtime.mjs";
import { executionWindow } from "./moex-schedule.mjs";
import { assertRemoteLock } from "./safety.mjs";

function check(condition, message) {
  if (!condition) throw new Error(message);
}

const ticker = "SBER";
export const otoTestTicker = ticker;
const post = (runtime, path, body, extra) => runtime.request(path, { method: "POST", body, ...extra });
const draft = (runtime, order_type, limit_price, side = "buy") => post(runtime, "/orders/diffs", {
  ticker, side, order_type, limit_price, lots: 1, source: "manual_ticket",
});
const approve = (runtime, diff, extra) => post(runtime, `/orders/diffs/${diff.id}/approve`, undefined, extra);
const positions = async (runtime) => (await runtime.request("/portfolio?fresh=true")).positions;
const lots = async (runtime) => (await positions(runtime)).find((p) => p.ticker === ticker)?.lots ?? 0;
const isFlat = async (runtime, symbol = ticker) => !(await positions(runtime)).some((p) => p.ticker === symbol && p.quantity !== 0);

export async function flattenSandboxTestTicker(runtime, config, symbol) {
  if (config.mode !== "tinvest_sandbox") return;
  const health = assertRemoteLock(await runtime.health(), "tinvest_sandbox");
  if (await isFlat(runtime, symbol)) return;
  assertReconciled(health);
  check(health.kill_switch_active === false, "Kill Switch active; refusing sandbox clean start");
  check(executionWindow(health, config).allowRoundTrip, "Cannot flatten residual sandbox position outside open trading hours");
  check(!(await runtime.request("/orders/active")).some((order) => order.ticker === symbol),
    "Cannot flatten residual sandbox position with active orders on the test ticker");
  const current = assertRemoteLock(await runtime.health(), "tinvest_sandbox");
  assertReconciled(current);
  check(current.kill_switch_active === false && executionWindow(current, config).allowRoundTrip,
    "Sandbox flatten no longer permitted");
  console.log(`QA sandbox cleanup: flattening ${symbol}`);
  const { execution } = await post(runtime, `/orders/flatten/${encodeURIComponent(symbol)}`);
  check(execution?.order_id, "Sandbox flatten did not submit an order");
  await expect.poll(async () => {
    if ((await runtime.request("/orders/active")).some((order) => order.ticker === symbol)) return false;
    return isFlat(runtime, symbol);
  }, { timeout: 15_000 }).toBe(true);
  const verified = await runtime.health();
  assertReconciled(verified);
  check(verified.kill_switch_active === false, "Kill Switch active after sandbox clean start");
  console.log(`QA sandbox cleanup: ${symbol} verified flat`);
}

export async function prepareScalper(runtime, config) {
  await flattenSandboxTestTicker(runtime, config, ticker);
}

const book = (runtime) => runtime.request(`/market/${ticker}/soak-passive-buy`);

export async function cancelPassive(runtime, id) {
  const active = () => runtime.request("/orders/active");
  const resting = (order) => order.id === id && order.lots === 1 && order.order_type === "LIMIT";
  const observed = (await active()).some(resting);
  let vanished = false;
  try {
    await post(runtime, `/orders/${id}/cancel`);
  } catch (error) {
    if (error.status !== 404 || (await active()).some((order) => order.id === id)) throw error;
    vanished = true;
  }
  await expect.poll(async () => (await active()).some((order) => order.id === id)).toBe(false);
  return observed && !vanished;
}

async function scalper({ page, runtime, config, window, coverage: c }) {
  c.start("watchlist-sync");
  for (const symbol of ["SBER", "T", "LKOH", "GAZP", "SBER"]) {
    await page.getByTestId(`watchlist-row-${symbol}`).click();
    await expect(page.getByTestId("chart-ticker").first()).toHaveText(symbol);
    await expect(page.getByTestId("toggle-order-ticket-btn")).toContainText(symbol);
  }
  c.pass("watchlist-sync");
  const marketId = config.mode === "paper" ? "paper-market" : "sandbox-sber-fill";
  if (!window.allowExecution) {
    c.skip("passive-cancel", "execution_window_closed");
    c.skip(marketId, "execution_window_closed");
    return;
  }
  c.start("passive-cancel");
  const baseline = await lots(runtime);
  check(config.mode === "paper" || await isFlat(runtime), "Expected flat sandbox SBER before scalper");
  try {
    const { entry } = await book(runtime);
    const limit = await approve(runtime, await draft(runtime, "LIMIT", entry));
    const id = limit.execution?.order_id;
    check(id, "Passive LIMIT missing execution id");
    const exercised = await cancelPassive(runtime, id);
    if (exercised) c.pass("passive-cancel");
    else c.skip("passive-cancel", "resting_limit_not_observed_or_vanished");
    if (await lots(runtime) !== baseline || !exercised) return c.skip(marketId, "passive_order_precondition_not_met");
    if (!executionWindow(await runtime.health(), config).allowRoundTrip) return c.skip(marketId, "round_trip_window_closed");
    c.start(marketId);
    const market = await draft(runtime, "MARKET");
    if (!executionWindow(await runtime.health(), config).allowRoundTrip) {
      await post(runtime, `/orders/diffs/${market.id}/reject`);
      return c.skip(marketId, "round_trip_window_closed");
    }
    await approve(runtime, market);
    await expect.poll(() => lots(runtime)).toBeGreaterThan(baseline);
  } finally {
    await runtime.health();
    await post(runtime, "/orders/cancel-all");
    const size = await lots(runtime);
    if (size > baseline && config.mode === "paper") await approve(runtime, await draft(runtime, "MARKET", undefined, "sell"));
    if (config.mode === "tinvest_sandbox") await prepareScalper(runtime, config);
    else await expect.poll(() => lots(runtime)).toBe(baseline);
  }
  c.pass(marketId);
}

async function swing_risk({ page, runtime, config, window, coverage: c }) {
  c.start("oto-ui-config");
  if (!window.allowExecution) {
    for (const id of swingChecks) c.skip(id, "execution_window_closed");
    return;
  }
  const baseline = await lots(runtime);
  check(config.mode !== "tinvest_sandbox" || await isFlat(runtime, otoTestTicker), "Expected flat sandbox OTO test ticker");
  const test = (id) => page.getByTestId(id);
  if (!(await test("manual-order-ticket").isVisible())) await test("toggle-order-ticket-btn").click();
  await test("ticket-type-limit").click();
  const { entry, sl, tp } = await book(runtime);
  await test("ticket-limit-price-input").fill(entry);
  await test("ticket-lots-input").fill("1");
  await test("ticket-sl-input").fill(sl);
  await test("ticket-tp-input").fill(tp);
  await test("ticket-oto-toggle").click();
  await expect(test("oto-venue-badge")).toHaveText(/Терминал.*Сервер брокера/);
  c.pass("oto-ui-config");
  c.start("oto-api-arm");
  try {
    const prices = await book(runtime);
    const armed = await post(runtime, "/orders/oto", {
      ticker: otoTestTicker, entry_side: "buy", entry_lots: 1,
      entry_price: prices.entry, sl_price: prices.sl, tp_price: prices.tp,
      protective_spread_pct: "0.20", idempotency_key: randomUUID(), source: "manual", confirm: true,
    });
    check(armed.status === "ARMED_WAITING_FILL", "OTO not waiting for fill");
    c.pass("oto-api-arm");
    c.start("kill-switch");
    const prior = await runtime.request("/notifications/inbox?category=execution&limit=100");
    const priorIds = new Set(prior.items.map((row) => row.notif_id));
    await test("kill-switch-btn").click();
    await expect.poll(async () => {
      const h = await runtime.health();
      return [h.kill_switch_active, h.execution_counts.open_orders, h.execution_counts.armed_oto_orders];
    }).toEqual([true, 0, 0]);
    await expect.poll(async () => {
      const inbox = await runtime.request("/notifications/inbox?category=execution&limit=100");
      return inbox.items.some((row) => row.priority === "P0" && row.title.startsWith("Kill Switch") && !priorIds.has(row.notif_id));
    }, { message: "Kill Switch did not publish a new P0 inbox event" }).toBe(true);
    c.pass("kill-switch");
    c.start("notification-read-close");
    await test("topbar-notifications-btn").click();
    await expect(test("notification-center-drawer")).toBeVisible();
    await expect(test("topbar-notifications-badge")).toHaveText(/[1-9]/);
    await test("notif-mark-all-read-btn").click();
    await expect(test("topbar-notifications-badge")).toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(test("notification-center-drawer")).toHaveCount(0);
    await test("topbar-notifications-btn").click();
    await expect(test("notification-center-drawer")).toBeVisible();
    await test("workspace-tab-ws_trading").click();
    await expect(test("notification-center-drawer")).toHaveCount(0);
    c.pass("notification-read-close");
  } finally {
    await runtime.health();
    await post(runtime, "/orders/cancel-all");
    await post(runtime, "/risk/kill-switch", { active: false, reason: "31B swing risk complete" });
    const changed = await lots(runtime) !== baseline;
    if (config.mode === "tinvest_sandbox") await flattenSandboxTestTicker(runtime, config, otoTestTicker);
    check(!changed, "OTO unexpectedly changed position");
  }
}

async function analyst_multiwindow({ page, runtime, coverage: c }) {
  c.start("ws_bonds-open");
  const test = (id) => page.getByTestId(id);
  await test("workspace-tab-ws_bonds").click();
  await expect(test("workspace-tab-ws_bonds")).toHaveAttribute("aria-current", "page");
  c.pass("ws_bonds-open");
  c.start("ws_quik_table-open");
  await test("workspace-tab-ws_quik_table").click();
  await expect(test("workspace-tab-ws_quik_table")).toHaveAttribute("aria-current", "page");
  c.pass("ws_quik_table-open");
  c.start("screener-copilot");
  await page.locator('[data-testid^="screener-action-copilot-"]').first().click();
  await test("copilot-input").fill("/тактика");
  c.pass("screener-copilot");
  c.start("copilot-sse-api");
  // The composer dispatches a leading slash to the playbook JSON endpoint.
  // Use the existing Copilot SSE endpoint for the streaming check of the same prompt.
  const response = page.waitForResponse((r) => new URL(r.url()).pathname === "/api/v1/ai/stream");
  const fetchStream = page.evaluate(async (message) => {
    const result = await fetch("/api/v1/ai/stream", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message, active_ticker: "SBER", timeframe: "5m" }),
      signal: AbortSignal.timeout(20_000),
    });
    await result.text();
  }, await test("copilot-input").inputValue());
  const [stream] = await Promise.all([response, fetchStream]);
  check(stream.ok() && stream.headers()["content-type"]?.includes("text/event-stream"), "Copilot did not stream SSE");
  check(/event: done\r?\n/.test(await stream.text()), "Copilot did not finish SSE");

  c.pass("copilot-sse-api");
  await post(runtime, "/news/seed-demo");
  c.start("ws_trading-open");
  await test("workspace-tab-ws_trading").click();
  await expect(test("workspace-tab-ws_trading")).toHaveAttribute("aria-current", "page");
  c.pass("ws_trading-open");
  c.start("news-filter-sources");
  await page.evaluate(() => window.dispatchEvent(new CustomEvent("tradecursor:focus-widget", { detail: { widgetType: "news" } })));
  await expect(test("news-intelligence-panel")).toBeVisible();
  const cards = test("news-story-card");
  await expect(cards.first()).toBeVisible();
  const hidden = await cards.count();
  await test("news-hide-rumors-toggle").click();
  await expect.poll(() => cards.count()).toBeGreaterThan(hidden);
  await test("news-hide-rumors-toggle").click();
  await test("news-sources-toggle-btn").click();
  await expect(test("news-sources-panel")).toBeVisible();
  c.pass("news-filter-sources");
  c.start("ws_autopilot-open");
  await test("workspace-tab-ws_autopilot").click();
  await expect(test("workspace-tab-ws_autopilot")).toHaveAttribute("aria-current", "page");
  c.pass("ws_autopilot-open");
  c.start("autopilot-shadow-menu");
  await test("autopilot-presets-dropdown-btn").click();
  const menu = test("autopilot-presets-menu");
  await expect(menu.getByTestId("autopilot-deploy-tactical-btn")).toContainText("Тактика (SHADOW)");
  await expect(menu.getByTestId("autopilot-deploy-structural-btn")).toContainText("Структура (SHADOW)");
  await expect(menu.getByTestId("autopilot-deploy-structural-btn")).toHaveAttribute("title", /H07.*SHADOW/);

  c.pass("autopilot-shadow-menu");
  c.start("copilot-detached-url");
  const detached = await page.context().newPage();
  const expected = `${runtime.appUrl}/?detached=1&widget=copilot`;
  try {
    await detached.goto(expected);
    await expect(detached.getByTestId("copilot-input")).toBeVisible();
    check(detached.url() === expected, "Detached Copilot URL contains unexpected parameters");
  } finally {
    await detached.close();
  }
  c.pass("copilot-detached-url");
}

async function chaos_security({ runtime, config, coverage: c }) {
  c.start("mcp-origin-discovery");
  const rpc = (method, params, extra) => post(runtime, "/mcp", { jsonrpc: "2.0", id: 1, method, params }, extra);
  check((await rpc("server/discover")).result?.serverInfo?.name === "TradeCursor", "MCP discovery failed");
  await rpc("ping", undefined, { expected: [403], headers: { Origin: "https://invalid.example" } });
  c.pass("mcp-origin-discovery");
  c.start("ai-to-money-mcp");
  check((await rpc("tools/call", { name: "place_order", arguments: { ticker } })).error?.code === -32601,
    "MCP did not reject mutating tool");
  c.pass("ai-to-money-mcp");
  c.start("rumor-priority-guard");

  await post(runtime, "/news/seed-demo");
  const rumors = await runtime.request("/news/stories?verification_status=RUMOR_OR_OPINION");
  check(rumors.items.some((r) => r.verification_status === "RUMOR_OR_OPINION"), "RUMOR_OR_OPINION fixture missing");
  const rumorIds = new Set(rumors.items.map((r) => r.story_id));
  const inbox = await runtime.request("/notifications/inbox?category=news&limit=100");
  check(!inbox.items.some((r) => r.priority === "P0" &&
    (r.verification_status === "RUMOR_OR_OPINION" || rumorIds.has(r.action_target?.entity_id))), "Rumor produced a P0 alert");
  c.pass("rumor-priority-guard");
  c.start("reconciliation");
  const report = await post(runtime, "/broker/reconcile");
  check(report.status === "OK" && report.discrepancies_count === 0,
    `Fresh reconciliation: ${report.status}; discrepancy kinds: ${report.discrepancies.map((d) => d.kind).join(", ")}`);
  const health = await runtime.health();
  assertReconciled(health);
  c.pass("reconciliation");
  c.start("live-lock-health");
  assertRemoteLock(health, config.mode);
  c.pass("live-lock-health");

  // Paper has no guaranteed exchange bands. This one-lot order exceeds both the
  // isolated paper account's cash and position-weight bounds, even offline.
  // Never use the aggressive price in sandbox.
  const paper = config.mode === "paper";
  const limit = paper ? "10000000.00" : "0.01";
  const codes = paper ? ["MAX_POSITION_WEIGHT", "INSUFFICIENT_CASH", "PRICE_LIMIT_BREACH"] : ["PRICE_LIMIT_BREACH"];
  const riskBlock = (view) => view?.verdict === "BLOCK" &&
    view.checks.some((c) => codes.includes(c.code) && c.severity === "BLOCK");
  const riskId = paper ? "paper-risk-block" : "sandbox-price-limit";
  c.start(riskId);
  const diff = await draft(runtime, "LIMIT", limit);
  try {
    check(riskBlock(diff), `Draft did not confirm ${codes.join(" or ")}`);
    const blocked = await approve(runtime, diff, { expected: [409] });
    check(!blocked.execution && riskBlock(blocked.diff), "Missing approval-time risk rejection");
    const { items } = await runtime.request("/transactions?ticker=SBER&status=BLOCKED_RISK");
    check(items.some((r) => r.action === "RISK_BLOCK" && r.status === "BLOCKED_RISK" &&
      r.idempotency_key === diff.id && r.broker_mode === config.mode &&
      blocked.diff.checks.some((c) => c.severity === "BLOCK" && c.code === r.error_code)),
    "Missing matching RiskEngine rejection ledger row");
  } finally {
    await post(runtime, `/orders/diffs/${diff.id}/reject`);
  }
  c.pass(riskId);
}

const swingChecks = ["oto-ui-config", "oto-api-arm", "kill-switch", "notification-read-close"];
export const personas = [
  { name: "scalper", run: scalper, ids: ["watchlist-sync", "passive-cancel", "paper-market", "sandbox-sber-fill"] },
  { name: "swing_risk", run: swing_risk, ids: swingChecks },
  { name: "analyst_multiwindow", run: analyst_multiwindow, ids: ["ws_bonds-open", "ws_quik_table-open", "screener-copilot",
    "copilot-sse-api", "ws_trading-open", "news-filter-sources", "ws_autopilot-open", "autopilot-shadow-menu", "copilot-detached-url"] },
  { name: "chaos_security", run: chaos_security, ids: ["mcp-origin-discovery", "ai-to-money-mcp", "rumor-priority-guard",
    "reconciliation", "live-lock-health", "paper-risk-block", "sandbox-price-limit"] },
];