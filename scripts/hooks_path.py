"""hooks_path: point a queue repo's git at the plugin's hooks, so a hand `git commit` meets done_guard.

`ensure` repairs an unset hooksPath or one whose directory is gone (the queue moved), and leaves any
hooksPath that names a live directory alone: that is someone else's hooks, so it only warns. Stdlib only.
"""

import os
import pathlib
import subprocess

from _paths import warn

HOOKS_DIR = pathlib.Path(__file__).resolve().parent.parent / "githooks"
HOOK_NAME = "pre-commit"


def _git(root: pathlib.Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)


def _configured(root: pathlib.Path) -> pathlib.Path | None:
    """The directory core.hooksPath names (a relative one is read from the repo top), None when unset."""
    out = _git(root, "config", "--get", "core.hooksPath").stdout.strip()
    return root / os.path.expanduser(out) if out else None


def _own_hook_in_default_dir(root: pathlib.Path) -> bool:
    """A hook already in .git/hooks would stop running the moment hooksPath is set."""
    # Not --git-path: that follows hooksPath, the very setting being decided.
    common = _git(root, "rev-parse", "--git-common-dir").stdout.strip()
    return (root / common / "hooks" / HOOK_NAME).exists()


def ensure(root: pathlib.Path, hooks_dir: pathlib.Path = HOOKS_DIR) -> bool:
    """True when the repo's hooksPath is the plugin's after the call; otherwise warn and change nothing."""
    current = _configured(root)
    if current is not None and current.is_dir():
        if current.resolve() == hooks_dir.resolve():
            return True
        warn(f"{root} uses git hooks from {current}; the done-guard commit hook is not installed")
        return False
    if current is None and _own_hook_in_default_dir(root):
        warn(f"{root} has its own {HOOK_NAME} hook; the done-guard commit hook is not installed")
        return False
    return _git(root, "config", "--local", "core.hooksPath", str(hooks_dir)).returncode == 0
