"""Briefs a host land would add under an id that origin's default branch already files in another state dir.

The land mirrors the queue's pending files into a checkout of origin's tip. A brief another session moved
there since this clone last synced would otherwise land as a second copy beside the moved one, so the
mirrored tree is read before anything is committed.
"""

import pathlib
from collections.abc import Callable

from _paths import Rival, rivals

Git = Callable[..., str]  # runs git in the worktree and returns stdout


def _changed(git: Git, rel: str, kind: str) -> list[str]:
    """Paths under `rel` of one change kind (A or D) between origin's tree and the mirrored index."""
    out = git("diff", "--cached", "--no-renames", "--name-only", f"--diff-filter={kind}", "--", rel)
    return out.splitlines()


def _rivals(git: Git, rel: str) -> list[Rival]:
    git("add", "--all")
    moved_away = set(_changed(git, rel, "D"))  # the old half of the land's own move
    on_origin = git("ls-tree", "-r", "--name-only", "HEAD", "--", rel).splitlines()
    return rivals(_changed(git, rel, "A"), (p for p in on_origin if p not in moved_away))


def rival_refusal(git: Git, queue_rel: pathlib.Path) -> str | None:
    """Why the land is refused, naming both copies of each clashing brief; None when there is none.

    Scoped to `queue_rel`, since another queue in the host may legitimately reuse a file name.
    """
    clashes = _rivals(git, queue_rel.as_posix())
    return "; ".join(map(str, clashes)) if clashes else None
