## 2026-12-04 a gh with no login is not a missing reference

Brief: `~/work-tasks/ready/triage-ghresolves-and-prstate-report-gh.md`.

1. **Outcome check.** Under launchd gh exits 4 asking for `gh auth login` / `GH_TOKEN`. `tests/test_triage_sources.py` proves `pr_state` returns `PrState.UNAUTHENTICATED` and `gh_resolves` returns None for that, and `tests/test_triage_promote.py` proves a brief citing such a source is not sent to search; each fails with its source line reverted.
2. **True constraints.** Capture stays fast and hygiene runs async (decisions/2026-11-17-capture-stays-fast-hygiene-runs-async.md), so triage must not drop, demote or search-stamp a brief for want of a token, and a tick never crashes: the answer is a value, not an exception.
3. **Check first.** Callers of `pr_state`: `unblock.merged_prs`, `triage_evidence.PrStates`, `triage_events.PrMerged.outlook`, `LiveSources`. All but `LiveSources` already read anything not OPEN/MERGED as "stays where it is".
4. **Already exists.** `exit_audit_checks.AUTH_MARKERS` on branch `exit-audit-gh-auth`; the marker list now lives once in `triage_sources.AUTH_MARKERS` / `is_auth_failure`, which that module already imports from.
5. **Cheapest experiment.** Fake `subprocess.run` with the real stderr and read what `LiveSources` answers.
6. **Waiting.** None.
7. **Interface.** `PrState.UNAUTHENTICATED`, `gh_resolves -> bool | None`, `LiveSources.unverified`, `Gate.unverified`. Additive.
8. **Cost.** None; one stderr line per process.
9. **Risk.** Low. An unverified source still never promotes a brief (fails closed).
10. **Capture.** The `infrastructure error` stderr line in the maintain log.

## 2026-12-04 superseded closes record their successor

Brief: `~/work-tasks/ready/superseded-closes-record-their-successor-in.md`.

1. **Outcome check.** `drain.py` stops reporting a brief closed with `transition.py move <id> done --superseded-by X` as "moved to done with no reference to the work" when X exists. `tests/test_drain.py` builds the closing frontmatter from `transition._closing_fields` and flags the brief only when its successor is missing; `tests/test_done_guard.py` proves the field is written and dropped on reopening, each test failing with its source line reverted.
2. **True constraints.** A brief reaching done must be checkable (decisions/2026-11-17-capture-stays-fast-hygiene-runs-async.md), and the drain numbers are what she reads (decisions/2026-12-03-drain-questions-reach-her-via-marvin-and-guided-session.md), so an honest supersession must not read as unreferenced.
3. **Check first.** In `~/work-tasks/done`, 60 briefs have `closed_reason: superseded` and 3 carry `superseded_by`.
4. **Already exists.** `transition._closing_fields`, `exit_basis.LEAVING_DONE`, `deps.parse_list` and `drain_evidence.has_reference`, which already reads `superseded_by`. The writer is extended to match the reader; the reader is unchanged.
5. **Cheapest experiment.** Move a scratch brief to done with `--superseded-by` and run `drain.py` over it.
6. **Waiting.** None; claude-tasks lands by direct push to main.
7. **Interface.** A `superseded_by: [a, b]` frontmatter key on superseded closes; no new flags. Additive.
8. **Cost.** One more frontmatter line per superseded close.
9. **Risk.** Low. The key is dropped when a brief leaves done, and the 57 existing superseded closes without it stay flagged until backfilled. Full autonomy.
10. **Capture.** The `done_without_reference` count in the `drain.py` health number and the tests.

## 2026-12-03 maintain can run promotion only

Brief: `~/work-tasks/in-progress/project-queue-hygiene-runs-from-maintain.md`.

