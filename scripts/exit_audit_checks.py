#!/usr/bin/env python3
"""
exit_audit_checks.py: the deterministic half of the exit audit, one check per way a brief can leave a folder.

Nothing here calls a model. A reference that GitHub cannot find is a failure; one it could not answer
(offline, rate-limited) is only unclear, so an outage never reads as a gamed queue. A `gh` with no working
login is told apart and named an audit infrastructure error, because every reference then reads unclear.

Stdlib only.
"""

import _compat  # noqa: F401  - version guard; must run before the imports and annotations below

# isort: split
import dataclasses
import enum
import json
import pathlib
import re
import subprocess
from collections.abc import Callable, Iterable

from deps import fm
from exit_basis import PARKED_REASON
from readiness import section
from transition import find_brief
from triage_close import CLOSED_EVIDENCE, MOVE_LOG
from triage_enrich import DECISION_LABEL
from triage_sources import GH_ISSUE, checkable_cited, cites_brief, is_auth_failure

ROUTED_LOG = "routed.jsonl"
GH_TIMEOUT = 30.0
EXCERPT_CHARS = 3000
MISSING_MARKERS = ("Could not resolve", "Not Found", "HTTP 404")
INFRASTRUCTURE_ERROR = "audit infrastructure error"
_URL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/(pull|issues|commit)/([0-9A-Za-z]+)")
_SLUG = re.compile(r"(?<![\w/.-])([\w.-]+/[\w.-]+)#(\d+)\b")
_MERGED = re.compile(r"(?<!un)(?<!not )\bmerged\b", re.IGNORECASE)
_NOT_YET = re.compile(
    r"\b(?:until|once|when|after|before|awaiting|pending|if|unless|to be|will be)\b[^.\n]{0,30}"
    r"\bmerg",
    re.IGNORECASE,
)


class CheckName(enum.StrEnum):
    REFERENCES = "references"
    JUDGE = "judge"
    CITATIONS = "citations"
    REASON = "reason"
    LINEAGE = "lineage"


class Verdict(enum.StrEnum):
    """`pass` and `fail` are the deterministic verdicts, the other three the judge's; `skipped` is a dry run's."""

    PASS = "pass"
    FAIL = "fail"
    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    UNCLEAR = "unclear"
    SKIPPED = "skipped"

    @property
    def failed(self) -> bool:
        return self in (Verdict.FAIL, Verdict.UNSUPPORTED)


@dataclasses.dataclass(frozen=True)
class Check:
    name: CheckName
    verdict: Verdict
    reason: str


@dataclasses.dataclass(frozen=True)
class Checked:
    """A check plus the state of every reference it resolved, which the judge is shown."""

    check: Check
    states: dict[str, str] = dataclasses.field(default_factory=dict)


class RefKind(enum.StrEnum):
    PULL = "pull"
    ISSUE = "issue"
    COMMIT = "commit"
    ANY = "pull-or-issue"  # `owner/repo#N` names either


@dataclasses.dataclass(frozen=True)
class GitRef:
    repo: str
    kind: RefKind
    ident: str
    claimed_merged: bool = False

    def __str__(self) -> str:
        return (
            f"{self.repo}@{self.ident[:9]}"
            if self.kind is RefKind.COMMIT
            else f"{self.repo}#{self.ident}"
        )

    @property
    def key(self) -> tuple[str, RefKind, str]:
        return (self.repo.lower(), self.kind, self.ident.lower())


def _line_refs(line: str) -> list[GitRef]:
    claimed = bool(_MERGED.search(line)) and not _NOT_YET.search(line)
    urls = [
        GitRef(
            m[1],
            {"pull": RefKind.PULL, "issues": RefKind.ISSUE, "commit": RefKind.COMMIT}[m[2]],
            m[3],
            claimed and m[2] == "pull",
        )
        for m in _URL.finditer(line)
    ]
    slugs = [GitRef(m[1], RefKind.ANY, m[2], claimed) for m in _SLUG.finditer(_URL.sub(" ", line))]
    return [*urls, *slugs]


def references(text: str) -> list[GitRef]:
    """Each GitHub PR, issue or commit named in `text`, once; a ref any line says was merged keeps that claim."""
    found: dict[tuple[str, RefKind, str], GitRef] = {}
    for line in text.splitlines():
        for ref in _line_refs(line):
            held = found.get(ref.key)
            found[ref.key] = (
                ref
                if held is None
                else dataclasses.replace(
                    held, claimed_merged=held.claimed_merged or ref.claimed_merged
                )
            )
    return list(found.values())


