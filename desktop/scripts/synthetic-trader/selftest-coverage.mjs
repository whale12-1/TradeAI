import assert from "node:assert/strict";
import { test } from "node:test";
import { CoverageTracker, loadMatrix, parseTiers, ScenarioRegistry, validateMatrix } from "./coverage.mjs";
import { personas } from "./personas.mjs";
import { coreUiScenarios } from "./scenarios/t1-core-ui.mjs";
import { cashAssetScenarios } from "./scenarios/t2-assets.mjs";
import { workspaceDockviewScenario } from "./scenarios/t3-workspaces-dockview.mjs";
import { copilotUiScenario } from "./scenarios/t3-copilot-ui.mjs";
import { settingsDialogsScenario } from "./scenarios/t4-settings-dialogs.mjs";
import { modulesProfilesScenario } from "./scenarios/t4-modules-profiles.mjs";
import { sdkExtensionsScenario } from "./scenarios/t4-sdk-extensions.mjs";
import { chartDrawingsScenario } from "./scenarios/t3-chart-drawings.mjs";
import { chartControlsScenario } from "./scenarios/t3-chart-controls.mjs";
import { tearOffRedockScenario } from "./scenarios/t3-tearoff-redock.mjs";

const matrix = loadMatrix();
const scenarios = [...coreUiScenarios, ...cashAssetScenarios, ...personas, workspaceDockviewScenario, tearOffRedockScenario, chartControlsScenario, chartDrawingsScenario, copilotUiScenario, settingsDialogsScenario, modulesProfilesScenario, sdkExtensionsScenario];

test("inventory validates and every implemented entry has exactly one binding", () => {
  assert.doesNotThrow(() => new ScenarioRegistry(matrix, scenarios));
  for (const invalid of [
    [...matrix, matrix[0]], [{ ...matrix[0], extra: true }], [{ ...matrix[0], asset_class: undefined }],
    [{ ...matrix[0], modes: ["tinvest_live"] }], [{ ...matrix[0], tier: "T5" }],
    [{ ...matrix[0], implemented: "false" }], [{ ...matrix[0], required_evidence: "sandbox_fill_confirmed" }],
  ]) assert.throws(() => validateMatrix(invalid), /Invalid coverage entry/);
  assert.throws(() => new ScenarioRegistry(matrix, []), /Unbound check/);
  assert.throws(() => new ScenarioRegistry(matrix, [...scenarios, scenarios[0]]), /Invalid scenario binding/);
});

test("default rotation, explicit tier filter, and mode skips", () => {
  const registry = new ScenarioRegistry(matrix, scenarios);
  const tracker = new CoverageTracker(matrix, "paper");
  const names = (cycle, tiers) => registry.schedule(cycle, parseTiers(tiers), "paper", tracker).map(({ name }) => name);
  const core = ["core_ui_preview", "core_ui_ticket_dom", "core_ui_execution", "scalper", "swing_risk", "chaos_security"];
  const withAssets = [...core.slice(0, 3), ...cashAssetScenarios.map(({ name }) => name), ...core.slice(3)];
  assert.deepEqual(names(0), withAssets);
  assert.deepEqual(names(1), [...core.slice(0, -1), "analyst_multiwindow", "chaos_security", "workspaces_dockview", "tearoff_redock", "chart_controls", "chart_drawings", "copilot_ui"]);
  assert.deepEqual(names(2), [...core, "settings_dialogs", "modules_profiles", "sdk_extensions"]);
  assert.deepEqual(names(3), withAssets);
  assert.deepEqual(names(4, "T3_SURFACES"), ["analyst_multiwindow", "workspaces_dockview", "tearoff_redock", "chart_controls", "chart_drawings", "copilot_ui"]);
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

test("explicit asset tier rotates in sandbox and preserves a scenario's concrete skip", async () => {
  const core = { ...matrix[0], id: "core", tier: "T1_CORE", implemented: true };
  const asset = { ...core, id: "asset", tier: "T2_ASSETS" };
  const entries = [core, asset];
  class AssetScenario {
    name = "asset";
    ids = ["asset"];
    async run({ coverage }) {
      coverage.start(this.ids[0]);
      coverage.skip(this.ids[0], "RFUD: FORTS clearing");
    }
  }
  const registry = new ScenarioRegistry(entries, [
    { name: "core", ids: ["core"], run: async ({ coverage }) => coverage.pass("core") },
    new AssetScenario(),
  ]);
  const tiers = parseTiers("T1_CORE,T2_ASSETS");
  const sandbox = new CoverageTracker(entries, "tinvest_sandbox");
  const paper = new CoverageTracker(entries, "paper");
  assert.deepEqual(registry.schedule(1, tiers, "paper", paper).map(({ name }) => name), ["core", "asset"]);
  const first = registry.schedule(0, tiers, "tinvest_sandbox", sandbox);
  assert.deepEqual(first.map(({ name }) => name), ["core", "asset"]);
  for (const scenario of first) await scenario.run({});
  assert.deepEqual(registry.schedule(1, tiers, "tinvest_sandbox", sandbox).map(({ name }) => name), ["core"]);
  assert.deepEqual(sandbox.report().entries[1].attempts, [
    { cycle: 1, status: "SKIP", skip_reason: "RFUD: FORTS clearing" },
    { cycle: 2, status: "SKIP", skip_reason: "tier_not_scheduled" },
  ]);
  assert.equal(sandbox.report().entries[1].skip_reason, "RFUD: FORTS clearing");
  assert.deepEqual(sandbox.report().counts, { PASS: 1, FAIL: 0, SKIP: 1, UNCOVERED: 0 });
});