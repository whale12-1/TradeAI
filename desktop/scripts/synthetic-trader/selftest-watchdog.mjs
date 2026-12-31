import assert from "node:assert/strict";
import { execFile, spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { mkdtemp, readFile, readdir, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { moexSession } from "./moex-schedule.mjs";
import { fingerprint, recorder } from "./oracles.mjs";
import { cancelPassive, flattenSandboxTestTicker } from "./personas.mjs";
import { redact } from "./runtime.mjs";
import { assertRemoteLock, LiveLockError } from "./safety.mjs";

const exec = promisify(execFile);
const supervisor = fileURLToPath(new URL("./supervisor.mjs", import.meta.url));
const root = await mkdtemp(join(tmpdir(), "tradecursor-watchdog-selftest-"));
const env = { ...process.env, TEMP: root, TMP: root, TMPDIR: root,
  TRADECURSOR_BROKER_MODE: "paper", TRADECURSOR_ALLOW_LIVE_TRADING: "false" };
const category = "P0_CRASH_RECOVERY";
const read = (dir, file) => readFile(join(dir, file), "utf8");
const killTree = (pid) => process.platform === "win32"
  ? exec("taskkill.exe", ["/PID", String(pid), "/T", "/F"], { windowsHide: true, timeout: 5000 })
  : process.kill(pid, "SIGKILL");

async function run(args, reportsDir, childEnv, timeout, onLine = () => {}) {
  const child = spawn(process.execPath, [supervisor, `--reports-dir=${reportsDir}`, ...args], {
    env: childEnv, windowsHide: true, stdio: ["ignore", "pipe", "pipe"],
  });
  let errorOutput = "";
  let timedOut = false;
  let actionError;
  const actions = [];
  const timer = setTimeout(() => {
    timedOut = true;
    if (child.pid) Promise.resolve().then(() => killTree(child.pid)).catch(() => child.kill());
  }, timeout);
  const lines = createInterface({ input: child.stdout });
  lines.on("line", (line) => actions.push(Promise.resolve().then(() => onLine(line)).catch((error) => { actionError = error; })));
  child.stderr.setEncoding("utf8");
  child.stderr.on("data", (chunk) => { errorOutput = (errorOutput + chunk).slice(-4000); });
  try {
    const code = await new Promise((resolve, reject) => {
      child.once("error", reject);
      child.once("close", resolve);
    });
    await Promise.all(actions);
    assert(!timedOut, "Supervisor timed out");
    if (actionError) throw actionError;
    return { code, errorOutput };
  } finally {
    clearTimeout(timer);
    lines.close();
  }
}

try {
  const cancelRace = (stillActive) => {
    let cancelAttempted = false;
    return { request: async (path) => {
      if (path === "/orders/active") {
        return !cancelAttempted || stillActive ? [{ id: "race", lots: 1, order_type: "LIMIT" }] : [];
      }
      assert.equal(path, "/orders/race/cancel");
      cancelAttempted = true;
      throw Object.assign(new Error("Order not found"), { status: 404 });
    } };
  };
  assert.equal(await cancelPassive(cancelRace(false), "race"), false);
  await assert.rejects(cancelPassive(cancelRace(true), "race"), { status: 404 });
  await assert.rejects(flattenSandboxTestTicker({
    health: async () => ({ broker_mode: "paper", live_trading_enabled: false }),
    request: async () => assert.fail("Cleanup must not proceed after a failed Live Lock check"),
  }, { mode: "tinvest_sandbox" }, "SBER"), LiveLockError);
  console.log("OK: passive cancel race and sandbox cleanup Live Lock");

  for (const [args, childEnv] of [
    [["--mode=tinvest_live"], env],
    [["--mode=paper"], { ...env, TRADECURSOR_ALLOW_LIVE_TRADING: "true" }],
  ]) {
    const denied = await run(args, join(root, "denied"), childEnv, 5000, () => assert.fail("Unexpected supervisor stdout"));
    assert.equal(denied.code, 1);
    assert.match(denied.errorOutput, /Live Lock/);
    assert.deepEqual(await readdir(root), [], "Live Lock must exit before creating runtime or reports");
  }
  assert.throws(() => assertRemoteLock({ broker_mode: "paper", live_trading_enabled: true }, "paper"), LiveLockError);
  assert.throws(() => assertRemoteLock({ broker_mode: "tinvest_live", live_trading_enabled: false }, "paper"), LiveLockError);
  console.log("OK: Live Lock (CLI, environment, remote health)");

  for (const [time, phase, open, clearing] of [
    ["2026-12-28T07:00:00Z", "MAIN_SESSION", true, false],
    ["2026-12-28T11:00:00Z", "CLEARING_INTRADAY", false, true],
    ["2026-12-28T15:50:00Z", "CLEARING_EVENING", false, true],
    ["2026-12-28T16:05:00Z", "EVENING_SESSION", true, false],
    ["2026-12-27T11:00:00Z", "CLOSED_WEEKEND", false, false],
  ]) {
    const result = moexSession(new Date(time));
    assert.deepEqual([result.phase, result.is_trading_open, result.is_clearing], [phase, open, clearing]);
    assert.match(result.msk_time_iso, /\+03:00$/);
  }

  const reports = join(root, "crash");
  const pids = [];
  const crash = await run(["--mode=paper", "--ignore-hours", "--cycles=1", "--watchdog-ms=1000"], reports, env, 180_000, async (line) => {
    const match = /^QA cycle 1 ready; backend PID (\d+)$/.exec(line);
    if (!match) return;
    const pid = Number(match[1]);
    pids.push(pid);
    if (pids.length === 1) await killTree(pid);
  });
  assert.equal(crash.code, 1, "A recovered P0 still gives the supervisor a nonzero exit");
  const summary = JSON.parse(await read(reports, "session_summary.json"));
  const incidents = JSON.parse(await read(reports, "latest_incidents.json"));
  assert.deepEqual([summary.mode, summary.cycles, summary.recovered, summary.incidents, summary.stopped_by_signal],
    ["paper", 1, 1, 1, false], JSON.stringify(incidents.map(({ category, persona, message }) => ({ category, persona, message }))));
  assert.equal(pids.length, 2);
  assert.notEqual(pids[0], pids[1]);
  const [incident] = incidents;
  assert.equal(incident.category, category);
  assert.equal(incident.occurrences, 1);
  assert.equal(incident.id, fingerprint("supervisor", category, incident.message));
  const prompt = await read(reports, "REPAIR_PROMPT.md");
  assert.match(prompt, /P0_CRASH_RECOVERY/);
  assert.doesNotMatch(prompt, /\b(?:[0-9a-f]{64}|Bearer\s+\S+|t\.[\w.-]{10,})\b/i);
  assert.equal(redact(prompt), prompt);
  console.log("OK: killed backend tree; one P0; replacement PID completed the cycle");
  console.log(summary.coverage);
  const { entries } = JSON.parse(await read(reports, "coverage_report.json"));
  const applicable = entries.filter((entry) => entry.implemented && entry.modes.includes("paper") &&
    ["T1_CORE", "T2_ASSETS"].includes(entry.tier));
  assert.equal(applicable.length, 39);
  for (const entry of applicable) assert.equal(entry.attempts.at(-1)?.status, "PASS", entry.id);
  const interrupted = applicable.filter((entry) => entry.status === "FAIL").map((entry) => entry.id);
  assert(interrupted.length <= 1, `Unexpected failures: ${interrupted.join(", ")}`);
  console.log(`Recovered coverage: ${applicable.length} PASS; interrupted checkpoint: ${interrupted.join(", ") || "none"}`);

  const dedup = join(root, "dedup");
  const token = randomUUID();
  const secret = randomUUID();
  const report = recorder(dedup, { scrub: (text) => redact(text, token), stderr: [], request: async () => Buffer.alloc(0) });
  for (const ms of [150, 275]) {
    await report.record("supervisor", category, `Health ${randomUUID()} took ${ms} ms (${token})\npassword=${secret}`);
  }
  const rows = JSON.parse(await read(dedup, "latest_incidents.json"));
  assert.equal(rows.length, 1);
  assert.equal(rows[0].occurrences, 2);
  for (const text of [await read(dedup, "REPAIR_PROMPT.md"), JSON.stringify(rows)]) {
    assert(!text.includes(token) && !text.includes(secret), "Artifact leaked a canary secret");
    assert.match(text, /\[REDACTED\]/);
  }
  console.log("OK: five MSK phases; incident fingerprint dedup (2 → 1); zero secret canary leaks");
} finally {
  await rm(root, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
}