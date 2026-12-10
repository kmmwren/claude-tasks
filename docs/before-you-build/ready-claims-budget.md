# Before you build: maintain claims ready briefs under a run budget

1. **Outcome check.** With `claim_ready = true`, a tick claims the top-ranked ready brief (`prioritise.rank` order) whose `autonomy` is exactly `full` and that passes `readiness`, and starts one headless run for it. A tick claims nothing, and reports why, when any budget gate refuses. Tests drive each gate with a fake clock, fake pressure file and fake spawn.
2. **True constraints.**
   - At most one claim per `claim_spacing_minutes` (30) and `max_runs_per_day` (48) runs per local day, counting wake and ready runs together. Source: the owner's answer A to q-25a709427d19 (decision `2026-12-04-queue-claims-on-with-daily-report-and-credit-care`).
   - No claim unless the pressure file reads an allowed level, no kill switch is engaged, and `has_capacity` is true. Source: the same answer ("only while laptop load is normal") and "be very careful about not unnecessarily using up lots of my Claude credits".
   - Only `autonomy: full`; a missing field is not consent. Source: answer A ("only for `autonomy: full` briefs").
   - One brief per maintain-started run: action-task does not chain when `CLAUDE_ANY_CALLER=claude-tasks-maintain`. Source: credit care; chaining is `skills/action-task/SKILL.md` "carry on into the next runnable brief".
   - Defaults keep today's behaviour for other queues: `claim_ready = false`, no daily cap, no spacing, no pressure file. Source: the plugin is public and generic.
3. **Check first.** Tests for each gate are written before the gates.
4. **Exists already.** Grepped `rank`, `readiness`, `has_capacity`, `RunLedger`, `Claimer`, `kill-switch`. Reused: `prioritise.rank`, `readiness`, `maintain_capacity.has_capacity`, `RunLedger`, `Claimer`, `LastRun`. Missing: a ready-brief candidate source and a budget in front of `_claim_and_run`.
5. **Cheapest experiment.** Turn it on with the cap and watch one day's run records and the daily report.
6. **Waiting.** None: the owner answered; ships direct to main.
7. **Interface.** New optional `[maintain]` keys: `claim_ready`, `max_runs_per_day`, `claim_spacing_minutes`, `pressure_file`, `pressure_allowed`, `stop_files`. Additive only.
8. **Cost.** Each run is one `claude -p` on the subscription; at most 48 a day by construction, and `--output-format json` in `run_args` records each run's cost in its log for the daily report.
9. **Risk tier.** Low: config-gated, reversible by setting `max_claims_per_tick = 0`.
10. **Capture.** The gates are tests; refusals are report lines in `maintain/last-run`, which the daily report reads.
