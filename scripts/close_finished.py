#!/usr/bin/env python3
"""
close_finished.py: move a brief to done/ once every PR it tracks has MERGED.

A brief that tracks a PR carries `pr:<repo>#<n>` (or `pr:<owner>/<repo>#<n>`) in its tags. When every PR
it names has merged, the merge ticks only the criteria it is evidence for: a line that says nothing but
that the brief's own PRs merged. The brief then moves to done through
transition.move_brief with `settle_with` naming the PRs, so `closed_reason: evidence` and `closed_evidence`
are recorded. A brief with a criterion still open stays where it is with one Execution log line.

A PR that is CLOSED unmerged never closes a brief: an automation that closes stale PRs keeps the branch,
so that state means "parked by a timer", not "done". The brief gets one Execution log line per such PR.
An open PR, a `gh` timeout or any failed lookup changes nothing for that PR; the pass carries on, and each
failed lookup is warned about and counted. Every pass prints one summary line, so an idle pass is visible.

A bare `pr:<repo>#<n>` tag needs its owner from tasks.toml; without one the whole brief is skipped with a
warning, because closing it with one PR never looked up would be a guess:

  [close_finished]
  owner = "my-org"                       # the GitHub owner a bare tag names
  [close_finished.owners]
  some-repo = "someone-else"             # per-repo overrides

Usage:
  python scripts/close_finished.py [--root DIR] [--dry-run] [--no-sync]
"""

import argparse
import datetime
import json
import pathlib
import re
import subprocess
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from _concurrency import atomic_write, repo_lock
from _paths import TASK_DIRS, require_queue, resolve_root, warn
from config import load_config
from deps import fm, parse_list
from done_guard import settle_criteria, unticked_criteria
from git_sync import sync_commit, warn_if_deferred
from transition import _append_log, move_brief

CONFIG_SECTION = "close_finished"
SCAN_DIRS = tuple(d for d in TASK_DIRS if d != "done")
GH_TIMEOUT_S = 60
PR_TAG = re.compile(r"^pr:(?:(?P<owner>[\w.-]+)/)?(?P<repo>[\w.-]+)#(?P<number>\d+)$")
PR_MENTION = re.compile(
    r"(?:(?:[\w.-]+/)?(?P<repo>[\w.-]+)(?:#|/pull/)|(?<![\w/])#)(?P<number>\d+)"
)
MERGE_CLAIM = re.compile(r"\b(?:merged?|merges|lands?|landed)\b", re.I)
GENERIC_PR = re.compile(r"\b(?:PRs?|(?i:pull requests?))\b")
CHECKBOX = re.compile(r"^\s*- \[ \]")
FILLER = re.compile(r"\b(?:has been|been|is|the|was|are|all|an?|its|their)\b", re.I)
NON_WORD = re.compile(r"[\W_]+")
HELD_MARKER = "kept open after merge"


class PrState(Enum):
    OPEN = "OPEN"
    MERGED = "MERGED"
    CLOSED = "CLOSED"


@dataclass(frozen=True)
class PullRef:
    owner: str
    repo: str
    number: int

    def __str__(self) -> str:
        return f"{self.owner}/{self.repo}#{self.number}"


@dataclass(frozen=True)
class Owners:
    """Who owns a repo named without an owner: its own entry, else the default (None when neither)."""

    default: str = ""
    by_repo: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def from_queue(cls, root: pathlib.Path) -> "Owners":
        section = load_config(root).get(CONFIG_SECTION, {})
        return cls(section.get("owner", ""), section.get("owners", {}))

    def of(self, repo: str) -> str | None:
        return self.by_repo.get(repo) or self.default or None


@dataclass(frozen=True)
class Outcome:
    """A PR's state and the date it merged or closed (None while open)."""

    state: PrState
    on: str | None


@dataclass(frozen=True)
class Annotation:
    brief_id: str
    folder: str
    line: str


@dataclass
class Sweep:
    """What one pass did to the briefs that name a PR; briefs with no `pr:` tag are not counted."""

    closed: list[Annotation] = field(default_factory=list)
    annotated: list[Annotation] = field(default_factory=list)
    held: list[Annotation] = field(default_factory=list)
    checked: int = 0
    recorded: int = 0  # already carries the note this pass would have written
    waiting: int = 0  # at least one PR still open
    skipped: int = 0  # gh lookups that could not say
    unresolved: int = 0  # briefs left alone for a `pr:` tag with no owner


