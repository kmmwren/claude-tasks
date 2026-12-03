"""
_merge_guard.py: the check that no automated rebase loses or duplicates a brief id.

Git resolves a rename on one side against a delete on the other as a delete, with no conflict, so a
rebase can finish clean and still drop briefs. `refusal` compares the rebased tree with each commit it was
built from; the caller refuses to push when it names anything. A check that itself fails warns and lets the
rebase through: the guard must never be the reason the queue stops syncing.
"""

import pathlib
import subprocess
import tarfile
from collections.abc import Mapping

from _paths import warn
from brief_ids import duplicated_since, lost_since
from deps import load_queue
from host_land import LandError

_QUEUE_MARKER = ":(glob)**/tasks.toml"
_CHECK_ERRORS = (LandError, OSError, ValueError, tarfile.TarError, subprocess.SubprocessError)


def queues(worktree: pathlib.Path) -> list[pathlib.Path]:
    """Every queue (a folder holding tasks.toml) in `worktree`."""
    listed = subprocess.run(
        ["git", "-C", str(worktree), "ls-files", "-z", "--", _QUEUE_MARKER],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [(worktree / name).parent for name in listed.split("\0") if name]


def _findings(worktree: pathlib.Path, refs: Mapping[str, str]) -> list[str]:
    roots = queues(worktree)
    now = [brief for queue in roots for brief in load_queue(queue)]
    names = {sha: label for label, sha in refs.items()}
    shas = list(refs.values())
    found: dict[str, str] = {}
    for queue in roots:
        for gone in lost_since(queue, shas, now):
            found[f"lost {gone.id}"] = (
                f"{gone.id} (filed in {gone.folder} at {names[gone.ref]}, filed nowhere now)"
            )
        for bid, places in duplicated_since(queue, shas, now).items():
            found[f"twice {bid}"] = f"{bid} (now filed in {', '.join(places)})"
    return sorted(found.values())


def refusal(worktree: pathlib.Path, refs: Mapping[str, str]) -> str | None:
    """Why the tree at `worktree` must not be pushed (ids lost or duplicated against `refs`), else None.

    `refs` maps a label for each parent of the rebase to its commit.
    """
    try:
        found = _findings(worktree, refs)
    except _CHECK_ERRORS as e:
        warn(f"brief-id check skipped ({e}); the rebase is not blocked", prefix="queue sync")
        return None
    return f"brief ids lost or duplicated by the rebase: {'; '.join(found)}" if found else None
