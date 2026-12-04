#!/usr/bin/env python3
"""
bound_goals.py: the goals a session is bound to, read the way the host's goal hook reads them.

The host keeps goal files and binding rules in a hooks library (`$GOAL_HOOKS_LIB`, default
`~/.claude/hooks/lib`: `goals.load` and `goal_binding.is_bound`). This runs that library in a child
process, so its imports never mix with this plugin's, and turns each bound goal into a `Goal` whose
queue is the known root named by the goal's queue folder. A missing library or a failure is a warning
and no goals, never an error.

  python scripts/bound_goals.py SESSION_ID [TRANSCRIPT]     # prints the bound goal ids
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
from collections.abc import Mapping, Sequence

from _paths import known_roots, text_of, warn
from deps import queue_name, resolve_queue
from facts import read_project_table
from session_goal import Goal, listed_titles

LIB_ENV = "GOAL_HOOKS_LIB"
DEFAULT_LIB = "~/.claude/hooks/lib"
TIMEOUT_S = 20

LOAD_BOUND_GOALS_SCRIPT = """
import json, sys
sys.path.insert(0, sys.argv[1])
import goal_binding, goals
sid, transcript = sys.argv[2], sys.argv[3] or None
bound = [g for g in goals.load(None, lambda message: None)
         if g.get("milestones") and goal_binding.is_bound(g, sid, transcript)]
print(json.dumps([{**g, "queue_dir": goals.queue_dir(g)} for g in bound], default=str))
"""


class HooksLibError(RuntimeError):
    """The host's hooks library is absent or its child process failed."""


def hooks_lib() -> pathlib.Path:
    return pathlib.Path(os.environ.get(LIB_ENV) or DEFAULT_LIB).expanduser()


def _rows(session_id: str, transcript: str) -> list[Mapping[str, object]]:
    lib = hooks_lib()
    if not (lib / "goal_binding.py").is_file():
        raise HooksLibError(f"{lib / 'goal_binding.py'} is not a file")
    done = subprocess.run(
        [sys.executable, "-c", LOAD_BOUND_GOALS_SCRIPT, str(lib), session_id, transcript],
        capture_output=True,
        text=True,
        timeout=TIMEOUT_S,
        check=False,
    )
    if done.returncode:
        raise HooksLibError(f"exited {done.returncode}: {done.stderr.strip()[-200:]}")
    rows = json.loads(done.stdout or "[]")
    return [r for r in rows if isinstance(r, Mapping)]


def _milestones(row: Mapping[str, object]) -> list[Mapping[str, object]]:
    listed = row.get("milestones")
    return (
        [m for m in listed if isinstance(m, Mapping) and m.get("id")]
        if isinstance(listed, list)
        else []
    )


def _queue(row: Mapping[str, object], roots: Sequence[pathlib.Path]) -> pathlib.Path | None:
    folder = pathlib.PurePosixPath(text_of(row, "queue_dir"))
    name = queue_name(pathlib.Path(folder)) if folder.name else ""
    return resolve_queue(name, roots) if name else None


def goal_of_row(row: Mapping[str, object], roots: Sequence[pathlib.Path]) -> Goal:
    slug = text_of(row, "slug")
    queue = _queue(row, roots)
    if queue is None:
        warn(
            f"goal {slug}: no known queue for {text_of(row, 'queue_dir')!r}; milestone states not read"
        )
    marks = _milestones(row)
    titles = {str(m["id"]): str(m.get("title") or m["id"]) for m in marks}
    if queue is not None:
        titles |= listed_titles(read_project_table(queue))
    return Goal(
        slug,
        text_of(row, "title") or slug,
        text_of(row, "definition_of_done"),
        tuple(str(m["id"]) for m in marks),
        queue or pathlib.Path(os.devnull),
        titles,
    )


def bound_goals(session_id: str, transcript: str = "") -> list[Goal]:
    """One Goal per goal the host binds to the session; empty (with a warning on a fault) when none or unreadable."""
    try:
        rows = _rows(session_id, transcript)
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        HooksLibError,
    ) as err:  # the prompt prints without its goals
        warn(f"bound goals not read: {type(err).__name__}: {err}")
        return []
    roots = known_roots(pathlib.Path(os.devnull))
    return [goal_of_row(r, roots) for r in rows if text_of(r, "slug")]


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.exit("usage: bound_goals.py SESSION_ID [TRANSCRIPT]")
    for goal in bound_goals(args[0], args[1] if len(args) > 1 else ""):
        print(goal.id)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
