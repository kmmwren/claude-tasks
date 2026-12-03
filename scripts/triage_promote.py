#!/usr/bin/env python3
"""
triage_promote.py — move inbox briefs that pass the readiness gate to ready/.

A brief is promoted when goal, criteria and context are real (not stubs) and it declares
`blocked_by: []`. A brief filled by a model must also cite, in its context, a source that appears
in the brief as it was filed and exists right now, since that is what catches an invented source;
a brief promoted as filed has no generated text to check. A brief citing nothing live is searched
instead: the fill must cite a live source it found, or be labelled as Claude's decision and cite
none that is invented. A fill that fails the gate, or names a blocker, leaves the brief in the
inbox untouched; a search that ends in a question writes it to the brief's notes.

Stdlib only.
"""

import dataclasses
import pathlib
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor

from _concurrency import atomic_write, require_lock
from deps import declares_dependencies, parse_list
from readiness import section
from transition import BRIEF_DIRS, find_brief, move_brief
from triage_brief import InboxBrief
from triage_enrich import DECISION_LABEL, Basis, Fill, PredictFn, apply_fill
from triage_sources import SourceCheck, cited_sources, grounded, holds, self_grounded

SOURCE_LIST_MAX = 5
NOTES = "Notes / open questions"
ASKED = "asked"
NO_NOTES = frozenset({"", "_none_"})


def depends_on_nothing(brief: InboxBrief) -> bool:
    """Declared, with nothing to wait for: a brief with blockers belongs in blocked/, not ready/."""
    fields = brief.fields
    return declares_dependencies(fields) and not (
        parse_list(fields.get("blocked_by", "")) or parse_list(fields.get("blockers", ""))
    )


@dataclasses.dataclass(frozen=True)
class Promotion:
    original: InboxBrief
    candidate: InboxBrief
    reason: str


def batches(briefs: Sequence[InboxBrief], size: int) -> Iterator[Sequence[InboxBrief]]:
    return (briefs[i : i + size] for i in range(0, len(briefs), size))


@dataclasses.dataclass(frozen=True)
class Question:
    """The one question a search could not settle without Katherine."""

    brief: InboxBrief
    text: str

    def asked(self, today: str) -> InboxBrief:
        notes = section(self.brief.text, NOTES).strip()
        kept = "" if notes in NO_NOTES else f"{notes}\n"
        body = f"{kept}- Asked {today}: {self.text}"
        return self.brief.with_section(NOTES, body).with_field(ASKED, today)


@dataclasses.dataclass(frozen=True)
class SearchOutcome:
    promotions: list[Promotion] = dataclasses.field(default_factory=list)
    questions: list[Question] = dataclasses.field(default_factory=list)


def _incomplete(brief: InboxBrief) -> bool:
    return bool(brief.missing) or not declares_dependencies(brief.fields)


def _fills(
    briefs: Sequence[InboxBrief], predict: PredictFn, size: int, jobs: int
) -> list[tuple[InboxBrief, Fill]]:
    """Every fill `predict` returns, asked in batches of `size`, `jobs` batches at a time."""
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        fills = [f for batch in pool.map(predict, batches(briefs, size)) for f in batch.items()]
    by_id = {b.id: b for b in briefs}
    return [(by_id[bid], fill) for bid, fill in fills]


