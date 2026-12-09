#!/usr/bin/env python3
"""
fan_out.py: gate and claim several briefs for one session, and print only what to dispatch.

A coordinator resuming a dozen handed-off briefs must not read their bodies: each is tens of KB, and the
context they fill is what forces the next handoff. This reads frontmatter only, holds a brief that cannot
start, claims the rest as the caller's session, and prints one line per brief. The agent dispatched for a
brief reads that brief itself.

  python scripts/fan_out.py <id> [<id> ...] [--root DIR] [--session SESSION_ID] [--no-sync]

Prints `dispatch: <id> <path>` or `[hold: <id> <reason>]` per id. The claim is `session <first 8 of the
session id>`, the form the worktree gate compares, so the session's own subagents are never locked out.
Exit 2 when no session id is known.
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import pathlib
import re
import sys
from collections.abc import Sequence

from _paths import SESSION_ENV, known_roots, require_queue, resolve_root
from deps import Brief, brief_id, done_ids, fm, fm_repeated, unmet
from git_sync import sync_commit, warn_if_deferred
from picks import note_choice
from transition import find_brief, move_brief

SESSION_PREFIX_LENGTH = 8
BRIEF_ID = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?")
DONE = "done"
IN_PROGRESS = "in-progress"
NO_SESSION = 2


@dataclasses.dataclass(frozen=True)
class Dispatch:
    id: str
    path: pathlib.Path

    def __str__(self) -> str:
        return f"dispatch: {self.id} {self.path}"


@dataclasses.dataclass(frozen=True)
class Hold:
    id: str
    reason: str

    def __str__(self) -> str:
        return f"[hold: {self.id} {self.reason}]"


Outcome = Dispatch | Hold


def claimant(session: str) -> str:
    """The assignee that `worktree_registry` reads back as this session: the session id, never a job id."""
    return f"session {session[:SESSION_PREFIX_LENGTH]}"


def frontmatter_brief(path: pathlib.Path) -> Brief:
    """The brief's frontmatter as a Brief; the body is left empty so nothing downstream carries it."""
    text = path.read_text()
    fields = fm(text)
    return Brief(brief_id(fields, path.stem), path.parent.name, fields, fm_repeated(text))


def hold_reason(brief: Brief, me: str, done: set[str]) -> str | None:
    """Why the brief cannot start now, or None when it can."""
    if brief.status == DONE:
        return "already done"
    if (autonomy := brief.fields.get("autonomy", "full")) != "full":
        return f"autonomy: {autonomy}"
    if blockers := unmet(brief, done):
        return f"blocked by {', '.join(blockers)}"
    held = brief.fields.get("assignee", "")
    return f"claimed by {held}" if held and held != me else None


def claim(
    brief: Brief, path: pathlib.Path, root: pathlib.Path, me: str, sync: bool
) -> pathlib.Path:
    """Move the brief to in-progress for `me`; a brief `me` already holds there is left as it is."""
    if brief.status == IN_PROGRESS and brief.fields.get("assignee") == me:
        return path
    moved = move_brief(brief.id, IN_PROGRESS, root, assignee=me, log="started")
    note_choice(root, "pick", brief.id)
    if sync:
        message = f"brief({brief.id}): → {IN_PROGRESS}"
        warn_if_deferred(sync_commit(message, root, ids=[moved.stem]), "fan_out")
    return moved


def outcome(wanted: str, root: pathlib.Path, me: str, done: set[str], sync: bool) -> Outcome:
    path = find_brief(wanted, root) if BRIEF_ID.fullmatch(wanted) else None
    if path is None:
        return Hold(wanted, "no such brief")
    brief = frontmatter_brief(path)
    if reason := hold_reason(brief, me, done):
        return Hold(wanted, reason)
    try:
        return Dispatch(wanted, claim(brief, path, root, me, sync))
    except (ValueError, RuntimeError) as error:
        return Hold(wanted, str(error))


def plan(ids: Sequence[str], root: pathlib.Path, session: str, sync: bool = True) -> list[Outcome]:
    me, done = claimant(session), done_ids(root, known_roots(root))
    return [outcome(i, root, me, done, sync) for i in ids]


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Gate and claim briefs; print what to dispatch.")
    ap.add_argument("ids", nargs="+")
    ap.add_argument("--root", default=None)
    ap.add_argument("--session", default=os.environ.get(SESSION_ENV, ""))
    ap.add_argument("--no-sync", action="store_true", help="skip the git commit/push")
    args = ap.parse_args(argv)
    if not args.session:
        print(f"error: no session id: pass --session or set ${SESSION_ENV}", file=sys.stderr)
        return NO_SESSION
    root = require_queue(pathlib.Path(args.root) if args.root else resolve_root())
    for result in plan(args.ids, root, args.session, sync=not args.no_sync):
        print(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())  # pragma: no cover
