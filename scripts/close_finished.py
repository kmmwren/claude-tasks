#!/usr/bin/env python3
"""
close_finished.py: move a brief to done/ once every PR it tracks has MERGED.

A brief that tracks a PR carries `pr:<repo>#<n>` (or `pr:<owner>/<repo>#<n>`) in its tags. When every PR
it names has merged, the merge ticks only the criteria it is evidence for: a line that claims a merge,
names no PR outside the brief's own, and names no later step. The brief then moves to done through
transition.move_brief with `settle_with` naming the PRs, so `closed_reason: evidence` and `closed_evidence`
are recorded. A brief with a criterion still open stays where it is with one Execution log line.

A PR that is CLOSED unmerged never closes a brief: an automation that closes stale PRs keeps the branch,
so that state means "parked by a timer", not "done". The brief gets one Execution log line per such PR.
An open PR, a `gh` timeout or any failed lookup changes nothing for that PR; the pass carries on.

A bare `pr:<repo>#<n>` tag needs its owner from tasks.toml; without one the tag is skipped, never guessed:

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

from _concurrency import atomic_write, repo_lock
from _paths import TASK_DIRS, require_queue, resolve_root, warn
from config import load_config
from deps import fm, parse_list
from done_guard import settle_criteria, unticked_criteria
from git_sync import sync_commit
from transition import _append_log, move_brief

CONFIG_SECTION = "close_finished"
SCAN_DIRS = tuple(d for d in TASK_DIRS if d != "done")
GH_TIMEOUT_S = 60
PR_TAG = re.compile(r"^pr:(?:(?P<owner>[\w.-]+)/)?(?P<repo>[\w.-]+)#(?P<number>\d+)$")
PR_MENTION = re.compile(r"(?:(?P<repo>[\w.-]+)(?:#|/pull/)|(?<![\w/])#)(?P<number>\d+)")
MERGE_CLAIM = re.compile(r"\b(?:merged?|merges|lands?|landed)\b", re.I)
GENERIC_PR = re.compile(r"\bPRs?\b")
LATER_STEP = re.compile(
    r"\b(?:after|once|then|when|follow-?up|deploy\w*|releas\w*|verif\w*|rollout)\b", re.I
)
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
    closed: list[Annotation] = field(default_factory=list)
    annotated: list[Annotation] = field(default_factory=list)
    held: list[Annotation] = field(default_factory=list)


@dataclass(frozen=True)
class MergeEvidence:
    """The criteria a set of merged PRs meets by merging, and nothing more."""

    merged: tuple[PullRef, ...]

    def _tracks(self, repo: str | None, number: int) -> bool:
        return any(ref.number == number and repo in (None, ref.repo) for ref in self.merged)

    def meets(self, line: str) -> bool:
        named = [(m["repo"], int(m["number"])) for m in PR_MENTION.finditer(line)]
        names_only_ours = all(self._tracks(repo, n) for repo, n in named)
        about_ours = bool(named) or bool(GENERIC_PR.search(line))
        return (
            names_only_ours
            and about_ours
            and bool(MERGE_CLAIM.search(line))
            and not LATER_STEP.search(line)
        )


Lookup = Callable[[PullRef], "Outcome | None"]
Found = list[tuple[PullRef, "Outcome | None"]]


def pull_refs(text: str, owners: Owners) -> list[PullRef]:
    """Every PR named by the brief's `pr:` tags, in tag order; a tag with no resolvable owner is skipped."""
    matches = (PR_TAG.match(tag) for tag in parse_list(fm(text).get("tags", "")))
    refs = (
        PullRef(g["owner"] or owners.of(g["repo"]) or "", g["repo"], int(g["number"]))
        for g in matches
        if g
    )
    return [ref for ref in refs if ref.owner]


