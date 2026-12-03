"""Keep a test's git calls off the developer's real config and repositories.

`git -C <tmp> config user.email ...` still writes to the repo named by an exported GIT_DIR (a git hook
or `rebase --exec` exports one), and `git config --global` writes to the real ~/.gitconfig, so a test's
throwaway identity lands in real history unless the environment is scrubbed first.
"""

import functools
import os
import pathlib
import subprocess

import pytest

# Every identity or config override; the repo-selecting variables come from git itself.
AMBIENT_PREFIXES = ("GIT_AUTHOR_", "GIT_COMMITTER_", "GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")


@functools.cache
def _repo_selecting_vars() -> tuple[str, ...]:
    listed = subprocess.run(
        ["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True, check=True
    )
    return tuple(listed.stdout.split())


def ambient_git_vars() -> list[str]:
    """The git variables in this process's environment that would steer a test's git calls."""
    named = set(_repo_selecting_vars())
    return [k for k in os.environ if k in named or k.startswith(AMBIENT_PREFIXES)]


def isolate_git(monkeypatch: pytest.MonkeyPatch, home: pathlib.Path) -> None:
    """Point HOME and git's global and system config at scratch files and drop every ambient git variable."""
    home.mkdir(parents=True, exist_ok=True)
    for name in ambient_git_vars():
        monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / ".gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(home / "system.gitconfig"))
