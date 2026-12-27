import { createHash } from "node:crypto";
import { mkdir, rename, writeFile } from "node:fs/promises";
import { join } from "node:path";

export function fingerprint(persona, category, message) {
  const normalized = message.toLowerCase().replace(/\b[0-9a-f]{8}-[0-9a-f-]{27}\b/g, "<id>")
    .replace(/\b\d+(?:\.\d+)?\s*(?:ms|mb)\b/g, "<metric>").replace(/\s+/g, " ").trim();
  return createHash("sha256").update(JSON.stringify([persona, category, normalized])).digest("hex").slice(0, 20);
}

export function recorder(dir, runtime) {
  const incidents = new Map();
  const atomic = async (name, text) => {
    const dst = join(dir, name);
    await writeFile(`${dst}.tmp`, text, "utf8");
    await rename(`${dst}.tmp`, dst);
  };
  async function flush() {
    await mkdir(dir, { recursive: true });
    await atomic("latest_incidents.json", JSON.stringify([...incidents.values()], null, 2));
    await atomic("REPAIR_PROMPT.md", [
      "# TradeCursor — QA handoff", "",
      "Воспроизведи открытые инциденты в изолированном paper. Добавь регрессионные тесты. Не изменяй frozen bots или Portable Alpha; не ослабляй Live Lock и AI-to-Money.", "",
      ...[...incidents.values()].map((row) => `- ${row.category} (${row.persona}, ${row.occurrences}): ${row.message.replace(/\s+/g, " ")} — ${row.artifacts.join(", ") || "нет доступных артефактов"}`),
      "",
    ].join("\n"));
  }
  async function record(persona, category, error, page) {
    const message = runtime.scrub(error instanceof Error ? error.message : error).slice(0, 2000);
    const id = fingerprint(persona, category, message);
    const time = new Date().toISOString();
    const existing = incidents.get(id);
    if (existing) {
      existing.occurrences += 1;
      existing.last_seen_utc = time;
    } else {
      const artifacts = [];
      const row = { id, persona, category, message, occurrences: 1, first_seen_utc: time, last_seen_utc: time,
        artifacts, stderr_tail: runtime.stderr.slice(-40).map(runtime.scrub) };
      incidents.set(id, row);
      await mkdir(join(dir, "artifacts"), { recursive: true });
      const png = `artifacts/${id}.png`;
      if (page && !page.isClosed() && category === "P1_PERSONA") {
        try {
          // Keep arbitrary account/settings text out of screenshot artifacts.
          await page.screenshot({ path: join(dir, png), fullPage: true, timeout: 3000,
            mask: [page.locator("body > *")] });
          artifacts.push(png);
        } catch { /* No screenshot from a crashed page. */ }
      }
      if (category === "P0_CRASH_RECOVERY") {
        const name = `artifacts/${id}-stderr.txt`;
        await writeFile(join(dir, name), row.stderr_tail.join("\n"));
        artifacts.push(name);
      }
      try {
        const zip = await runtime.request("/diagnostics/bundle.zip", { binary: true });
        if (zip.length <= 5 * 1024 * 1024 && zip.subarray(0, 2).toString() === "PK") {
          const name = `artifacts/${id}-bundle.zip`;
          await writeFile(join(dir, name), zip);
          artifacts.push(name);
        }
      } catch { /* Bundle is unavailable if the backend crashed. */ }
    }
    await flush();
  }
  return { record, flush, incidents, atomic };
}

export function monitorPage(page, noise) {
  page.on("console", (msg) => { if (msg.type() === "error") noise.push(`console.error: ${msg.text()}`); });
  page.on("pageerror", (error) => noise.push(`pageerror: ${error.message}`));
  page.on("response", (res) => {
    if (res.status() >= 400) noise.push(`HTTP ${res.status()} ${new URL(res.url()).pathname}`);
  });
}

export async function assertPage(page, noise) {
  if (noise.length) throw new Error(noise.splice(0).join(" | "));
  const issues = await page.evaluate(() => {
    const problems = [];
    const doc = document.documentElement;
    if (doc.scrollWidth !== doc.clientWidth || doc.scrollHeight !== doc.clientHeight) problems.push("docOverflow");
    const rect = (el) => el?.getBoundingClientRect();
    const inside = (a, b) => a && b && a.left >= b.left && a.right <= b.right && a.top >= b.top && a.bottom <= b.bottom;
    const header = document.querySelector("header");
    if (!header || rect(header).height > 40) problems.push("TopBar height");
    const options = rect(header?.querySelector('[data-testid="workspace-tab-ws_options"]'));
    if (!inside(options, rect(header?.querySelector("nav")))) problems.push("Опционы clipped or missing");
    const controls = Array.from(header?.querySelectorAll("button") ?? [], rect).filter((r) => r.width && r.height);
    if (controls.some((a, i) => controls.slice(i + 1).some((b) =>
      Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1 &&
      Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1))) problems.push("TopBar collision");
    const status = rect(document.querySelector('[data-testid="status-bar"]'));
    if (status?.height !== 24 || !inside(status, { left: 0, top: 0, right: innerWidth, bottom: innerHeight })) problems.push("StatusBar bounds");
    if (/\b(?:NaN|Infinity)\b/.test(document.body.innerText)) problems.push("Non-finite value in DOM");
    return problems;
  });
  if (issues.length) throw new Error(issues.join(" | "));
}

export function assertAccounting(health) {
  for (const key of ["equity_rub", "cash_rub"]) {
    if (typeof health[key] !== "string" || !/^-?\d+(?:\.\d+)?$/.test(health[key])) throw new Error(`Non-finite or missing ${key}`);
  }
}

export function memoryOracle() {
  let last;
  let low;
  return ({ process_rss_mb }) => {
    if (process_rss_mb === null) return false;
    const rss = Number(process_rss_mb);
    if (!Number.isFinite(rss)) return false;
    if (last === undefined || rss < last) low = rss;
    last = rss;
    return rss > 1500 || rss - low > 250;
  };
}