#!/usr/bin/env python3
"""
_queue_scope.py — what a sync run found in its queue, and what sits uncommitted in the queues beside it.

A run that resolves a root with nothing pending would otherwise exit 0 and print nothing, which reads
as success while the work waits in another queue of the same repo.
"""

import collections
import dataclasses
import pathlib
import subprocess
from collections.abc import Iterable, Iterator

from _paths import CONFIG_FILE


def _git(top: pathlib.Path, *args: str) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(["git", "-C", str(top), *args], capture_output=True, text=True)


def toplevel(path: pathlib.Path) -> pathlib.Path | None:
    """The root of the git repo holding `path`, None when it is in none."""
    out = _git(path, "rev-parse", "--show-toplevel")
    return pathlib.Path(out.stdout.strip()).resolve() if out.returncode == 0 else None


@dataclasses.dataclass(frozen=True)
class Changes:
    """The uncommitted paths of one git repo, as absolute paths."""

    paths: tuple[pathlib.Path, ...]

    @classmethod
    def of(cls, top: pathlib.Path) -> "Changes":
        out = _git(top, "status", "--porcelain", "-z", "--untracked-files=all").stdout
        return cls(tuple(top / rel for rel in _status_paths(out)))

    def per_queue(self, queues: Iterable[pathlib.Path]) -> "collections.Counter[pathlib.Path]":
        """Each changed path counted once, against the deepest queue that holds it."""
        deepest_first = sorted(queues, key=lambda queue: len(queue.parts), reverse=True)
        holders = (
            next((q for q in deepest_first if path.is_relative_to(q)), None) for path in self.paths
        )
        return collections.Counter(queue for queue in holders if queue is not None)


def _status_paths(porcelain_z: str) -> Iterator[str]:
    """The paths of `git status --porcelain -z`; a rename or copy carries its source as an extra field."""
    fields = iter(porcelain_z.split("\0"))
    for entry in filter(None, fields):
        yield entry[3:]
        if entry[0] in "RC":
            next(fields, None)


def repo_queues(top: pathlib.Path) -> list[pathlib.Path]:
    """Every initialised queue in the repo at `top`, tracked or new."""
    out = _git(
        top,
        "ls-files",
        "-z",
        "--cached",
        "--others",
        "--exclude-standard",
        f":(glob)**/{CONFIG_FILE}",
    ).stdout
    return sorted({(top / rel).parent for rel in out.split("\0") if rel})


def _counts(root: pathlib.Path) -> "collections.Counter[pathlib.Path]":
    """Uncommitted paths per queue of the root's repo, empty when the root is in none."""
    top = toplevel(root)
    if top is None:
        return collections.Counter()
    return Changes.of(top).per_queue(sorted({*repo_queues(top), root.resolve()}))


def pending_count(root: pathlib.Path) -> int:
    """How many uncommitted paths belong to `root` itself, not to a queue nested in it."""
    return _counts(root).get(root.resolve(), 0)


def pending_line(root: pathlib.Path, pending: int) -> str:
    """One line naming the root a run used and what it found there."""
    found = "nothing to commit" if pending == 0 else f"{pending} changed paths"
    return f"git_sync: {root}: {found}"


def elsewhere_warnings(root: pathlib.Path) -> list[str]:
    """A line for each other queue in the root's repo that holds uncommitted changes."""
    counts = _counts(root)
    return [_warning(q, n, root) for q, n in sorted(counts.items()) if q != root.resolve()]


def _warning(queue: pathlib.Path, count: int, root: pathlib.Path) -> str:
    return (
        f"{queue} has {count} uncommitted paths this run did not sync (it used {root}). "
        f"Run it from inside {queue} to sync them."
    )
