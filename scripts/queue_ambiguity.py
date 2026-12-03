"""
queue_ambiguity.py: refuse a write to a brief id that more than one known queue files.

A stray copy of a brief in a second queue (a half-finished consolidation, a mirror) would otherwise be moved,
declared or resurrected as if it were the real one. The writer must not pick; a person removes the duplicate.
"""

import pathlib

from _paths import TASK_DIRS, known_roots
from deps import same_queue


def _files(brief_id: str, root: pathlib.Path) -> bool:
    return any((root / state / f"{brief_id}.md").is_file() for state in TASK_DIRS)


def require_single_queue(brief_id: str, root: pathlib.Path) -> None:
    """Raise ValueError naming every known queue that files `brief_id` when `root` is not the only one."""
    others = [r for r in known_roots(root) if not same_queue(r, root) and _files(brief_id, r)]
    if others:
        queues = ", ".join(str(r) for r in (root, *others))
        raise ValueError(
            f"brief {brief_id!r} is filed in more than one queue ({queues}); "
            "remove the stray copy before writing it"
        )
