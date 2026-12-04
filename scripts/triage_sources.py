#!/usr/bin/env python3
"""
triage_sources.py — what counts as a source a brief can cite, and whether a citation holds up.

A brief leaves the inbox only when its context cites a source that exists right now: a path on
disk below a generic root, a GitHub issue or an open PR (a merged or closed PR never counts, and
one whose state could not be read is unverified), a file or tree on a live branch, or another
brief in the queue. Text an LLM wrote may cite only
sources already in the brief it came from, so an invented reference can never carry a brief to
ready/. Bare file names, ticket keys and links off GitHub are recognised but cannot be checked,
so they never qualify a brief on their own; any other citation must resolve, so the check fails
closed on a shape it does not know.

Stdlib only.
"""

import enum
import functools
import pathlib
import re
import subprocess
from collections.abc import Callable

from _paths import warn
from transition import find_brief

_URL = r"https?://[^\s)>\]`'\"]+"
_PATH = r"(?:~|/Users|/tmp|\.\.?)/[\w./@-]+"
_PR_REF = r"\b[\w.-]+/[\w.-]+#\d+\b"
_TICKET = r"\b[A-Z][A-Z0-9]+-\d+\b"
_FILE = r"\b[\w./-]+\.(?:py|sh|md|ts|js|json|toml|ya?ml|scala|java|sql|plist|html|conf|gradle)\b"
SOURCE = re.compile("|".join((_URL, _PATH, _PR_REF, _TICKET, _FILE)))
# Standards and encodings shaped like ticket keys.
NOT_TICKETS = frozenset({"UTF", "SHA", "ISO", "RFC", "TLS", "HTTP", "ES", "PEP"})
GH_ISSUE = re.compile(r"(?:https://github\.com/)?([\w.-]+/[\w.-]+)(?:/(?:pull|issues)/|#)(\d+)")
GH_TREE = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/(?:tree|blob)/(\S+)")
QUEUE_BRIEF = re.compile(r"(?:inbox|ready|in-progress|blocked|done|parked)/([\w.-]+)\.md")
OFF_GITHUB = re.compile(r"https?://(?!(?:www\.)?github\.com/)")

DIR_DEPTH_MIN = 3


class PrState(enum.StrEnum):
    OPEN = "OPEN"
    MERGED = "MERGED"
    CLOSED = "CLOSED"
    NOT_A_PR = "NOT_A_PR"
    UNAUTHENTICATED = "UNAUTHENTICATED"  # gh had no login: the PR was never looked up


SourceCheck = Callable[[str], bool]
PrStateCheck = Callable[[str, int], PrState | None]
GhCheck = Callable[[str], bool | None]  # None: gh had no login, so the question went unanswered
NOT_A_PR_MESSAGE = "Could not resolve to a PullRequest"
AUTH_MARKERS = ("gh auth login", "GH_TOKEN", "HTTP 401", "Bad credentials")


def is_auth_failure(stderr: str) -> bool:
    """`gh` failed for want of a login, which says nothing about whether the thing asked for exists."""
    return any(marker in stderr for marker in AUTH_MARKERS)


@functools.cache
def _report_unauthenticated() -> None:
    warn(
        "gh has no login; GitHub references are left unverified, not treated as missing",
        "infrastructure error",
    )


def _is_source(token: str) -> bool:
    prefix = token.partition("-")[0]
    return not (re.fullmatch(_TICKET, token) and prefix in NOT_TICKETS)


def cited_sources(text: str) -> set[str]:
    """Every source reference in `text`."""
    return {t.rstrip(".,;:") for t in SOURCE.findall(text) if _is_source(t)}


