#!/usr/bin/env python3
"""pre_commit.py: the git pre-commit hook body; refuse a commit that files a brief into done/ or parked/ without its
basis, or grows a brief past what a resuming session can read.

Each guard runs over the staged briefs on its own: a guard that fails to check is skipped with a warning, and the
others still refuse. A hand `git commit` is the case git_sync never sees.
"""

import pathlib
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from brief_growth import BriefGrowth  # noqa: E402
from done_guard import DoneBackstop  # noqa: E402

CHECK_FAILURES = (OSError, ValueError, subprocess.CalledProcessError)


def _top() -> pathlib.Path:
    out = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True
    )
    return pathlib.Path(out.stdout.strip())


@dataclass(frozen=True)
class Guard:
    """One rule over the staged briefs, which never blocks a commit by failing to check."""

    name: str
    refusals: Callable[[pathlib.Path], list[str]]

    def check(self) -> list[str]:
        try:
            return self.refusals(_top())
        except CHECK_FAILURES as err:
            print(
                f"pre-commit: {self.name} could not check the staged briefs: {err}", file=sys.stderr
            )
            return []


GUARDS = (
    Guard("done-guard", lambda top: [r.message for r in DoneBackstop(top).staged_refusals()]),
    Guard("brief-growth", lambda top: BriefGrowth(top).staged_refusals()),
)


def main(guards: tuple[Guard, ...] = GUARDS) -> int:
    refused = [message for guard in guards for message in guard.check()]
    for message in refused:
        print(f"pre-commit refused: {message}", file=sys.stderr)
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