1. **Outcome check.** With `[maintain] max_claims_per_tick = 0`, one tick runs a due DETERMINISTIC hygiene phase and claims or launches no ready brief. Done when `tests/test_maintain.py` proves it and fails with the config change reverted.
2. **True constraints.** Nothing counts as working until its outcome is proved (decisions/2026-12-03-queue-pipeline-failure-must-be-loud.md). Inbox to ready routing stays asynchronous (decisions/2026-11-17-capture-stays-fast-hygiene-runs-async.md). Parked automation returns only when used and proved (decisions/2026-12-03-park-unused-launchagents.md). Her words, 2026-12-03: "Stop everything that starts Python", "we don't need to run all of these tests every time", so only the maintain and hygiene test files run.
3. **Check first.** `test_maintain_state.py` (0 parses, -1 is rejected) and `test_maintain.py` (a tick with 0 claims).
4. **Already exists.** `MaintainSettings.load`, `_positive` (`maintain_config.py`), `Maintainer._claim_and_run`, and the hygiene phase split. Only the zero bound and an early return in `_work` are new.
5. **Cheapest experiment.** Set `max_claims = 0` in the test settings and read which phases the tick ran.
6. **Waiting.** None.
7. **Interface.** `max_claims_per_tick = 0` is now valid; negative values still warn and take the default. Additive.
8. **Cost.** A zero-claim tick skips the scan, probes and origin refresh, so it is cheaper than a normal tick.
9. **Risk.** Low: a queue that never sets 0 behaves as before. The hygiene phases still write to the queue as they already do.
10. **Capture.** The two tests, and the `drain.py` health number once a queue runs with 0.

## 2026-12-03 the inbox drain is measured, not assumed

Brief: `~/work-tasks/ready/inbox-backlog-drain-rate-in-work.md`.

1. **Outcome check.** `scripts/drain.py --root ~/work-tasks --json` prints `inbox`, `oldest_days`, `arrived_24h`, `left_24h` and `problem`, and exits 1 when `left_24h < arrived_24h` or `oldest_days` exceeds the age limit. All of these are counted from the queue's own git history and files. On the live queue it reads red today (1,073 in inbox, oldest 2026-10-08). The build is done only when the same command reads green on real ticks.
2. **True constraints.**
   - Briefs leave inbox at least as fast as they arrive, and the oldest inbox brief's age stays bounded. "It ran", exit 0 or a log line is not proof (her words, decisions/2026-12-03-queue-pipeline-failure-must-be-loud.md).
   - Capture stays fast; dedup, done-checks and routing run asynchronously (decisions/2026-11-17-capture-stays-fast-hygiene-runs-async.md).
   - No GitHub Actions (her words, 2026-12-03). The laptop is CPU-bound (load 89 on 12 cores, 2026-12-03). A no-Claude triage dry run costs 23 s of CPU (measured 2026-12-03).
   - Graceful degradation: a missing tool or PATH entry warns and falls back. No per-machine property (CLAUDE.md).
   - *Preference:* one `hygiene_interval_minutes` (240, `maintain_config.py:48`) for both phases. It is now an experiment: the deterministic phase needs no Claude capacity, so it gets its own interval.
3. **Check first.** `drain.py` and its tests come first, against a temporary git queue with adds and moves on known dates. Then a replay against `~/work-tasks` gives the red baseline.
4. **Already exists.**
   - `triage_brief.load_inbox`, and the `hygiene.Phase` split into DETERMINISTIC and JUDGEMENT (`hygiene.py:50-58`), whose freshness is `LastRun.fresh(now, self.interval)` (`hygiene.py:342-347`).
   - `RouterLaunch.env` (`triage_route.py:110`) returns None, so a detached `router land` inherits maintain's PATH (`/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin`). That PATH lacks the interpreter's own bin, which holds `uv`. This is the "make: uv: No such file" in router.log on 2026-11-30 and 2026-12-03.
5. **Cheapest experiment.** `triage.py --dry-run promote` without `--llm` promotes 0 of 1,073 inbox briefs. 461 of them have every field and declare dependencies. A subagent is counting which `Gate.passes` condition (`triage_promote.py:66-71`) holds them; its result decides the promotion change.
6. **Waiting.** None; claude-tasks lands by direct push to main.
7. **Interface.**
   - New: `drain.py [--root] [--json]`, exit 0 for green and 1 for a problem.
   - New: `[maintain] deterministic_interval_minutes`, which defaults to `hygiene_interval_minutes` when absent, so other queues keep their behaviour.