def gh_resolves(api_path: str) -> bool | None:
    """True when the GitHub API answers `api_path`, None when gh has no login; offline or unknown counts as not found."""
    try:
        done = subprocess.run(
            ["gh", "api", api_path, "--silent"], capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if done.returncode != 0 and is_auth_failure(done.stderr or ""):
        _report_unauthenticated()
        return None
    return done.returncode == 0


def _failed_state(stderr: str) -> PrState | None:
    """Auth is tested first: a `gh` with no login says so before it asks GitHub anything."""
    if is_auth_failure(stderr):
        _report_unauthenticated()
        return PrState.UNAUTHENTICATED
    return PrState.NOT_A_PR if NOT_A_PR_MESSAGE in stderr else None


def pr_state(repo: str, number: int) -> PrState | None:
    """The state `gh pr view` reports; None when it could not be read, so the PR stays unverified.

    A gh with no login gives `PrState.UNAUTHENTICATED`, which no caller may read as a missing PR.
    """
    try:
        done = subprocess.run(
            ["gh", "pr", "view", str(number), "-R", repo, "--json", "state", "-q", ".state"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return _failed_state(done.stderr or "")
    try:
        state = PrState(done.stdout.strip())
    except ValueError:
        return None
    return None if state in (PrState.NOT_A_PR, PrState.UNAUTHENTICATED) else state


def specific_path(path: pathlib.Path) -> bool:
    """An existing file, or a directory deep enough to name one thing rather than a root like ~/.claude."""
    home = pathlib.Path.home()
    depth = len(path.relative_to(home).parts) if path.is_relative_to(home) else len(path.parts) - 1
    return path.is_file() or (path.is_dir() and depth >= DIR_DEPTH_MIN)


class LiveSources:
    """Whether a cited source exists now, each answer cached for the run.

    A source gh could not look up for want of a login is not live, but `unverified` names it, so a
    caller never reads the missing login as a missing source.
    """

    def __init__(
        self,
        root: pathlib.Path,
        gh: GhCheck = gh_resolves,
        prs: PrStateCheck = pr_state,
    ) -> None:
        self._root, self._gh, self._prs = root, gh, prs
        self._seen = dict[str, bool | None]()

    def __call__(self, source: str) -> bool:
        return bool(self._answer(source))

    def unverified(self, source: str) -> bool:
        """gh had no login when `source` was looked up, so it is neither live nor known to be gone."""
        return self._answer(source) is None

    def _answer(self, source: str) -> bool | None:
        if source not in self._seen:
            self._seen[source] = self._exists(source)
        return self._seen[source]

    def _exists(self, source: str) -> bool | None:
        if m := GH_ISSUE.fullmatch(source):
            return self._issue_or_open_pr(m[1], int(m[2]), "/pull/" in source)
        if m := GH_TREE.fullmatch(source):
            return self._branch_exists(m[1], m[2].split("/"))
        if m := QUEUE_BRIEF.fullmatch(source):
            return find_brief(m[1], self._root) is not None
        return source.startswith(("~", "/")) and specific_path(pathlib.Path(source).expanduser())

    def _issue_or_open_pr(self, repo: str, number: int, is_pr_link: bool) -> bool | None:
        """A PR holds only while open; a bare `o/r#N` that is not a PR is checked as an issue."""
        state = self._prs(repo, number)
        if state is PrState.UNAUTHENTICATED:
            return None
        if state is PrState.NOT_A_PR and not is_pr_link:
            return self._gh(f"repos/{repo}/issues/{number}")
        return state is PrState.OPEN

    def _branch_exists(self, repo: str, parts: list[str]) -> bool | None:
        """A tree or blob link holds while a leading part of its path is a live branch; branch names may hold slashes."""
        for n in range(1, len(parts) + 1):
            answer = self._gh(f"repos/{repo}/branches/{'/'.join(parts[:n])}")
            if answer is not False:
                return answer
        return False


def checkable(source: str) -> bool:
    """Fails closed: only a link off GitHub, a ticket key or a bare file name escapes the existence check."""
    if OFF_GITHUB.match(source) or re.fullmatch(_TICKET, source):
        return False
    return "/" in source or "#" in source


def cites_brief(source: str, brief_id: str) -> bool:
    """`source` names the queue brief `brief_id`, by its folder path."""
    return any(m[1] == brief_id for m in QUEUE_BRIEF.finditer(source))


def checkable_cited(generated: str) -> list[str]:
    return sorted(filter(checkable, cited_sources(generated)))


def holds(generated: str, exists: SourceCheck) -> bool:
    """Every checkable source `generated` cites exists, so it invents none."""
    return all(map(exists, checkable_cited(generated)))


def self_grounded(generated: str, exists: SourceCheck) -> bool:
    """`generated` cites a checkable source of its own, and every one it cites exists."""
    return bool(checkable_cited(generated)) and holds(generated, exists)


def grounded(generated: str, original: str, exists: SourceCheck) -> bool:
    """`generated` cites only sources from `original`, and at least one of them exists."""
    cited = cited_sources(generated)
    return cited <= cited_sources(original) and any(map(exists, cited))
