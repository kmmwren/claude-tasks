#!/usr/bin/env python3
"""pre_commit.py: the git pre-commit hook body; refuse a commit that files a brief into done/ or parked/ without its basis.

It runs the rules `done_guard.DoneBackstop` already applies, over the staged adds and renames only. A
hand `git commit` is the case git_sync never sees. Any failure of the check itself lets the commit through.
"""

import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from done_guard import DoneBackstop  # noqa: E402


def _top() -> pathlib.Path:
    out = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True
    )
    return pathlib.Path(out.stdout.strip())


def main() -> int:
    try:
        refused = DoneBackstop(_top()).staged_refusals()
    except (OSError, subprocess.CalledProcessError) as err:
        print(f"pre-commit: done-guard could not check the staged briefs: {err}", file=sys.stderr)
        return 0
    for item in refused:
        print(f"pre-commit refused: {item.message}", file=sys.stderr)
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
