import assert from "node:assert/strict";
import { test } from "node:test";
import { CoverageTracker, loadMatrix, parseTiers, ScenarioRegistry, validateMatrix } from "./coverage.mjs";
import { personas } from "./personas.mjs";

const matrix = loadMatrix();

test("inventory validates and every implemented entry has exactly one binding", () => {
  assert.doesNotThrow(() => new ScenarioRegistry(matrix, personas));
  for (const invalid of [
    [...matrix, matrix[0]], [{ ...matrix[0], extra: true }], [{ ...matrix[0], asset_class: undefined }],
    [{ ...matrix[0], modes: ["tinvest_live"] }], [{ ...matrix[0], tier: "T5" }],
    [{ ...matrix[0], implemented: "false" }], [{ ...matrix[0], required_evidence: "sandbox_fill_confirmed" }],
  ]) assert.throws(() => validateMatrix(invalid), /Invalid coverage entry/);
  assert.throws(() => new ScenarioRegistry(matrix, []), /Unbound check/);
  assert.throws(() => new ScenarioRegistry(matrix, [...personas, personas[0]]), /Invalid scenario binding/);
});

test("default rotation, explicit tier filter, and mode skips", () => {
  const registry = new ScenarioRegistry(matrix, personas);
  const tracker = new CoverageTracker(matrix, "paper");
  const names = (cycle, tiers) => registry.schedule(cycle, parseTiers(tiers), "paper", tracker).map(({ name }) => name);
  const core = ["scalper", "swing_risk", "chaos_security"];
  assert.deepEqual(names(0), core);
  assert.deepEqual(names(1), ["scalper", "swing_risk", "analyst_multiwindow", "chaos_security"]);
  assert.deepEqual(names(2), core);
  assert.deepEqual(names(3), core);
  assert.deepEqual(names(4, "T3_SURFACES"), ["analyst_multiwindow"]);
  assert.deepEqual(names(5, "T1_CORE"), core);
  assert.throws(() => parseTiers("T1_CORE,T1_CORE"), /Invalid --tiers/);
  assert.throws(() => parseTiers(""), /Invalid --tiers/);
  assert.equal(tracker.report().entries.find(({ id }) => id === "sandbox-sber-fill").skip_reason, "mode_not_supported");
});

test("failures survive retries; later checks are skipped; report is serialized", async () => {
  const entries = matrix.slice(0, 4).map((entry, index) => ({ ...entry, implemented: index < 3 }));
  const [first, second, third] = entries.map(({ id }) => id);
  const tracker = new CoverageTracker(entries, "paper");
  const registry = new ScenarioRegistry(entries, [{ name: "example", ids: [first, second, third], run: async ({ coverage }) => {
    coverage.start(first);
    coverage.pass(first);
    coverage.start(second);
    throw new Error("assertion failed");
  } }]);
  await assert.rejects(registry.schedule(0, parseTiers(), "paper", tracker)[0].run({}), /assertion failed/);
  tracker.record(second, 1, "PASS");
  assert.throws(() => tracker.record(third, 1, "SKIP"), /Invalid coverage result/);
  let written;
  const summary = await tracker.write(async (name, text) => {
    assert.equal(name, "coverage_report.json");
    written = JSON.parse(text);
  });
  assert.equal(summary, "Coverage: 3/4 implemented (1 PASS, 1 FAIL, 1 SKIP, 1 UNCOVERED)");
  assert.deepEqual(written.entries.map(({ status }) => status), ["PASS", "FAIL", "SKIP", "UNCOVERED"]);
  assert.equal(written.entries[2].skip_reason, "scenario_interrupted");
  assert.equal(written.entries[1].attempts.length, 2);
});