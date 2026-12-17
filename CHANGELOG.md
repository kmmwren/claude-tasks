# Changelog

## Unreleased

### Fixed
- **`append_log.py` files a tracked brief's local edits before logging.** A brief already in HEAD but
  edited in the main checkout was treated as filed, so the log line reached origin while the edits
  stayed local and the checkout never showed the line. A brief that differs from HEAD now goes through
  `git_sync` first, so origin carries the edits under the log line and the next pull stays clean.
- **`route.py apply` refuses ids it will not route instead of skipping them.** It used to drop an unknown
  id, an id whose copy is already in flight, or one `unrouted_titles` leaves, then exit 0 having moved
  nothing; a zsh variable holding many ids arrives as one word and hit exactly that. It now raises
  `Refused` naming each such id and why, before copying anything.
- **A resumed coordinating session no longer reads brief bodies.** The resume prompt tells each item's
  agent to read its own brief, so a session resuming many handed-off items keeps its context small.
- **CI's mutation gate runs in minutes, not 70 to 100.** mutmut 3 runs only the tests that reach
  each mutated function, where mutmut 2 re-ran the whole suite per mutant; its config moves from
  `setup.cfg` to `[tool.mutmut]` and the job drops its Python 3.12 pin. The test job runs pytest
  across all cores with pytest-xdist.
- **A leftover checkout of a wip branch no longer defers every host land.** `host_land` cuts its throwaway
  worktree detached and sets the `wip/tasks-<slug>` upstream on the host, so a stale worktree holding that
  branch neither blocks the push nor moves.

### Added
- **`check_deps.py` flags a brief that contradicts a recorded decision.** A brief still to be done that names
  the `**Nouns:**` of a decision in the decisions directory without citing it is a `decision-contradiction`;
  cite the decision (`Consistent with <id>: <why>`) or update the brief. The matcher is
  `scripts/decision_consistency.py`, which also runs as a retro CLI: `decision_consistency.py <decision>
  --roots <queue root> ...`. A brief counts only when it names at least two of the decision's nouns (a common
  tool in more than 25 briefs never counts towards the two). A brief edited after the decision still counts:
  an edit to another section leaves the contradiction standing, so only citing the decision clears it.
- **`init_queue.py --milestones <file>` turns milestones on when the queue is created.** It writes a live
  `milestones = "<file>"` into `tasks.toml` in place of the commented example; unset, milestones stay off.

- **A brief resting on vendor data closes only on real-tenant counts, and an "error test" must be able to fail.**
  `move_brief` and the done backstop refuse a done close unless a ticked `Real tenant:` criterion lists every
  vendor as `<vendor> <linked>/<total>` with a linked count above zero; an unparsable item, a figure a CI job
  produced, or a vendor with no records is a named problem. A criterion that says "error test <name>" is looked
  up in the brief's `requires-repo` checkout (found under `[vendor_evidence] repo_roots`), or, with no
  `requires-repo`, in the checkout holding the queue; the guard reads dbt severity from the singular test, yml
  entry or `dbt_project.yml` default and refuses a test that only warns, cannot be found, or sits in a
  `requires-repo` no `repo_roots` entry holds. A found repo with no dbt project, or an unreadable file, is not
  checked, with a warning naming it. Won't-do,
  superseded and duplicate closes claim no completion and skip the check. `[vendor_evidence] data_patterns` and
  `computed_patterns` name a queue's own vendor datasets, and `check_deps` flags a vendor-data brief with no
  `Real tenant:` criterion or one that names a CI job.
- **`route.py` and the `[routing]` and `[[route]]` tables route a queue's briefs into project queues.** The
  `route_*` modules score each brief against a route's project, names and terms, copy it into the project
  queue, optionally ask a configured `judge` about the ambiguous ones, and settle the source once the copy
  has landed. See README, "Routing briefs into project queues".
- **A git pre-commit hook runs the done backstop on a hand `git commit`.** `githooks/pre-commit` execs
  `scripts/pre_commit.py`, which applies `done_guard`'s own rules to the briefs staged as added or renamed into
  done/ or parked/ and refuses the commit with the backstop's message. `git_sync` points a queue repo's
  `core.hooksPath` at `githooks/` when it is unset or names a directory that no longer exists (`hooks_path.py`);
  a hooksPath that names a live directory, or a hook already in `.git/hooks`, is left alone with a warning.

### Changed
- **The resume prompt starts every handed-off item at once.** `resume_prompt.py` prints one fan-out
  `/claude-tasks:action-task <id> <id> ...` command for the handed-off briefs, so the successor claims and
  dispatches them in a single message instead of one at a time; a brief id the downstream Stop gate cannot
  parse is printed as its own single-item command so it cannot break the batch.
