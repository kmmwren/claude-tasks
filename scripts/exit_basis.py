"""exit_basis: the frontmatter a brief carries when it leaves the open folders, and what parking requires.

`transition.move_brief`, `add_task.py` and the done/parked commit backstop all read the same keys, so
the names and the parking rule live here once. Stdlib only.
"""

import datetime
import re
from collections.abc import Mapping

CLOSED_REASON = "closed_reason"
CLOSED_EVIDENCE = "closed_evidence"
# The successors a superseded close names, which `drain_evidence` checks exist.
SUPERSEDED_BY = "superseded_by"
PARKED_REASON = "parked_reason"
REVISIT = "revisit"
# Closes that make no claim the work was done, so no evidence of the work is owed.
NOT_COMPLETED = ("wont-do", "superseded", "duplicate")
# `criteria` says the ticked list is the evidence, so it is no basis for a brief that has no list.
CRITERIA_BASIS = "criteria"
# Each tuple is dropped when the brief leaves the folder that wrote it, so a reopened brief carries no stale reason.
LEAVING_DONE = (CLOSED_REASON, CLOSED_EVIDENCE, SUPERSEDED_BY)
LEAVING_PARKED = (PARKED_REASON, REVISIT)
# A question brief closes by the store recording its outcome and when, not by ticking criteria.
QUESTION = "question"
CLOSED_OUTCOMES = ("answered", "expired", "superseded", "decided")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def require_parking(status: str, reason: str | None, revisit: str | None) -> dict[str, str]:
    """The frontmatter filing into `status` records, or a refusal; only parked takes a reason and a revisit date."""
    if status != "parked":
        if reason or revisit:
            raise ValueError("--reason and --revisit only apply when moving a brief to parked")
        return {}
    why = " ".join((reason or "").split())
    if why.lower() in ("", "parked"):
        raise ValueError("moving to parked needs --reason <why it is set aside>, not just 'parked'")
    if not (revisit and _ISO_DATE.fullmatch(revisit)):
        raise ValueError("moving to parked needs --revisit YYYY-MM-DD, the day to look at it again")
    try:
        datetime.date.fromisoformat(revisit)
    except ValueError:
        raise ValueError(f"--revisit {revisit!r} is not a real date; write YYYY-MM-DD") from None
    return {PARKED_REASON: why, REVISIT: revisit}


def has_closing_basis(fields: Mapping[str, str]) -> bool:
    """Whether the frontmatter names a reason for closing that stands without a list of ticked criteria."""
    return fields.get(CLOSED_REASON, "") not in ("", CRITERIA_BASIS)


def is_closed_question(fields: Mapping[str, str]) -> bool:
    """A question the questions store closed: it records the outcome and when, and has no criteria to tick."""
    return (
        fields.get("type") == QUESTION
        and fields.get("outcome") in CLOSED_OUTCOMES
        and bool(fields.get("answered_at"))
    )


def claims_no_completion(fields: Mapping[str, str]) -> bool:
    """Whether a close makes no claim the work was done (a closed question, won't do, superseded, duplicate), so it owes no evidence of it."""
    return is_closed_question(fields) or fields.get(CLOSED_REASON) in NOT_COMPLETED
