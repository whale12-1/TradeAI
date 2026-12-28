# Synthetic Trader coverage

`coverage_matrix.json` is the inventory. `implemented` describes whether a
runtime check exists, not whether it ran or passed. Bind each implemented ID to
one scenario in `ScenarioRegistry`; start the checkpoint before its assertions,
then record PASS only after its evidence is verified, or SKIP with a reason.
Do not label API calls as UI actions or infer a sandbox fill from paper results.

From `desktop/`:

```powershell
npm run qa:selftest:coverage
npm run qa:soak:paper -- --reports-dir=../qa_reports/stage32a-paper
```

The default runs T1 every cycle and rotates T2 → T3 → T4 in order. A listed tier
with no runnable checks still occupies its slot. `--tiers=T1_CORE,T3_SURFACES`
runs both each cycle; omitting T1 explicitly disables its personas, not the
supervisor safety checks. Run the watchdog self-test separately from the soak:
both use the same default ports.

`coverage_report.json` includes the matrix rows, mode, status and cycle attempts;
the summary also appears in `session_summary.json`. FAIL takes precedence over
PASS across retries; PASS takes precedence over SKIP. Checks with no recorded
attempt are UNCOVERED. Mode-incompatible and unscheduled implemented checks are
SKIP, not PASS. Keep the incident report alongside coverage: infrastructure or
cleanup failures can occur outside a coverage checkpoint.