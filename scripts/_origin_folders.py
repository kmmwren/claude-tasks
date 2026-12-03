"""Where origin's default branch files each brief of a queue.

A sweep that works from its own checkout can act on a folder another session has already changed: it
releases a brief origin has parked, and the land then holds the brief twice. Origin's tree is the truth
for which folder a brief occupies, so the sweep reads it before it decides.
"""

import pathlib
import subprocess

from _concurrency import NETWORK_TIMEOUT
from _default_branch import DefaultBranchError, default_branch
from _paths import is_brief


def _git(root: pathlib.Path, *args: str, timeout: float | None = None) -> str | None:
    """Git's stdout in `root`; None when git fails or times out, as it does with no origin."""
    try:
        run = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return None
    return run.stdout if run.returncode == 0 else None


def refresh(root: pathlib.Path) -> bool:
    """Fetch origin's default branch so the folders read next are current; False when it could not."""
    try:
        branch = default_branch(root)
    except DefaultBranchError:
        return False
    return _git(root, "fetch", "-q", "origin", branch, timeout=NETWORK_TIMEOUT) is not None


def origin_folders(root: pathlib.Path) -> dict[str, frozenset[str]] | None:
    """Each brief id under `root` on origin's default branch -> the state dirs holding it.

    None when origin cannot be read, so the caller falls back to its own checkout. An id filed in
    two dirs maps to both.
    """
    try:
        ref = f"origin/{default_branch(root)}"
    except DefaultBranchError:
        return None
    listed = _git(root, "ls-tree", "-r", "--name-only", ref)
    if listed is None:
        return None
    folders: dict[str, set[str]] = {}
    for name in filter(is_brief, listed.splitlines()):
        path = pathlib.PurePath(name)
        folders.setdefault(path.stem, set()).add(path.parent.name)
    return {brief_id: frozenset(dirs) for brief_id, dirs in folders.items()}
