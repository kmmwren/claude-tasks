#!/usr/bin/env python3
"""
goal_checklist.py: render a goal's checklist from its milestones and the briefs that carry them.

For each `[[goals]]` table in the queue's project.toml this writes `<goal id>.md` into the checklists folder
(`$CLAUDE_CHECKLISTS_DIR`, default `~/.claude/checklists`): one line per milestone, the briefs placed under it
indented two spaces, their children two more. A brief is placed under its own `milestone:`, else under its
parent's. Parked briefs are left out.

  [x] done   [>] in review (blocked only on pull requests)   [~] in progress   [!] blocked   [ ] open

  python scripts/goal_checklist.py [--root QUEUE] [--goal ID] [--out DIR]
"""

from __future__ import annotations

import argparse
import dataclasses
import enum
import os
import pathlib
import re
import sys
from collections.abc import Iterable, Sequence

from _concurrency import atomic_write
from _paths import Warn, resolve_root, warn
from deps import Brief, load_queue
from milestones import members
from pr_wait import is_pr_wait
from session_goal import Goal, title_of

CHECKLISTS_ENV = "CLAUDE_CHECKLISTS_DIR"
DEFAULT_DIR = "~/.claude/checklists"
INDENT = "  "
CHECKLIST_ITEM = re.compile(r"^\s*- \[(.)\]")

SCOPE_RULE = (
    "Your scope is the whole goal, not only the items pasted below. Before working anything, create a "
    "ledger item for each open milestone and for each unticked checklist item (every line not marked "
    "[x], the indented ones under their parent), with metadata.brief set where a brief is named. Then "
    "work them."
)


class State(enum.Enum):
    """A checklist marker, ordered from most to least active for a milestone's roll-up."""

    DONE = "x"
    ACTIVE = "~"
    REVIEW = ">"
    BLOCKED = "!"
    OPEN = " "

    @classmethod
    def of(cls, brief: Brief) -> State:
        if brief.status == "done":
            return cls.DONE
        if brief.status == "in-progress":
            return cls.ACTIVE
        if brief.status == "blocked":
            waits = brief.blocked_by
            return cls.REVIEW if waits and all(is_pr_wait(w) for w in waits) else cls.BLOCKED
        return cls.OPEN

    @classmethod
    def rollup(cls, states: Sequence[State]) -> State:
        if states and all(s is cls.DONE for s in states):
            return cls.DONE
        return next((s for s in (cls.ACTIVE, cls.REVIEW, cls.BLOCKED) if s in states), cls.OPEN)

    @property
    def box(self) -> str:
        return f"[{self.value}]"


class Placement:
    """Which milestone and parent each live brief of a queue sits under."""

    def __init__(self, briefs: Iterable[Brief]) -> None:
        self.briefs = {b.id: b for b in briefs if b.status != "parked"}

    def parent_of(self, brief: Brief) -> Brief | None:
        return self.briefs.get(brief.fields.get("parent", "").strip())

    def milestone_of(self, brief: Brief) -> str:
        seen: set[str] = set()
        current: Brief | None = brief
        while current is not None and current.id not in seen:
            if current.milestone:
                return current.milestone
            seen.add(current.id)
            current = self.parent_of(current)
        return ""

    def members(self, milestone: str) -> list[Brief]:
        return sorted(
            members(self.briefs.values(), milestone, self.milestone_of), key=lambda b: b.id
        )

    def children(self, brief: Brief, members: Sequence[Brief]) -> list[Brief]:
        return [m for m in members if self.parent_of(m) is brief]

    def tops(self, members: Sequence[Brief]) -> list[Brief]:
        return [m for m in members if self.parent_of(m) not in members]


def _lines(
    brief: Brief, placement: Placement, members: Sequence[Brief], depth: int, seen: set[str]
) -> list[str]:
    seen.add(brief.id)
    own = [f"{INDENT * depth}- {State.of(brief).box} {title_of(brief)}"]
    kids = [k for k in placement.children(brief, members) if k.id not in seen]
    return own + [line for k in kids for line in _lines(k, placement, members, depth + 1, seen)]


@dataclasses.dataclass(frozen=True)
class MilestoneState:
    """A milestone of a goal and where its briefs stand."""

    id: str
    title: str
    state: State

    @property
    def line(self) -> str:
        label = self.id if self.title == self.id else f"{self.id} {self.title}"
        return f"- {self.state.box} {label}"