- **Routing runs in the plugin, configured in `tasks.toml`.** A `[routing]` section and `[[route]]` tables
  declare the project queues a queue routes into; `route.py` (`plan`, `apply`, `tick`, ...) and the `route_*`
  modules replace the external router command. Triage routes in-process and starts `route.py land` detached,
  hygiene runs `route.py tick` (judge in the judgement phase), and `$CLAUDE_TASKS_ROUTER` is gone. A queue with
  no `[[route]]` tables routes nothing and warns nothing. Alert text names the operator, not a person, and
  says why a brief was left unplaced. See docs/design.md, "Project routing".
- **The commit backstop enforces the same basis as `move_brief`.** `DoneBackstop` returns, to the folder it
  came from, a brief newly filed in done/ with an open criterion or with no criteria and no `closed_reason:`
  that stands without them (`criteria` does not), and a brief newly filed in parked/ with no `parked_reason:`
  (an unknown origin returns to ready/ for done, inbox/ for parked). `add_task.py --status parked` needs
  `--reason` and `--revisit` and writes both, so a direct filing and a `move_brief` park carry one record.
- **A daily exit audit samples what left inbox/ready.** `exit_audit.py` checks references, search citations,
  deletions (accounted for in a log or another folder) and the `parked_reason:` of a parked brief, then asks one
  read-only judge about a done or search-promoted brief; a done brief that fails is reopened to ready/.
  Results go to `maintain/exit-audit.jsonl`; it runs in the hygiene judgement phase.
- **Parking and closing a brief say why.** `transition.py move <id> parked` needs `--reason` and
  `--revisit YYYY-MM-DD` (written as `parked_reason:` and `revisit:`). `move <id> done` needs every Success
  criteria line ticked and at least one, else `--settle-with`, `--superseded-by` or the new `--wont-do <reason>`;
  a brief with no criteria and no basis is refused. Every done brief records `closed_reason:` (`criteria`,
  `evidence`, `superseded` or `wont-do`), so won't-do is never counted as completed. Leaving done/ or
  parked/ drops those fields.

### Added
- **One id is one brief, checked.** `check_deps.py` reports `duplicate-brief-id` for an id filed in two
  state folders or in two queues of one host repo, and `--against REF` reports `lost-brief-id` for an id a
  merge parent or the pre-rebase tip filed that the queue no longer files (git can resolve a rename on one
  side and a delete on the other without a conflict). Both read briefs through `deps.load_queue`.
- **A behind host checkout advances instead of drifting.** `host_land.level_host` brings a repo that
  hosts a queue level with origin's default branch. Local edits that would block the advance are first
  committed to a pushed `superseded/rescue/<repo>-<date>` tag, so nothing is lost and the host's
  pre-push gates, which skip `superseded/*` refs, do not run. A checkout off the default branch, or
  holding a commit origin lacks, is never moved and is reported by its `Standing`.
- **A milestone shows its feature's rollout.** `project_facts.py set-rollout --key K --from FILE` records
  each customer's release and whether the feature is on, as change-only `history/rollout/` facts. The
  project roll-up adds a Rollout column (`K on: some n/m, released r/m`) and a `K not on:` detail line
  to a milestone that names the key, and a `rollouts` list in its JSON. A project with no rollout
  history renders exactly as before.
- **A rollout says how much has merged and which release each customer runs.** The `set-rollout` JSON
  takes optional `merged_prs` and `open_prs`; the Rollout cell then opens `merged n/m PRs`, and a
  `K released:` detail line groups customers by release. The JSON gains `releases`, and the PR counts
  when recorded. Rollout history written without the counts still reads.
- **`maintain.py` wakes due briefs without a person.** `maintain --tier laptop|cloud` is one
  trigger-agnostic entry point: it exits at once while its tier's last-run record (kept in the queue)
  is younger than the interval, otherwise claims each due brief with a git-pushed lease and starts a
  detached headless run through the configured launcher. A brief is due when `not_before` has passed
  or its `wake_probe` exits 0; `valid_until`, `needs:` and `escalate_after` produce `overdue` and
  `overdue-needs-<cap>` report lines. A run record per wake stops a second tick or the other tier
  running it twice. `launchd/` holds a LaunchAgent template and an install script that renders it
  without loading it. A due brief still waits for its unmet `blocked_by` entries, including `date:` days.

### Changed
- **History facts are named by the clock.** `set-health`, `set-due` and `set-rollout` name each
  `history/` file `<day>-<hex seconds>.toml`, taking the next second when the name exists, so a second
  change on the same day is always the one read as current. A random suffix could mis-order them.
