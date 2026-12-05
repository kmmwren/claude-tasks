"""
triage_events.py: the outside event a waiting brief is held for, as a typed value.

The search model names the event as JSON, never as a command. Each kind parses only its own
validated fields, and the `blocked_by` entry that frees the brief is built here from them:
`pr:owner/repo#N`, `date:YYYY-MM-DD` or a brief id, each of which unblock.py already checks on its
own. An event is vouched for only when it can be read now (a PR that is open or merged, a date, a
brief that exists in the queue) and the brief, or the fill's own sources, name it.

Stdlib only.
"""

import abc
import dataclasses
import datetime
import enum
import pathlib
import re
from collections.abc import Mapping
from typing import Any, ClassVar, Self

from deps import DATE_PREFIX
from pr_wait import PR_PREFIX, PrWait
from transition import find_brief
from triage_sources import GH_ISSUE, PrState, PrStateCheck, pr_state

BRIEF_ID = re.compile(r"[\w.-]+", re.ASCII)
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
DONE_FOLDER = "done"


class Outlook(enum.Enum):
    """Where an event stands now, which decides what the waiting brief does."""

    PENDING = "pending"
    HAPPENED = "happened"
    UNRESOLVED = "unresolved"


@dataclasses.dataclass(frozen=True)
class World:
    """What the gate may ask about the outside: the queue, the day and the state of a PR."""

    root: pathlib.Path
    today: datetime.date
    prs: PrStateCheck = pr_state


class WaitEvent(abc.ABC):
    """An event the work cannot start before. A kind is one subclass."""

    kind: ClassVar[str]

    @classmethod
    @abc.abstractmethod
    def parse(cls, raw: Mapping[str, Any]) -> Self | None:
        """The event `raw` spells, None unless every field of this kind is valid."""

    @abc.abstractmethod
    def blocker(self) -> str:
        """The `blocked_by` entry that stands for this event."""

    @abc.abstractmethod
    def outlook(self, world: World) -> Outlook: ...

    @abc.abstractmethod
    def mentioned_in(self, text: str) -> bool: ...

    def names(self, source: str) -> bool:
        """`source` is this event's own reference, which counts as a source once it is resolved."""
        return False

    def cited(self, brief_text: str, fill_text: str) -> bool:
        """The filed brief or what the fill wrote names this event."""
        return self.mentioned_in(brief_text) or self.mentioned_in(fill_text)


@dataclasses.dataclass(frozen=True)
class PrMerged(WaitEvent):
    wait: PrWait
    kind: ClassVar[str] = "pr"

    @classmethod
    def parse(cls, raw: Mapping[str, Any]) -> Self | None:
        repo, number = raw.get("repo"), raw.get("number")
        if not isinstance(repo, str) or type(number) is not int:
            return None
        wait = PrWait.parse(f"{PR_PREFIX}{repo}#{number}")
        return cls(wait) if wait else None

    def blocker(self) -> str:
        return str(self.wait)

    def outlook(self, world: World) -> Outlook:
        match world.prs(self.wait.repo, self.wait.number):
            case PrState.OPEN:
                return Outlook.PENDING
            case PrState.MERGED:
                return Outlook.HAPPENED
            case _:
                return Outlook.UNRESOLVED

    def _is(self, repo: str, number: str) -> bool:
        return repo == self.wait.repo and int(number) == self.wait.number

    def mentioned_in(self, text: str) -> bool:
        return any(self._is(m[1], m[2]) for m in GH_ISSUE.finditer(text))

    def names(self, source: str) -> bool:
        m = GH_ISSUE.fullmatch(source)
        return m is not None and self._is(m[1], m[2])


@dataclasses.dataclass(frozen=True)
class DateArrives(WaitEvent):
    on: datetime.date
    kind: ClassVar[str] = "date"

    @classmethod
    def parse(cls, raw: Mapping[str, Any]) -> Self | None:
        day = raw.get("on")
        if not isinstance(day, str) or not ISO_DATE.fullmatch(day):
            return None
        try:
            return cls(datetime.date.fromisoformat(day))
        except ValueError:
            return None

    def blocker(self) -> str:
        return f"{DATE_PREFIX}{self.on.isoformat()}"

    def outlook(self, world: World) -> Outlook:
        return Outlook.HAPPENED if self.on <= world.today else Outlook.PENDING

    def mentioned_in(self, text: str) -> bool:
        return self.on.isoformat() in text

    def cited(self, brief_text: str, fill_text: str) -> bool:
        """A date has nothing to look up, so only the filed brief can vouch for it."""
        return self.mentioned_in(brief_text)


@dataclasses.dataclass(frozen=True)
class BriefDone(WaitEvent):
    id: str
    kind: ClassVar[str] = "brief"

    @classmethod
    def parse(cls, raw: Mapping[str, Any]) -> Self | None:
        brief_id = raw.get("id")
        return cls(brief_id) if isinstance(brief_id, str) and BRIEF_ID.fullmatch(brief_id) else None

    def blocker(self) -> str:
        return self.id

    def outlook(self, world: World) -> Outlook:
        path = find_brief(self.id, world.root)
        if path is None:
            return Outlook.UNRESOLVED
        return Outlook.HAPPENED if path.parent.name == DONE_FOLDER else Outlook.PENDING

    def mentioned_in(self, text: str) -> bool:
        return re.search(rf"(?<![\w.-]){re.escape(self.id)}(?![\w-])", text) is not None

    def names(self, source: str) -> bool:
        return any(m[1] == self.id for m in re.finditer(r"(?:\w[\w-]*)/([\w.-]+)\.md", source))


EVENTS: dict[str, type[WaitEvent]] = {e.kind: e for e in (PrMerged, DateArrives, BriefDone)}


def parse_event(raw: Any) -> WaitEvent | None:
    """The typed event a model's `wait` object spells, None for no event or one that is not valid."""
    kind = raw.get("kind") if isinstance(raw, dict) else None
    event = EVENTS.get(kind) if isinstance(kind, str) else None
    return event.parse(raw) if event else None
