import { setTimeout as sleep } from "node:timers/promises";
import { LiveLockError, options } from "./safety.mjs";
import { assertReconciled, browserLaunch, createRuntime, redact, requireSandboxToken } from "./runtime.mjs";
import { executionWindow } from "./moex-schedule.mjs";
import { assertAccounting, assertPage, memoryOracle, monitorPage, recorder } from "./oracles.mjs";
import { personas, prepareScalper } from "./personas.mjs";

class RecoveryError extends Error {}

async function openTerminal(page) {
  await page.getByTestId("workspace-tab-ws_trading").click({ timeout: 30_000 });
  await page.getByTestId("watchlist-row-SBER").waitFor({ timeout: 30_000 });
}

async function guarded(task, signal) {
  signal.throwIfAborted();
  let abort;
  try {
    return await Promise.race([task(), new Promise((_, reject) => {
      abort = () => reject(signal.reason);
      if (signal.aborted) abort();
      else signal.addEventListener("abort", abort, { once: true });
    })]);
  } finally {
    signal.removeEventListener("abort", abort);
  }
}

async function supervise(config) {
  const runtime = createRuntime(config);
  const report = recorder(config.reportsDir, runtime);
  const shutdown = new AbortController();
  const onSignal = () => shutdown.abort();
  process.on("SIGINT", onSignal);
  process.on("SIGTERM", onSignal);
  const started = Date.now();
  const deadline = config.durationMin ? started + config.durationMin * 60_000 : Infinity;
  const cap = config.cycles || (config.durationMin ? Infinity : 1);
  const restarts = [];
  let uiRetries = 0;
  let cycles = 0;
  let browser;
  let context;
  let page;
  let recovered = 0;
  let authenticated = false;

  async function cancelOutstanding() {
    if (!authenticated) return;
    await runtime.health();
    await runtime.request("/orders/cancel-all", { method: "POST" });
  }

  async function closeBrowser() {
    try { await browser?.close(); }
    finally { browser = context = page = undefined; }
  }

  try {
    if (config.mode === "tinvest_sandbox") await requireSandboxToken();
    while (!shutdown.signal.aborted && cycles < cap && Date.now() < deadline) {
      const epoch = new AbortController();
      const signal = AbortSignal.any([epoch.signal, shutdown.signal]);
      let watcher;
      try {
        const initial = await runtime.start({ signal });
        authenticated = true;
        if (config.mode === "tinvest_sandbox") {
          const accounts = await runtime.request("/broker/accounts");
          if (!accounts.length) throw new Error("Sandbox account unavailable");
        }
        await runtime.request("/broker/reconcile", { method: "POST" });
        await runtime.request("/portfolio");
        if (!config.attachExisting) {
          // Consecutive synthetic round trips can trigger a real cooldown. This
          // fixture lives only in the supervisor-owned disposable paper database.
          if (config.mode === "paper") {
            const settings = await runtime.request("/risk/settings", { method: "PUT", body: {
              antitilt_enabled: false, antitilt_reason: "Isolated synthetic paper rehearsal",
            } });
            if (settings.antitilt_enabled !== false) throw new Error("Paper risk fixture not applied");
          }
          for (const module of ["bonds_yield", "news_blackbox"]) {
            await runtime.request(`/modules/${module}/toggle`, { method: "POST", body: { enabled: true } });
          }
        }
        assertReconciled(await runtime.health());
        browser = await browserLaunch(config.headless);
        browser.on("disconnected", () => epoch.abort(new RecoveryError("Browser disconnected")));
        const sampleMemory = memoryOracle();
        sampleMemory(initial);
        const health = async () => {
          try { return await runtime.health(config.watchdogMs); }
          catch (error) {
            if (error instanceof LiveLockError) throw error;
            throw new RecoveryError("Backend soak-health unavailable");
          }
        };
        watcher = (async () => {
          while (!signal.aborted) {
            await sleep(config.watchdogMs, undefined, { signal });
            runtime.ensureChildren();
            const probe = await fetch(runtime.appUrl, { redirect: "error", signal: AbortSignal.timeout(config.watchdogMs) });
            await probe.body?.cancel();
            if (!probe.ok) throw new RecoveryError("Vite unavailable");
            await health();
          }
        })().catch((error) => {
          if (!signal.aborted) epoch.abort(error instanceof LiveLockError ? error : new RecoveryError("Backend or Vite watchdog failed"));
        });

        while (cycles < cap && Date.now() < deadline) {
          signal.throwIfAborted();
          const snapshot = await guarded(health, signal);
          const window = executionWindow(snapshot, config);
          if (config.respectHours && !window.allowExecution) {
            await sleep(Math.min(30_000, Math.max(0, deadline - Date.now())), undefined, { signal });
            continue;
          }
          assertAccounting(snapshot);
          if (snapshot.kill_switch_active !== false) throw new Error("Kill Switch is already active; refusing to trade");
          if (sampleMemory(snapshot)) await report.record("supervisor", "P1_MEMORY", "Backend RSS threshold exceeded");
          const noise = [];
          context = await runtime.browserContext(browser);
          context.on("page", (tab) => tab.on("crash", () => epoch.abort(new RecoveryError("Browser page crashed"))));
          page = await context.newPage();
          monitorPage(page, noise);
          try {
            await guarded(() => page.goto(runtime.appUrl, { waitUntil: "domcontentloaded", timeout: 30_000 }), signal);
            await guarded(() => openTerminal(page), signal);
          } catch (error) {
            signal.throwIfAborted();
            if (error.name !== "TimeoutError") throw error;
            await report.record("supervisor", "P1_UI_TIMEOUT", error, page);
            await context.close();
            context = page = undefined;
            // No persona has run in this cycle. Verify the prior cycle's state
            // before replacing the browser context; do not resume if uncertain.
            await cancelOutstanding();
            await runtime.request("/broker/reconcile", { method: "POST" });
            const clean = await runtime.health();
            assertReconciled(clean);
            if (clean.kill_switch_active !== false || (await runtime.request("/orders/active")).length) {
              throw new Error("Execution state not clean after UI timeout; stopping");
            }
            if (++uiRetries > 5) throw new Error("Consecutive UI retry budget exhausted (5)");
            recovered += 1;
            await sleep(2000, undefined, { signal });
            continue;
          }
          uiRetries = 0;
          const pid = runtime.backendPid();
          if (pid) console.log(`QA cycle ${cycles + 1} ready; backend PID ${pid}`);
          for (const [name, run] of Object.entries(personas)) {
            if (name === "scalper" && window.allowExecution) await prepareScalper(runtime, config);
            const current = await guarded(health, signal);
            const exposure = async () => JSON.stringify((await runtime.request("/portfolio")).positions
              .map(({ ticker, quantity }) => [ticker, quantity]).sort());
            const before = await exposure();
            try {
              await guarded(() => run({ page, runtime, config, window: executionWindow(current, config) }), signal);
              await guarded(() => assertPage(page, noise), signal);
            } catch (error) {
              signal.throwIfAborted();
              if (error instanceof LiveLockError) throw error;
              try { runtime.ensureChildren(); } catch { throw new RecoveryError("Backend or Vite process exited"); }
              await guarded(health, signal);
              await report.record(name, "P1_PERSONA", error, page);
              await cancelOutstanding();
              if (name === "scalper" || name === "swing_risk") {
                if (await exposure() !== before || (await health()).kill_switch_active) {
                  throw new Error("Execution state not clean after persona failure; stopping");
                }
              }
              // Reset UI before the next persona, which must not inherit a half-open modal.
              await guarded(() => page.reload({ waitUntil: "domcontentloaded" }), signal);
              if (name === "scalper") await guarded(() => openTerminal(page), signal);
            }
          }
          await context.close();
          context = undefined;
          page = undefined;
          cycles += 1;
        }
      } catch (error) {
        if (shutdown.signal.aborted) break;
        const cause = epoch.signal.reason ?? error;
        if (cause instanceof LiveLockError) {
          authenticated = false;
          throw cause;
        }
        const recovery = cause instanceof RecoveryError || /startup timeout|fetch failed|exited/i.test(cause.message);
        if (!recovery) throw cause;
        await report.record("supervisor", "P0_CRASH_RECOVERY", cause, page);
        await cancelOutstanding().catch(() => {});
        await closeBrowser();
        await runtime.stop();
        while (restarts.length && Date.now() - restarts[0] >= 3_600_000) restarts.shift();
        if (restarts.length >= 5) throw new Error("Restart budget exhausted (5/hour)");
        if (config.attachExisting) {
          // An attached process belongs to its launcher; only the browser may be restarted.
          await runtime.health(config.watchdogMs).catch(() => { throw new Error("Attached backend unavailable; restart it externally"); });
        }
        const delay = [2000, 5000, 15000][Math.min(restarts.length, 2)];
        restarts.push(Date.now());
        await sleep(delay, undefined, { signal: shutdown.signal });
        recovered += 1;
      } finally {
        epoch.abort();
        await watcher;
      }
    }
  } catch (error) {
    if (!shutdown.signal.aborted) {
      await report.record("supervisor", "P1_SESSION", error, page);
      process.exitCode = 1;
    }
  } finally {
    try {
      await closeBrowser().catch(() => {});
      await cancelOutstanding().catch(async () => {
        await report.record("supervisor", "P1_CLEANUP", "Could not confirm cancellation of outstanding orders");
      });
      await report.flush();
      await report.atomic("session_summary.json", JSON.stringify({
        mode: config.mode, cycles, recovered, stopped_by_signal: shutdown.signal.aborted,
        started_utc: new Date(started).toISOString(), ended_utc: new Date().toISOString(),
        incidents: report.incidents.size,
      }, null, 2));
      if (report.incidents.size) process.exitCode = 1;
      console.log(`QA ${config.mode}: ${cycles} cycle(s), ${report.incidents.size} incident(s), ${recovered} restart(s).`);
    } finally {
      await runtime.stop({ removeData: true });
      process.off("SIGINT", onSignal);
      process.off("SIGTERM", onSignal);
    }
  }
}

try { await supervise(options()); }
catch (error) {
  console.error(redact(error.message));
  process.exitCode = 1;
}