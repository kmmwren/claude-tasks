#!/usr/bin/env python3
"""
exit_audit_moves.py: which briefs left a folder in the last day, and which of those the audit samples.

A brief moved between folders shows in `git log --no-renames` as a delete in one folder and an add in
another, in the same commit; rename detection misses them because the status line changes too. Pairing
the two by id recovers the move. A delete with no matching add is a removal from an open folder.

Moves are sorted into the classes a gamed queue would hide in, and each class is sampled with a random
generator seeded by the date, so a rerun on the same day audits the same briefs.

Stdlib only.
"""

import _compat  # noqa: F401  - version guard; must run before the imports and annotations below

# isort: split
import dataclasses
import datetime as dt
import enum
import pathlib
import random
import subprocess
from collections.abc import Callable, Iterable, Mapping, Sequence

from _paths import TASK_DIRS
from done_guard import OPEN_FOLDERS
from triage_promote import PROMOTED_LOG, SEARCH_FILL

WINDOW = dt.timedelta(hours=24)
DEFAULT_PER_CLASS = 2
WORK_FOLDERS = ("ready", "in-progress", "blocked")
DELETED = "(deleted)"
_COMMIT = "\x01"  # prefixes the commit line of `git log --format`
SEARCH_PROMOTION = f"{PROMOTED_LOG}: {SEARCH_FILL} ("


class HistoryError(Exception):
    """The queue's git history could not be read."""


class MoveClass(enum.StrEnum):
    """What a move is audited as; the declaration order is the order the classes are sampled in."""

    DONE = "work-done"
    INBOX_DONE = "inbox-done"
    SEARCH_PROMOTED = "search-promoted"
    PARKED = "parked"
    DELETED = "deleted"


@dataclasses.dataclass(frozen=True)
class Move:
    """One brief that left `src` for `dst` (`DELETED` when it only left) in one commit."""

    brief_id: str
    src: str
    dst: str
    commit: str

    @property
    def label(self) -> str:
        return f"{self.src}->{self.dst}"

    @property
    def deleted(self) -> bool:
        return self.dst == DELETED

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.brief_id, self.src, self.dst)


Folders = Mapping[str, str]  # brief id -> the folder it was added to (or deleted from) in a commit


def commit_moves(commit: str, added: Folders, deleted: Folders) -> list[Move]:
    """The moves one commit made: an id deleted from one folder and added to another, or only deleted from an open one."""
    moves = []
    for brief_id, src in deleted.items():
        dst = added.get(brief_id, DELETED)
        if dst != src and (dst != DELETED or src in OPEN_FOLDERS):
            moves.append(Move(brief_id, src, dst, commit))
    return moves


def _folder_and_id(path: str) -> tuple[str, str] | None:
    folder, _, name = path.partition("/")
    if folder in TASK_DIRS and name.endswith(".md") and "/" not in name:
        return folder, name.removesuffix(".md")
    return None


def parse_log(lines: Iterable[str]) -> list[Move]:
    """Every move in `git log --name-status` output whose commit lines start with the marker."""
    moves: list[Move] = []
    commit, added, deleted = "", dict[str, str](), dict[str, str]()
    for line in lines:
        if line.startswith(_COMMIT):
            moves += commit_moves(commit, added, deleted)
            commit, added, deleted = line[1:].strip(), {}, {}
            continue
        status, _, path = line.partition("\t")
        found = _folder_and_id(path)
        if found and status in ("A", "D"):
            (added if status == "A" else deleted)[found[1]] = found[0]
    return [*moves, *commit_moves(commit, added, deleted)]


def latest_each(moves: Iterable[Move]) -> list[Move]:
    """One move per (id, from, to): the log lists newest first, so the first seen is kept."""
    return list({m.key: m for m in reversed(list(moves))}.values())


@dataclasses.dataclass(frozen=True)
class History:
    """The queue's own git history, read-only."""

    root: pathlib.Path

    def _git(self, *args: str) -> str:
        command = ["git", "-C", str(self.root), *args]
        try:
            done = subprocess.run(command, capture_output=True, text=True, check=True)
        except (OSError, subprocess.CalledProcessError) as e:
            detail = getattr(e, "stderr", "") or str(e)
            raise HistoryError(f"git {args[0]} failed in {self.root}: {detail.strip()}") from e
        return done.stdout

    def moves(self, now: dt.datetime) -> list[Move]:
        """The moves committed in the 24 hours before `now`."""
        window = (f"--since={int((now - WINDOW).timestamp())}", f"--until={int(now.timestamp())}")
        out = self._git(
            *("log", "--no-renames", "--relative", *window),
            *("--name-status", f"--format={_COMMIT}%H", "--", *TASK_DIRS),
        )
        return latest_each(parse_log(out.splitlines()))

    def text(self, move: Move) -> str:
        """The brief as the commit left it in its new folder; empty for a deletion."""
        if move.deleted:
            return ""
        return self._git("show", f"{move.commit}:./{move.dst}/{move.brief_id}.md")


def classify(move: Move, text_of: Callable[[Move], str]) -> MoveClass | None:
    """The audit class of a move, or None for one the audit does not cover (a reopen, a plain claim)."""
    if move.deleted:
        return MoveClass.DELETED
    match (move.src, move.dst):
        case (src, "done") if src in WORK_FOLDERS:
            return MoveClass.DONE
        case ("inbox", "done"):
            return MoveClass.INBOX_DONE
        case ("inbox", "ready") if SEARCH_PROMOTION in text_of(move):
            return MoveClass.SEARCH_PROMOTED
        case (_, "parked"):
            return MoveClass.PARKED
    return None


def by_class(moves: Iterable[Move], text_of: Callable[[Move], str]) -> dict[MoveClass, list[Move]]:
    classes: dict[MoveClass, list[Move]] = {c: [] for c in MoveClass}
    for move in moves:
        if (cls := classify(move, text_of)) is not None:
            classes[cls].append(move)
    return classes


def sample(
    classes: Mapping[MoveClass, Sequence[Move]], per_class: int, day: dt.date
) -> list[tuple[MoveClass, Move]]:
    """Up to `per_class` moves of every class, chosen by a generator seeded with the day and the class."""
    picked: list[tuple[MoveClass, Move]] = []
    for cls in MoveClass:
        pool = sorted(classes.get(cls, ()), key=lambda m: m.key)
        chosen = random.Random(f"{day.isoformat()}:{cls.value}").sample(
            pool, min(per_class, len(pool))
        )
        picked += [(cls, m) for m in sorted(chosen, key=lambda m: m.key)]
    return picked
