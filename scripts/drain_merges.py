"""
drain_merges: was a deleted brief merged into another brief by the commit that deleted it.

A duplicate is folded by writing its content into the surviving brief and deleting its own file, so
the delete is explained by what else the same commit changed. Read from git on demand: only a delete
nothing else accounts for gets here. Stdlib only.
"""

import _compat  # noqa: F401  - version guard; must run before the imports and annotations below

# isort: split
import pathlib
import re
import subprocess

from _paths import TASK_DIRS
from drain_evidence import DrainError

_MERGE_WORDS = re.compile(r"duplicate|merge|fold", re.I)
_CHANGED = "AM"  # a brief added or modified by the commit


def run_git(root: pathlib.Path, *args: str) -> str:
    """Stdout of `git -C root args`; a git that cannot run is a DrainError, never an empty answer."""
    try:
        done = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError) as e:
        detail = getattr(e, "stderr", "") or str(e)
        raise DrainError(f"git {args[0]} failed in {root}: {detail.strip()}") from e
    return done.stdout


def merged_in_commit(root: pathlib.Path, sha: str, brief: str) -> bool:
    """True when `sha` also changed another brief, and says it merged `brief` in or names it."""
    others = _other_briefs_changed(root, sha, brief)
    if not others:
        return False
    if _MERGE_WORDS.search(run_git(root, "log", "-1", "--format=%B", sha)):
        return True
    named = re.compile(rf"(?<![\w-]){re.escape(brief)}(?![\w-])")
    return any(named.search(run_git(root, "show", f"{sha}:./{path}")) for path in others)


def _other_briefs_changed(root: pathlib.Path, sha: str, brief: str) -> list[str]:
    """Paths of the briefs, other than `brief`, that `sha` added or modified."""
    listing = run_git(root, "show", "--format=", "--name-status", "--no-renames", "--relative", sha)
    changed = (line.partition("\t") for line in listing.splitlines())
    paths = [pathlib.PurePath(path) for status, _, path in changed if status in _CHANGED]
    return [
        p.as_posix()
        for p in paths
        if len(p.parts) == 2 and p.parts[0] in TASK_DIRS and p.suffix == ".md" and p.stem != brief
    ]