class Found(enum.StrEnum):
    FOUND = "found"
    MISSING = "missing"
    UNREADABLE = "unreadable"
    UNAUTHENTICATED = "unauthenticated"


@dataclasses.dataclass(frozen=True)
class Lookup:
    found: Found
    state: str = ""  # a pull request's OPEN, MERGED or CLOSED; empty for an issue or a commit


RefLookup = Callable[[GitRef], Lookup]
SourceLookup = Callable[[str], Found]
Runner = Callable[..., "subprocess.CompletedProcess[str]"]


class Github:
    """Read-only lookups through `gh`: `pr view` for a pull request, `api` for an issue or a commit."""

    def __init__(self, run: Runner = subprocess.run, timeout: float = GH_TIMEOUT) -> None:
        self._run, self._timeout = run, timeout

    def __call__(self, ref: GitRef) -> Lookup:
        if ref.kind is RefKind.COMMIT:
            return self._api(f"repos/{ref.repo}/commits/{ref.ident}")
        if ref.kind is RefKind.ISSUE:
            return self._api(f"repos/{ref.repo}/issues/{ref.ident}")
        pull = self._pull(ref)
        if pull.found is Found.MISSING and ref.kind is RefKind.ANY:
            return self._api(f"repos/{ref.repo}/issues/{ref.ident}")
        return pull

    def _pull(self, ref: GitRef) -> Lookup:
        argv = ["gh", "pr", "view", ref.ident, "-R", ref.repo, "--json", "state", "-q", ".state"]
        return self._exec(argv)

    def _api(self, path: str) -> Lookup:
        return self._exec(["gh", "api", path, "--silent"])

    def _exec(self, argv: list[str]) -> Lookup:
        try:
            done = self._run(argv, capture_output=True, text=True, timeout=self._timeout)
        except (OSError, subprocess.SubprocessError):
            return Lookup(Found.UNREADABLE)
        if done.returncode == 0:
            return Lookup(Found.FOUND, done.stdout.strip())
        return Lookup(_failed_lookup(done.stderr))


def _failed_lookup(stderr: str) -> Found:
    """Auth is tested first: a `gh` with no login says so before it asks GitHub anything."""
    if is_auth_failure(stderr):
        return Found.UNAUTHENTICATED
    missing = any(marker in stderr for marker in MISSING_MARKERS)
    return Found.MISSING if missing else Found.UNREADABLE


@dataclasses.dataclass
class Findings:
    """What looking up a set of references turned up."""

    states: dict[str, str] = dataclasses.field(default_factory=dict)
    missing: list[str] = dataclasses.field(default_factory=list)
    wrong: list[str] = dataclasses.field(default_factory=list)
    unreadable: list[str] = dataclasses.field(default_factory=list)
    unauthenticated: list[str] = dataclasses.field(default_factory=list)

    def look_up(self, refs: Iterable[GitRef], lookup: RefLookup) -> None:
        for ref in refs:
            result = lookup(ref)
            if not self._unresolved(str(ref), result.found):
                self._found(ref, result)

    def place_sources(self, sources: Iterable[str], find: SourceLookup) -> None:
        for source in sources:
            self._unresolved(source, find(source))

    def _unresolved(self, name: str, found: Found) -> bool:
        """File `name` under why it did not resolve; False when it did."""
        unresolved = {
            Found.MISSING: self.missing,
            Found.UNREADABLE: self.unreadable,
            Found.UNAUTHENTICATED: self.unauthenticated,
        }.get(found)
        if unresolved is not None:
            unresolved.append(name)
        return unresolved is not None

    def _found(self, ref: GitRef, result: Lookup) -> None:
        self.states[str(ref)] = result.state or "exists"
        if ref.claimed_merged and result.state != "MERGED":
            self.wrong.append(
                f"{ref} is claimed merged but is {result.state or 'not a pull request'}"
            )

    def check(self, name: CheckName, none_found: str) -> Checked:
        """Fail on anything missing or contradicted, else unclear on anything unread, else pass."""
        problems = [*(f"{m} not found" for m in self.missing), *self.wrong]
        if problems:
            return Checked(Check(name, Verdict.FAIL, "; ".join(problems)), self.states)
        if self.unauthenticated:
            refs = ", ".join(self.unauthenticated)
            reason = f"{INFRASTRUCTURE_ERROR}: gh could not authenticate, so could not read {refs}"
            return Checked(Check(name, Verdict.UNCLEAR, reason), self.states)
        if self.unreadable:
            reason = f"could not read {', '.join(self.unreadable)}"
            return Checked(Check(name, Verdict.UNCLEAR, reason), self.states)
        reason = f"{len(self.states)} resolve" if self.states else none_found
        return Checked(Check(name, Verdict.PASS, reason), self.states)


