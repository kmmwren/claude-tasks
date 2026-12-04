#!/usr/bin/env python3
"""
session_goal.py: which goal a brief serves, and binding a session to it.

A queue's `project.toml` carries `[[goals]]` tables (`id`, `title`, `words`, `milestones`), the single record of
a session's end goal. A brief serves the goal whose milestones include the `milestone:` of its ROOT: the brief at
the top of its `parent:` chain, followed through routed stubs (`<queue>/routed/<id>.md`, whose `routed-to:` names
the queue the brief moved to).

Binding runs the host's goal_binding.py (`$GOAL_BINDING_SCRIPT`, default `~/.claude/hooks/lib/goal_binding.py`)
for the session in `$CLAUDE_SESSION_ID` (else `$CLAUDE_CODE_SESSION_ID`). Both are optional: a missing session id
or script is a warning, never an error.

  python scripts/session_goal.py [--root QUEUE] BRIEF_ID     # prints the goal id, or nothing
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import pathlib
import subprocess
import sys
from collections.abc import Mapping, Sequence

from _paths import Warn, known_roots, resolve_root, text_of, warn
from deps import Brief, QueueRef, fm, load_queue, queue_name, resolve_queue
from facts import read_project_table
from readiness import raw_title

SESSION_ENV = ("CLAUDE_SESSION_ID", "CLAUDE_CODE_SESSION_ID")
BINDING_ENV = "GOAL_BINDING_SCRIPT"
BIND_TIMEOUT_S = 10


def binding_script() -> pathlib.Path:
    configured = os.environ.get(BINDING_ENV)
    return pathlib.Path(configured or "~/.claude/hooks/lib/goal_binding.py").expanduser()


def bind_command(goal_id: str, warn_with: Warn = warn) -> str | None:
    """The command a session runs to bind itself, for the resume prompt to print; None, with a warning, when the script is absent."""
    script = binding_script()
    if not script.is_file():
        warn_with(f"no bind command for goal {goal_id}: {script} is not a file")
        return None
    return f"python3 {script} bind {goal_id}"


def listed_titles(table: Mapping[str, object]) -> dict[str, str]:
    """Milestone id -> its text in the table's `[[milestones]]`; a milestone with none is left out."""
    rows = table.get("milestones")
    listed = (
        {
            text_of(r, "id"): text_of(r, "title") or text_of(r, "plain")
            for r in rows
            if isinstance(r, dict)
        }
        if isinstance(rows, list)
        else {}
    )
    return {m: title for m, title in listed.items() if m and title}


@dataclasses.dataclass(frozen=True)
class Goal:
    """One `[[goals]]` table of a queue's project.toml."""

    id: str
    title: str
    words: str
    milestones: tuple[str, ...]
    queue: pathlib.Path
    titles: Mapping[str, str] = dataclasses.field(default_factory=dict)

    @classmethod
    def read_all(cls, queue: pathlib.Path) -> list[Goal]:
        table = read_project_table(queue)
        rows = table.get("goals")
        found = (
            [r for r in rows if isinstance(r, dict) and text_of(r, "id")]
            if isinstance(rows, list)
            else []
        )
        titles = listed_titles(table)
        return [
            cls(
                text_of(r, "id"),
                text_of(r, "title") or text_of(r, "id"),
                text_of(r, "words"),
                tuple(str(m) for m in r.get("milestones") or []),
                queue,
                titles,
            )
            for r in found
        ]

    def serves(self, milestone: str) -> bool:
        return bool(milestone) and milestone in self.milestones

    def milestone_titles(self) -> dict[str, str]:
        """Milestone id -> its text, the id itself when it has none."""
        return {m: self.titles.get(m) or m for m in self.milestones}


def _slug(queue: pathlib.Path) -> str:
    return text_of(read_project_table(queue).get("project"), "slug")


def _destination(name: str, roots: Sequence[pathlib.Path]) -> pathlib.Path | None:
    """The queue a stub's `routed-to:` names: its folder name or the project slug of exactly one known root."""
    matches = [r for r in roots if name in (queue_name(r), _slug(r))]
    return matches[0] if len(matches) == 1 else None


def title_of(brief: Brief) -> str:
    """The brief's title as written, `#` included; fm() would cut `Review PR #42 now` at the `#`."""
    return raw_title(brief.body).strip("\"'") or brief.id


@dataclasses.dataclass(frozen=True)
class Located:
    """A brief and the queue that holds it."""

    brief: Brief
    queue: pathlib.Path

    @property
    def title(self) -> str:
        return title_of(self.brief)