@dataclass(frozen=True)
class MergeEvidence:
    """The criteria a set of merged PRs meets by merging, and nothing more."""

    merged: tuple[PullRef, ...]

    def _tracks(self, repo: str | None, number: int) -> bool:
        return any(ref.number == number and repo in (None, ref.repo) for ref in self.merged)

    def meets(self, line: str) -> bool:
        """True when the line says only that the brief's own PRs merged; any other claim needs its own evidence."""
        named = [(m["repo"], int(m["number"])) for m in PR_MENTION.finditer(line)]
        about_ours = bool(named) or bool(GENERIC_PR.search(line))
        names_only_ours = all(self._tracks(repo, n) for repo, n in named)
        claims_merge = bool(MERGE_CLAIM.search(line))
        return about_ours and names_only_ours and claims_merge and not self._residue(line)

    @staticmethod
    def _residue(line: str) -> str:
        """What the line says beyond the PR, its merge and filler words."""
        rest = CHECKBOX.sub("", line)
        for covered in (PR_MENTION, GENERIC_PR, MERGE_CLAIM, FILLER):
            rest = covered.sub(" ", rest)
        return NON_WORD.sub("", rest)


Lookup = Callable[[PullRef], "Outcome | None"]
Found = list[tuple[PullRef, "Outcome | None"]]


@dataclass(frozen=True)
class PullTags:
    """The PRs a brief's `pr:` tags name, and the tags whose owner could not be resolved."""

    refs: tuple[PullRef, ...]
    unresolved: tuple[str, ...]

    @property
    def named(self) -> bool:
        return bool(self.refs or self.unresolved)


def pull_tags(text: str, owners: Owners) -> PullTags:
    """Every PR named by the brief's `pr:` tags, in tag order; a tag with no resolvable owner is kept apart."""
    refs: list[PullRef] = []
    unresolved: list[str] = []
    for tag in parse_list(fm(text).get("tags", "")):
        match = PR_TAG.match(tag)
        if not match:
            continue
        owner = match["owner"] or owners.of(match["repo"])
        if owner:
            refs.append(PullRef(owner, match["repo"], int(match["number"])))
        else:
            unresolved.append(tag)
    return PullTags(tuple(refs), tuple(unresolved))


class LookupFailed(Exception):
    """gh could not say what state a PR is in; the message is why."""


