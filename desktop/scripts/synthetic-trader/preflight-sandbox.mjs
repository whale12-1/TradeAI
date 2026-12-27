import { options } from "./safety.mjs";
import { assertReconciled, browserLaunch, createRuntime, requireSandboxToken } from "./runtime.mjs";
import { moexSession } from "./moex-schedule.mjs";

let runtime;
let browser;
let mode;
try {
  const config = options();
  mode = config.mode;
  if (config.attachExisting) throw new Error("Pre-flight requires an isolated backend.");
  runtime = createRuntime(config);
  if (config.mode === "tinvest_sandbox") await requireSandboxToken();
  browser = await browserLaunch(config.headless);
  const page = await browser.newPage();
  await page.goto("about:blank");
  await runtime.start({ vite: false });
  if (config.mode === "tinvest_sandbox") {
    const accounts = await runtime.request("/broker/accounts");
    if (!Array.isArray(accounts) || !accounts.length) throw new Error("Нет доступного счёта Sandbox.");
  }
  await runtime.request("/broker/reconcile", { method: "POST" });
  const health = await runtime.health();
  assertReconciled(health);
  const session = moexSession(new Date(health.ts_utc));
  for (const key of ["phase", "is_trading_open", "is_clearing"]) {
    if (session[key] !== health.moex_session?.[key]) throw new Error("MSK session mismatch.");
  }
  const iss = await fetch("https://iss.moex.com/iss/index.json", { signal: AbortSignal.timeout(10_000), redirect: "error" })
    .catch(() => { throw new Error("MOEX ISS unreachable over HTTPS"); });
  await iss.body?.cancel();
  if (!iss.ok) throw new Error(`MOEX ISS: HTTP ${iss.status}`);
  console.log(`Pre-flight OK: ${config.mode}; MOEX ${session.phase}; live=false.`);
} catch (error) {
  console.error(runtime ? runtime.scrub(error.message) : "Pre-flight: неверные параметры или Live Lock.");
  if (mode === "tinvest_sandbox") console.error("Проверьте счёт и наличие токена Sandbox в хранилище Windows.");
  process.exitCode = 1;
} finally {
  try { await browser?.close(); }
  finally { await runtime?.stop({ removeData: true }); }
}