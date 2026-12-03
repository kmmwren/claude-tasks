# Before you build: close PR-tracking briefs through the plugin, and fold same-id duplicate stubs

Brief: `~/work-tasks/ready/close-pr-tracking-briefs-through-the.md`.

1. **Outcome, machine-checkable.**
   - A1: `pytest tests/test_close_finished.py` passes, and fails with each fix disabled.
     - A brief whose `pr:` PRs have all merged, and whose open criteria all claim that merge, moves to done/ with `closed_reason: evidence` and a `closed_evidence` that names the PRs.
     - A brief with a criterion naming a later step stays where it is, with one Execution log line.
     - A CLOSED-unmerged PR never closes a brief.
     - A `gh` timeout skips that PR and the pass carries on.
   - A2: `pytest tests/test_duplicate_fold.py` passes.
     - When a done/ brief has a stub copy elsewhere, the stub's text is appended to the done brief's Execution log and the stub is removed, in one commit.
     - Two substantive copies of one id are reported and never merged automatically.
   - A3: `~/work-tasks/engine/scripts/{close_finished_prs,transition,git_sync,validate_briefs}.py` are gone, and the `com.katherine.work-tasks-close-finished` plist runs the plugin closer.
2. **Constraints.**
   - True: queue moves go through `transition.move_brief`. The exit guard needs ticked criteria or a basis (`--settle-with`, `--superseded-by`, `--wont-do`), per `scripts/done_guard.py` and `scripts/exit_basis.py`.
   - True: a parked LaunchAgent comes back only when used and proved, with `[outcome-proof: ...]` (`~/.claude/decisions/2026-12-03-park-unused-launchagents.md`).
   - True: a merge closes only the criteria it is evidence for (`engine/scripts/close_finished_prs.py:93-105`, `MergeEvidence.meets`). A blanket settle would close briefs whose later steps are still owed.
   - True: PR Sheriff closes live PRs after 20 days and keeps the branch, so CLOSED-unmerged means parked by a timer, not done (`close_finished_prs.py` docstring).
   - True: stdlib only, matching the plugin's scripts. Typed domain objects, short functions.
   - Preference: the module name.
3. **Check first.** Yes. Each test is written red against the current behaviour before the code exists.
4. **Already exists.**
   - Grepped `close_finished`, `settle_criteria`, `duplicate-brief-id`, `duplicate_of`.
   - Found:
     - `engine/scripts/close_finished_prs.py`, the logic to port: `MergeEvidence`, `gh_lookup` and the CLOSED-unmerged annotation.
     - The plugin's `done_guard.settle_criteria(text, note)`, which ticks every criterion and has no predicate.
     - `transition.move_brief`, which takes `settle_with`.
     - `check_deps.py:133`, which already detects `duplicate-brief-id`. It is never acted on, because `hygiene.py:122` accepts exit 1.
     - `triage_close.py`, the plugin's evidence and duplicate closer for inbox briefs.
   - The port extends these. Either selective ticking goes in the plugin through an optional predicate, or the closer ticks first and then moves with `settle_with`.
5. **Cheapest experiment.** Unit tests with a fake `gh`, then `--dry-run` against `~/work-tasks`. The closer and the duplicate fold are independent.
6. **Waiting.** None. claude-tasks lands direct to main after the affected tests pass.
7. **Interface.** A plugin script `close_finished.py [--dry-run] [--root]`, plus a hygiene step for the duplicate fold. `settle_criteria` gains an optional keyword only, so existing callers are unchanged.
8. **Cost.** One `gh pr view` per tracked PR per run, about 24 tracked briefs today, with a per-call timeout. At ten times that, it is still bounded by the hourly schedule.
9. **Risk tier.** Low: personal queue tooling. Every move is logged and reversible with `git revert`.
10. **Capture.** The tests are the mechanism. The duplicate fold turns an unread lint finding into an action.
