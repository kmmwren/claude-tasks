#!/usr/bin/env python3
"""
duplicate_fold.py: fold a stub copy of a done brief into it, so one id is filed once.

check_deps reports `duplicate-brief-id` when an id sits in two state folders; nothing acted on it. The one
case that needs no judgement is a done brief plus a stub copy (no frontmatter, no `## ` heading, so no
content a reader could lose beyond its text): the stub's text is appended to the done brief's Execution log,
the stub is removed, and one commit holds both. Any other duplicate, two copies that each hold content or
no done copy at all, is reported and left alone, because choosing between them is a decision.

Runs each hygiene tick and always exits 0: a reported duplicate is a finding, not a failed step.

Usage:
  python scripts/duplicate_fold.py [--root DIR] [--no-sync]
"""

import argparse
import datetime
import pathlib
import re
from dataclasses import dataclass, field

from _concurrency import atomic_write, require_lock
from _paths import TASK_DIRS, require_queue, resolve_root
from deps import brief_id, fm
from git_sync import sync_commit
from transition import _append_log

DONE = "done"
HEADING = re.compile(r"^## ", re.M)


@dataclass(frozen=True)
class Copy:
    brief_id: str
    path: pathlib.Path
    text: str

    @property
    def folder(self) -> str:
        return self.path.parent.name

    @property
    def is_stub(self) -> bool:
        return not self.text.startswith("---\n") and not HEADING.search(self.text)


@dataclass(frozen=True)
class Folded:
    brief_id: str
    stub: str
    into: str


@dataclass(frozen=True)
class Duplicate:
    brief_id: str
    folders: tuple[str, ...]


@dataclass
class Report:
    folded: list[Folded] = field(default_factory=list)
    unmerged: list[Duplicate] = field(default_factory=list)
    touched: list[str] = field(default_factory=list)


def filed_copies(root: pathlib.Path) -> dict[str, list[Copy]]:
    """Every brief in the state folders, grouped by id."""
    copies: dict[str, list[Copy]] = {}
    for folder in TASK_DIRS:
        for path in sorted((root / folder).glob("*.md")):
            text = path.read_text()
            bid = brief_id(fm(text), path.stem)
            copies.setdefault(bid, []).append(Copy(bid, path, text))
    return {bid: found for bid, found in copies.items() if len(found) > 1}


def foldable(found: list[Copy]) -> bool:
    """One done brief, every other copy a stub."""
    done = [c for c in found if c.folder == DONE]
    return len(done) == 1 and all(c.is_stub for c in found if c.folder != DONE)


def stub_note(stub: Copy, root: pathlib.Path) -> str:
    quoted = "\n".join(f"> {line}" for line in stub.text.strip().splitlines())
    rel = stub.path.relative_to(root)
    return (
        f"folded duplicate stub from {rel}:\n{quoted}"
        if quoted
        else f"folded empty duplicate stub from {rel}"
    )


def fold(found: list[Copy], root: pathlib.Path, today: str, report: Report) -> None:
    done = next(c for c in found if c.folder == DONE)
    text = done.text
    for stub in (c for c in found if c.folder != DONE):
        text = _append_log(text, today, stub_note(stub, root))
        stub.path.unlink()
        report.folded.append(
            Folded(
                done.brief_id, str(stub.path.relative_to(root)), str(done.path.relative_to(root))
            )
        )
        report.touched.append(str(stub.path.relative_to(root)))
    atomic_write(done.path, text)
    report.touched.append(str(done.path.relative_to(root)))


def fold_duplicates(root: pathlib.Path, today: str | None = None, sync: bool = True) -> Report:
    """Fold every done-plus-stub duplicate under the queue lock and commit once; report the rest."""
    today = today or datetime.date.today().isoformat()
    report = Report()
    with require_lock(root):
        for bid, found in sorted(filed_copies(root).items()):
            if foldable(found):
                fold(found, root, today, report)
            else:
                report.unmerged.append(Duplicate(bid, tuple(sorted(c.folder for c in found))))
        if report.touched and sync:
            sync_commit(
                f"queue: fold {len(report.folded)} duplicate stub(s) into their done briefs",
                root,
                paths=report.touched,
                lock_held=True,
            )
    return report


def print_report(report: Report) -> None:
    for f in report.folded:
        print(f"folded {f.stub} into {f.into}")
    for d in report.unmerged:
        print(
            f"duplicate-brief-id {d.brief_id}: filed in {', '.join(d.folders)}; not merged automatically"
        )
    if not (report.folded or report.unmerged):
        print("no duplicate brief ids")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Fold stub copies of done briefs into them.")
    ap.add_argument("--root", default=None)
    ap.add_argument("--no-sync", action="store_true", help="skip the git commit")
    a = ap.parse_args(argv)
    root = require_queue(pathlib.Path(a.root) if a.root else resolve_root())
    print_report(fold_duplicates(root, sync=not a.no_sync))


if __name__ == "__main__":
    main()  # pragma: no cover
