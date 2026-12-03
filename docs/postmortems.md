# Postmortems

## 2026-12-03: close-finished fixer stalled (a0e0071508fc78287)

- **Waited on:** nothing external. Its diff (6 files, +598/-87) was written; it stopped producing output while running tests.
- **Why it was allowed to wait:** the brief carried nine review items and no single done-condition, so the agent had no point at which to stop and report.
- **Cause class:** an oversized subagent brief on a CPU-bound host (load 104 on 12 cores, Jamf Protect at about 340%), so each test run took minutes.
- **Fix:** resumed with a narrowed scope: three named test files run serially, ruff on the six changed files, and a `Done when:` line. The `warn-agent-brief-done-condition` dispatch hook already flags a brief with no done-condition.
