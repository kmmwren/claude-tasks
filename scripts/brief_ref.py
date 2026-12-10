"""The queue brief a closed ledger item was handed to, found wherever it has moved since."""

from __future__ import annotations

import pathlib
import re
from dataclasses import dataclass

from _paths import resolve_root
from transition import find_brief

# The downstream Stop gate parses brief ids with this shape; one id outside it breaks the whole
# fan-out line, so such ids are run singly.
GATE_BRIEF_ID = re.compile(r"[a-z0-9][a-z0-9-]*[a-z0-9]")


def absolute_brief(value: str | None) -> pathlib.Path | None:
    """The value as an absolute `.md` path (a leading ~ expanded), or None for an id or a relative path."""
    path = pathlib.Path(value).expanduser() if value else None
    return path if path and path.suffix == ".md" and path.is_absolute() else None


def bare_brief_id(value: str | None) -> str | None:
    """The value when it is a brief id rather than a path or prose."""
    return value if value and GATE_BRIEF_ID.fullmatch(value) else None


@dataclass(frozen=True)
class BriefRef:
    """The brief a closed item named, by id, and the queue it was filed in."""

    id: str
    queue: pathlib.Path

    @classmethod
    def of(
        cls, handed_to: str | None, recorded: pathlib.Path | None, brief: str | None
    ) -> BriefRef | None:
        """handed_to is a brief path or a bare id. An id is looked up in the queue of the brief path the
        item recorded, else in the default queue, so a handoff that recorded only ids still resolves."""
        if target := absolute_brief(handed_to):
            return cls(target.stem, target.parent.parent)
        brief_id = handed_to or (recorded.stem if recorded else bare_brief_id(brief))
        queue = recorded.parent.parent if recorded else resolve_root()
        return cls(brief_id, queue) if brief_id else None

    @property
    def names_a_brief(self) -> bool:
        """A peer session or prose in handed_to is not a brief, so not finding it loses nothing."""
        return GATE_BRIEF_ID.fullmatch(self.id) is not None

    def locate(self) -> pathlib.Path | None:
        """Where the brief sits now: its recorded folder goes stale as it moves through the queue."""
        return find_brief(self.id, self.queue)
