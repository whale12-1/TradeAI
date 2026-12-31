import { spawn, execFile } from "node:child_process";
import { randomBytes } from "node:crypto";
import { mkdtemp, rename, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { once } from "node:events";
import { setTimeout as sleep } from "node:timers/promises";
import { promisify } from "node:util";
import { assertRemoteLock, backendDir, desktopDir, LiveLockError } from "./safety.mjs";

const exec = promisify(execFile);
const python = join(backendDir, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");

export async function probeMoexIss() {
  // Use the same strict TLS context as the backend, including Windows truststore.
  const code = `
import urllib.error
import urllib.request
from src.core.tls import configure_windows_truststore, create_ssl_context

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

configure_windows_truststore()
opener = urllib.request.build_opener(
    NoRedirect(), urllib.request.HTTPSHandler(context=create_ssl_context())
)
try:
    request = urllib.request.Request(
        "https://iss.moex.com/iss/index.json", headers={"User-Agent": "TradeCursor-QA"}
    )
    with opener.open(request, timeout=15) as response:
        if response.status != 200:
            print(f"HTTP {response.status}")
except urllib.error.HTTPError as error:
    print(f"HTTP {error.code}")
except OSError as error:
    reason = getattr(error, "reason", error)
    print(f"{type(reason).__name__}: {reason}")
`;
  let stdout;
  try {
    ({ stdout } = await exec(python, ["-c", code], { cwd: backendDir, windowsHide: true, timeout: 20_000 }));
  } catch (error) {
    throw new Error(`MOEX ISS HTTPS probe ${error.killed ? "timed out after 20s" : "could not run; check the backend Python environment"}`);
  }
  if (stdout.trim()) {
    throw new Error(`MOEX ISS HTTPS (iss.moex.com/iss/index.json): ${stdout.trim()}. Check DNS, proxy and trusted CA configuration.`);
  }
}

export async function requireSandboxToken() {
  if (process.platform !== "win32") throw new Error("Проверка DPAPI требует Windows.");
  // The token never crosses the subprocess boundary, even in stdout or stderr.
  const code = [
    "import sys",
    "from keyring.backends.Windows import WinVaultKeyring",
    "from src.core.vault import KeyringVault, vault_key_for_mode",
    "from src.domain.models import BrokerMode",
    "import keyring",
    "keyring.set_keyring(WinVaultKeyring())",
    "sys.exit(0 if KeyringVault().has_token(vault_key_for_mode(BrokerMode.TINVEST_SANDBOX)) else 3)",
  ].join("\n");
  try {
    await exec(python, ["-c", code], { cwd: backendDir, windowsHide: true, timeout: 10_000 });
  } catch (error) {
    if (error.code === 3) throw new Error("Токен T-Invest Sandbox не найден в хранилище Windows.");
    throw new Error("Не удалось проверить хранилище Windows. Проверьте окружение Python проекта.");
  }
}

export function redact(text, token) {
  let clean = String(text);
  if (token) clean = clean.replaceAll(token, "[REDACTED]");
  return clean
    .replace(/(?:authorization|(?:x[-_]session[-_]token)|[\w-]*(?:token|secret|api[_-]?key|password))["']?\s*[:=][^\r\n]*/gi, "[REDACTED]")
    .replace(/\b(?:Bearer\s+\S+|t\.[\w.-]{10,}|\d{6,}:[\w-]{20,})/gi, "[REDACTED]")
    .replace(/(https?:\/\/)[^/\s@]+@/gi, "$1[REDACTED]@");
}

async function requireFreePort(port) {
  const socket = createServer();
  socket.listen(port, "127.0.0.1");
  await once(socket, "listening");
  await new Promise((resolve) => socket.close(resolve));
}

export async function browserLaunch(headless) {
  const { chromium } = await import("@playwright/test");
  for (const channel of ["chrome", "msedge", undefined]) {
    try { return await chromium.launch({ channel, headless, timeout: 15_000 }); } catch { /* Try next installation. */ }
  }
  throw new Error("Playwright: установите Chrome или Microsoft Edge.");
}

export function createRuntime(config) {
  const { mode, attachExisting, backendPort, vitePort } = config;
  const apiUrl = `http://127.0.0.1:${backendPort}`;
  const appUrl = `http://127.0.0.1:${vitePort}`;
  const token = attachExisting ? process.env.TRADECURSOR_SESSION_TOKEN : randomBytes(32).toString("hex");
  if (!token) throw new Error("Attach requires an authenticated isolated QA instance.");
  const scrub = (text) => redact(text, token);
  const children = new Map();
  const stderr = [];
  let dir;

  function run(label, executable, args, cwd, env) {
    const child = spawn(executable, args, { cwd, env, windowsHide: true, stdio: ["ignore", "ignore", "pipe"] });
    const state = { child, exited: false };
    children.set(label, state);
    let pending = "";
    const line = (value) => {
      stderr.push(`${label}: ${scrub(value).slice(0, 1500)}`);
      if (stderr.length > 40) stderr.shift();
    };
    child.stderr.setEncoding("utf8");
    child.stderr.on("data", (chunk) => {
      pending += chunk;
      const lines = pending.split(/\r?\n/);
      pending = lines.pop();
      for (const value of lines) line(value);
      if (pending.length > 16384) pending = "[oversized stderr line omitted]";
    });
    child.on("error", (error) => { state.exited = true; line(error.code ?? "spawn failed"); });
    child.on("exit", () => { state.exited = true; });
    child.on("close", () => { if (pending) line(pending); });
  }

  function ensureChildren() {
    for (const [name, state] of children) if (state.exited) throw new Error(`${name} process exited`);
  }

  async function request(path, { method = "GET", body, headers, expected = [], binary = false, timeout = 10_000, signal } = {}) {
    const timeoutSignal = AbortSignal.timeout(timeout);
    const response = await fetch(`${apiUrl}/api/v1${path}`, {
      method, redirect: "error", signal: signal ? AbortSignal.any([signal, timeoutSignal]) : timeoutSignal,
      headers: { "Content-Type": "application/json", ...headers, "X-Session-Token": token },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (expected.length ? !expected.includes(response.status) : !response.ok) {
      const detail = response.status === 409 ? (await response.json().catch(() => null))?.detail : undefined;
      if (!response.bodyUsed) await response.body?.cancel();
      throw Object.assign(new Error(`${method} ${path.split("?")[0]}: HTTP ${response.status}${typeof detail === "string" ? ` — ${scrub(detail).slice(0, 300)}` : ""}`), { status: response.status });
    }
    if (response.status === 204) return;
    return binary ? Buffer.from(await response.arrayBuffer()) : response.json();
  }
  const health = async (timeout, signal) => assertRemoteLock(await request("/diagnostics/soak-health", { timeout, signal }), mode);

  async function browserContext(browser) {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, serviceWorkers: "block" });
    await context.route(`${appUrl}/api/**`, async (route) => {
      // Stream through Vite; never send the session header to an external origin.
      await route.continue({ headers: { ...route.request().headers(), "x-session-token": token } });
    });
    const { default: WebSocket } = await import("ws");
    await context.routeWebSocket(`${appUrl.replace("http:", "ws:")}/ws/market?*`, (route) => {
      const url = new URL(`${apiUrl.replace("http:", "ws:")}/ws/market`);
      url.searchParams.set("ticker", new URL(route.url()).searchParams.get("ticker") ?? "SBER");
      const socket = new WebSocket(url, { headers: { "X-Session-Token": token } });
      socket.on("message", (data) => route.send(data.toString()));
      socket.on("close", () => route.close());
      socket.on("error", () => route.close());
      route.onClose(() => socket.close());
      route.onMessage((data) => { if (socket.readyState === WebSocket.OPEN) socket.send(data); });
    });
    context.setDefaultTimeout(10_000);
    return context;
  }

  async function start({ vite = true, signal } = {}) {
    if (!attachExisting) {
      await requireFreePort(backendPort);
      if (vite) await requireFreePort(vitePort);
      dir ??= await mkdtemp(join(tmpdir(), "tradecursor-qa-"));
      const serverArgs = mode === "paper"
        ? ["-c", [
          "import sys, uvicorn, json, os",
          "from decimal import Decimal",
          "from datetime import UTC, datetime, timedelta",
          "from pathlib import Path",
          "from src.api.app import create_app",
          "from src.core.config import Settings",
          "from src.core.vault import InMemoryVault",
          "from src.domain.models import Candle, Timeframe",
          "app = create_app(settings=Settings(_env_file=None), vault=InMemoryVault(), allow_live_moex=False)",
          "app.state.model_hub.get_inference_target = lambda: None",
          // These bars are synthetic chart evidence, never live market history.
          "anchor = datetime(2026, 12, 1, tzinfo=UTC)",
          "closes = [Decimal('2840.00') + i for i in range(11)]",
          "app.state.market_store.upsert_candles(Timeframe.D1, [Candle(ticker='IMOEX', timeframe=Timeframe.D1, ts=anchor+timedelta(days=i), open=p, high=p, low=p, close=p, volume=Decimal('0')) for i, p in enumerate(closes)])",
          // Offline candles for chart navigation, replay and companion panes.
          "chart_anchor = (anchor + timedelta(days=10)) - timedelta(hours=120)",
          "for symbol in ('SBER', 'IMOEXF', 'CNY'):",
          "    app.state.market_store.upsert_candles(Timeframe.H1, [Candle(ticker=symbol, timeframe=Timeframe.H1, ts=chart_anchor+timedelta(hours=i), open=p, high=p+1, low=p-1, close=p, volume=Decimal('100')) for i in range(120) for p in [Decimal('280')+Decimal(i)/100]])",
          // Keep price levels stable for resting-order gestures in disposable paper only.
          "tick = Path(os.environ['TRADECURSOR_DATA_DIR']) / 'qa-paper-tick.json'",
          "def apply_ticks(quotes, seq):",
          "    if not tick.exists(): return quotes",
          "    ticker, price = json.loads(tick.read_text())",
          "    if not any(q.ticker == ticker for q in quotes): return quotes",
          "    tick.unlink()",
          "    return [q.model_copy(update={'last_price': Decimal(price)}) if q.ticker == ticker else q for q in quotes]",
          "app.state.hub._apply_micro_ticks = apply_ticks",
          "uvicorn.run(app, host='127.0.0.1', port=int(sys.argv[1]), access_log=False)",
        ].join("\n"), String(backendPort)]
        : ["-m", "uvicorn", "src.api.app:app", "--host", "127.0.0.1", "--port", String(backendPort), "--no-access-log"];
      run("backend", python, serverArgs, backendDir, {
        ...process.env, TRADECURSOR_SESSION_TOKEN: token, TRADECURSOR_DEFAULT_BROKER_MODE: mode,
        TRADECURSOR_BROKER_MODE: mode, TRADECURSOR_ALLOW_LIVE_TRADING: "false",
        TRADECURSOR_DATA_DIR: dir, TRADECURSOR_SQLITE_PATH: join(dir, "qa.db"),
        TRADECURSOR_MARKET_DIR: join(dir, "market"), TRADECURSOR_BLACKBOX_DIR: join(dir, "blackbox"),
        TRADECURSOR_MODELS_DIR: join(dir, "models"), TRADECURSOR_BIN_DIR: join(dir, "bin"),
      });
    }
    const deadline = Date.now() + 90_000;
    let snapshot;
    while (!snapshot) {
      signal?.throwIfAborted();
      ensureChildren();
      try { snapshot = await health(); } catch (error) {
        if (attachExisting || error instanceof LiveLockError || Date.now() >= deadline) throw error;
        await sleep(500, undefined, { signal });
      }
    }
    if (vite && !attachExisting) {
      run("vite", process.execPath, [join(desktopDir, "node_modules/vite/bin/vite.js"), "--host", "127.0.0.1", "--port", String(vitePort), "--strictPort"], desktopDir,
        { ...process.env, VITE_PROXY_TARGET: apiUrl, VITE_API_BASE: "", VITE_SESSION_TOKEN: "", TRADECURSOR_SESSION_TOKEN: "" });
    }
    if (vite) {
      const until = Date.now() + 30_000;
      for (;;) {
        signal?.throwIfAborted();
        ensureChildren();
        try {
          const response = await fetch(appUrl, { redirect: "error", signal: AbortSignal.timeout(2000) });
          await response.body?.cancel();
          if (response.ok) break;
        } catch { /* Wait for Vite to listen. */ }
        if (Date.now() >= until) throw new Error("Vite startup timeout");
        await sleep(400, undefined, { signal });
      }
    }
    return snapshot;
  }

  async function stop({ removeData = false } = {}) {
    await Promise.all([...children.values()].map(async ({ child, exited }) => {
      if (exited || !child.pid) return;
      if (process.platform === "win32") {
        await exec("taskkill.exe", ["/PID", String(child.pid), "/T", "/F"], { windowsHide: true, timeout: 5000 })
          .catch(() => { child.kill(); });
      } else child.kill("SIGTERM");
      if (child.exitCode === null && child.signalCode === null) {
        await Promise.race([once(child, "exit"), sleep(5000).then(() => child.kill("SIGKILL"))]);
      }
    }));
    children.clear();
    if (removeData && dir) {
      await rm(dir, { recursive: true, force: true, maxRetries: 5 });
      dir = undefined;
    }
  }

  async function clearPaperNewsFixture() {
    if (mode !== "paper" || attachExisting || !dir) return;
    // Offline paper only: the preceding cycle's demo macro shock must not
    // spill over into the next cycle's independent execution checks.
    await health();
    await exec(python, ["-c", "import sqlite3, sys; db = sqlite3.connect(sys.argv[1]); db.execute('DELETE FROM news_items'); db.commit()",
      join(dir, "qa.db")], { cwd: backendDir, windowsHide: true, timeout: 10_000 });
  }

  async function paperTick(ticker, price) {
    if (mode !== "paper" || attachExisting || !dir) throw new Error("Isolated paper required");
    await health();
    const pending = join(dir, "qa-paper-tick.pending");
    await writeFile(pending, JSON.stringify([ticker, price]), { flag: "wx" });
    await rename(pending, join(dir, "qa-paper-tick.json"));
  }

  async function snapshotPaperTraderRules() {
    if (mode !== "paper" || attachExisting || !dir) throw new Error("Isolated paper required");
    await health();
    const db = join(dir, "qa.db");
    const code = [
      "import json, sqlite3, sys",
      "with sqlite3.connect(sys.argv[1]) as db:",
      "    if len(sys.argv) == 2:",
      "        print(json.dumps(db.execute('SELECT id, content_markdown, updated_at FROM trader_rules WHERE id=1').fetchone()))",
      "    else:",
      "        row = json.loads(sys.argv[2])",
      "        db.execute('DELETE FROM trader_rules WHERE id=1')",
      "        if row is not None:",
      "            db.execute('INSERT INTO trader_rules (id, content_markdown, updated_at) VALUES (?, ?, ?)', row)",
    ].join("\n");
    const invoke = (...args) => exec(python, ["-c", code, db, ...args], { cwd: backendDir, windowsHide: true, timeout: 10_000 });
    const { stdout } = await invoke();
    // PUT cannot restore the original revision timestamp or an absent singleton.
    return async () => { await invoke(stdout.trim()); };
  }

  return { request, health, start, stop, appUrl, apiUrl, scrub, stderr, ensureChildren, browserContext, clearPaperNewsFixture, paperTick, snapshotPaperTraderRules,
    isolatedPaper: mode === "paper" && !attachExisting,
    backendPid: () => children.get("backend")?.child.pid };
}

export function assertReconciled({ reconciliation }) {
  if (reconciliation?.status !== "OK" || !reconciliation.last_checked_utc ||
      reconciliation.orphan_orders_count !== 0 || reconciliation.position_drift_count !== 0) {
    throw new Error("Reconciliation did not confirm zero orphan orders and zero position drift.");
  }
}