@dataclasses.dataclass(frozen=True)
class Gate:
    """The readiness gate from inbox/ to ready/, judging citations with `exists`."""

    exists: SourceCheck

    def live_sources(self, brief: InboxBrief) -> list[str]:
        return [s for s in sorted(brief.sources) if self.exists(s)]

    def with_cited_context(self, brief: InboxBrief) -> InboxBrief:
        """A filed context that names no source gains a line listing the brief's sources that exist."""
        live = self.live_sources(brief)
        if "context" in brief.missing or cited_sources(brief.context) or not live:
            return brief
        listing = ", ".join(live[:SOURCE_LIST_MAX])
        return brief.with_section(
            "Context", f"{brief.context}\n\nSources cited in this brief: {listing}"
        )

    @staticmethod
    def complete(candidate: InboxBrief) -> bool:
        return not candidate.missing and depends_on_nothing(candidate)

    def passes(self, candidate: InboxBrief, original: InboxBrief) -> bool:
        """The gate for a model's fill: complete, and grounded in a live source the filed brief cited."""
        return self.complete(candidate) and grounded(candidate.context, original.text, self.exists)

    def as_filed(self, brief: InboxBrief) -> Promotion | None:
        candidate = self.with_cited_context(brief)
        return Promotion(brief, candidate, "ready as filed") if self.complete(candidate) else None

    def enriched(self, brief: InboxBrief, fill: Fill) -> Promotion | None:
        candidate = apply_fill(self.with_cited_context(brief), fill)
        reason = "missing fields filled from the brief"
        return Promotion(brief, candidate, reason) if self.passes(candidate, brief) else None

    def backed(self, fill: Fill) -> bool:
        """A searched fill holds up: found work cites a live source, a decision is labelled and invents none."""
        match fill.basis:
            case Basis.FOUND:
                return self_grounded(fill.context, self.exists)
            case Basis.DECIDED:
                return fill.context.startswith(DECISION_LABEL) and holds(fill.context, self.exists)
            case _:
                return False

    def searched(self, brief: InboxBrief, fill: Fill) -> Promotion | None:
        candidate = apply_fill(brief, fill)
        reason = f"filled by search ({fill.basis})"
        ok = self.complete(candidate) and self.backed(fill)
        return Promotion(brief, candidate, reason) if ok else None

    def needs_fill(self, brief: InboxBrief) -> bool:
        """Missing fields or no dependency declaration, but cites a live source a fill could ground its context in."""
        return _incomplete(brief) and bool(self.live_sources(brief))

    def needs_search(self, brief: InboxBrief) -> bool:
        """Incomplete, citing nothing live, and not already waiting on a question to Katherine."""
        return _incomplete(brief) and not brief.fields.get(ASKED) and not self.live_sources(brief)

    def enrich_all(
        self, briefs: Sequence[InboxBrief], predict: PredictFn, size: int, jobs: int
    ) -> list[Promotion]:
        """Fill every brief from its own text; keep the fills that pass."""
        found = (self.enriched(b, f) for b, f in _fills(briefs, predict, size, jobs))
        return [p for p in found if p is not None]

    def search_all(
        self, briefs: Sequence[InboxBrief], search: PredictFn, size: int, jobs: int
    ) -> SearchOutcome:
        """Search for every brief; keep the fills that pass and the questions it could not settle."""
        fills = _fills(briefs, search, size, jobs)
        found = (self.searched(b, f) for b, f in fills)
        asks = (Question(b, f.question) for b, f in fills if f.basis is Basis.ASK and f.question)
        return SearchOutcome([p for p in found if p is not None], list(asks))


def already_triaged(brief: InboxBrief, root: pathlib.Path) -> bool:
    """A same-id brief already sits in a brief folder; find_brief prefers it to the inbox copy."""
    twin = find_brief(brief.id, root)
    return twin is not None and twin.parent.name in BRIEF_DIRS


def ask(question: Question, root: pathlib.Path, today: str) -> bool:
    """Write the question into the brief's notes, unless the brief changed since it was read."""
    brief = question.brief
    with require_lock(root):
        if not brief.path.exists() or brief.path.read_text() != brief.text:
            return False
        atomic_write(brief.path, question.asked(today).text)
    return True


def promote(p: Promotion, root: pathlib.Path, today: str) -> bool:
    """Move the candidate to ready/, unless the brief changed since it was read.

    A brief already filed beyond the inbox is not promoted a second time: the inbox copy is
    removed and the filed one kept, since the move would otherwise resolve to that copy (or
    drag it back to ready/) and leave the inbox file behind as a duplicate id.
    """
    with require_lock(root):
        if not p.original.path.exists() or p.original.path.read_text() != p.original.text:
            return False
        if already_triaged(p.original, root):
            p.original.path.unlink()
            return True
        atomic_write(p.original.path, p.candidate.text)
    move_brief(
        p.original.id,
        "ready",
        root,
        log=f"promoted by inbox-triage: {p.reason}",
        today=today,
        only_if=lambda: p.original.path.read_text() == p.candidate.text,
    )
    return True
