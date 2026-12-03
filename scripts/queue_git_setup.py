#!/usr/bin/env python3
"""
queue_git_setup.py: wire a queue's git repo to merge briefs key by key and to check brief ids after a merge.

Three parts, all idempotent, none touching a brief:
  .gitattributes    in the queue: `<state dir>/*.md merge=claude-tasks-brief`, so git runs the driver on briefs only
  merge driver      `merge.claude-tasks-brief.driver` in the repo's config: scripts/brief_merge_driver.py
  post-merge and    hooks (wherever core.hooksPath points) that run scripts/queue_merge_check.py, which warns
  post-rewrite      when a merge or rebase lost or duplicated a brief id; they never fail the merge

  python scripts/queue_git_setup.py <queue>

`init_queue.py` runs it for a queue that is already in a git repo; run it again after cloning, since git
config and hooks are not part of a clone.
"""

import argparse
import os
import pathlib
import re
import shlex
import subprocess
import sys

from _paths import TASK_DIRS, require_queue

DRIVER = "claude-tasks-brief"
ATTRIBUTES = ".gitattributes"
HOOKS = ("post-merge", "post-rewrite")
SCRIPTS = pathlib.Path(__file__).resolve().parent
_BLOCK = re.compile(r"# claude-tasks: begin\n.*?# claude-tasks: end\n", re.DOTALL)


def _git(root: pathlib.Path, *args: str) -> str:
    run = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    if run.returncode != 0:
        raise OSError(f"git {args[0]}: {run.stderr.strip()}")
    return run.stdout.strip()


def _attribute_lines() -> list[str]:
    return [f"{state}/*.md merge={DRIVER}" for state in TASK_DIRS]


def write_attributes(root: pathlib.Path) -> None:
    """Add the driver's lines to the queue's .gitattributes, keeping every line already there."""
    path = root / ATTRIBUTES
    have = path.read_text().splitlines() if path.exists() else []
    missing = [line for line in _attribute_lines() if line not in have]
    if missing:
        path.write_text("\n".join([*have, *missing]) + "\n")


def configure_driver(root: pathlib.Path) -> None:
    command = shlex.join([sys.executable, str(SCRIPTS / "brief_merge_driver.py")]) + " %O %A %B %P"
    _git(root, "config", "--local", f"merge.{DRIVER}.name", "claude-tasks brief merge")
    _git(root, "config", "--local", f"merge.{DRIVER}.driver", command)


def _hook_block(hook: str) -> str:
    check = shlex.join([sys.executable, str(SCRIPTS / "queue_merge_check.py"), hook])
    return f'# claude-tasks: begin\n{check} "$@" || true\n# claude-tasks: end\n'


def install_hook(root: pathlib.Path, hook: str) -> pathlib.Path:
    """Put the check in `hook`, replacing an earlier copy of it and keeping anything else the hook runs."""
    hooks = pathlib.Path(_git(root, "rev-parse", "--path-format=absolute", "--git-path", "hooks"))
    hooks.mkdir(parents=True, exist_ok=True)
    path = hooks / hook
    text = path.read_text() if path.exists() else "#!/bin/sh\n"
    block = _hook_block(hook)
    path.write_text(
        _BLOCK.sub(lambda _: block, text)
        if _BLOCK.search(text)
        else text.rstrip("\n") + "\n" + block
    )
    path.chmod(path.stat().st_mode | 0o111)
    return path


def install(root: pathlib.Path) -> bool:
    """Wire `root` up; False when it is not inside a git repository, so there is nothing to wire."""
    try:
        _git(root, "rev-parse", "--show-toplevel")
    except OSError:
        return False
    write_attributes(root)
    configure_driver(root)
    for hook in HOOKS:
        install_hook(root, hook)
    return True


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Wire a queue's git repo to the brief merge driver.")
    ap.add_argument("root", type=pathlib.Path)
    root = require_queue(ap.parse_args(argv).root.expanduser())
    if not install(root):
        raise SystemExit(
            f"{root} is not in a git repository; run `git init` there, then this again"
        )
    print(f"brief merge driver and post-merge check installed for {os.fspath(root)}")


if __name__ == "__main__":
    main()  # pragma: no cover