- **Triage routes a brief into any project queue and starts the land.** A move into a pr-mode
  queue is a route like any other, and after a successful `router.py apply` triage starts
  `router.py land` detached (log: `~/.claude/logs/claude-tasks-router.log`). The `NEEDS_PR` outcome
  and the "route needs a PR" and "routing unsure" alerts are gone; the router's own judge owns
  ambiguous briefs, which stay in ready.
- **A queue inside another repo lands on that repo's default branch.** `host_land` used to force-push a
  nested queue's writes to `wip/tasks-<slug>` and nothing merged it, so the host checkout kept them as
  uncommitted edits, `reset --keep` refused and the checkout fell further behind. It now pushes the commit
  to `origin/<default>`, rebasing and retrying when origin moved, and parks on the wip branch (saying so)
  only when the default branch refuses. The advance clears tracked edits and deletions that already match
  origin, not just untracked copies.
- **Breaking: the default wrapper launcher is removed.** Set `[rank] launcher` or
  `$CLAUDE_TASKS_LAUNCHER` to run the judge and the triage calls through a launcher script; with
  neither, both call plain `claude -p`. A named launcher that is missing or not executable prints one
  notice and falls back. To keep a custom launcher, set `CLAUDE_TASKS_LAUNCHER` to it.
- **One launch model.** `Launch`, `DirectLaunch` and `ScriptLaunch` live in `headless.py` (`WrapperLaunch`
  is now `ScriptLaunch`, and it no longer carries the reason); `resolve_launch` builds the launch the
  judge, `rank.py`, the triage and `headless.command` all use, and `rank_table` is the one reader of
  `[rank]`. A launcher is run with `CLAUDE_TASKS_STDIN` and `CLAUDE_TASKS_LOCAL_REASON` (the legacy
  `CLAUDE_ANY_STDIN` and `CLAUDE_LOCAL_OK` are still set).
- **`[rank] local_reason` replaces `local_ok`.** It is the reason a launcher is told the run stays
  local. `local_ok` and `$CLAUDE_ANY_BIN` still work as deprecated aliases with a notice; with
  `local_ok` set and no launcher configured, the notice says to set `[rank] launcher` or
  `$CLAUDE_TASKS_LAUNCHER` because no default launcher is assumed.
- **`handoff` is generic.** An optional `~/.config/claude-tasks/handoff.md` adds personal steps; Step 0
  project routing, the headroom check and the long-running-session branch are removed.
- **`action-task` records what shipped when a brief is done.** After `transition.py move <id> done`
  the skill calls `project_facts.py set-shipped` with a one-line summary, and `--release` when the
  project has a current `[[releases]]` row. Moving a brief marked `evidence: required` to `done/`
  with no evidence row still succeeds and prints a warning from `transition.py`, so the warning holds
  without the skill.
- **The `rollup` skill names every field a roll-up carries** (including `outcome` and the automatic-check
  text) and says that the Desktop Code tab generates and serves, while Desktop Chat and claude.ai
  read the published files through **+ > Add from GitHub**; recheck that split after 2026-11-30.

- **Breaking: `rollup.py` reads each project from its queue on the repository's GitHub default
  branch, never from a local clone.** A source is `Source(label, repo, queue=".tasks")`: the flag is
  `--source LABEL=REPO[#QUEUE]` (`REPO` a URL or a path git can read) and a `[[source]]` row takes
  `label`, `repo` and an optional `queue`. The config key `path` is renamed `repo` (a row that still says `path` is read as the repo, with
  the warning ``[[source]] row N: `path` is now `repo`; reading it as the repo``); directory search
  is gone, so one source is one project. Each source is read through `queue_snapshot.read_queue`;
  offline it shows the newest cached copy with a "Source warnings" line giving its as-at time, and
  with no cache it is listed under "Not shown". Unpushed work does not appear. `serve` reads every
  source on each request.
- **The roll-up model is `rollup_model.py`'s.** `rollup.py` reads each queue snapshot once with
  `rollup_views.Entry.read`, which builds the project and its board from one `QueueRead`, and uses its `Project`, `Health`, `MilestoneSummary`, `Stage` and `Ask`; the behind-upstream check,
  `find_queues`, `BehindCounts` and the contribution rules are removed. The JSON stays
  `claude-tasks.rollup/v1`: `behind` is kept as an always-empty object on each warning, each project
  gains `as_at` (`sha`, `committed`, `stale`), and a project's slug falls back to its source label.