8. **Cost.** `drain.py` runs one `git log` over 24 h of the queue, well under a second. The deterministic phase at a 30-minute interval costs about 48 × 23 s of CPU a day, roughly 1.3 % of one core.
9. **Risk.** The metric is low risk because it is read-only. The cadence change is medium risk: it writes to the queue, but the code already runs every 4 h, so this only makes it more frequent. Agents build unreviewed, and this session reviews and ships.
10. **Capture.** The `drain.py` health number, read by a claude-config SessionStart hook and by `queue_freshness.py`, so a slow drain shows as a red number in the next session.

Open decisions (Assumed, for her to rule on): a 30-minute deterministic interval, and a 14-day limit on the age of the oldest inbox brief.


1. **Outcome check.** `check_deps.py` reports `duplicate-brief-id` for an id filed in two state folders of a queue or in two queues of one host repo (each queue reports its own briefs), and `--against REF` reports `lost-brief-id` for an id a ref filed that the queue no longer files. `tests/test_brief_ids.py` holds one test per behaviour, each failing when its check is disabled.
2. **True constraints.** "the most important thing is that I don't lose things" (2026-11-17-triage-never-loses-work.md): a silent drop is the failure to prevent. Checks only report; no script moves or rewrites a brief. A brief closed on purpose moves to done/, so an id vanishing from every folder is always a finding.
3. **Check first.** Real temporary git repos: two queues in one repo, and a merge stopped on rename/delete then resolved by deleting.
4. **Already exists.** `deps.load_queue` and `brief_id` parse every brief; `host_land.HostQueue` finds the host repo; the `duplicate-frontmatter-key` finding set the shape. The checks extend `check_deps`; `git_sync._rival_briefs` compares file names on the owned-repo push path only and is left alone.
5. **Cheapest experiment.** Run `check_deps.py` over a real host repo's queues and read the `duplicate-brief-id` rows.
6. **Waiting.** None.
7. **Interface.** `check_deps.py --against REF` (repeatable); two new finding kinds. Additive.
8. **Cost.** One `git ls-files` per queue check, plus one `git archive` per `--against` ref.
9. **Risk.** Low: read-only. A bad ref stops the check with a message rather than passing it.
10. **Capture.** The findings, and the daily dependency check that alerts Claude.

## 2026-11-25 triage asks the router at promotion

1. **Outcome check.** A brief triage promotes from inbox to ready that the router places in a project queue is routed there, in any queue mode, after triage commits, and triage then starts a detached `route.py land`; one the router cannot place stays in the general queue for the router's own judge, which alerts on it, and triage raises no routing alert. A brief the router has no view on (already routed, already judged) is promoted with no route and no alert. `tests/test_triage_routing.py` holds one test per behaviour.
2. **True constraints.** Capture stays a plain write: "I don't want to add lots of slowness at the time of doing handoff into inbox" (decisions/2026-11-17-capture-stays-fast-hygiene-runs-async.md), so routing runs only in the async triage. "the most important thing is that I don't lose things" (2026-11-17-triage-never-loses-work.md): an unsure brief stays in ready for the router's judge to alert on, never dropped or parked, and an absent or failing router leaves every brief where it is. One router, one registry: "one single source of truth" (2026-11-04-generic-tasks-fold-into-projects.md).
3. **Check first.** The plan from `route_plan.plan` (`moves`, `ambiguous`) is the contract, exercised against real queues in the tests.
4. **Already exists.** The plugin's own router (`route.py plan` and `apply`, the `route_*` modules) and `triage_alerts.py` (`AlertReason`, `Alert`, the ledger). Both are extended; triage re-implements neither the scoring nor the alert path.
5. **Cheapest experiment.** Run `route.py plan` over the live generic queue and read its `moves` and `ambiguous` rows.
6. **Waiting.** None.
7. **Interface.** `[routing]` and `[[route]]` in `tasks.toml` declare the routes; a queue with none routes nothing. Additive.
8. **Cost.** One `plan` call per triage run that promotes something; no model call.
9. **Risk.** Low: a failed plan or apply leaves the brief in ready/. The land runs detached and its output goes to `~/.claude/logs/claude-tasks-router.log`; a land that fails to start is a warning, and the router's own tick lands the route later.
10. **Capture.** `route_notice` in the run report and the router log.

