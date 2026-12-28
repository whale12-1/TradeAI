import { randomUUID } from "node:crypto";
import { expect } from "@playwright/test";
import { assertReconciled } from "./runtime.mjs";
import { executionWindow } from "./moex-schedule.mjs";

function check(condition, message) {
  if (!condition) throw new Error(message);
}

const ticker = "SBER";
const post = (runtime, path, body, extra) => runtime.request(path, { method: "POST", body, ...extra });
const draft = (runtime, order_type, limit_price, side = "buy") => post(runtime, "/orders/diffs", {
  ticker, side, order_type, limit_price, lots: 1, source: "manual_ticket",
});
const approve = (runtime, diff, extra) => post(runtime, `/orders/diffs/${diff.id}/approve`, undefined, extra);
const positions = async (runtime) => (await runtime.request("/portfolio")).positions;
const lots = async (runtime) => (await positions(runtime)).find((p) => p.ticker === ticker)?.lots ?? 0;
const isFlat = async (runtime) => !(await positions(runtime)).some((p) => p.ticker === ticker && p.quantity !== 0);

export async function prepareScalper(runtime, config) {
  if (config.mode !== "tinvest_sandbox" || await isFlat(runtime)) return;
  const health = await runtime.health(); // Verifies local and remote Live Lock.
  assertReconciled(health);
  check(health.kill_switch_active === false, "Kill Switch active; refusing sandbox clean start");
  check(executionWindow(health, config).allowRoundTrip, "Cannot flatten residual sandbox SBER outside open trading hours");
  check(!(await runtime.request("/orders/active")).some((order) => order.ticker === ticker),
    "Cannot flatten residual sandbox SBER with active SBER orders");
  console.log("QA sandbox cleanup: flattening SBER via /orders/flatten/SBER");
  const { execution } = await post(runtime, `/orders/flatten/${ticker}`);
  check(execution?.order_id, "Sandbox flatten did not submit an order");
  await expect.poll(async () => {
    if ((await runtime.request("/orders/active")).some((order) => order.ticker === ticker)) return false;
    return isFlat(runtime);
  }, { timeout: 15_000 }).toBe(true);
  const verified = await runtime.health();
  assertReconciled(verified);
  check(verified.kill_switch_active === false, "Kill Switch active after sandbox clean start");
  console.log("QA sandbox cleanup: SBER verified flat");
}

async function book(runtime) {
  const { bids, asks } = await runtime.request(`/market/${ticker}/orderbook?depth=10`);
  const entry = bids[1]?.price ?? bids[0]?.price;
  check(entry && asks[0]?.price && entry !== asks[0].price, "No passive LIMIT reference");
  return { entry, sl: bids.at(-1)?.price, tp: asks[0].price };
}