def milestone_states(goal: Goal, briefs: Sequence[Brief] | None = None) -> list[MilestoneState]:
    """Each of the goal's milestones in order, with its roll-up; the queue's briefs are read when not given."""
    placement = Placement(load_queue(goal.queue) if briefs is None else briefs)
    titles = goal.milestone_titles()
    return [
        MilestoneState(m, titles[m], State.rollup([State.of(b) for b in placement.members(m)]))
        for m in goal.milestones
    ]


def _milestone_lines(milestone: MilestoneState, placement: Placement) -> list[str]:
    members = placement.members(milestone.id)
    seen: set[str] = set()
    body = [
        line for b in placement.tops(members) for line in _lines(b, placement, members, 1, seen)
    ]
    body += [
        line for b in members if b.id not in seen for line in _lines(b, placement, members, 1, seen)
    ]
    return [milestone.line, *body]


def render(goal: Goal, briefs: Sequence[Brief] | None = None) -> str:
    """The checklist text for `goal`; the queue's briefs are read when not given."""
    live = load_queue(goal.queue) if briefs is None else briefs
    placement = Placement(live)
    lines = [f"# {goal.title}", ""]
    for milestone in milestone_states(goal, live):
        lines += _milestone_lines(milestone, placement)
    return "\n".join(lines) + "\n"


def checklists_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get(CHECKLISTS_ENV) or DEFAULT_DIR).expanduser()


def write_all(
    queue: pathlib.Path, out: pathlib.Path | None = None, only: str | None = None
) -> list[pathlib.Path]:
    """Write `<goal id>.md` for each goal of the queue (just `only`, when named); the paths written.

    The project table is parsed once, by Goal.read_all, and the briefs are loaded once for every goal.
    """
    goals = [g for g in Goal.read_all(queue) if only in (None, g.id)]
    if not goals:
        return []
    briefs = load_queue(queue)
    folder = out if out is not None else checklists_dir()
    paths = []
    for goal in goals:
        path = folder / f"{goal.id}.md"
        text = render(goal, briefs)
        if not path.is_file() or path.read_text() != text:
            atomic_write(path, text)
        paths.append(path)
    return paths


def refresh(queue: pathlib.Path, warn_with: Warn = warn, out: pathlib.Path | None = None) -> None:
    """Re-render the queue's checklists after a move; a failure is a warning, never an error."""
    try:
        write_all(queue, out)
    except (OSError, ValueError) as err:  # a checklist must never block a transition
        warn_with(f"checklist not refreshed for {queue}: {type(err).__name__}: {err}")


@dataclasses.dataclass(frozen=True)
class Checklist:
    """A checklist file of the goal and how many of its items are still unticked."""

    path: pathlib.Path
    total: int
    unticked: int

    @classmethod
    def read(cls, path: pathlib.Path) -> Checklist:
        marks = [
            m.group(1)
            for line in path.read_text(errors="replace").splitlines()
            if (m := CHECKLIST_ITEM.match(line))
        ]
        return cls(path, len(marks), sum(1 for mark in marks if mark != "x"))

    def line(self) -> str:
        return f"- {self.path} ({self.total} items, {self.unticked} unticked)"


def _read_checklist(path: pathlib.Path) -> Checklist | None:
    try:
        return Checklist.read(path)
    except OSError as err:
        warn(f"skipping unreadable checklist {path}: {type(err).__name__}: {err}")
        return None


def checklists_for(goal: Goal) -> list[Checklist]:
    """The goal's rendered `<id>.md` and any hand-kept `<id>-*.md` in the checklists folder."""
    folder = checklists_dir()
    paths = [folder / f"{goal.id}.md", *sorted(folder.glob(f"{goal.id}-*.md"))]
    return [c for c in (_read_checklist(p) for p in paths if p.is_file()) if c]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Render goal checklists from a queue's project.toml.")
    ap.add_argument("--root", default=None)
    ap.add_argument("--goal", default=None)
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    queue = pathlib.Path(args.root).expanduser() if args.root else resolve_root()
    out = pathlib.Path(args.out).expanduser() if args.out else None
    written = write_all(queue, out, args.goal)
    if args.goal and not written:
        warn(f"no goal {args.goal!r} in {queue / 'project.toml'}", prefix="error")
        return 1
    for path in written:
        print(path)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
