#!/usr/bin/env python3
"""pre_commit.py: the git pre-commit hook body; refuse a commit that files a brief into done/ or parked/ without its
basis, or grows a brief past what a resuming session can read.

It runs `done_guard.DoneBackstop` and `brief_growth.BriefGrowth` over the staged briefs. A hand `git commit` is the
case git_sync never sees. Any failure of the check itself lets the commit through.
"""

import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from brief_growth import BriefGrowth  # noqa: E402
from done_guard import DoneBackstop  # noqa: E402


def _top() -> pathlib.Path:
    out = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True
    )
    return pathlib.Path(out.stdout.strip())


def _refusals(top: pathlib.Path) -> list[str]:
    return [r.message for r in DoneBackstop(top).staged_refusals()] + BriefGrowth(
        top
    ).staged_refusals()


def main() -> int:
    try:
        refused = _refusals(_top())
    except (OSError, subprocess.CalledProcessError) as err:
        print(f"pre-commit: done-guard could not check the staged briefs: {err}", file=sys.stderr)
        return 0
    for message in refused:
        print(f"pre-commit refused: {message}", file=sys.stderr)
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