def _gh_json(ref: PullRef, run: Callable[..., Any]) -> Any:
    argv = ["gh", "pr", "view", str(ref.number), "-R", f"{ref.owner}/{ref.repo}"]
    argv += ["--json", "state,mergedAt,closedAt"]
    try:
        done = run(argv, capture_output=True, text=True, timeout=GH_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise LookupFailed(f"timed out after {GH_TIMEOUT_S}s") from None
    except OSError as err:
        raise LookupFailed(f"gh could not run: {err}") from err
    if done.returncode != 0:
        first = next(iter(done.stderr.strip().splitlines()), "no error output")
        raise LookupFailed(f"gh exited {done.returncode}: {first}")
    try:
        return json.loads(done.stdout)
    except ValueError as err:
        raise LookupFailed(f"unreadable gh output: {err}") from err


def _outcome(data: Any) -> Outcome:
    try:
        state = PrState(data["state"])
    except (KeyError, TypeError, ValueError) as err:
        raise LookupFailed(f"unreadable gh output: {err!r}") from err
    stamp = data.get("mergedAt") if state is PrState.MERGED else data.get("closedAt")
    return Outcome(state, (stamp or "")[:10] or None)


def gh_lookup(ref: PullRef, run: Callable[..., Any] = subprocess.run) -> Outcome | None:
    """The PR's state from GitHub, or None, with a warning, when gh cannot say (never guessed)."""
    try:
        return _outcome(_gh_json(ref, run))
    except LookupFailed as err:
        # A hung or missing gh must skip this PR, not abort the pass for every brief after it.
        warn(f"gh lookup skipped for {ref}: {err}")
        return None


def all_merged(found: Found) -> bool:
    return bool(found) and all(o is not None and o.state is PrState.MERGED for _, o in found)


def describe_merges(found: Found) -> str:
    return "; ".join(f"{ref} merged{f' {o.on}' if o.on else ''}" for ref, o in found if o)


def unmerged_marker(ref: PullRef) -> str:
    return f"{ref} closed unmerged"


def pending_notes(found: Found, text: str) -> list[str]:
    """One note per CLOSED-unmerged PR the brief does not already record."""
    return [
        f"{unmerged_marker(ref)} {o.on}; branch kept, reopen it or raise a new PR from the branch: tag."
        for ref, o in found
        if o is not None and o.state is PrState.CLOSED and unmerged_marker(ref) not in text
    ]


def held_note(open_lines: list[str], merges: str) -> str:
    listing = "; ".join(line.strip().removeprefix("- [ ] ") for line in open_lines)
    return f"{HELD_MARKER} ({merges}); these criteria need their own evidence: {listing}"


@dataclass
class Closer:
    """One pass over the open briefs; every outcome is looked up once however many briefs name the PR."""

    root: pathlib.Path
    lookup: Lookup
    owners: Owners
    today: str
    dry_run: bool
    sweep: Sweep = field(default_factory=Sweep)
    touched: list[str] = field(default_factory=list)
    _asked: dict[PullRef, "Outcome | None"] = field(default_factory=dict)

    def outcome(self, ref: PullRef) -> Outcome | None:
        if ref not in self._asked:
            found = self.lookup(ref)
            if found is None:
                self.sweep.skipped += 1
            self._asked[ref] = found
        return self._asked[ref]

    def briefs(self) -> Iterator[tuple[str, pathlib.Path]]:
        for folder in SCAN_DIRS:
            yield from ((folder, p) for p in sorted((self.root / folder).glob("*.md")))

    def run(self) -> Sweep:
        for folder, path in self.briefs():
            try:
                self.visit(folder, path, path.read_text())
            except FileNotFoundError:  # another writer moved it since the scan
                continue
        return self.sweep

    def visit(self, folder: str, path: pathlib.Path, text: str) -> None:
        tags = pull_tags(text, self.owners)
        if not tags.named:
            return
        self.sweep.checked += 1
        if tags.unresolved:
            return self.skip_unresolved(path, tags)
        found: Found = [(ref, self.outcome(ref)) for ref in tags.refs]
        if not all_merged(found):
            return self.settle_unmerged(folder, path, text, found)
        merges = describe_merges(found)
        evidence = MergeEvidence(tags.refs)
        ticked = settle_criteria(text, f"met {self.today}: {merges}", evidence.meets)
        open_lines = unticked_criteria(ticked)
        if open_lines:
            self.hold(folder, path, text, ticked, held_note(open_lines, merges))
        else:
            self.close(folder, path, text, ticked, merges)

    def skip_unresolved(self, path: pathlib.Path, tags: PullTags) -> None:
        """A brief with a PR nobody looked up must not close on the others alone."""
        self.sweep.unresolved += 1
        warn(
            f"skipped {path.stem}: no owner for {', '.join(tags.unresolved)}; "
            f"set close_finished.owner in tasks.toml"
        )

    def settle_unmerged(self, folder: str, path: pathlib.Path, text: str, found: Found) -> None:
        notes = pending_notes(found, text)
        if notes:
            return self.annotate(folder, path, text, notes)
        states = {o.state for _, o in found if o}
        if PrState.CLOSED in states:
            self.sweep.recorded += 1
        elif PrState.OPEN in states:
            self.sweep.waiting += 1

    def hold(self, folder: str, path: pathlib.Path, text: str, ticked: str, note: str) -> None:
        if HELD_MARKER in text:
            self.sweep.recorded += 1
            return
        held = _append_log(ticked, self.today, note)
        if not self.dry_run and not self.write(path, held, expected=text):
            return
        self.sweep.held.append(Annotation(path.stem, folder, f"{self.today}: {note}"))

    def annotate(self, folder: str, path: pathlib.Path, text: str, notes: list[str]) -> None:
        for note in notes:
            if not self.dry_run:
                noted = _append_log(text, self.today, note)
                if not self.write(path, noted, expected=text):
                    return
                text = noted
            self.sweep.annotated.append(Annotation(path.stem, folder, f"{self.today}: {note}"))

    def close(self, folder: str, path: pathlib.Path, text: str, ticked: str, merges: str) -> None:
        reason = f"closed automatically: {merges}."
        if not self.dry_run and not self.move(path, text, ticked, merges, reason):
            return
        self.sweep.closed.append(Annotation(path.stem, folder, reason))

    def write(self, path: pathlib.Path, text: str, expected: str) -> bool:
        """Replace the brief's text under the queue lock while it still reads `expected`; False when skipped."""
        with repo_lock(self.root) as acquired:
            if not acquired:
                warn(f"skipped {path.stem}: timed out waiting for the queue lock")
                return False
            if path.read_text() != expected:
                warn(f"skipped {path.stem}: changed since the scan")
                return False
            atomic_write(path, text)
        self.touched.append(str(path.relative_to(self.root)))
        return True

    def move(self, path: pathlib.Path, scanned: str, ticked: str, merges: str, reason: str) -> bool:
        """Settle through move_brief, which re-checks every criterion under the lock and records the basis."""
        if not self.write(path, ticked, expected=scanned):
            return False
        try:
            new = move_brief(
                path.stem,
                "done",
                self.root,
                log=reason,
                today=self.today,
                settle_with=merges,
                only_if=lambda: path.read_text() == ticked,
            )
        except (ValueError, RuntimeError) as err:
            warn(f"skipped {path.stem}: {err}")
            return False
        self.touched.append(str(new.relative_to(self.root)))
        return True


def close_finished(
    root: pathlib.Path,
    lookup: Lookup = gh_lookup,
    today: str | None = None,
    dry_run: bool = False,
    sync: bool = True,
    owners: Owners | None = None,
) -> Sweep:
    """Close briefs whose PRs all merged, annotate those with a closed-unmerged PR; one commit covers the pass."""
    today = today or datetime.date.today().isoformat()
    closer = Closer(root, lookup, owners or Owners.from_queue(root), today, dry_run)
    sweep = closer.run()
    if closer.touched and sync:
        result = sync_commit(
            f"queue: close {len(sweep.closed)} merged brief(s), hold {len(sweep.held)} with open "
            f"criteria, note {len(sweep.annotated)} closed-unmerged PR(s)",
            root,
            paths=sorted(set(closer.touched)),
        )
        warn_if_deferred(result, "close-finished")
    return sweep


def verbs(dry_run: bool) -> tuple[str, str]:
    return ("would close", "would annotate") if dry_run else ("closed", "annotated")


def summary(sweep: Sweep, dry_run: bool) -> str:
    close_verb, note_verb = verbs(dry_run)
    return (
        f"close-finished: {sweep.checked} briefs with PRs checked; "
        f"{len(sweep.closed)} {close_verb}, {len(sweep.annotated)} {note_verb}, "
        f"{len(sweep.held)} held, {sweep.recorded} already recorded, "
        f"{sweep.waiting} waiting on an open PR, {sweep.skipped} gh lookups skipped, "
        f"{sweep.unresolved} with an unresolved pr: owner"
    )


def report(sweep: Sweep, dry_run: bool) -> None:
    close_verb, note_verb = verbs(dry_run)
    for verb, items in ((close_verb, sweep.closed), (note_verb, sweep.annotated)):
        for a in items:
            print(f"{verb} {a.folder}/{a.brief_id}: {a.line}")
    for a in sweep.held:
        print(f"kept open {a.folder}/{a.brief_id}: {a.line}")
    print(summary(sweep, dry_run))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        description="Close briefs whose PRs all merged; note closed-unmerged ones."
    )
    ap.add_argument("--root", default=None)
    ap.add_argument("--dry-run", action="store_true", help="list what would change, change nothing")
    ap.add_argument("--no-sync", action="store_true", help="skip the git commit")
    a = ap.parse_args(argv)
    root = require_queue(pathlib.Path(a.root) if a.root else resolve_root())
    sweep = close_finished(root, lookup=gh_lookup, dry_run=a.dry_run, sync=not a.no_sync)
    report(sweep, a.dry_run)


if __name__ == "__main__":
    main()  # pragma: no cover