def gh_lookup(ref: PullRef, run=subprocess.run) -> Outcome | None:
    """The PR's state from GitHub, or None when gh cannot say (never guessed)."""
    argv = ["gh", "pr", "view", str(ref.number), "-R", f"{ref.owner}/{ref.repo}"]
    argv += ["--json", "state,mergedAt,closedAt"]
    try:
        done = run(argv, capture_output=True, text=True, timeout=GH_TIMEOUT_S)
        if done.returncode != 0:
            return None
        data = json.loads(done.stdout)
        state = PrState(data["state"])
    except (subprocess.TimeoutExpired, OSError, ValueError, KeyError):
        # A hung or missing gh must skip this PR, not abort the pass for every brief after it.
        return None
    stamp = data.get("mergedAt") if state is PrState.MERGED else data.get("closedAt")
    return Outcome(state, (stamp or "")[:10] or None)


def all_merged(found: Found) -> bool:
    return bool(found) and all(o is not None and o.state is PrState.MERGED for _, o in found)


def describe_merges(found: Found) -> str:
    return "; ".join(f"{ref} merged {o.on}" for ref, o in found if o)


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
            self._asked[ref] = self.lookup(ref)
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
        found: Found = [(ref, self.outcome(ref)) for ref in pull_refs(text, self.owners)]
        if not all_merged(found):
            return self.annotate(folder, path, text, pending_notes(found, text))
        merges = describe_merges(found)
        evidence = MergeEvidence(tuple(ref for ref, _ in found))
        ticked = settle_criteria(text, f"met {self.today}: {merges}", evidence.meets)
        open_lines = unticked_criteria(ticked)
        if open_lines:
            self.hold(folder, path, text, ticked, held_note(open_lines, merges))
        else:
            self.close(folder, path, ticked, merges)

    def hold(self, folder: str, path: pathlib.Path, text: str, ticked: str, note: str) -> None:
        if HELD_MARKER in text:
            return
        if not self.dry_run and not self.write(path, _append_log(ticked, self.today, note)):
            return
        self.sweep.held.append(Annotation(path.stem, folder, f"{self.today}: {note}"))

    def annotate(self, folder: str, path: pathlib.Path, text: str, notes: list[str]) -> None:
        for note in notes:
            if not self.dry_run:
                text = _append_log(text, self.today, note)
                if not self.write(path, text):
                    return
            self.sweep.annotated.append(Annotation(path.stem, folder, f"{self.today}: {note}"))

    def close(self, folder: str, path: pathlib.Path, ticked: str, merges: str) -> None:
        reason = f"closed automatically: {merges}."
        if not self.dry_run and not self.move(path, ticked, merges, reason):
            return
        self.sweep.closed.append(Annotation(path.stem, folder, reason))

    def write(self, path: pathlib.Path, text: str) -> bool:
        """Replace the brief's text under the queue lock; False when the lock timed out."""
        with repo_lock(self.root) as acquired:
            if not acquired:
                warn(f"skipped {path.stem}: timed out waiting for the queue lock")
                return False
            atomic_write(path, text)
        self.touched.append(str(path.relative_to(self.root)))
        return True

    def move(self, path: pathlib.Path, ticked: str, merges: str, reason: str) -> bool:
        """Settle through move_brief, which re-checks every criterion under the lock and records the basis."""
        if not self.write(path, ticked):
            return False
        try:
            new = move_brief(
                path.stem, "done", self.root, log=reason, today=self.today, settle_with=merges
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
        sync_commit(
            f"queue: close {len(sweep.closed)} merged brief(s), hold {len(sweep.held)} with open "
            f"criteria, note {len(sweep.annotated)} closed-unmerged PR(s)",
            root,
            paths=sorted(set(closer.touched)),
        )
    return sweep


def report(sweep: Sweep, dry_run: bool) -> None:
    close_verb, note_verb = (
        ("would close", "would annotate") if dry_run else ("closed", "annotated")
    )
    for verb, items in ((close_verb, sweep.closed), (note_verb, sweep.annotated)):
        for a in items:
            print(f"{verb} {a.folder}/{a.brief_id}: {a.line}")
    for a in sweep.held:
        print(f"kept open {a.folder}/{a.brief_id}: {a.line}")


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
