---
name: action-task
description: Use when the user wants Claude to actually DO / execute / action / run / work on / pick up / start / tackle a SPECIFIC task that already lives in the claude-tasks queue — e.g. "action the staging task", "do the onboarding brief", "work on the billing one", "pick up X from the queue", "start the migration task". Resolves the phrase to a single brief, moves it to in-progress, executes it end-to-end against its success criteria, and marks it done (or escalates if it hits something only the user can decide). Given several ids at once, starts them all in parallel, one agent per brief. NOT for adding a task (use queue-task / raw-capture) or offloading the current session's loose ends (use handoff).
---

# action-task — execute one specific brief from the queue

The user names a task; you find it, do it, and close it out. The must-be-consistent
mechanics (frontmatter edits, the file move, the locked commit, the `ESCALATED —` token)
live in the tested `scripts/transition.py` — **always go through it; never hand-edit
`status:` or run raw git** in the queue (that bypasses the cross-process lock and can
corrupt concurrent writes).

All commands below resolve the queue via `$CLAUDE_TASKS_DIR` → nearest `.tasks/` →
`~/tasks`, or pass `--root <path>`.

## Several ids: fan out

`/claude-tasks:action-task a b c`, the form a resume prompt prints, starts every named brief at once:

1. Run ONE command; it gates and claims every id from frontmatter alone:
   ```bash
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/fan_out.py" a b c
   ```
   It prints `dispatch: <id> <path>` for a brief it claimed as this session, and
   `[hold: <id> <reason>]` for one that needs input, is blocked, is done or is held by another
   session; the resume Stop gate accepts the hold lines. Never read a brief body here: the
   coordinator's context is what forces the next handoff, and each agent reads its own brief.
2. In ONE message, dispatch one background Agent per `dispatch:` line. Each prompt names its brief
   id and path and says to read the brief, then work the success criteria in its own worktree,
   leaving the change uncommitted.
3. As each agent reports, the session commits, pushes, opens the PR, watches CI and closes the
   brief with step 6. Agents never commit, push or watch.

With one id, the flow below runs unchanged.

## The flow

### 1. Resolve the phrase to ONE brief
```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/transition.py" resolve "<what the user said>"
```
Ranks actionable briefs (ready / in-progress / parked — never inbox) by relevance; exact
id wins outright. Then:
- **One clear top hit** → use it, name it back ("Actioning `<id>` — <title>"), continue.
- **Several close hits** → show the top 3–4 (id + title + status) and ask which.
- **No hits** → say so, show the closest if any, and offer to add it (`queue-task`). Don't
  invent a brief and execute it.

### 2. Load the full brief + its context
Read the resolved file in full, then pull the context it points to (parent/related briefs,
linked repos, PRs, docs) so you execute with zero guesswork. The **Success criteria are
the contract** — that list is what "done" means.

### 3. Gate on autonomy + blockers (before touching anything)
- `autonomy: full`, no unmet `blockers:` → proceed.
- `autonomy: needs-input` or an open question in Notes → this brief is waiting on the
  user. Surface the specific decision and ask it; do not silently upgrade and charge ahead.
- `autonomy: blocked` or listed blockers unmet → name the blocker; offer to action the
  blocker first, or do the unblocked part. Don't start the blocked work. If work already
  under way hits a blocker, park it where it is visible:
  `transition.py move <id> blocked --blocked-by <id|external:reason>`; completing the
  blocker with `move <blocker> done` returns it to `ready/` automatically. An `external:`
  blocker waiting for a PR to merge is refused unless you add `--why-not-stacked "<reason>"`;
  stack the work on that PR's branch instead whenever you can.

### 4. Claim it and move it to in-progress
On a shared queue, `git pull` first so you see other people's claims, then claim and move in
one locked, committed step with `--assignee`:
```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/transition.py" move <id> in-progress \
  --assignee "<who is doing the work>" --log "started"
```
(Commits via the shared lock automatically. Pass `--no-sync` only if you'll batch the
commit yourself with `scripts/git_sync.py '<message>' <id>`. Omit `--assignee` on later transitions and the
existing claim is left alone; pass `--assignee ""` to release it.)

