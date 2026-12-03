"""
queue_ambiguity.py: refuse a write to a brief id that one queue files in more than one state folder.

A stray copy (a half-finished consolidation, a mirror) would otherwise be moved, declared or resurrected as
if it were the real one. The writer must not pick; a person removes the duplicate. Ids are per queue, so
another queue, or a claim's scratch worktree of this one, filing the same slug is not ambiguous.
"""

import pathlib

from _paths import TASK_DIRS


class AmbiguousBriefError(ValueError):
    """A brief id the queue files more than once, so a write cannot tell which copy it means."""


def require_single_queue(brief_id: str, root: pathlib.Path) -> None:
    """Raise AmbiguousBriefError naming every state folder of `root` that files `brief_id` when it is not one."""
    folders = [d for d in TASK_DIRS if (root / d / f"{brief_id}.md").is_file()]
    if len(folders) > 1:
        raise AmbiguousBriefError(
            f"brief {brief_id!r} is filed in more than one state folder of {root} ({', '.join(folders)}); "
            "remove the stray copy before writing it"
        )