### Added
- **Roll-ups render through one document model, `rollup_views.py`, in three views and three formats.**
  `rollup.py` builds a `Report` from its sources and `rollup_views.render(view, fmt, report)` writes
  every output (written files, served routes, `html`, `markdown` and `json`), so a view is defined once.
  The views are levels of detail, not readers: `work` lists ready briefs most urgent first, open bugs
  and the requirements no brief covers; `project` is project tiles (red, amber, stale or unset, then
  green, slip breaking ties), a milestone table and a collapsed detail section; `portfolio` groups
  projects by initiative with one sentence
  and a line per milestone. Each project shows its "Source: <label> @ <commit>, <date>" line once,
  a gap reads as a sentence ("No open bugs.") and counts use correct singular and plural.
  `--level` takes `work|project|portfolio`; `write --out` writes `work`, `project` and `portfolio` as
  `.md` and `.json`, and `serve` answers `/work`, `/project` and `/portfolio`. Pages carry
  `default-src 'none'; style-src 'unsafe-inline'; img-src https:; media-src https:; frame-ancestors 'none'`
  (served as a header and written into the page), and links, images and video are shown only for
  `https` addresses.
- **The roll-up JSON stays `claude-tasks.rollup/v1` and only gains keys.** No key is removed or
  renamed, `behind: {}` stays on each warning and `as_at` and the slug fallback are unchanged. Added:
  per project `initiative`, `tile`, `board`, `backlog`, `shipped_by_release`, per milestone `stage`, `release`, `baseline`, `slip_days`, `late_days`, `effort_days`,
  `unestimated`, `counts`, `blockers`, `flags` and `evidence`, the portfolio view's `initiatives`
  and `milestone_lines`, and the work view's `ready`, `bugs` and `uncovered_requirements`.
  The project JSON and Markdown now name what each brief waits on (`blockers[].waiting_on`), so check
  blocker names are safe for the audience before sharing a roll-up; brief bodies still never appear.
- **The README that `write` generates describes the three views** and how someone else gets their own.
- **Project facts are recorded as add-only files, written by `project_facts.py`.** Health, due-date
  re-forecasts and CI readings are one new file each under `history/health`, `history/due` and
  `history/ci`; per-brief flags, evidence, `shipped`, `shipped_on` and `release` live in
  `facts/<brief>.toml`; `project.toml` takes an optional `initiative`, `[links]` and `[[releases]]`,
  and a brief takes `architecture:` and `evidence: required`. `facts.py` reads them into typed rows
  and derives the current health, the current due date and the slip (owner health is stale from 7
  days). `project_facts.py --root <queue> set-health|set-due|set-ask|set-flag|add-evidence|set-shipped|set-ci`
  exits 0 recorded, 1 invalid, 2 lock timeout. The project page reads all of it, and owner health is
  now optional. A `briefs = [...]` list and a `[health]` table still read, with a deprecation
  warning. Sync resolves the origin's default branch instead of assuming `main`, and holds back a
  file carrying a signed or token-bearing link.
- **Triage stops calling `claude` for the rest of a run once no account has capacity.** After a
  wrapper exit of 2, 3, 4 or 10, later batches return nothing without spawning; their briefs get
  no verdict, are not logged, stay untouched and are counted as `unclassified` in the report. Each
  `triage.run` starts unlatched. A failure prints its exit status and reason, never the command.
- **A brief's milestone membership lives only in its `milestone:` frontmatter, and a milestone can
  name its `release`.** `milestones.members` is the one function every reader uses (progress, the
  board strip and the project page); a `briefs = [...]` list on a `project.toml` milestone is
  ignored, not an error. An optional `release` string per milestone, in the milestones file or
  `project.toml`, is read into `MilestoneSpec` and shown in the CLI, the board strip and the
  project page; absent means unset.
- **`add_task.py --source intake --source-ref <url|path>` records where a brief came from.** An
  intake brief must carry a ref; the ref is written as `source_ref:` after `source:`, a repeat
  capture logs its own ref on the brief it merges into, and a ref that would not read back as one
  frontmatter line (a newline, or a ` #` comment) is rejected. The queue template and design doc
  list the field.
- **Every frontmatter flag is written as a value that reads back whole.** `--title`, `--domain`,
  `--due`, `--effort` and `--parent` fold any whitespace run, line breaks included, into one space
  and join a ` #` to its word (`Fix PR #12` is filed as `Fix PR#12` instead of reading back as
  `Fix PR`); each `--tags`, `--requirements` and `--blocks` value splits on `,` into items with
  `[` and `]` replaced, so no flag can inject a key or close a list early. A changed value is
  reported once on stderr.
- **`resume_prompt.py` prints the successor prompt for a long-running session.** At the end of a
  session handoff it rebuilds the paste-ready resume prompt from the live ledger (open items, in
  progress first, each with its `metadata.brief` and blocker) and the long-running registry's
  mission; an unreadable registry, job state or ledger file warns and is skipped.
