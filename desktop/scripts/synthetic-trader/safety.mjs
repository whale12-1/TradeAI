import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";
import { parseTiers, TIERS } from "./coverage.mjs";

export const desktopDir = fileURLToPath(new URL("../../", import.meta.url));
export const backendDir = resolve(desktopDir, "../backend");

export class LiveLockError extends Error {}

export function assertLocalLock(mode, env = process.env) {
  if (!["paper", "tinvest_sandbox"].includes(mode) ||
      ![undefined, "", "paper", "tinvest_sandbox"].includes(env.TRADECURSOR_BROKER_MODE?.trim().toLowerCase()) ||
      ![undefined, "", "false", "0", "no", "off"].includes(env.TRADECURSOR_ALLOW_LIVE_TRADING?.trim().toLowerCase())) {
    throw new LiveLockError("Live Lock: разрешены только paper и tinvest_sandbox без разрешения LIVE.");
  }
}

export function assertRemoteLock(health, mode) {
  assertLocalLock(mode);
  if (health?.broker_mode !== mode || health?.live_trading_enabled !== false) {
    const brokerMode = ["paper", "tinvest_sandbox", "tinvest_readonly", "tinvest_live"].includes(health?.broker_mode)
      ? health.broker_mode : health?.broker_mode == null ? String(health?.broker_mode) : "<invalid>";
    const liveEnabled = typeof health?.live_trading_enabled === "boolean" || health?.live_trading_enabled == null
      ? String(health?.live_trading_enabled) : "<invalid>";
    throw new LiveLockError(`Live Lock: сервер не подтвердил ожидаемый режим ${mode} и отключённый LIVE (broker_mode=${brokerMode}, live_trading_enabled=${liveEnabled}).`);
  }
  return health;
}

export function options(args = process.argv.slice(2)) {
  const { values, tokens } = parseArgs({ args, tokens: true, options: {
    mode: { type: "string", default: "paper" },
    cycles: { type: "string", default: "0" },
    tiers: { type: "string" },
    "duration-min": { type: "string", default: "0" },
    "respect-moex-hours": { type: "boolean" },
    "ignore-hours": { type: "boolean" },
    "backend-port": { type: "string", default: "8791" },
    "vite-port": { type: "string", default: "1431" },
    "attach-existing": { type: "boolean" },
    "watchdog-ms": { type: "string", default: "15000" },
    "cycle-pause-sec": { type: "string" },
    "reports-dir": { type: "string", default: resolve(desktopDir, "../qa_reports") },
    headless: { type: "boolean" },
    headed: { type: "boolean" },
  } });
  // Reject an unsafe mode even if a later flag would override it.
  for (const token of tokens) if (token.name === "mode") assertLocalLock(token.value);
  assertLocalLock(values.mode);
  const integer = (name, min, max) => {
    const value = Number(values[name]);
    if (!/^\d+$/.test(values[name]) || !Number.isSafeInteger(value) || value < min || value > max) {
      throw new Error(`Invalid --${name}`);
    }
    return value;
  };
  const backendPort = integer("backend-port", 1, 65535);
  const vitePort = integer("vite-port", 1, 65535);
  if ([backendPort, vitePort].includes(8765) || backendPort === vitePort) {
    throw new Error("QA requires two distinct ports other than 8765");
  }
  if (values["respect-moex-hours"] && values["ignore-hours"]) throw new Error("Conflicting schedule flags");
  if (values.headed && values.headless) throw new Error("Conflicting browser flags");
  const tiers = parseTiers(values.tiers);
  return {
    mode: values.mode, backendPort, vitePort,
    tiers,
    fullPaperMatrix: values.mode === "paper" && values.tiers !== undefined && tiers.length === TIERS.length,
    cycles: integer("cycles", 0, Number.MAX_SAFE_INTEGER),
    durationMin: integer("duration-min", 0, 1440),
    watchdogMs: integer("watchdog-ms", 1, 300_000),
    cyclePauseMs: 1000 * (values["cycle-pause-sec"] === undefined
      ? (values.mode === "tinvest_sandbox" ? 30 : 0) : integer("cycle-pause-sec", 0, 3600)),
    respectHours: values["respect-moex-hours"] || (!values["ignore-hours"] && values.mode === "tinvest_sandbox"),
    attachExisting: Boolean(values["attach-existing"]),
    reportsDir: resolve(values["reports-dir"]),
    headless: !values.headed,
  };
}