That commit **is** the claim: it lands before any of the actual work, so everyone else sees
the brief is taken. If the brief is already claimed by someone else the command **fails**
and names them, rather than taking it from them: pick a different brief rather than working
it in parallel. If you know the claim is stale (the holder is gone), free it with
`--assignee ""` first, then claim it. Across clones `assignee` is still advisory, not a
lock — pulling first narrows the race, it does not close it.

### 5. Do the work — properly
Execute against the success criteria using the right approach (TDD for code, etc.). Tick
`- [ ]` → `- [x]` in the brief as criteria land, so the board shows real progress.

### 6. Close it out
- **Done** (all criteria met, *verified* — run the tests/build, don't assume):
  ```bash
  python3 "${CLAUDE_PLUGIN_ROOT}/scripts/transition.py" move <id> done --log "<one-line outcome + evidence>"
  ```
  `done` needs a basis: every Success criteria line ticked, and at least one. A brief without
  criteria is refused unless you say why: `--settle-with "<evidence>"` (it was done),
  `--superseded-by <id>` (a successor carries it) or `--wont-do "<reason>"` (vague, obsolete,
  will not be done). Each is recorded as `closed_reason:`, and a won't-do is never counted as completed.

  A brief with `evidence: required` and no evidence row in `facts/<id>.toml` still moves;
  `transition.py` prints a warning naming it. Record the screenshot or video with
  `project_facts.py add-evidence` (README, "Recording a fact"); the warning clears on the next move.

  The move also does the follow-through itself. Every brief whose `blocked_by` names this one,
  in this queue or in another queue as `<queue>:<id>`, gets an execution-log line saying what
  landed (and one flagging any "after <id> merges" prose as stale), and is released to ready/ when
  nothing else holds it. Other queues are found through `CLAUDE_TASKS_ROOTS`, a PATH-style list
  of queue roots. The command ends with a `next: <id> ...` line naming the picker's top runnable
  brief, or `next: nothing runnable in ready/`.

  Then re-pick. Interactive session: name that brief to the user and offer to continue into it.
  Headless session: continue straight into it with `action-task <id>`; stop only when the line
  says nothing is runnable.

  Then record what shipped, so the roll-up's shipped list says it in the project's own words:
  ```bash
  python3 "${CLAUDE_PLUGIN_ROOT}/scripts/project_facts.py" --root <queue> set-shipped \
    --brief <id> --line "<one line saying what shipped>" [--release <release-id>]
  ```
  Pass `--release` when the project's `project.toml` has `[[releases]]` and one is current: the
  release named by the brief's milestone, else the earliest release dated today or later. Leave it
  out when there is none. Exit 1 means the line or id failed validation: fix it and rerun. The brief
  is already done, so never undo the move.
- **Escalate** (hit something only the user can decide or access): append the load-bearing
  token and pause, leaving the brief in in-progress so the work isn't lost —
  ```bash
  python3 "${CLAUDE_PLUGIN_ROOT}/scripts/transition.py" move <id> in-progress --log "ESCALATED — <exact decision/access needed>"
  ```
  then edit the brief to set `autonomy: needs-input`, write the precise question under
  `## Notes / open questions`, commit with `scripts/git_sync.py '<message>' <id>`, and stop. The
  `ESCALATED —` spelling is exact (an autonomy tracker can grep for it).
- **Park** only on the user's explicit word ("park it"): `transition.py move <id> parked --reason
  "<their words>" --revisit YYYY-MM-DD` (both required; ask for the date if they gave none).
  Judgement never parks: a wait is a dependency, a question is an escalation.
- **Leave until a date** ("leave it until 1 December") is a dependency on the day, not a park:
  `transition.py move <id> blocked --blocked-by date:2026-12-01`. The daily release sweep
  returns it to `ready/` on that day, like any other finished dependency.

## Safety rails (these override "just finish it")
- **Destructive or outward-facing actions get confirmed first.** Never delete/overwrite
  in an external system, send an email, or post publicly without explicit confirmation,
  unless the brief explicitly authorises it. Prefer additive/reversible operations.
- **No charges without explicit sign-off.** Any action that could cost money stops, states
  exactly what would be charged, and waits for the user to confirm.
- **One brief per execution.** If you discover adjacent work, capture it with `queue-task`
  rather than scope-creeping the current brief. This limits scope, not concurrency: a queue
  loop runs every unblocked actionable brief at once, one agent per brief (see `tasks-next`).