- **`handoff` also hands off running agents and background tasks.** Step 1 lists the session's
  background `Agent` and `run_in_background` work with no completion yet, writes each one's brief
  (what it was asked, its output file, how to collect or re-run it) into the item it serves, and
  records them in the ledger item's `metadata.agents`; `resume_prompt.py` prints them under the item.
- **`rollup.py` rolls one or more queues' projects up to project and portfolio level.** `project` gives
  each project's health, ask, now/next/done and what shipped in the last 14 days; `portfolio` gives a table
  of health, milestones done of total, next due and missed. Output is JSON (schema
  `claude-tasks.rollup/v1`) plus Markdown, written to a folder for GitHub (`write --out <dir>`) or served on a
  loopback port (`serve`). Sources come from `~/.config/claude-tasks/rollup.toml` (or `--config`,
  `$CLAUDE_TASKS_ROLLUP_CONFIG`) and default to the current repository. Project text is escaped, never
  becomes a link or script; one bad queue file is skipped with a reason, and a queue or source that
  cannot be read, or one that holds no project, is reported as a "Not shown" row rather than
  stopping the run (the JSON also gains `source_projects`, a project count per source). A bad `[[source]]`
  row or a malformed default config warns and the run carries on; only a config you named is an
  error. A source that could not be reached shows its cached copy with a warning in `sources`,
  the Markdown and HTML footers and the JSON `warnings`. `write` also
  generates a `README.md` saying how someone else gets their own view. A project milestone's `waiting` key counts
  its briefs waiting on an unmet blocker. A destination `write` cannot create is a one-line error.
  A milestone's percent is the one the project page shows (from ticked criteria). An absent default
  config falls back to the current repository without a warning; a repeated source label, a `[[milestones]]`
  row without a text `id` and a `[project] slug` that is not text each warn and skip just that row
  (`--config` given with `--source` warns that it is ignored). Bare URLs and emails in project text are
  escaped so GitHub does not link them; `serve` also sends `X-Content-Type-Options: nosniff` and
  `frame-ancestors 'none'`. The `rollup` skill drives it.
- **Project views warn and skip a malformed milestones file**, and a `[[milestones]]` row without a text `id`,
  instead of stopping.
- **One shared `warn` in `_paths.py`** replaces the copies in `project_view`, `seed_profile`, `headless`
  and `fleet_blockers`; each keeps its output prefix.
- **Triage closes on evidence and alerts on judgement.** `triage.py promote --apply` closes a brief in
  `inbox/` or `ready/` whose own evidence says it is finished (`closed_reason: evidence`,
  `closed_evidence`), and a fingerprinted duplicate (`closed_reason: duplicate`, `duplicate_of`) once its
  body is appended to the survivor under `## Merged from <id>`. A PR closes a brief only when every cited
  PR is merged or closed, the title or goal names it as the deliverable, and nothing looks past the merge;
  all success criteria ticked also counts. A needs-info brief idle past `[triage] stale_days` (default
  21) and a model-called drop are never moved: one aggregated alert per run goes to the session-alerts
  channel (stderr warning when `~/.claude/scripts/session_alerts.py` is absent), and
  `.triage-alerts.json` in the queue stops the same brief being raised again for `stale_days`. Every
  close is a line in `closed.jsonl`, written as the move lands, and the brief records `closed_from` itself, so
  `triage.py reopen <id>` puts it back in the folder it came from and clears its closing fields even when the log row is missing;
  a duplicate merges only into a survivor still in `inbox/` or `ready/` and unclaimed, a brief edited since the run read it
  (criterion unticked, assignee set) is not closed, and a move that times out on the queue lock is skipped while the run goes on;
  an alert that could not be delivered shows in the report's `alert_notice`;
  a reopened brief, or one carrying a closing reason or an `assignee`, is never closed again. A run closes at most `[triage] max_moves`
  (default 200), evidence first. `--dry-run` prints the planned closes and alerts.
- **A brief filed with `add_task.py --ready` gets the same dedup and done checks as a promoted one.**
  The capture stays a plain write and marks the brief `unchecked: <date>`; the next
  `triage.py promote --apply` merges one that repeats an earlier brief into it (body kept, same
  `closed_reason: duplicate` close), closes one whose evidence says it is finished, and drops the mark
  from the rest. A brief whose close is capped or refused keeps the mark and is retried. Briefs
  already in `ready/` without the mark are left alone.
- **`prioritise.py` weights typed work signals per scope.** `--scope all|tag:<t>|project:<slug>|session:<id>`
  filters and weights the ranking; the scope parser moved from `rank.py` to a shared `scope.py`, and
  `rank.py` passes its scope through. Signals `multiplier`, `ships-pr` and `clears-blocker` are matched by
  `[priority.signals]` (tags, types, fields, min_leverage) and weighted by `[priority.scope_weights]`:
  the whole queue favours multipliers (1500) over shipping and unblocking (800 each), a project favours
  shipping and unblocking (2000 each) over multipliers (500). Both scorers add them; `--json` (schema 3)
  adds `status`, `why.signals` and `why.scope`. `--ids` ranks named briefs across the live folders, and
  `--root` names the queue. With the defaults, a brief with a `clears:` field or a live waiter now ranks
  higher than before.
