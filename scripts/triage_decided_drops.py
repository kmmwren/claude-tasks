#!/usr/bin/env python3
"""
triage_decided_drops.py: put back the briefs triage closed on a drop Claude had decided, not she.

A drop is her call. Each brief returns to inbox/ waiting on its question, which the store reopens as
a her-call question, so only her answer of "drop" closes it again. A dry run lists them and writes nothing.

Stdlib only.
"""

import dataclasses
import pathlib
import re
import sys
from typing import Protocol

from triage_close import LogEvent, MoveLog, reopen
from triage_questions import DECIDED, Asked, State

DECIDED_DROP = re.compile(r"^(q-[0-9a-f]+): Claude decided drop")


class QuestionStore(Protocol):
    def reopen_for_her(self, qid: str) -> object | None: ...


@dataclasses.dataclass(frozen=True)
class DecidedDrop:
    """A brief triage closed on `question_id`, which the store had decided on its default."""

    brief_id: str
    question_id: str


def decided_drops(root: pathlib.Path) -> list[DecidedDrop]:
    """The briefs whose latest move is a close on a decided drop, in the log's order, once each."""
    log = MoveLog(root)
    found: dict[str, DecidedDrop] = {}
    for row in log.records():
        match = DECIDED_DROP.match(row.evidence)
        if row.reason is LogEvent.DROPPED and match and log.last(row.brief_id) == row:
            found[row.brief_id] = DecidedDrop(row.brief_id, match[1])
    return [d for d in found.values() if _decided(d, root)]


def _decided(drop: DecidedDrop, root: pathlib.Path) -> bool:
    settled = Asked.read(root, drop.question_id)
    return settled.state is State.CLOSED and settled.outcome == DECIDED


def plan_text(drops: list[DecidedDrop]) -> str:
    questions = {d.question_id for d in drops}
    lines = [f"{len(drops)} briefs to reopen, {len(questions)} questions to reopen as her-call"]
    return "\n".join(lines + [f"  {d.brief_id} <- {d.question_id}" for d in drops])


def reopen_all(
    drops: list[DecidedDrop], root: pathlib.Path, today: str, store: QuestionStore
) -> list[DecidedDrop]:
    """Reopen each question, then its brief waiting on it; one that cannot be reopened is skipped and said."""
    reopened = []
    for drop in drops:
        try:
            if store.reopen_for_her(drop.question_id) is None:
                raise ValueError(f"question {drop.question_id} is not in the store")
            reopen(drop.brief_id, root, today, waiting_on=drop.question_id)
        except ValueError as err:
            print(f"triage: {drop.brief_id} not reopened: {err}", file=sys.stderr)
            continue
        reopened.append(drop)
    return reopened
