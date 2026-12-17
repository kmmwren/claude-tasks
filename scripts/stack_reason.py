"""
stack_reason.py: an `external:` blocker on an unmerged pull request needs a reason the work cannot be stacked.

A brief parked behind "PR #N to merge" sits idle until it merges, when the work could usually be
stacked on that PR's branch (a PR targeting it, body saying "depends on #N") or checked by a CI run on
the branch. `add_task.py`, `transition.py move ... blocked` and `transition.py declare` refuse such a
blocker unless `--why-not-stacked` says why that is impossible; the reason lands in `why_not_stacked:`
and the execution log. Stdlib only.
"""

import re

from deps import is_external

STACK_REASON = "why_not_stacked"
FLAG = "--why-not-stacked"
LOG_PREFIX = "not stacked on the PR branch:"
_PR_REF = re.compile(r"#\d+|/pull/\d+")
_MERGE_WORD = re.compile(r"\bmerg(?:e|es|ed)\b", re.IGNORECASE)


def waits_on_merge(item: str) -> bool:
    """An `external:` blocker that names a pull request by number and waits for it to merge."""
    return is_external(item) and bool(_PR_REF.search(item) and _MERGE_WORD.search(item))


def recorded_reason(reason: str | None) -> str:
    """`reason` on one line; empty when absent or blank."""
    return " ".join((reason or "").split())


def stack_problem(blocked_by: list[str], reason: str | None) -> str | None:
    """Why these blockers and this reason are refused, else None."""
    waits = [b for b in blocked_by if waits_on_merge(b)]
    given = bool(recorded_reason(reason))
    if waits and not given:
        return (
            f"blocker(s) {waits} wait for a pull request to merge. Stack the work on that PR's "
            "branch instead (open a PR targeting it with a body saying 'depends on #N', or run CI "
            "on the branch) and file it as in-progress. If it cannot be stacked, say why with "
            f"{FLAG} '<reason>'."
        )
    if given and not waits:
        return f"{FLAG} only applies to an external: blocker that waits for a pull request to merge"
    return None