- **A brief can declare the fleet blocker it clears, and `prioritise.py` ranks it first.** A new optional
  `clears: <blocker-id>` (or `[ids]`) names a blocker whose record sits in `fleet_blockers_dir` (a new
  `tasks.toml` key, unset by default so the feature is off). While the record's `status` is `active` or
  `unverified`, the brief takes a new `fleet-blocker` lane that sorts ahead of every other lane under both
  scorers and is outside `expedite_cap`; `--json` gives `lane: fleet-blocker` and `why.fleet_blocker`
  (the blocker id and summary). A cleared or missing record, or an unset directory, leaves the brief in its
  normal lane. An unreadable directory or record warns once on stderr and is skipped. A blocked brief does
  not take the lane. `rank.py` pins these briefs above the judged list and never sends them to the judge.
- **`rank.py`: rank a scope's candidates against a taste profile, with a reason each.** It filters
  through `prioritise.py`, then makes two setwise `claude -p` passes (forward and reversed, tools off,
  schema-validated). Bradley-Terry merges the passes, and their agreement sets each item's confidence.
  Results are cached by brief and profile hash. Any failure falls back to filter order and says why.
  `--json` gives machine-readable output.
- **`seed_profile.py` drafts `profile/priorities.md`** from goal files, a north-stars document
  (`gh api`) and recent decision titles, marked `draft: true` until the owner edits it.
- **Pick log and learning loop.** Shown lists and picks, bumps and skips go to a local JSONL log
  outside the queue repo. `transition.py` to `in-progress` and `bump.py` record a choice;
  `log_pick.py` records the rest. `learn.py` proposes capped goal-weight changes, validated on
  held-out picks, applied and reverted by profile version. Auto-apply is off by default.
- **`prioritise.py` gains an opt-in WSJF scorer.** Cost of delay (importance, due curve and lead
  time, milestone, tag weights, chain leverage) over job size, plus aging; blockers inherit their
  waiters' score; `cos:` lanes (expedite cap, fixed-date, chore share) and a `move` per brief.
  Chosen by `[priority] scorer` (default `additive`, unchanged) or `--scorer`. `--json` adds both
  scores and ranks, `lane`, `move`, `leverage`, `why` and `schema_version`; existing fields are
  unchanged.

### Changed
- **The project view's rollout table headers show each stage's own label.** The `STAGE_WORDS`
  mapping that renamed stage labels is removed, so a header reads exactly as the project declares it.