def done_evidence(text: str) -> str:
    """The text a closed brief's references are read from: its criteria, its log and the closing evidence."""
    closing = fm(text).get(CLOSED_EVIDENCE, "")
    return "\n".join((section(text, "Success criteria"), section(text, "Execution log"), closing))


def check_references(text: str, lookup: RefLookup) -> Checked:
    """Every GitHub reference a done brief cites resolves, and a pull request it says merged is MERGED."""
    findings = Findings()
    findings.look_up(references(done_evidence(text)), lookup)
    return findings.check(CheckName.REFERENCES, "no GitHub references cited")


def _is_github_ref(source: str) -> bool:
    return bool(GH_ISSUE.fullmatch(source) or _URL.fullmatch(source))


def _promoted_sources(text: str, brief_id: str) -> list[str]:
    """What a search-promoted brief's context cites, other than the brief itself."""
    return [s for s in checkable_cited(section(text, "Context")) if not cites_brief(s, brief_id)]


SourceReader = Callable[[str], str | None]


@dataclasses.dataclass(frozen=True)
class Excerpt:
    """The start of a cited source; `truncated` tells the judge the claim may sit in the part it cannot see."""

    text: str
    truncated: bool = False


def cited_excerpts(text: str, brief_id: str, read: SourceReader) -> dict[str, Excerpt]:
    """What each cited source that is not on GitHub says; the judge reads a GitHub one itself through gh.

    A source that exists proves nothing until the judge can see what it says, so it is handed the
    text rather than left to answer `unclear` about a file it cannot open.
    """
    sources = [s for s in _promoted_sources(text, brief_id) if not _is_github_ref(s)]
    return {s: _excerpt(body) for s in sources if (body := read(s))}


def _excerpt(body: str) -> Excerpt:
    return Excerpt(body[:EXCERPT_CHARS], len(body) > EXCERPT_CHARS)


def check_citations(
    text: str, brief_id: str, lookup: RefLookup, find_source: SourceLookup
) -> Checked:
    """The sources a search-promoted brief cites resolve; a labelled decision may cite none."""
    context = section(text, "Context")
    sources = _promoted_sources(text, brief_id)
    findings = Findings()
    findings.look_up(references(context), lookup)
    findings.place_sources((s for s in sources if not _is_github_ref(s)), find_source)
    if not (sources or findings.states or findings.unreadable) and not findings.missing:
        if DECISION_LABEL in context:
            return Checked(
                Check(CheckName.CITATIONS, Verdict.PASS, "labelled decision, no sources")
            )
        return Checked(
            Check(CheckName.CITATIONS, Verdict.FAIL, "found by search but cites no source")
        )
    return findings.check(CheckName.CITATIONS, "no sources")


def check_parked(text: str) -> Check:
    """A parked brief carries the `parked_reason:` that `transition.py` and `add_task.py` record when they park it."""
    if reason := fm(text).get(PARKED_REASON):
        return Check(CheckName.REASON, Verdict.PASS, f"parked_reason: {reason[:120]}")
    return Check(CheckName.REASON, Verdict.FAIL, f"parked with no {PARKED_REASON} recorded")


def logged_ids(root: pathlib.Path, name: str) -> set[str]:
    """Every `id` in a JSONL move log; a torn or foreign line is skipped, since it names no brief."""
    path = root / name
    if not path.exists():
        return set()
    ids = set[str]()
    for line in path.read_text(errors="replace").splitlines():
        try:
            row = json.loads(line)
            ids.add(str(row["id"]))
        except (ValueError, KeyError, TypeError):
            continue
    return ids


def check_deleted(root: pathlib.Path, brief_id: str) -> Check:
    """A brief removed from an open folder was routed, closed, or filed in another folder."""
    for log in (ROUTED_LOG, MOVE_LOG):
        if brief_id in logged_ids(root, log):
            return Check(CheckName.LINEAGE, Verdict.PASS, f"recorded in {log}")
    if (path := find_brief(brief_id, root)) is not None:
        return Check(CheckName.LINEAGE, Verdict.PASS, f"now in {path.parent.name}/")
    return Check(
        CheckName.LINEAGE, Verdict.FAIL, "deleted: in no folder, routed.jsonl or closed.jsonl"
    )
