#!/usr/bin/env python3
"""
triage_questions.py — a question the inbox search cannot settle reaches Katherine's question store,
and the answer that closes it, hers or the default that stood, comes back into the brief.

The store lives in claude-config; it is loaded from its path, so a machine without it keeps the
question in the brief's notes alone and says so.

Stdlib only.
"""

import dataclasses
import enum
import functools
import importlib.util
import pathlib
import re
import sys
from collections.abc import Callable
from types import ModuleType

from deps import fm, parse_list
from readiness import section
from triage_brief import InboxBrief

STORE_SCRIPT = pathlib.Path.home() / ".claude" / "tools" / "ledger-viewer" / "questions_store.py"
QUESTION_PREFIX = "q-"
BLOCKERS = "blockers"
ASKER = "inbox-triage"
ANSWERED = (
    "answered"  # the store's outcome for a reply from her, as against an expiry on the default
)
# The store closes a question without a her-call tag on its own default at post time (claude-config dcbf6edc8).
DECIDED = "decided"
# How a settled question's note reads; an outcome not named here closed on the default without her.
VERBS = {ANSWERED: "Answered", "": "Answered", DECIDED: "Decided on its default"}
# Only her own answer closes a brief by drop; a default the store took, decided or expired, is not hers.
DROP_BASIS = {ANSWERED: "she answered drop"}
# "drop", "DECIDED: drop", or an option label before it: "(a) drop", "B: drop".
DROP_ANSWER = re.compile(r"\W*(?:[a-d][).:]\s*)?(?:decided\W*)?drop\b", re.IGNORECASE)

Poster = Callable[[InboxBrief, str], str | None]
"""Posts a brief's question and returns the blocker naming it, or None when it went nowhere."""


def unposted(_brief: InboxBrief, _question: str) -> str | None:
    return None


def _warn(why: str) -> None:
    print(f"triage: question kept in the brief's notes only, {why}", file=sys.stderr)


@functools.cache
def _store(script: pathlib.Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location("questions_store", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def question_store(script: pathlib.Path = STORE_SCRIPT) -> ModuleType:
    """The question store module, for the commands that act on questions already posted."""
    return _store(script)


def store_poster(script: pathlib.Path = STORE_SCRIPT) -> Poster:
    """Post to the question store, whose default answer is the recommendation the question names."""

    def post(brief: InboxBrief, question: str) -> str | None:
        if not script.exists():
            _warn(f"{script} is absent")
            return None
        context = f"Inbox brief `{brief.id}`: {brief.title}"
        try:
            posted = _store(script).post(ASKER, brief.title, question, context=context)
        except (Exception, SystemExit) as err:  # a broken store never loses the question
            _warn(f"{script.name} failed: {err}")
            return None
        return QUESTION_PREFIX + str(posted.id)

    return post


def question_blockers(brief: InboxBrief) -> tuple[str, ...]:
    blockers = parse_list(brief.fields.get(BLOCKERS, ""))
    return tuple(b for b in blockers if b.startswith(QUESTION_PREFIX))


def awaiting_answer(brief: InboxBrief) -> bool:
    return bool(question_blockers(brief))


def with_blockers(brief: InboxBrief, blockers: tuple[str, ...]) -> InboxBrief:
    if not blockers:
        return brief.without_field(BLOCKERS)
    return brief.with_field(BLOCKERS, f"[{', '.join(blockers)}]")


@dataclasses.dataclass(frozen=True)
class Gap:
    """A section the readiness gate reads, and how an answer is written into it."""

    field: str
    section: str
    render: Callable[[str], str]


GAPS = (
    Gap("goal", "Goal", str),
    Gap("criteria", "Success criteria", "- [ ] {}".format),
)


def with_answer(brief: InboxBrief, answer: str) -> InboxBrief:
    """The brief with `answer`, verbatim, in each section the gate found missing; the gate still judges it."""
    gaps = [g for g in GAPS if g.field in brief.missing]
    return functools.reduce(lambda b, g: b.with_section(g.section, g.render(answer)), gaps, brief)


class State(enum.Enum):
    OPEN = "blocked"
    CLOSED = "done"
    GONE = ""


@dataclasses.dataclass(frozen=True)
class Asked:
    """A question a brief waits on, as its file in the queue shows it."""

    blocker: str
    state: State
    answer: str = ""
    outcome: str = ""

    @classmethod
    def read(cls, root: pathlib.Path, blocker: str) -> "Asked":
        for state in (State.CLOSED, State.OPEN):
            path = root / state.value / f"{blocker}.md"
            if path.exists():
                text = path.read_text()
                answer = " ".join(section(text, "Answer").split())
                return cls(blocker, state, answer, fm(text).get("outcome", ""))
        return cls(blocker, State.GONE)

    @property
    def drops(self) -> bool:
        """She answered "drop"; a question closed on its default, decided or expired, is not her answer."""
        return (
            self.state is State.CLOSED
            and self.outcome in DROP_BASIS
            and bool(DROP_ANSWER.match(self.answer))
        )

    @property
    def supplies(self) -> bool:
        """Her own words, which may stand in for a field the brief lacks; a default that stood is not hers."""
        return self.state is State.CLOSED and self.outcome in (ANSWERED, "") and bool(self.answer)

    @property
    def settled(self) -> bool:
        """Closed, or lost, which would otherwise hold the brief forever; either way it waits no more."""
        return self.state is not State.OPEN

    def note(self, today: str) -> str:
        if self.state is State.GONE:
            return (
                f"- {self.blocker} disappeared unanswered {today}; asked again if still unsettled."
            )
        verb = VERBS.get(self.outcome, "Expired unanswered, default taken")
        return f"- {verb} {today} ({self.blocker}): {self.answer or '_no answer recorded_'}"
