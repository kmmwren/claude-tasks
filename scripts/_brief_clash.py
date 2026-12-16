"""A brief id filed in two state dirs of one queue after a rebase, and the commit that settles it."""

import dataclasses
import pathlib
import subprocess
from collections.abc import Sequence

from _default_branch import default_branch
from _paths import LIFECYCLE, is_brief


def _git(root: pathlib.Path, *args: str) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)


def diff_names(root: pathlib.Path, rev_range: str, kind: str) -> list[str]:
    """Paths of one change kind (A or D) in `rev_range`; renames are split so a move shows as both."""
    out = _git(
        root,
        "diff",
        "--relative",
        "--no-renames",
        "--name-only",
        f"--diff-filter={kind}",
        rev_range,
    )
    return out.stdout.splitlines()


@dataclasses.dataclass(frozen=True)
class BriefClash:
    """One brief id filed in two state dirs of the same queue; the further-along state is kept."""

    kept: pathlib.PurePath
    dropped: pathlib.PurePath

    @classmethod
    def between(cls, one: pathlib.PurePath, other: pathlib.PurePath) -> "BriefClash":
        ranked = sorted((one, other), key=lambda p: LIFECYCLE.index(p.parent.name))
        return cls(kept=ranked[1], dropped=ranked[0])


def brief_clashes(root: pathlib.Path) -> list[BriefClash]:
    """Briefs the unpushed commits add whose id origin already files in another state dir of the same queue.

    Call it on a tree rebased onto origin: a rival pushed since the commit rebases cleanly (different
    paths), so only the post-rebase tree shows both copies.
    """
    remote = f"origin/{default_branch(root)}"
    listed = _git(root, "ls-tree", "-r", "--name-only", remote).stdout.splitlines()
    moved_away = set(diff_names(root, f"{remote}...HEAD", "D"))  # the old half of our own move
    filed = [pathlib.PurePath(p) for p in listed if p not in moved_away and is_brief(p)]
    added = (pathlib.PurePath(p) for p in diff_names(root, f"{remote}...HEAD", "A") if is_brief(p))
    return [
        BriefClash.between(new, f)
        for new in added
        for f in filed
        if f.name == new.name and f.parent.parent == new.parent.parent and f.parent != new.parent
    ]


def settle_clashes(wt: pathlib.Path, clashes: Sequence[BriefClash]) -> bool:
    """Commit the removal of each clash's earlier state so one copy of the id is pushed; False when git refuses."""
    if not clashes:
        return True
    dropped = sorted({str(c.dropped) for c in clashes})
    kept = ", ".join(sorted({str(c.kept) for c in clashes}))
    removed = _git(wt, "rm", "-q", "--ignore-unmatch", "--", *dropped)
    committed = _git(wt, "commit", "-q", "-m", f"queue: settle duplicate brief id, keep {kept}")
    settled = removed.returncode == 0 and committed.returncode == 0
    if settled:
        # The dropped copy's edits survive only in history, so name it where the sweep log shows it.
        print(f"  (settled duplicate brief id: kept {kept}; dropped {', '.join(dropped)})")
    return settled