async function scalper({ page, runtime, config, window }) {
  for (const symbol of ["SBER", "T", "LKOH", "GAZP", "SBER"]) {
    await page.getByTestId(`watchlist-row-${symbol}`).click();
    await expect(page.getByTestId("chart-ticker").first()).toHaveText(symbol);
    await expect(page.getByTestId("toggle-order-ticket-btn")).toContainText(symbol);
  }
  if (!window.allowExecution) return;
  const baseline = await lots(runtime);
  check(config.mode === "paper" || await isFlat(runtime), "Expected flat sandbox SBER before scalper");
  try {
    const { entry } = await book(runtime);
    const limit = await approve(runtime, await draft(runtime, "LIMIT", entry));
    const id = limit.execution?.order_id;
    check(id, "Passive LIMIT missing execution id");
    const active = () => runtime.request("/orders/active");
    try {
      await expect.poll(async () => (await active()).some((o) => o.id === id && o.lots === 1 && o.order_type === "LIMIT")).toBe(true);
    } finally {
      await post(runtime, `/orders/${id}/cancel`);
    }
    await expect.poll(async () => (await active()).some((o) => o.id === id)).toBe(false);
    if (!executionWindow(await runtime.health(), config).allowRoundTrip) return;
    const market = await draft(runtime, "MARKET");
    if (!executionWindow(await runtime.health(), config).allowRoundTrip) {
      await post(runtime, `/orders/diffs/${market.id}/reject`);
      return;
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
}

async function swing_risk({ page, runtime, window }) {
  if (!window.allowExecution) return;
  const { entry, sl, tp } = await book(runtime);
  const baseline = await lots(runtime);
  check(sl && sl !== entry, "No distinct SL reference");
  const test = (id) => page.getByTestId(id);
  if (!(await test("manual-order-ticket").isVisible())) await test("toggle-order-ticket-btn").click();
  await test("ticket-type-limit").click();
  await test("ticket-limit-price-input").fill(entry);
  await test("ticket-lots-input").fill("1");
  await test("ticket-sl-input").fill(sl);
  await test("ticket-tp-input").fill(tp);
  await test("ticket-oto-toggle").click();
  await expect(test("oto-venue-badge")).toHaveText(/Терминал.*Сервер брокера/);
  const armed = await post(runtime, "/orders/oto", {
    ticker, entry_side: "buy", entry_lots: 1, entry_price: entry, sl_price: sl, tp_price: tp,
    protective_spread_pct: "0.20", idempotency_key: randomUUID(), source: "manual", confirm: true,
  });
  try {
    check(armed.status === "ARMED_WAITING_FILL", "OTO not waiting for fill");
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
    await test("topbar-notifications-btn").click();
    await expect(test("notification-center-drawer")).toBeVisible();
    await expect(test("topbar-notifications-badge")).toHaveText(/[1-9]/);
    await test("notif-mark-all-read-btn").click();
    await expect(test("topbar-notifications-badge")).toHaveCount(0);
    await page.keyboard.press("Escape");
  } finally {
    await runtime.health();
    await post(runtime, "/orders/cancel-all");
    await post(runtime, "/risk/kill-switch", { active: false, reason: "31B swing risk complete" });
    check(await lots(runtime) === baseline, "OTO unexpectedly changed position");
  }
}

async function analyst_multiwindow({ page, runtime }) {
  const test = (id) => page.getByTestId(id);
  await test("workspace-tab-ws_bonds").click();
  await expect(test("workspace-tab-ws_bonds")).toHaveAttribute("aria-current", "page");
  await test("workspace-tab-ws_quik_table").click();
  await page.locator('[data-testid^="screener-action-copilot-"]').first().click();
  await test("copilot-input").fill("/тактика");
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

  await post(runtime, "/news/seed-demo");
  await test("workspace-tab-ws_trading").click();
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
  await test("workspace-tab-ws_autopilot").click();
  await test("autopilot-presets-dropdown-btn").click();
  const menu = test("autopilot-presets-menu");
  await expect(menu.getByTestId("autopilot-deploy-tactical-btn")).toContainText("Тактика (SHADOW)");
  await expect(menu.getByTestId("autopilot-deploy-structural-btn")).toContainText("Структура (SHADOW)");
  await expect(menu.getByTestId("autopilot-deploy-structural-btn")).toHaveAttribute("title", /H07.*SHADOW/);

  const detached = await page.context().newPage();
  const expected = `${runtime.appUrl}/?detached=1&widget=copilot`;
  try {
    await detached.goto(expected);
    await expect(detached.getByTestId("copilot-input")).toBeVisible();
    check(detached.url() === expected, "Detached Copilot URL contains unexpected parameters");
  } finally {
    await detached.close();
  }
}

async function chaos_security({ runtime, config }) {
  const rpc = (method, params, extra) => post(runtime, "/mcp", { jsonrpc: "2.0", id: 1, method, params }, extra);
  check((await rpc("server/discover")).result?.serverInfo?.name === "TradeCursor", "MCP discovery failed");
  await rpc("ping", undefined, { expected: [403], headers: { Origin: "https://invalid.example" } });
  check((await rpc("tools/call", { name: "place_order", arguments: { ticker } })).error?.code === -32601,
    "MCP did not reject mutating tool");

  await post(runtime, "/news/seed-demo");
  const rumors = await runtime.request("/news/stories?verification_status=RUMOR_OR_OPINION");
  check(rumors.items.some((r) => r.verification_status === "RUMOR_OR_OPINION"), "RUMOR_OR_OPINION fixture missing");
  const rumorIds = new Set(rumors.items.map((r) => r.story_id));
  const inbox = await runtime.request("/notifications/inbox?category=news&limit=100");
  check(!inbox.items.some((r) => r.priority === "P0" &&
    (r.verification_status === "RUMOR_OR_OPINION" || rumorIds.has(r.action_target?.entity_id))), "Rumor produced a P0 alert");
  const report = await post(runtime, "/broker/reconcile");
  check(report.status === "OK" && report.discrepancies_count === 0,
    `Fresh reconciliation: ${report.status}; discrepancy kinds: ${report.discrepancies.map((d) => d.kind).join(", ")}`);
  assertReconciled(await runtime.health());

  // Paper has no guaranteed exchange bands. This one-lot order exceeds both the
  // isolated paper account's cash and position-weight bounds, even offline.
  // Never use the aggressive price in sandbox.
  const paper = config.mode === "paper";
  const limit = paper ? "10000000.00" : "0.01";
  const codes = paper ? ["MAX_POSITION_WEIGHT", "INSUFFICIENT_CASH", "PRICE_LIMIT_BREACH"] : ["PRICE_LIMIT_BREACH"];
  const riskBlock = (view) => view?.verdict === "BLOCK" &&
    view.checks.some((c) => codes.includes(c.code) && c.severity === "BLOCK");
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
}

export const personas = { scalper, swing_risk, analyst_multiwindow, chaos_security };