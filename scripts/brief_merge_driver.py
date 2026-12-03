#!/usr/bin/env python3
"""
brief_merge_driver.py: git merge driver for queue briefs (`merge=claude-tasks-brief`).

Git runs it as `brief_merge_driver.py %O %A %B %P` (ancestor, current, other, path) and reads the result from
the `%A` file; a non-zero exit marks the path conflicted. Install it with `queue_git_setup.py <queue>`.
"""

import argparse
import pathlib
import sys

from _brief_merge import merge_briefs


def merge_files(base: pathlib.Path, ours: pathlib.Path, theirs: pathlib.Path) -> bool:
    """Merge into `ours` in place; True when the result is clean, False when it carries conflict markers."""
    merged = merge_briefs(base.read_text(), ours.read_text(), theirs.read_text())
    ours.write_text(merged.text)
    return merged.clean


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Merge three versions of one brief.")
    for name in ("base", "ours", "theirs"):
        ap.add_argument(name, type=pathlib.Path)
    ap.add_argument("path", nargs="?", help="the brief's path in the repo (unused)")
    a = ap.parse_args(argv)
    sys.exit(0 if merge_files(a.base, a.ours, a.theirs) else 1)


if __name__ == "__main__":
    main()  # pragma: no cover
