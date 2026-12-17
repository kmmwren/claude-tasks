---
name: enrich
description: Process the queue's inbox/ items into full ready/ briefs. Human-initiated (never automatic). For each item — dedup check, gather context, fill all frontmatter fields, write goal + criteria + context, commit to ready/, and archive the raw file to inbox/.processed/ (never delete — audit trail). Flag if the inbox grows past 20 items.
---

# enrich

Turns raw `inbox/` captures into executable `ready/` briefs. **Run on demand only** —
human-initiated, never automatic.

## When to run

- The user runs `/enrich` or says "enrich the inbox" / "clear the inbox".
- When `inbox/` has 5+ unprocessed items and there's a natural gap.

## Process (one item at a time)

For each file in `inbox/` (whether `raw: true` or partial frontmatter):

### 1. Dedup check first
```bash
grep -rl "<keyword>" "$CLAUDE_TASKS_DIR"/{inbox,ready,in-progress,done} 2>/dev/null
```
If a match exists, fold this capture's context into the existing brief and archive the
raw file — don't create a duplicate.

### 2. Gather context
Pull from every source available before enriching: linked repos/PRs/docs, related prior
briefs, the current session, anything the capture references. Don't ask the user for
context that's already discoverable.

### 3. Fill the brief fully

| Field | Guidance |
|---|---|
| `title` | Scannable one-liner, lead with the noun |
| `goal` | End state, not "do X" |
| `context` | Everything a zero-context agent needs (paths, repos, links, why) |
| `criteria` | Checkable conditions — if you can't check it, rewrite it |
| `importance` | 1–4 (default 3 unless clearly urgent/strategic) |
| `autonomy` | Honest: `full` ONLY if a future agent can complete end-to-end with zero user input. Work the user already asked for or approved is `full`; `needs-input` needs a real undecided question, written in Notes |
| `estimated-effort` | xs / s / m / l / xl |
| `not_before` | ISO date; the brief is not offered before it (omit unless the work is waiting on a date) |
| `domain` | one of the domains in `tasks.toml` |
| `blocked_by` | Required. The briefs (`<id>`) and outside gates (`external:<reason without commas>`, each with a `blocked_probe: N: <command\|human>`) the work waits on; `[]` when it waits on nothing. Never leave it out |
| `tags` | free-form labels |
| `assignee` | leave empty — enrichment doesn't claim work; `action-task` sets it |
| `clears` | id of the fleet blocker this brief clears (the reverse of `blockers`); only when a blocker record names it |
| `requires-local` | `true` if the brief needs local-machine files or creds |
| `requires-repo` | repo slug if the brief needs a repo other than this queue |

### 4. Check the dependencies before filing

- A wait written only in prose ("after #942 merges", "once X approves") is a defect:
  `check_deps.py` reports it as `prose-dependency`. Every wait goes into `blocked_by`.
- An approved item left at `autonomy: needs-input` is a defect: `check_deps.py` reports it
  as `approved-needs-input`.

### 5. Write to ready/ or blocked/

Waits on nothing:
```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/add_task.py" --ready --no-deps \
  --goal "<end state>" --criteria "<checkable condition>" --context "<...>"
```

Waits on something (files to blocked/; it returns to ready/ when the blocker clears):
```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/add_task.py" \
  --blocked-by <id|external:reason> --probe "1: <command that exits 0 once it clears|human>" \
  --goal "<end state>" --criteria "<checkable condition>" --context "<...>"
```

An `external:` blocker waiting for a PR to merge is refused without `--why-not-stacked "<reason>"`;
stack the work on that PR's branch instead when you can.

`--ready` refuses a brief with no declaration and refuses one with `--blocked-by`; goal,
criteria and context are required for both. Then run
`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/check_deps.py" --root <queue>` and fix every finding
on the briefs you filed before ending.

### 6. Archive the raw file
```bash
mkdir -p "$CLAUDE_TASKS_DIR/inbox/.processed"
mv "$CLAUDE_TASKS_DIR/inbox/<file>.md" "$CLAUDE_TASKS_DIR/inbox/.processed/<file>.md"
```
**Never delete.** `.processed/` is the audit trail for where briefs originated.

## Inbox hygiene
- `inbox/` items are **not briefs** — never present them as the actionable queue.
- If inbox grows to 20+ items, flag it: "Inbox has N items — consider an enrich session."
- After enrichment, commit all new `ready/` briefs and the `.processed/` archives together, naming every brief id involved so their moves land whole:
  `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/git_sync.py" 'enrich: <n> briefs' <raw-file-id...> <new-brief-id...>`
