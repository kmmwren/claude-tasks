#!/usr/bin/env python3
"""
exit_audit.py: once a day, check a stratified sample of the briefs that left inbox/ or ready/ in the last 24
hours really left for the recorded reason, so moving briefs cannot be used to make the queue look healthy.

Deterministic checks run first (references resolve, a parked brief says why, a deleted brief is accounted for);
only then does one headless judge call read a done or search-promoted brief. A done brief that fails is reopened
into ready/ with a log line naming the check; every other failure is only recorded. Every result is one line of
`maintain/exit-audit.jsonl`. Exit 1 when any sampled brief failed, 2 when the history could not be read.

Usage: exit_audit.py [--root ROOT] [--json] [--dry-run] [--per-class N] [--model M] [--no-sync]

Stdlib only.
"""

import _compat  # noqa: F401  - version guard; must run before the imports and annotations below

# isort: split
import argparse
import dataclasses
import datetime as dt
import fcntl
import json
import pathlib
import re
import sys
from collections.abc import Callable, Sequence

from _concurrency import atomic_write, require_lock
from _paths import require_queue, resolve_root
from deps import declares_dependencies, fm
from done_guard import SECTION
from exit_audit_checks import (
    EXCERPT_CHARS,
    Check,
    Checked,
    CheckName,
    Found,
    Github,
    RefLookup,
    SourceLookup,
    SourceReader,
    Verdict,
    check_citations,
    check_deleted,
    check_parked,
    check_references,
    cited_excerpts,
)
from exit_audit_judge import Case, CaseKind, JudgeFn, claude_judge
from exit_audit_moves import (
    DEFAULT_PER_CLASS,
    History,
    HistoryError,
    Move,
    MoveClass,
    by_class,
    sample,
)
from git_sync import sync_commit
from headless import configured_launch
from maintain_state import STATE_DIR, LastRun
from transition import find_brief, move_brief
from triage_close import CLOSING_FIELDS, REOPENED_FIELD
from triage_enrich import SEARCH_TOOLS
from triage_sources import QUEUE_BRIEF, LiveSources

TIER = "exit-audit"
LOG = f"{STATE_DIR}/exit-audit.jsonl"
JUDGE_BUDGET = 10
REOPEN_TO = "ready"
REOPENING = (MoveClass.DONE, MoveClass.INBOX_DONE)
_TICKED = re.compile(r"^(\s*- )\[[xX]\](.*)$", re.MULTILINE)

CommitFn = Callable[[str, pathlib.Path, Sequence[str], Sequence[str]], object]


@dataclasses.dataclass(frozen=True)
class Result:
    """One line of the audit log."""

    date: str
    id: str
    move: str
    check: str
    verdict: Verdict
    reason: str

    def row(self) -> dict[str, str]:
        return {**dataclasses.asdict(self), "verdict": str(self.verdict)}


