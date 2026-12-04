#!/usr/bin/env python3
"""
triage_drops.py: a model-suggested drop is a question to Katherine, and only her answer closes it.

The question goes to the same store as an unsettled search question, with drop as the recommendation
and the model's reason beside it, and the brief waits on it like any other question. An answer of
"drop" closes the brief to done/ with that question as the evidence; any other answer is folded into
the brief like a search answer, and a question that expired on its default closes nothing. An expired
drop question is asked again, so the brief never sits unseen; once she has replied it is not.

Stdlib only.
"""

import dataclasses
import pathlib
import re
from collections.abc import Mapping, Sequence

from class_log import BriefClass, Verdict
from triage_brief import InboxBrief
from triage_close import Move, Reason, eligible
from triage_promote import rewrite
from triage_questions import (
    ANSWERED,
    DECIDED,
    DROP_BASIS,
    VERBS,
    Asked,
    Poster,
    awaiting_answer,
    question_blockers,
    with_blockers,
)

NO_REASON = "no reason given"
ASKED_DROP = re.compile(r"^- Asked \S+ \((q-[0-9a-f]+)\): Drop inbox brief ", re.MULTILINE)
REPLIED = re.compile(
    rf"^- (?:{VERBS[ANSWERED]}|{VERBS[DECIDED]}) \S+ \((q-[0-9a-f]+)\)", re.MULTILINE
)


@dataclasses.dataclass(frozen=True)
class DropAsk:
    """The question whether to drop one brief, and the blocker it was posted under once it was."""

    brief_id: str
    title: str
    reason: str
    blocker: str = ""

    @property
    def opening(self) -> str:
        return f"Drop inbox brief `{self.brief_id}` ({self.title})?"

    @property
    def question(self) -> str:
        return f"{self.opening}\nRecommendation: drop, {self.reason}"

    def posted(self, brief: InboxBrief, post: Poster) -> "DropAsk":
        """Sent to Katherine's question store; the blocker stays empty when the store takes nothing."""
        return dataclasses.replace(self, blocker=post(brief, self.question) or "")

    def written(self, brief: InboxBrief, today: str) -> InboxBrief:
        """The brief noting the question and waiting on it."""
        asked = brief.with_note(f"- Asked {today} ({self.blocker}): {self.opening}")
        return with_blockers(asked, (*question_blockers(asked), self.blocker))

    def recorded(self, brief: InboxBrief, root: pathlib.Path, today: str) -> bool:
        """Written into the brief, unless it changed since it was read."""
        return rewrite(brief, self.written(brief, today), root)


@dataclasses.dataclass(frozen=True)
class DropPlan:
    """The drops to ask about now, and the drop-called briefs she is already being asked about or has answered."""

    asks: list[DropAsk]
    settled: frozenset[str]


def _ask(verdict: Verdict) -> DropAsk:
    return DropAsk(verdict.brief_id, verdict.title, " ".join(verdict.reason.split()) or NO_REASON)


def plan_drops(verdicts: Sequence[Verdict], inbox: Mapping[str, InboxBrief]) -> DropPlan:
    """Ask about each eligible drop verdict whose brief waits on no question and was never asked this."""
    asks: list[DropAsk] = []
    settled: set[str] = set()
    for verdict in verdicts:
        brief = inbox.get(verdict.brief_id)
        if verdict.cls is not BriefClass.DROP or brief is None or not eligible(brief):
            continue
        ask = _ask(verdict)
        if awaiting_answer(brief) or _replied(brief):
            settled.add(brief.id)
        else:
            asks.append(ask)
    return DropPlan(asks, frozenset(settled))


def _replied(brief: InboxBrief) -> bool:
    """A drop question about this brief was answered or decided; an expired one does not count."""
    return bool(set(REPLIED.findall(brief.notes)) & set(ASKED_DROP.findall(brief.notes)))


def drop_move(brief: InboxBrief, root: pathlib.Path) -> Move | None:
    """The close for a brief one of whose questions was answered or decided "drop", if it is still hers to close."""
    if not eligible(brief):
        return None
    asked = dict.fromkeys((*question_blockers(brief), *REPLIED.findall(brief.notes)))
    for blocker in asked:
        settled = Asked.read(root, blocker)
        if settled.drops:
            basis = DROP_BASIS[settled.outcome]
            return Move(brief.id, brief.title, "inbox", Reason.DROPPED, f"{blocker}: {basis}")
    return None


def drops_plan(asks: Sequence[DropAsk]) -> str:
    """The questions a dry run would post, one line per brief."""
    lines = [f"{len(asks)} drop questions to ask (briefs stay until she answers)"]
    return "\n".join(lines + [f"  {a.brief_id}: {a.reason}" for a in asks])