class QueueIndex:
    """The briefs of each queue by id, each queue read once however many hops of a walk land in it."""

    def __init__(self) -> None:
        self._by_queue: dict[pathlib.Path, dict[str, Brief]] = {}

    def find(self, brief_id: str, queue: pathlib.Path) -> Located | None:
        key = queue.resolve()
        if key not in self._by_queue:
            self._by_queue[key] = {b.id: b for b in reversed(load_queue(queue))}
        brief = self._by_queue[key].get(brief_id)
        return Located(brief, queue) if brief else None


def locate(
    brief_id: str,
    queue: pathlib.Path,
    roots: Sequence[pathlib.Path],
    index: QueueIndex | None = None,
) -> Located | None:
    """The brief in `queue`, else where its routed stub there says it went."""
    index = index or QueueIndex()
    found = index.find(brief_id, queue)
    if found:
        return found
    stub = queue / "routed" / f"{brief_id}.md"
    try:
        name = fm(stub.read_text()).get("routed-to", "") if stub.is_file() else ""
    except (OSError, UnicodeDecodeError):
        return None
    target = _destination(name, roots) if name else None
    return index.find(brief_id, target) if target and target != queue else None


def _parent_step(
    parent: str, queue: pathlib.Path, roots: Sequence[pathlib.Path]
) -> tuple[pathlib.Path, str] | None:
    """Where a `parent:` leads: the same queue for a plain id, the known queue a `<queue>:<id>` names, None at the top."""
    ref = QueueRef.parse(parent) if parent else None
    if ref is None:
        return (queue, parent) if parent else None
    target = resolve_queue(ref.queue, roots)
    return (target, ref.id) if target else None


def root_of(
    brief_id: str, queue: pathlib.Path, roots: Sequence[pathlib.Path] = ()
) -> Located | None:
    """The brief at the top of `brief_id`'s `parent:` chain, None when the brief is not found."""
    index = QueueIndex()
    seen: set[tuple[pathlib.Path, str]] = set()
    top: Located | None = None
    current = brief_id
    while (queue.resolve(), current) not in seen:
        seen.add((queue.resolve(), current))
        found = locate(current, queue, roots, index)
        if found is None:
            return top
        top, queue = found, found.queue
        step = _parent_step(found.brief.fields.get("parent", "").strip(), queue, roots)
        if step is None:
            return top
        queue, current = step
    return top


def goal_of_brief(
    brief_id: str, queue: pathlib.Path, roots: Sequence[pathlib.Path] | None = None
) -> Goal | None:
    """The goal whose milestones include the root brief's `milestone:`, in the root's own queue."""
    top = root_of(brief_id, queue, known_roots(queue) if roots is None else roots)
    milestone = top.brief.milestone if top else ""
    return next((g for g in Goal.read_all(top.queue) if g.serves(milestone)), None) if top else None


def session_id() -> str | None:
    return next((os.environ[n] for n in SESSION_ENV if os.environ.get(n)), None)


def bind(goal: Goal, warn_with: Warn = warn) -> bool:
    """Bind the current session to the goal; a warning (and False) when it has no id or the script fails."""
    sid = session_id()
    if sid is None:
        warn_with(f"goal {goal.id} not bound: no {SESSION_ENV[0]} in the environment")
        return False
    script = binding_script()
    try:
        done = subprocess.run(
            [sys.executable, str(script), "bind", goal.id, sid],
            capture_output=True,
            text=True,
            timeout=BIND_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as err:
        warn_with(f"goal {goal.id} not bound: {script} did not run: {err}")
        return False
    if done.returncode:
        warn_with(
            f"goal {goal.id} not bound: {script} exited {done.returncode}: {done.stderr.strip()[:200]}"
        )
    return not done.returncode


def bind_claim(brief_id: str, queue: pathlib.Path, warn_with: Warn = warn) -> Goal | None:
    """Bind the session to the goal a just-claimed brief serves; None (and a warning on a fault) when it has none."""
    try:
        goal = goal_of_brief(brief_id, queue)
    except (OSError, ValueError) as err:  # a claim must never fail on the goal lookup
        warn_with(f"goal not bound for {brief_id}: {type(err).__name__}: {err}")
        return None
    if goal is not None:
        bind(goal, warn_with)
    return goal


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Print the goal id a brief serves.")
    ap.add_argument("brief_id")
    ap.add_argument("--root", default=None)
    args = ap.parse_args(argv)
    queue = pathlib.Path(args.root).expanduser() if args.root else resolve_root()
    goal = goal_of_brief(args.brief_id, queue)
    if goal:
        print(goal.id)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