class AuditLog:
    """Append-only JSONL in the queue, so what was audited travels with the briefs."""

    def __init__(self, root: pathlib.Path) -> None:
        self.path = root / LOG

    def append(self, results: Sequence[Result]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            fh.writelines(json.dumps(r.row(), sort_keys=True) + "\n" for r in results)


def source_found(root: pathlib.Path) -> SourceLookup:
    """Whether a cited source is there now; a local path only has to exist, however shallow.

    A source gh could not look up for want of a login is unauthenticated, so the audit reads it
    as its own infrastructure error rather than failing, and reopening, a brief that was fine.
    """
    live = LiveSources(root)

    def found(source: str) -> Found:
        if source.startswith(("~", "/")):
            return Found.FOUND if pathlib.Path(source).expanduser().exists() else Found.MISSING
        if live.unverified(source):
            return Found.UNAUTHENTICATED
        return Found.FOUND if live(source) else Found.MISSING

    return found


def queue_brief_text(root: pathlib.Path) -> SourceReader:
    """The text of a cited queue brief such as `done/<id>.md`, read only if it stays inside the queue."""
    guarded = local_file_text([root])

    def read(source: str) -> str | None:
        found = QUEUE_BRIEF.fullmatch(source)
        path = find_brief(found[1], root) if found else None
        return guarded(str(path.resolve())) if path else None

    return read


def local_file_text(allowed: Sequence[pathlib.Path]) -> SourceReader:
    """The text of a cited local file, only below the folders the search itself was allowed to read."""
    roots = [p.resolve() for p in allowed]

    def read(source: str) -> str | None:
        if not source.startswith(("~", "/")):
            return None
        path = pathlib.Path(source).expanduser().resolve()
        if not (path.is_file() and any(path.is_relative_to(r) for r in roots)):
            return None
        return head(path)

    return read


def head(path: pathlib.Path) -> str | None:
    """One character more than an excerpt keeps, so a longer file is still told from one that fits."""
    try:
        with path.open(errors="replace") as f:
            return f.read(EXCERPT_CHARS + 1)
    except OSError:
        return None


def source_reader(root: pathlib.Path) -> SourceReader:
    """Reads a cited queue brief or an allowed local file; the judge reads a GitHub source with gh."""
    queue = queue_brief_text(root)
    local = local_file_text([root, *(pathlib.Path(d).expanduser() for d in SEARCH_TOOLS.dirs)])
    return lambda source: queue(source) or local(source)


def unread(_source: str) -> None:
    """The reader of a caller that supplies none: the judge then sees the brief alone."""


def audited_today(root: pathlib.Path, now: dt.datetime) -> bool:
    """True once a real run has finished on this local day, whenever in the day it was."""
    last = LastRun.read(root, TIER)
    return last is not None and last.at.astimezone().date() == now.astimezone().date()


def untick(text: str) -> str:
    """The brief with every Success criteria line open again; a reopened brief must not read as finished."""
    section = SECTION.search(text)
    if not section:
        return text
    opened = _TICKED.sub(r"\1[ ]\2", section.group(1))
    return text[: section.start(1)] + opened + text[section.end(1) :]


def reopen(root: pathlib.Path, brief_id: str, check: Check, today: dt.date) -> bool:
    """Return a done brief to ready/ with its criteria open and a log line naming the failed check."""
    path = find_brief(brief_id, root)
    if path is None or path.parent.name != "done":
        return False
    fields = {**dict.fromkeys(CLOSING_FIELDS, ""), REOPENED_FIELD: today.isoformat()}
    log = f"reopened by exit-audit: the {check.name} check failed: {check.reason}"
    declared = declares_dependencies(fm(path.read_text()))
    moved = move_brief(
        brief_id,
        REOPEN_TO,
        root,
        log=log,
        today=today.isoformat(),
        no_deps=not declared,
        fields=fields,
    )
    with require_lock(root):
        atomic_write(moved, untick(moved.read_text()))
    return True


@dataclasses.dataclass
class Audit:
    results: list[Result] = dataclasses.field(default_factory=list)
    reopened: list[str] = dataclasses.field(default_factory=list)

    @property
    def failed(self) -> bool:
        return any(r.verdict.failed for r in self.results)


@dataclasses.dataclass
class Auditor:
    root: pathlib.Path
    history: History
    github: RefLookup
    judge: JudgeFn
    find_source: SourceLookup
    today: dt.date
    dry_run: bool = False
    budget: int = JUDGE_BUDGET
    read_source: SourceReader = unread

    def run(self, picked: Sequence[tuple[MoveClass, Move]]) -> Audit:
        audit = Audit()
        for cls, move in picked:
            results = self._audit(cls, move)
            audit.results += results
            failed = next((c for c in results if c.verdict.failed), None)
            if failed and cls in REOPENING and not self.dry_run and self._reopened(move, failed):
                audit.reopened.append(move.brief_id)
        return audit

    def _reopened(self, move: Move, failed: Result) -> bool:
        check = Check(CheckName(failed.check), failed.verdict, failed.reason)
        try:
            return reopen(self.root, move.brief_id, check, self.today)
        except (ValueError, RuntimeError, OSError) as e:
            print(f"exit-audit: could not reopen {move.brief_id}: {e}", file=sys.stderr)
            return False

    def _result(self, move: Move, check: Check) -> Result:
        return Result(
            self.today.isoformat(),
            move.brief_id,
            move.label,
            check.name,
            check.verdict,
            check.reason,
        )

    def _audit(self, cls: MoveClass, move: Move) -> list[Result]:
        match cls:
            case MoveClass.DONE | MoveClass.INBOX_DONE:
                text = self.history.text(move)
                checked = check_references(text, self.github)
                return self._then_judge(
                    move, checked, Case(CaseKind.DONE, move.brief_id, text, checked.states)
                )
            case MoveClass.SEARCH_PROMOTED:
                text = self.history.text(move)
                checked = check_citations(text, move.brief_id, self.github, self.find_source)
                excerpts = cited_excerpts(text, move.brief_id, self.read_source)
                case = Case(CaseKind.PROMOTED, move.brief_id, text, checked.states, excerpts)
                return self._then_judge(move, checked, case)
            case MoveClass.PARKED:
                return [self._result(move, check_parked(self.history.text(move)))]
            case MoveClass.DELETED:
                return [self._result(move, check_deleted(self.root, move.brief_id))]

    def _then_judge(self, move: Move, checked: Checked, case: Case) -> list[Result]:
        results = [self._result(move, checked.check)]
        if checked.check.verdict is Verdict.PASS:
            results.append(self._result(move, self._judged(case)))
        return results

    def _judged(self, case: Case) -> Check:
        if self.dry_run:
            return Check(CheckName.JUDGE, Verdict.SKIPPED, "dry run: no judge call")
        if self.budget <= 0:
            return Check(
                CheckName.JUDGE,
                Verdict.SKIPPED,
                f"daily budget of {JUDGE_BUDGET} judge calls spent",
            )
        self.budget -= 1
        judgement = self.judge(case)
        return Check(CheckName.JUDGE, judgement.verdict, judgement.reason)


def render(audit: Audit, dry_run: bool, ran: bool) -> str:
    payload = {
        "ran": ran,
        "dry_run": dry_run,
        "results": [r.row() for r in audit.results],
        "reopened": audit.reopened,
        "failed": audit.failed,
    }
    return json.dumps(payload, indent=2)


def _summary(audit: Audit) -> str:
    lines = [f"exit-audit: {len(audit.results)} results, {len(audit.reopened)} reopened"]
    lines += [f"  {r.id} {r.move} {r.check}: {r.verdict} ({r.reason})" for r in audit.results]
    return "\n".join(lines)


def _commit(root: pathlib.Path, audit: Audit) -> None:
    sync_commit(
        f"exit-audit: {len(audit.results)} results, {len(audit.reopened)} reopened",
        root,
        ids=audit.reopened,
        paths=[LOG],
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Audit a sample of the briefs that left inbox/ready today."
    )
    ap.add_argument("--root", default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument(
        "--dry-run", action="store_true", help="no judge calls, no moves, nothing recorded"
    )
    ap.add_argument("--per-class", type=int, default=DEFAULT_PER_CLASS)
    ap.add_argument("--model", default="sonnet")
    ap.add_argument("--no-sync", action="store_true", help="skip the git commit/push")
    a = ap.parse_args(argv)
    root = require_queue(pathlib.Path(a.root) if a.root else resolve_root())
    now = dt.datetime.now().astimezone()
    if not a.dry_run and audited_today(root, now):
        print(render(Audit(), False, False) if a.json else "exit-audit: already ran today")
        return 0
    history = History(root)
    try:
        classes = by_class(history.moves(now), history.text)
    except HistoryError as e:
        print(f"exit-audit: {e}", file=sys.stderr)
        return 2
    picked = sample(classes, a.per_class, now.date())
    judge = claude_judge(a.model, launch=configured_launch(root))
    auditor = Auditor(
        root,
        history,
        Github(),
        judge,
        source_found(root),
        now.date(),
        a.dry_run,
        read_source=source_reader(root),
    )
    audit = auditor.run(picked)
    if not a.dry_run:
        AuditLog(root).append(audit.results)
        LastRun(TIER, now, tuple(r.id for r in audit.results)).write(root, now)
        if not a.no_sync:
            _commit(root, audit)
    print(render(audit, a.dry_run, True) if a.json else _summary(audit))
    return 1 if audit.failed else 0


if __name__ == "__main__":
    sys.exit(main())
