# Before you build: a daily report of what the queue did

1. **Outcome check.** After local midnight, the first maintain tick writes `reports/daily/<yesterday>.md` and `reports/daily/latest.md` in the queue repo and commits them through `git_sync`, once per day. A test with a fake clock and a fixture queue asserts the file's sections and that a second tick the same day writes nothing.
2. **True constraints.**
   - At least daily, the owner can see what was done. Source: "at least daily, give me a way to see, as a report, what you have done" (decision `2026-12-04-queue-claims-on-with-daily-report-and-credit-care`).
   - No Claude run and no network beyond the queue's own push. Source: "be very careful about not unnecessarily using up lots of my Claude credits".
   - Facts only, each with its link: a done brief lists its evidence or `settle_with`; nothing is summarised by a model. Source: the queue's done guard (a close needs evidence).
   - Generic code: the plugin is public, so no owner names or paths in it.
3. **Check first.** The report builder is a pure function of the queue files and a date; tests come first.
4. **Exists already.** Grepped `closed.jsonl`, `last-run`, `maintain/runs`, `maintain-runs`, `report`. Reused: `closed.jsonl` (every move with reason and evidence), `RunLedger` records, run logs, `git_sync`. No daily report exists.
5. **Cheapest experiment.** The first real report on GitHub after midnight, checked against `closed.jsonl` counts.
6. **Waiting.** None.
7. **Interface.** `scripts/daily_report.py` (`build(root, day) -> str`, `write(root, day)`), called from the tick; new optional `[report] daily = true`.
8. **Cost.** Zero Claude credits; one commit a day.
9. **Risk tier.** Low: additive files in the queue repo.
10. **Capture.** Tests; the report itself carries each run's cost, so credit use is visible daily.
