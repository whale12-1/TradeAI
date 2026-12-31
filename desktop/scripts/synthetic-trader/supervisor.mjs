import { setTimeout as sleep } from "node:timers/promises";
import { LiveLockError, options } from "./safety.mjs";
import { assertReconciled, browserLaunch, createRuntime, redact, requireSandboxToken } from "./runtime.mjs";
import { executionWindow } from "./moex-schedule.mjs";
import { assertAccounting, assertPage, memoryOracle, monitorPage, recorder } from "./oracles.mjs";
import { flattenSandboxTestTicker, otoTestTicker, personas, prepareScalper } from "./personas.mjs";
import { CoverageTracker, loadMatrix, ScenarioRegistry } from "./coverage.mjs";
import { coreUiScenarios } from "./scenarios/t1-core-ui.mjs";
import { cashAssetScenarios, flattenCashAssetFixture } from "./scenarios/t2-assets.mjs";
import { workspaceDockviewScenario } from "./scenarios/t3-workspaces-dockview.mjs";
import { copilotUiScenario } from "./scenarios/t3-copilot-ui.mjs";
import { settingsDialogsScenario } from "./scenarios/t4-settings-dialogs.mjs";
import { modulesProfilesScenario } from "./scenarios/t4-modules-profiles.mjs";
import { sdkExtensionsScenario } from "./scenarios/t4-sdk-extensions.mjs";
import { knowledgeConfigScenario } from "./scenarios/t4-knowledge-config.mjs";
import { chartDrawingsScenario } from "./scenarios/t3-chart-drawings.mjs";
import { chartControlsScenario } from "./scenarios/t3-chart-controls.mjs";
import { tearOffRedockScenario } from "./scenarios/t3-tearoff-redock.mjs";

