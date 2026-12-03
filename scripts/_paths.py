#!/usr/bin/env python3
"""
_paths.py — resolve which queue directory the scripts operate on.

The scripts ship inside the plugin, but the queue is the user's own data living
somewhere else entirely. So "where is the queue?" can't be `__file__.parent.parent`
any more (that points at the plugin). It is resolved, in order:

  1. $CLAUDE_TASKS_DIR — an explicit override (a global personal queue).
  2. The queue bound to this Claude Code session ($CLAUDE_CODE_SESSION_ID), registered
     as <id>.toml in $CLAUDE_TASKS_SESSIONS (default ~/.claude-tasks/sessions), so a
     long-running session files into its own queue until fold_session.py folds it back.
  3. The nearest ancestor `.tasks/` directory, found by walking up from the cwd —
     the same trick git uses for `.git`, giving project-scoped queues.
  4. ~/tasks — the default when nothing else is set.

A resolved directory only becomes a *usable* queue once it has a tasks.toml (written
by /tasks-init). require_queue() refuses to operate on an uninitialised directory so a
stray run can never silently scatter folders into the wrong place.
"""

import _compat  # noqa: F401  - version guard; must run before the imports and annotations below

# isort: split
import dataclasses
import os
import pathlib
import re
import sys
import tomllib
from collections.abc import Iterable, Mapping

TASK_DIRS = ("inbox", "ready", "in-progress", "blocked", "done", "parked")
ENV_VAR = "CLAUDE_TASKS_DIR"
SESSION_ENV = "CLAUDE_CODE_SESSION_ID"
SESSIONS_ENV = "CLAUDE_TASKS_SESSIONS"
ROOTS_ENV = "CLAUDE_TASKS_ROOTS"
PROJECT_MARKER = ".tasks"
CONFIG_FILE = "tasks.toml"
DEFAULT_ROOT = "~/tasks"
DEFAULT_SESSIONS = "~/.claude-tasks/sessions"

# A session id becomes a filename, so anything beyond this set (a `/`, `..`) is refused.
_SESSION_ID = re.compile(r"[A-Za-z0-9_-]+")

# A frontmatter comment starts at a `#` that opens the value or is spaced off from it, so a
# `#` inside a value (issue#42, [a#b]) is never mistaken for one.
COMMENT_START = re.compile(r"(?:^|\s)#")
_COMMENT = re.compile(COMMENT_START.pattern + ".*")
# As in YAML, a quoted value runs to its closing quote, so a spaced `#` inside it is text.
_QUOTED = re.compile(r"""\s*(["'])(.*?)\1(?=\s|$)""")


def known_roots(current: pathlib.Path) -> list[pathlib.Path]:
    """Every queue root this run may name: `current`, then each existing directory in $CLAUDE_TASKS_ROOTS.

    The list is separated like PATH and supplied by the caller, so the plugin never reads its host's config.
    """
    raw = os.environ.get(ROOTS_ENV)
    listed = (
        () if raw is None else (pathlib.Path(p).expanduser() for p in raw.split(os.pathsep) if p)
    )
    roots: dict[pathlib.Path, pathlib.Path] = {}
    for root in (current, *listed):
        if root.is_dir():
            roots.setdefault(root.resolve(), root)
    return list(roots.values())


def warn(message: str, prefix: str = "warning") -> None:
    """One line on stderr saying something was ignored; the run carries on."""
    print(f"{prefix}: {message}", file=sys.stderr)


def is_brief(path: str | os.PathLike[str]) -> bool:
    """True if `path` names a task brief: a `.md` file directly inside a state directory."""
    pure = pathlib.PurePath(path)
    return pure.suffix == ".md" and pure.parent.name in TASK_DIRS


@dataclasses.dataclass(frozen=True)
class Rival:
    """A brief file whose id is already filed in another state dir: two copies of one brief."""

    new: pathlib.PurePath
    filed: pathlib.PurePath

    def __str__(self) -> str:
        return f"{self.new} duplicates the brief id filed at {self.filed}"


def rivals(added: Iterable[str], filed: Iterable[str]) -> list[Rival]:
    """Each added brief paired with a filed brief of the same name in a different state dir."""
    filed_briefs = [pathlib.PurePath(f) for f in filed if is_brief(f)]
    return [
        Rival(new, other)
        for new in (pathlib.PurePath(a) for a in added if is_brief(a))
        for other in filed_briefs
        if other.name == new.name and other.parent != new.parent
    ]


def strip_comment(value: str) -> str:
    """Drop a frontmatter value's inline `#` comment, and a quoted value's quotes. The shared cleaner."""
    quoted = _QUOTED.match(value)
    return quoted.group(2) if quoted else _COMMENT.sub("", value).strip()


def resolve_root(
    env: Mapping[str, str] | None = None,
    cwd: str | os.PathLike[str] | None = None,
) -> pathlib.Path:
    """Return the queue root per the documented precedence. Pure given its inputs."""
    env = os.environ if env is None else env
    override = env.get(ENV_VAR)
    if override:
        return pathlib.Path(override).expanduser()
    bound = session_root(env)
    if bound is not None:
        return bound
    cwd = pathlib.Path.cwd() if cwd is None else pathlib.Path(cwd)
    for parent in (cwd, *cwd.parents):
        candidate = parent / PROJECT_MARKER
        if candidate.is_dir():
            return candidate
    return pathlib.Path(DEFAULT_ROOT).expanduser()


def binding_path(session_id: str, env: Mapping[str, str] | None = None) -> pathlib.Path:
    """Where the binding of `session_id` to its queue lives."""
    env = os.environ if env is None else env
    if not _SESSION_ID.fullmatch(session_id):
        raise ValueError(f"invalid session id {session_id!r}")
    return (
        pathlib.Path(env.get(SESSIONS_ENV) or DEFAULT_SESSIONS).expanduser() / f"{session_id}.toml"
    )


def session_root(env: Mapping[str, str]) -> pathlib.Path | None:
    """The queue bound to the session in `env`, or None so resolution falls through."""
    session_id = env.get(SESSION_ENV)
    if not session_id or not _SESSION_ID.fullmatch(session_id):
        return None
    try:
        root = tomllib.loads(binding_path(session_id, env).read_text()).get("root")
    except (OSError, tomllib.TOMLDecodeError):
        return None
    if not isinstance(root, str) or not root:
        return None
    path = pathlib.Path(root).expanduser()
    return path if is_queue(path) else None


def is_queue(root: str | os.PathLike[str]) -> bool:
    """True if `root` is an initialised queue (has a tasks.toml)."""
    return (pathlib.Path(root) / CONFIG_FILE).is_file()


def require_queue(root: str | os.PathLike[str]) -> pathlib.Path:
    """Return `root` if it is a queue, else exit with a message pointing at /tasks-init."""
    root = pathlib.Path(root)
    if not is_queue(root):
        raise SystemExit(
            f"No task queue at {root}.\n"
            f"Run /tasks-init (or: python scripts/init_queue.py {root}) to create one."
        )
    return root