### Fixed
- **An unreadable `tasks.toml` no longer drops a queue from ranking or the roll-up.** The fleet-blocker
  lookup, the priority weights and the roll-up's timezone warn `cannot read <queue>/tasks.toml (...); using the
  defaults` and carry on with them, so the roll-up shows that project instead of listing it under "Not shown".
  A rank reads the file once, and the roll-up reads it once per queue and hands it to the rank, so each
  queue warns once, naming the file as `<source label>/tasks.toml` rather than its cache path.
- **Roll-up omission messages no longer carry the local queue path.** A queue that cannot be read is
  named by its repository and queue path only.
- **`git_sync.py '<message>' <path>` commits the brief the path names.** A trailing argument was only ever
  read as an id, so a path to a brief in any state folder matched nothing and committed nothing. A path
  now resolves to its brief's id; one outside the queue root, or not `<state dir>/<id>.md`, exits 1 with
  the reason before anything is staged.
- **Adjacent Execution-log appends no longer wedge `git_sync.py`.** When the rebase of local commits
  onto `origin/main` conflicts only because two writers each appended to one brief's Execution log
  (typically `append_log.py` on origin against a local move to `done/`), the file resolves as the base
  entries unchanged followed by both sides' new entries in date order, and the push goes ahead. A union
  built on an `origin/main` that has since moved is refused by the fast-forward-only push and reported
  as a deferral. Any other conflict, including a side that rewrote or reordered an existing entry,
  still aborts and reports as before.
- **`append_log.py` retries a push GitHub refused because another writer was updating main.** A
  server-side ref-lock clash reports `[remote rejected] HEAD -> main (failed)` (or `cannot lock ref`,
  `incorrect old value`), which the retry loop did not count as a lost race, so the line was dropped.
  These now retry from fresh origin/main like `[rejected]`; a declined hook still fails at once.
- **`append_log.py` no longer hangs when GitHub does.** Its fetch and push each stop after 20 s
  (`git_sync.NETWORK_TIMEOUT`); it then exits 2 naming the line it could not log.
- **Queue writes no longer fork a `git push` each.** `git_sync.sync_commit` still commits
  synchronously, then marks the clone dirty and returns; one detached pusher per clone (a flock on
  `.git/.tasks-push.lock`) waits for in-flight writers, pushes once, and pushes again only if a write
  landed meanwhile. Twenty concurrent writes cost at most two pushes. Its output, including any
  divergence report, goes to `.git/.tasks-push.log`, which the next write prints and clears.
  `sync_commit_and_push` pushes before returning, which `append_log.py` uses because it reads the
  brief back from `origin/main`. `triage.py`'s report field `synced` is now `committed`. A write never runs `git fetch`: the shadow
  check reads `origin/main` as the last sweep, push or rejected-push fetch left it. The sweep fetches
  unless `FETCH_HEAD` is under 45 s old, so a dispatch-time sweep reuses the timer's fetch, and a rejected push still fetches and rebases. The 60 s `git_sync.py --sweep` job is the catch-up for a push that failed. `--sweep` pushes
  before it exits, after any running pusher, so `dispatch-cloud.sh` sees a fresh brief on `origin/main`. A sweep finishes inside 110 s, under dispatch's 120 s flush timeout: its fetch is cut off at 20 s and its wait for a running pusher shrinks by whatever the fetch and commit took. A sweep with
  nothing ahead of `origin/main` starts no push. The queue's sync lock also moved to the clone's
  common git dir, so every worktree of one clone shares it.
- **The readiness gate also covers `parked/` (and `done/`) sources.** `transition.py move` from any folder
  outside `ready`, `in-progress` and `blocked` into one of them refuses an un-enriched brief, so inbox to
  parked to ready is no longer a way round it. Landing in `parked` and closing to `done` stay unconditional.
- **`transition.py move` promotes an inbox file only once it carries a goal, success criteria and
  context.** Moving it to `ready`, `in-progress` or `blocked` runs the same check `add_task.py --ready`
  applies (now `readiness.py`), treating add_task's placeholder stubs as missing, and refuses naming
  the missing fields. `done` and `parked` are unconditional, so a folded brief can still be closed.
- **`git_sync.py` commits only what the caller names.** It no longer runs `git add --ignore-removal .`,
  which swept another writer's uncommitted edit into an unrelated brief's commit. `ids` stage that
  brief's file at any depth (moves included); `paths` stage explicit pathspecs (`fold_session.py`
  passes `.`). A lock-held deferral now says to re-run with the same ids.
- **No autostash on a diverged push.** The local commits are rebased onto `origin/main` in a scratch
  worktree and pushed; the checkout advances with `reset --keep`, so uncommitted edits are never
  stashed or dropped. A rebase conflict leaves the local commits in place and prints the conflicting
  paths plus the unpushed and unintegrated commits.
- **A closed brief is no longer re-created.** `git_sync.py` fetches `origin/main` and refuses to
  commit a new brief file whose id is already filed in another state dir (`done/` included), on
  disk or on origin. The file stays untracked and a message names it, so a late note aimed at a
  moved brief cannot leave the id in two states.
- **`append_log.py` finds a brief that is uncommitted in the main checkout.** A brief filed on disk
  but never committed (a peer-message brief, say) was invisible to the temporary worktree and
  failed with "no brief with id". It is now committed through `git_sync` first, staging only that
  brief, so the log line lands and the checkout's next pull is not blocked by an untracked copy.
- **`append_log.py` no longer gives up while other writers keep pushing.** Local callers take turns
  on the queue lock, and a push that loses a race retries from fresh `origin/main` with jittered
  backoff (8 attempts). A push refused for any other reason fails at once with git's message, and
  every failure prints the line that was not logged.

### Added
- **`append_log.py`** appends a dated execution-log line to a brief from a temporary worktree
  off `origin/main`, commits, pushes and removes the worktree, so a subagent refused writes in
  the queue's main checkout can still log: `python scripts/append_log.py <id> "<line>"`.
- **Slack handoffs can go to `parked/`.** `slack_links.py` flags each link `parked` when the
  batch direction or that link's own note says park; `handoff` files flagged links with
  `--status parked`, other directions still route through Directed handoff, and `queue-task`
  sends pasted Slack links there. A Slack or artifact handoff captures only those links: the
  session keeps its open work and carries on.
- **Slack links as a handoff input.** Paste Slack permalinks, each optionally followed by a
  note, and `handoff` files one brief per link; `slack_links.py` splits the batch, with text
  before the first link as a shared direction.
- **A first-class `blocked/` lifecycle state.** `transition.py move <id> blocked --blocked-by
  <ids|external:reason>` records what a brief waits for; moving it anywhere else clears the
  list. Unknown ids and self-blocks are refused.
- **`unblock.py`** returns blocked briefs to `ready/` once every blocker is `done`, in priority
  order, automatically after `move ... done` and on demand. `unblock.py resolve` clears an
  `external:` blocker.
- **`check_deps.py`** reports dependency cycles, dangling ids, in-progress briefs with unmet
  dependencies, reasonless blocked briefs and releasable ones.
- **Optional, project-owned milestones.** `milestones = "<path>"` in `tasks.toml` validates a
  brief's `milestone:` against that file and groups board progress by it; unset, nothing
  changes. The board also gains a Blocked column showing each brief's reasons.

### Fixed
- **Claiming no longer overwrites someone else's claim.** `move --assignee` now reads the
  current `assignee` under the same move lock and refuses a *different* non-empty claimant
  instead of replacing it, closing a race where two local sessions could both report success
  and the first could commit the second's claim. Re-claiming with the same assignee and
  claiming an unclaimed brief are unchanged; a plain `move` still preserves the claim
  silently; and `--assignee ""` still releases whoever holds it, which stays the documented
  way to free a stuck brief.
- **`--assignee` is validated as a single-line value.** A newline or carriage return in it is
  rejected with a clear error instead of being written into the frontmatter, where it could
  have injected further keys. A whitespace-only value normalises to a release.
- **Inline frontmatter comments are no longer parsed as values.** Every parser
  (`transition.py`, `prioritise.py`, `build_board.py`) shared the same gap: `assignee: #
  OPTIONAL who has claimed this…` read back as that whole comment, so a brief copied
  straight from `_template.md` looked *claimed by a comment*, and even populated fields like
  `status: ready # inbox | ready | …` carried their comment into the value. Cleaning is now
  one shared `_paths.strip_comment`. A `#` that opens the value or is spaced off from it
  starts a comment; a `#` inside a value (`issue#42`, `[a#b]`) is kept.

