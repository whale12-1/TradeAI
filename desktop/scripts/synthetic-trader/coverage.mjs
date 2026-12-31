import { readFileSync } from "node:fs";

export const TIERS = ["T1_CORE", "T2_ASSETS", "T3_SURFACES", "T4_CONFIG"];
const MODES = ["paper", "tinvest_sandbox"];
const EVIDENCE = ["ui", "api", "ui+api", "sandbox_fill_confirmed"];
const TEXT_FIELDS = ["id", "surface_id", "action", "selector_or_gesture", "expected_outcome"];
const KEYS = new Set([...TEXT_FIELDS, "tier", "modes", "asset_class", "required_evidence", "implemented"]);
const text = (value) => typeof value === "string" && value.trim().length > 0;

export function validateMatrix(entries) {
  if (!Array.isArray(entries) || !entries.length) throw new Error("Empty or invalid coverage matrix");
  const ids = new Set();
  for (const entry of entries) {
    if (!entry || Object.keys(entry).length !== KEYS.size || Object.keys(entry).some((key) => !KEYS.has(key)) ||
        TEXT_FIELDS.some((key) => !text(entry[key])) || ids.has(entry.id) || !TIERS.includes(entry.tier) ||
        !Array.isArray(entry.modes) || !entry.modes.length || new Set(entry.modes).size !== entry.modes.length ||
        entry.modes.some((mode) => !MODES.includes(mode)) || !(entry.asset_class === null || text(entry.asset_class)) ||
        typeof entry.implemented !== "boolean" || !EVIDENCE.includes(entry.required_evidence) ||
        (entry.required_evidence === "sandbox_fill_confirmed" && (entry.modes.length !== 1 || entry.modes[0] !== "tinvest_sandbox"))) {
      throw new Error(`Invalid coverage entry: ${entry?.id ?? "<missing>"}`);
    }
    ids.add(entry.id);
  }
  return entries;
}

export const loadMatrix = () => validateMatrix(JSON.parse(readFileSync(new URL("./coverage_matrix.json", import.meta.url), "utf8")));

export function parseTiers(value) {
  if (value === undefined) return [...TIERS];
  const tiers = value.split(",");
  if (new Set(tiers).size !== tiers.length || tiers.some((tier) => !TIERS.includes(tier))) throw new Error("Invalid --tiers");
  return tiers;
}

export class ScenarioRegistry {
  constructor(matrix, scenarios) {
    this.matrix = new Map(validateMatrix(matrix).map((entry) => [entry.id, entry]));
    this.scenarios = scenarios;
    const bound = new Set();
    for (const { name, ids, run } of scenarios) {
      if (!text(name) || typeof run !== "function" || !ids.length) throw new Error("Invalid scenario");
      for (const id of ids) {
        if (!this.matrix.get(id)?.implemented || bound.has(id)) throw new Error(`Invalid scenario binding: ${id}`);
        bound.add(id);
      }
      if (new Set(ids.map((id) => this.matrix.get(id).tier)).size !== 1) throw new Error(`Mixed tiers: ${name}`);
    }
    for (const entry of matrix) if (entry.implemented && !bound.has(entry.id)) throw new Error(`Unbound check: ${entry.id}`);
  }

  schedule(cycle, tiers, mode, tracker, { fullPaperMatrix = false } = {}) {
    const rotating = tiers.filter((tier) => tier !== "T1_CORE");
    const selected = new Set(tiers.includes("T1_CORE") ? ["T1_CORE"] : []);
    // Do not turn asset coverage into a per-cycle sandbox workload just
    // because T2_ASSETS is the only requested rotating tier.
    const slots = mode === "tinvest_sandbox" && rotating.length === 1 && rotating[0] === "T2_ASSETS"
      ? 2 : rotating.length;
    const rotatingTier = rotating[cycle % slots];
    if (rotatingTier) selected.add(rotatingTier);
    if (fullPaperMatrix && mode === "paper") for (const tier of tiers) selected.add(tier);
    return this.scenarios.flatMap((scenario) => {
      const { name, ids } = scenario;
      const eligible = ids.filter((id) => {
        const entry = this.matrix.get(id);
        const reason = !entry.modes.includes(mode) ? "mode_not_supported"
          : !tiers.includes(entry.tier) ? "tier_not_requested"
            : !selected.has(entry.tier) ? "tier_not_scheduled" : null;
        if (reason) tracker.record(id, cycle, "SKIP", reason);
        return !reason;
      });
      if (!eligible.length) return [];
      const pending = new Set(eligible);
      let active;
      const finish = (id, status, reason) => {
        if (!ids.includes(id)) throw new Error(`Unbound checkpoint: ${id}`);
        if (!eligible.includes(id)) return;
        if (!pending.has(id)) throw new Error(`Duplicate checkpoint: ${id}`);
        tracker.record(id, cycle, status, reason);
        pending.delete(id);
        if (active === id) active = undefined;
      };
      return [{ name, run: async (context) => {
        try {
          await scenario.run({ ...context, coverage: {
            start: (id) => { if (eligible.includes(id)) active = id; },
            pass: (id) => finish(id, "PASS"),
            skip: (id, reason) => finish(id, "SKIP", reason),
            enabled: (id) => eligible.includes(id),
          } });
          if (pending.size) throw new Error(`Missing checkpoints: ${[...pending].join(", ")}`);
        } catch (error) {
          if (active && pending.has(active)) finish(active, "FAIL");
          for (const id of pending) finish(id, "SKIP", "scenario_interrupted");
          throw error;
        }
      } }];
    });
  }
}

export class CoverageTracker {
  constructor(matrix, mode) {
    this.mode = mode;
    this.results = new Map(validateMatrix(matrix).map((entry) => [entry.id, { ...entry, attempts: [] }]));
  }

  record(id, cycle, status, skip_reason) {
    const result = this.results.get(id);
    if (!result?.implemented || !["PASS", "FAIL", "SKIP"].includes(status) ||
        (status === "SKIP" ? !text(skip_reason) : !result.modes.includes(this.mode))) throw new Error(`Invalid coverage result: ${id}`);
    result.attempts.push({ cycle: cycle + 1, status, ...(status === "SKIP" ? { skip_reason } : {}) });
  }

  report() {
    const counts = { PASS: 0, FAIL: 0, SKIP: 0, UNCOVERED: 0 };
    const entries = [...this.results.values()].map((entry) => {
      const { attempts } = entry;
      // A later successful retry must not hide an earlier failure.
      const status = ["FAIL", "PASS", "SKIP"].find((value) => attempts.some((attempt) => attempt.status === value)) ?? "UNCOVERED";
      counts[status] += 1;
      const skip = status === "SKIP" && ([...attempts].reverse().find(({ skip_reason }) => skip_reason !== "tier_not_scheduled") ?? attempts.at(-1));
      return { ...entry, attempts: [...attempts], status, ...(skip ? { skip_reason: skip.skip_reason } : {}) };
    });
    const implemented = entries.filter((entry) => entry.implemented).length;
    const summary = `Coverage: ${implemented}/${entries.length} implemented (${counts.PASS} PASS, ${counts.FAIL} FAIL, ${counts.SKIP} SKIP, ${counts.UNCOVERED} UNCOVERED)`;
    return { mode: this.mode, summary, implemented, total: entries.length, counts, entries };
  }

  async write(atomic) {
    const report = this.report();
    await atomic("coverage_report.json", JSON.stringify(report, null, 2));
    return report.summary;
  }
}