## 2026-11-23 every brief declares its dependencies

1. **Outcome check.** `check_deps.py --root <queue>` exits 0 on every queue; it reports `undeclared` for a ready, in-progress or parked brief whose frontmatter has no `blocked_by:` key, no non-empty `blockers:` and no `depends:` tag. A `blocked_by: []` on disk always means someone or something judged the brief to wait on nothing.
2. **True constraints.** Every task carries an explicit dependency declaration in structured fields, never only in prose (decisions/2026-11-23-dependencies-always-set.md, in claude-config). The key's presence is the declaration, so no script may write `blocked_by: []` as a side effect. Briefs written before the rule keep working: legacy `blockers:` and `depends:` tags count.
3. **Check first.** `check_deps` `undeclared` and `prose_dependency` (a brief whose body describes a wait while `blocked_by` is empty) are the checks; both run daily across every queue.
4. **Already exists.** `deps.py` (`Brief`, `parse_list`), `transition.py` (`blocked_by` on moves to blocked, the completion cascade), `triage_enrich.Fill`. Each is extended, not paralleled.
5. **Cheapest experiment.** Run `check_deps` over the real queues before and after the backfill and compare counts.
6. **Waiting.** None; claude-tasks lands by direct push to main.
7. **Interface.** `add_task.py --blocked-by` / `--no-deps`, `transition.py --no-deps`, and the `blocked_by` field in the triage fill schema. Additive flags; existing callers that already declare are unaffected.
8. **Cost.** Triage adds one array field to an existing batched `claude -p` call; nothing else calls a model.
9. **Risk.** Low: gates refuse a move or a filing, never rewrite a brief's content. Full autonomy.
10. **Capture.** The `undeclared` finding, the transition and add_task refusals, and the daily check that alerts Claude.

## 2026-11-23 a checkout advances past briefs it already holds untracked

1. **Outcome check.** A test repo whose checkout holds an untracked brief byte-identical to the same path on `origin/<default>` advances to `origin/<default>` through `_advance_checkout`, leaving the file tracked with no content lost. An untracked file that differs, or a tracked edit that overlaps, still blocks the advance, and the blocked file is never deleted. `host_land` advances the host checkout the same way when it is on its default branch.
2. **True constraints.**
   - A nested queue's writes land on `wip/tasks-<slug>` and leave untracked copies in the host checkout (`docs/queue-sync.md`). Once that branch merges, `git reset --keep` and `git merge --ff-only` both refuse to overwrite the copies. Observed on ai-knowledge-mm, 2026-11-23.
   - The checkout's uncommitted work is never lost: `reset --keep` semantics (`scripts/git_sync.py` `_advance_checkout`).
   - Graceful degradation (CLAUDE.md): a failed advance prints the recovery line and never fails the write.
3. **Check first.** Write the tests above against real temporary git repos before the code.
4. **Already exists.** `_advance_checkout` in `git_sync.py`: extend it, and have `host_land` call it; write no second advance.
5. **Cheapest experiment.** Unit tests plus one real nested write against ai-knowledge-mm.
6. **Waiting.** None; claude-tasks lands by direct push to main.
7. **Interface.** None new.
8. **Cost.** One `git ls-files --others` and one `git hash-object` per untracked file at each advance.
9. **Risk.** Low. A file is removed only when its blob equals the incoming one, so the advance restores it. Full autonomy.
10. **Capture.** The tests.
