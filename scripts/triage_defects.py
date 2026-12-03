#!/usr/bin/env python3
"""
triage_defects.py: escalate a queue-tooling defect brief that has sat in the inbox too long.

A defect in the queue's own tooling is tagged `queue-tooling-defect`. Left unworked it keeps
corrupting every other brief, so once it is older than `defect_days` it is raised to importance 1
before the promotion pass, which moves it to ready/ through the same readiness gate as any brief.
One that still fails the gate stays in the inbox and is flagged to the owner with what it lacks.

Stdlib only.
"""

import dataclasses
import datetime
import pathlib
from collections.abc import Collection, Sequence

from _concurrency import atomic_write, require_lock
from prioritise import DEFECT_TAG
from triage_alerts import Alert, AlertReason
from triage_brief import InboxBrief
from triage_close import CloseRules, eligible
from triage_promote import Gate

TOP_IMPORTANCE = "1"


def filed_days(brief: InboxBrief, today: datetime.date) -> int | None:
    """Days since `created`, which later edits never reset; None when it is not a date."""
    try:
        return (today - datetime.date.fromisoformat(brief.fields.get("created", ""))).days
    except ValueError:
        return None


@dataclasses.dataclass(frozen=True)
class AgedDefect:
    brief: InboxBrief
    days: int

    def alert(self, gate: Gate) -> Alert:
        """The flag for a defect still in the inbox, naming what the readiness gate wants of it."""
        lacking = gate.unready(self.brief)
        detail = f"in the inbox {self.days} days" + (
            f"; not ready: {'; '.join(lacking)}" if lacking else ""
        )
        return Alert(self.brief.id, self.brief.title, AlertReason.TOOLING_DEFECT, detail)

    @property
    def needs_raise(self) -> bool:
        return self.brief.fields.get("importance") != TOP_IMPORTANCE


def aged_defects(
    inbox: Sequence[InboxBrief], rules: CloseRules, today: datetime.date
) -> list[AgedDefect]:
    """The unclaimed tooling-defect briefs filed more than `rules.defect_days` ago."""
    found = [
        AgedDefect(b, days)
        for b in inbox
        if DEFECT_TAG in b.tags and eligible(b)
        for days in [filed_days(b, today)]
        if days is not None and days > rules.defect_days
    ]
    return sorted(found, key=lambda d: d.brief.id)


def raise_importance(defect: AgedDefect, root: pathlib.Path) -> bool:
    """Write importance 1 into the brief unless it changed since it was read; True when written."""
    path = defect.brief.path
    with require_lock(root):
        if not path.exists() or path.read_text() != defect.brief.text:
            return False
        atomic_write(path, defect.brief.with_field("importance", TOP_IMPORTANCE).text)
    return True


def escalate(
    defects: Sequence[AgedDefect], root: pathlib.Path, apply: bool, skip: Collection[str] = ()
) -> list[str]:
    """Raise each defect that needs it and return the ids written; a dry run writes nothing."""
    pending = [d for d in defects if apply and d.needs_raise and d.brief.id not in skip]
    return [d.brief.id for d in pending if raise_importance(d, root)]