class RecoveryError extends Error {}
class CleanupError extends Error {}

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
  const matrix = loadMatrix();
  // Armed execution needs a clean fixture before other personas seed news shocks.
  const registry = new ScenarioRegistry(matrix, [...coreUiScenarios, ...cashAssetScenarios, ...personas, workspaceDockviewScenario, tearOffRedockScenario, chartControlsScenario, chartDrawingsScenario, copilotUiScenario, settingsDialogsScenario, modulesProfilesScenario, sdkExtensionsScenario, knowledgeConfigScenario]);
  const coverage = new CoverageTracker(matrix, config.mode);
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
  const cycle_metrics = [];
  const rssSample = (backend) => ({
    backend: backend ?? null,
    runner: Math.round(process.memoryUsage.rss() / 1024 ** 2 * 100) / 100,
  });
  let uiRetries = 0;
  let cycles = 0;
  let browser;
  let context;
  let page;
  let recovered = 0;
  let authenticated = false;
  let cleanupTicker;

  async function cleanupRequest(path, { signal, ...options } = {}) {
    for (let attempt = 0; ; attempt += 1) {
      signal?.throwIfAborted();
      try {
        await runtime.health(config.watchdogMs, signal);
        return await runtime.request(path, { ...options, signal });
      } catch (error) {
        signal?.throwIfAborted();
        if (error instanceof LiveLockError) {
          authenticated = false;
          throw error;
        }
        if (![502, 503, 504].includes(error.status) || attempt >= 2) throw error;
        await sleep(400 * 2 ** attempt, undefined, { signal });
      }
    }
  }

  async function cancelOutstanding(signal) {
    if (!authenticated) return;
    await cleanupRequest("/orders/cancel-all", { method: "POST", signal });
    if (cleanupTicker) {
      await flattenSandboxTestTicker({
        health: () => runtime.health(config.watchdogMs, signal),
        request: (path, options) => runtime.request(path, { ...options, signal }),
      }, config, cleanupTicker);
    }
  }

  async function verifyCleanup(task, signal) {
    try { await task(); }
    catch (error) {
      signal?.throwIfAborted();
      if (error instanceof LiveLockError) throw error;
      await report.record("supervisor", "P1_CLEANUP", error, page);
      throw new CleanupError("Could not confirm a clean execution state", { cause: error });
    }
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
          // The existing chart-controls scenario exercises the enabled multi-chart feature.
          for (const module of ["bonds_yield", "news_blackbox", "multi_chart"]) {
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
          const cycleStarted = performance.now();
          const startRss = rssSample(snapshot.process_rss_mb);
          await runtime.clearPaperNewsFixture();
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
            await verifyCleanup(async () => {
              await cancelOutstanding(signal);
              await cleanupRequest("/broker/reconcile", { method: "POST", signal });
              const clean = await runtime.health(config.watchdogMs, signal);
              assertReconciled(clean);
              if (clean.kill_switch_active !== false || (await cleanupRequest("/orders/active", { signal })).length) {
                throw new Error("Execution state not clean after UI timeout; stopping");
              }
            }, signal);
            if (++uiRetries > 5) throw new Error("Consecutive UI retry budget exhausted (5)");
            recovered += 1;
            await sleep(2000, undefined, { signal });
            continue;
          }
          uiRetries = 0;
          const pid = runtime.backendPid();
          if (pid) console.log(`QA cycle ${cycles + 1} ready; backend PID ${pid}`);
          for (const { name, run } of registry.schedule(cycles, config.tiers, config.mode, coverage, config)) {
            if (name === "scalper" && window.allowExecution) await prepareScalper(runtime, config);
            const current = await guarded(health, signal);
            const positions = async (request) => (await request("/portfolio?fresh=true")).positions;
            const exposure = (rows) => JSON.stringify(rows.filter(({ quantity }) => quantity !== 0)
              .map(({ ticker, quantity }) => [ticker, quantity]).sort());
            const baseline = await positions(runtime.request);
            const before = exposure(baseline);
            const testTicker = name === "scalper" ? "SBER" : name === "swing_risk" ? otoTestTicker : undefined;
            if (config.mode === "tinvest_sandbox" && executionWindow(current, config).allowExecution &&
                testTicker && !baseline.some((p) => p.ticker === testTicker && p.quantity !== 0)) {
              cleanupTicker = testTicker;
            }
            try {
              await guarded(() => run({ page, runtime, config, window: executionWindow(current, config) }), signal);
              await guarded(() => assertPage(page, noise), signal);
            } catch (error) {
              signal.throwIfAborted();
              if (error instanceof LiveLockError) throw error;
              try { runtime.ensureChildren(); } catch { throw new RecoveryError("Backend or Vite process exited"); }
              await guarded(health, signal);
              await report.record(name, "P1_PERSONA", error, page);
              await verifyCleanup(async () => {
                await cancelOutstanding(signal);
                if (name === "scalper" || name === "swing_risk") {
                  if (exposure(await positions((path) => cleanupRequest(path, { signal }))) !== before || (await health()).kill_switch_active) {
                    throw new Error("Execution state not clean after persona failure; stopping");
                  }
                }
              }, signal);
              // Reset UI before the next persona, which must not inherit a half-open modal.
              await guarded(() => page.reload({ waitUntil: "domcontentloaded" }), signal);
              if (name === "scalper") await guarded(() => openTerminal(page), signal);
            }
            cleanupTicker = undefined;
          }
          if (cycles + 1 === cap && config.tiers?.includes("T2_ASSETS")) {
            await guarded(() => flattenCashAssetFixture({ page, runtime, config }), signal);
          }
          await context.close();
          context = undefined;
          page = undefined;
          const duration_ms = Math.round(performance.now() - cycleStarted);
          // Best-effort diagnostic only: supervision and safety checks above
          // retain their existing failure and recovery semantics.
          const endSnapshot = await runtime.request("/diagnostics/soak-health", {
            signal, timeout: config.watchdogMs,
          }).catch(() => null);
          cycle_metrics.push({ cycle: cycles + 1, duration_ms,
            rss_mb: { start: startRss, end: rssSample(endSnapshot?.process_rss_mb) } });
          cycles += 1;
          if (config.cyclePauseMs && cycles < cap && Date.now() < deadline) {
            await sleep(Math.min(config.cyclePauseMs, Math.max(0, deadline - Date.now())), undefined, { signal });
          }
        }
      } catch (error) {
        if (shutdown.signal.aborted) break;
        const cause = epoch.signal.reason ?? error;
        if (cause instanceof LiveLockError) {
          authenticated = false;
          throw cause;
        }
        if (error instanceof CleanupError) throw error;
        const recovery = cause instanceof RecoveryError || /startup timeout|fetch failed|exited/i.test(cause.message);
        if (!recovery) throw cause;
        await report.record("supervisor", "P0_CRASH_RECOVERY", cause, page);
        await cancelOutstanding(shutdown.signal).catch((error) => {
          if (error instanceof LiveLockError || config.attachExisting) throw error;
          // An owned crashed backend cannot always answer; restart into the
          // existing reconciliation gate rather than assuming state is clean.
          if (!["TimeoutError", "TypeError"].includes(error.name)) throw error;
        });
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
      await cancelOutstanding().catch(async (error) => {
        await report.record("supervisor", error instanceof LiveLockError ? "P1_SESSION" : "P1_CLEANUP", error);
      });
      await report.flush();
      const coverageSummary = await coverage.write(report.atomic);
      await report.atomic("session_summary.json", JSON.stringify({
        mode: config.mode, cycles, recovered, stopped_by_signal: shutdown.signal.aborted,
        started_utc: new Date(started).toISOString(), ended_utc: new Date().toISOString(),
        incidents: report.incidents.size,
         cycle_metrics,
        coverage: coverageSummary,
      }, null, 2));
      if (report.incidents.size) process.exitCode = 1;
      console.log(`QA ${config.mode}: ${cycles} cycle(s), ${report.incidents.size} incident(s), ${recovered} restart(s).`);
      console.log(coverageSummary);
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