### Added
- **`assignee:` frontmatter field** — optional, free-form (person or agent), empty means
  unclaimed. Lets several people/agents share one queue without silently picking the same
  brief: pull, then `transition.py move <id> in-progress --assignee <who>`, which claims and
  moves in one locked commit that lands before the work starts. Advisory coordination only,
  **not** a lock across clones. Rendered as a chip on the board and included in its search.
  Briefs without the field keep working unchanged, and transitions without `--assignee`
  leave an existing claim untouched (`--assignee ""` releases it).
- **Directed handoff** — `add_task.py` gains `--status {inbox,ready,parked}` (default
  inbox; `--ready` kept as an alias). The `handoff` skill can now route a session's items to
  a chosen lifecycle state per the user's direction (e.g. "hand off everything to parked"),
  optionally with a shared directive note.
- **`prioritise.py` + `prioritise` skill + `/tasks-next` command** — a dependency-aware
  ranking of the `ready/` queue ("what's next?"). Generic, transparent score: due urgency
  + importance + quick-win effort + lead time + a bonus for briefs that unblock others,
  plus optional `[priority] tag_weights` from `tasks.toml`.
- **Real dependency handling** — `blockers:` ids and `depends:<id>` tags are resolved
  against the queue; a brief stays blocked until its dependency reaches `done/`, and
  briefs that unblock more others rank higher.

## 0.1.0 — initial release

First generic, open-sourceable extraction of a personal task-queue system into a Claude
Code plugin.

### Added
- **Engine** (pure-stdlib Python): git-backed brief lifecycle with cross-process locking
  (`_concurrency.py`), serialised commits (`git_sync.py`), queue-root resolution
  (`_paths.py`), per-queue config (`config.py`), and queue scaffolding (`init_queue.py`).
- **Scripts**: `add_task.py` (mint a brief), `raw_capture.py` (inbox dump),
  `transition.py` (resolve + move briefs through the lifecycle), `build_board.py`
  (self-contained HTML board).
- **Skills**: `queue-task`, `raw-capture`, `enrich`, `action-task`, `handoff`, `recap`.
- **Commands**: `/tasks-init`, `/tasks-board`.
- **Quality**: ruff, `mypy --strict`, 100% test coverage (110 tests), and mutation testing
  (zero surviving mutants on the resolution/config core) — all gated in CI.

### Notes
- Root resolution: `$CLAUDE_TASKS_DIR` → nearest `.tasks/` → `~/tasks`.
- Config (`tasks.toml`) is the only per-user surface; the engine is identical for everyone.

See [docs/design.md](docs/design.md) for the design and what was deferred to later add-ons.
