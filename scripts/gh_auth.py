#!/usr/bin/env python3
"""
gh_auth.py: a GitHub token for the steps launchd starts.

launchd gives a job only the plist's PATH, so `gh` has no login and no GH_TOKEN there. The token is looked
for the way the shell helpers do: the environment, then the `export GITHUB_TOKEN=` line of ~/.credentials,
then `gh auth token`. Nothing is sourced or executed from the file, and with no token the environment is
returned as it was, so a step still runs and reports what it could not read.

Stdlib only.
"""

import _compat  # noqa: F401  - version guard; must run before the imports and annotations below

# isort: split
import pathlib
import re
import subprocess
from collections.abc import Callable, Mapping

from _paths import warn

TOKEN_VARS = ("GH_TOKEN", "GITHUB_TOKEN")
CREDENTIALS = pathlib.Path("~/.credentials")
GH_TOKEN_TIMEOUT = 10.0
# A literal value only: one that needs the shell to expand it would be a command line, not a token.
_EXPORTED = re.compile(r"""^\s*(?:export\s+)?GITHUB_TOKEN=["']?([^"'\s#$`]+)""", re.MULTILINE)

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


def _from_credentials(path: pathlib.Path) -> str:
    try:
        found = _EXPORTED.search(path.expanduser().read_text())
    except OSError:
        return ""
    return found.group(1) if found else ""


def _from_gh(run: Runner, env: Mapping[str, str]) -> str:
    try:
        done = run(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            timeout=GH_TOKEN_TIMEOUT,
            env=dict(env),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def with_github_token(
    env: Mapping[str, str],
    credentials: pathlib.Path = CREDENTIALS,
    run: Runner = subprocess.run,
) -> dict[str, str]:
    """`env` with GH_TOKEN set when a token can be found; otherwise `env` unchanged, after a warning."""
    if any(env.get(var) for var in TOKEN_VARS):
        return dict(env)
    token = _from_credentials(credentials) or _from_gh(run, env)
    if not token:
        warn("no GitHub token found; GitHub reads will fail", "gh_auth")
        return dict(env)
    return {**env, "GH_TOKEN": token}
