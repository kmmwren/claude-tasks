#!/usr/bin/env python3
"""
triage_promote.py — move inbox briefs that pass the readiness gate to ready/.

A brief is promoted when goal, criteria and context are real (not stubs) and it declares
`blocked_by: []`. A brief filled by a model must also cite, in its context, a source that appears
in the brief as it was filed and exists right now, since that is what catches an invented source;
a brief promoted as filed has no generated text to check. A brief citing nothing live is searched
instead: the fill must cite a live source it found, or be labelled as Claude's decision and cite
none that is invented; no generated field may cite a source that does not resolve, nor the
brief itself. A fill that fails the gate, or names a blocker, leaves the brief in the inbox; a
searched brief left there is stamped so it waits a week before the next search, and a question
the search could not settle is written to its notes.

Stdlib only.
"""

import dataclasses
import datetime
import pathlib
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor

from _concurrency import atomic_write, require_lock
from deps import declares_dependencies, parse_list
from readiness import section
from transition import BRIEF_DIRS, find_brief, move_brief
from triage_brief import InboxBrief
from triage_enrich import DECISION_LABEL, Basis, Fill, PredictFn, apply_fill
from triage_sources import (
    SourceCheck,
    cited_sources,
    cites_brief,
    grounded,
    holds,
    self_grounded,
)

SOURCE_LIST_MAX = 5
NOTES = "Notes / open questions"
SEARCHED = "searched"
SEARCH_COOLDOWN = datetime.timedelta(days=7)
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
class Unsettled:
    """A searched brief left in the inbox, with the question only its owner can settle, if any."""

    brief: InboxBrief
    question: str = ""

    def written(self, today: str) -> InboxBrief:
        stamped = self.brief.with_field(SEARCHED, today)
        notes = section(self.brief.text, NOTES).strip()
        if not self.question or self.question in notes:
            return stamped
        kept = "" if notes in NO_NOTES else f"{notes}\n"
        return stamped.with_section(NOTES, f"{kept}- Asked {today}: {self.question}")


@dataclasses.dataclass(frozen=True)
class SearchOutcome:
    promotions: list[Promotion] = dataclasses.field(default_factory=list)
    unsettled: list[Unsettled] = dataclasses.field(default_factory=list)


def _incomplete(brief: InboxBrief) -> bool:
    return bool(brief.missing) or not declares_dependencies(brief.fields)


def _searched_recently(brief: InboxBrief, today: str) -> bool:
    try:
        last = datetime.date.fromisoformat(brief.fields.get(SEARCHED, ""))
    except ValueError:
        return False
    return datetime.date.fromisoformat(today) - last < SEARCH_COOLDOWN


def _unsettled(brief: InboxBrief, fill: Fill) -> Unsettled:
    question = " ".join(fill.question.split()) if fill.basis is Basis.ASK else ""
    return Unsettled(brief, question)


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

    def apart_from(self, brief: InboxBrief) -> SourceCheck:
        """`exists`, except that a brief never counts as a source for itself."""
        return lambda source: not cites_brief(source, brief.id) and self.exists(source)

    def backed(self, brief: InboxBrief, fill: Fill) -> bool:
        """A searched fill invents no source; found work cites a live one, a decision is labelled."""
        exists = self.apart_from(brief)
        match fill.basis:
            case Basis.FOUND:
                return self_grounded(fill.context, exists) and holds(fill.text, exists)
            case Basis.DECIDED:
                return fill.context.startswith(DECISION_LABEL) and holds(fill.text, exists)
            case _:
                return False

    def searched(self, brief: InboxBrief, fill: Fill) -> Promotion | None:
        candidate = apply_fill(brief, fill)
        reason = f"filled by search ({fill.basis})"
        ok = self.complete(candidate) and self.backed(brief, fill)
        return Promotion(brief, candidate, reason) if ok else None

    def needs_fill(self, brief: InboxBrief) -> bool:
        """Missing fields or no dependency declaration, but cites a live source a fill could ground its context in."""
        return _incomplete(brief) and bool(self.live_sources(brief))

    def needs_search(self, brief: InboxBrief, today: str) -> bool:
        """Incomplete, citing nothing live, and not searched within the cooldown."""
        fresh = not _searched_recently(brief, today)
        return _incomplete(brief) and fresh and not self.live_sources(brief)

    def enrich_all(
        self, briefs: Sequence[InboxBrief], predict: PredictFn, size: int, jobs: int
    ) -> list[Promotion]:
        """Fill every brief from its own text; keep the fills that pass."""
        found = (self.enriched(b, f) for b, f in _fills(briefs, predict, size, jobs))
        return [p for p in found if p is not None]

    def search_all(
        self, briefs: Sequence[InboxBrief], search: PredictFn, size: int, jobs: int
    ) -> SearchOutcome:
        """Search for every brief; keep the fills that pass and note the briefs left unsettled."""
        outcome = SearchOutcome()
        for brief, fill in _fills(briefs, search, size, jobs):
            promotion = self.searched(brief, fill)
            if promotion is None:
                outcome.unsettled.append(_unsettled(brief, fill))
            else:
                outcome.promotions.append(promotion)
        return outcome


def already_triaged(brief: InboxBrief, root: pathlib.Path) -> bool:
    """A same-id brief already sits in a brief folder; find_brief prefers it to the inbox copy."""
    twin = find_brief(brief.id, root)
    return twin is not None and twin.parent.name in BRIEF_DIRS


def record(unsettled: Unsettled, root: pathlib.Path, today: str) -> bool:
    """Stamp the search, and any question, into the brief, unless it changed since it was read."""
    brief = unsettled.brief
    with require_lock(root):
        if not brief.path.exists() or brief.path.read_text() != brief.text:
            return False
        atomic_write(brief.path, unsettled.written(today).text)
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
