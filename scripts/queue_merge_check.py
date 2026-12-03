#!/usr/bin/env python3
"""
queue_merge_check.py: the post-merge and post-rewrite hook body; warns when a merge or rebase lost a brief id.

It runs `check_deps --against <each parent>` for every queue in the repo and prints only what a merge can
break: an id a parent filed that is gone, an id filed twice, a frontmatter key declared twice. It always
exits 0: git has already merged, and a check that cannot run must not break the merge.

  queue_merge_check.py post-merge            (git passes the squash flag; a fast-forward or squash has no parents to compare)
  queue_merge_check.py post-rewrite rebase   (git passes `rebase` or `amend`, and `old new` pairs on stdin)
"""

import pathlib
import subprocess
import sys
from collections.abc import Sequence
from typing import TextIO

from _merge_guard import queues
from _paths import warn
from check_deps import check

KINDS = frozenset({"lost-brief-id", "duplicate-brief-id", "duplicate-frontmatter-key"})


def _git(*args: str) -> str:
    run = subprocess.run(["git", *args], capture_output=True, text=True, check=True)
    return run.stdout.strip()


def merge_parents() -> list[str]:
    """Both parents of a merge commit at HEAD; none when HEAD is not one (a fast-forward, a squash)."""
    commit = _git("rev-list", "--parents", "-n", "1", "HEAD").split()
    return commit[1:] if len(commit) > 2 else []


def rebase_parents(pairs: TextIO) -> list[str]:
    """The pre-rebase tip and the commit the rebase replayed onto, from the `old new` pairs git writes."""
    first = pairs.readline().split()
    return [_git("rev-parse", "ORIG_HEAD"), _git("rev-parse", f"{first[1]}^")] if first else []


def report(top: pathlib.Path, refs: Sequence[str]) -> int:
    """Print each finding of every queue in `top` against `refs`; how many there were."""
    count = 0
    for root in queues(top):
        for problem in check(root, against=refs):
            if problem.kind in KINDS:
                warn(f"{problem.kind} {problem.brief}: {problem.detail}", prefix="queue merge")
                count += 1
    return count


def main(argv: list[str]) -> None:
    mode = argv[0] if argv else ""
    try:
        if mode == "post-merge":
            refs = merge_parents()
        elif mode == "post-rewrite" and argv[1:2] == ["rebase"]:
            refs = rebase_parents(sys.stdin)
        else:
            refs = []
        if refs:
            report(pathlib.Path(_git("rev-parse", "--show-toplevel")), refs)
    except Exception as e:  # noqa: BLE001  the hook warns and never fails the merge it follows
        warn(f"brief-id check skipped: {e}", prefix="queue merge")
    sys.exit(0)


if __name__ == "__main__":
    main(sys.argv[1:])  # pragma: no cover
