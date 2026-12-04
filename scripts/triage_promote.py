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
the search could not settle is written to its notes and sent to Katherine's question store; the
brief waits on that question until its answer, or the default that stood, is folded back in.

Stdlib only.
"""

import dataclasses
import datetime
import functools
import pathlib
import sys
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor

from _concurrency import atomic_write, require_lock
from deps import declares_dependencies, parse_list
from transition import BRIEF_DIRS, find_brief, move_brief
from triage_brief import InboxBrief
from triage_enrich import DECISION_LABEL, Basis, Fill, PredictFn, apply_fill
from triage_events import Outlook, WaitEvent, World
from triage_questions import (
    Asked,
    Poster,
    awaiting_answer,
    question_blockers,
    with_answer,
    with_blockers,
)
from triage_sources import (
    SourceCheck,
    cited_sources,
    cites_brief,
    grounded,
    holds,
    self_grounded,
)

SOURCE_LIST_MAX = 5
SEARCHED = "searched"
PROMOTED_LOG = "promoted by inbox-triage"
SEARCH_FILL = "filled by search"
SEARCH_COOLDOWN = datetime.timedelta(days=7)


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
    blocked_by: tuple[str, ...] = ()

    @property
    def target(self) -> str:
        """Where the brief goes: blocked/ while it waits for an event, else ready/."""
        return "blocked" if self.blocked_by else "ready"


def batches(briefs: Sequence[InboxBrief], size: int) -> Iterator[Sequence[InboxBrief]]:
    return (briefs[i : i + size] for i in range(0, len(briefs), size))


@dataclasses.dataclass(frozen=True)
class Unsettled:
    """A searched brief left in the inbox, with the question only its owner can settle, if any."""

    brief: InboxBrief
    question: str = ""
    blocker: str = ""

    def posted(self, post: Poster) -> "Unsettled":
        """Sent to Katherine's question store, when there is a question and the store takes it."""
        blocker = post(self.brief, self.question) if self.question else None
        return dataclasses.replace(self, blocker=blocker or "")

    def written(self, today: str) -> InboxBrief:
        stamped = self.brief.with_field(SEARCHED, today)
        fresh = self.question and self.question not in self.brief.notes
        asked = stamped.with_note(f"- Asked {today}: {self.question}") if fresh else stamped
        waiting = (*question_blockers(asked), self.blocker)
        return with_blockers(asked, waiting) if self.blocker else asked


@dataclasses.dataclass(frozen=True)
class SearchOutcome:
    promotions: list[Promotion] = dataclasses.field(default_factory=list)
    waiting: list[Promotion] = dataclasses.field(default_factory=list)
    unsettled: list[Unsettled] = dataclasses.field(default_factory=list)


def _incomplete(brief: InboxBrief) -> bool:
    return bool(brief.missing) or not declares_dependencies(brief.fields)


def _holds_blockers(brief: InboxBrief) -> bool:
    return bool(parse_list(brief.fields.get("blocked_by", "")))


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


def _never(_source: str) -> bool:
    return False


@dataclasses.dataclass(frozen=True)
class Gate:
    """The readiness gate from inbox/ to ready/, judging citations with `exists`.

    `unverified` names a source that could not be looked up (gh had no login); it is not live, yet
    not known to be gone either.
    """

    exists: SourceCheck
    world: World | None = None
    unverified: SourceCheck = _never

    def live_sources(self, brief: InboxBrief) -> list[str]:
        return [s for s in sorted(brief.sources) if self.exists(s)]

    def cites_unverified(self, brief: InboxBrief) -> bool:
        return any(map(self.unverified, brief.sources))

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

    def vouched(self, brief: InboxBrief, fill: Fill, event: WaitEvent) -> Outlook:
        """The event's outlook, UNRESOLVED unless it is real, not the brief itself, named, and the fill grounded."""
        if not self.world or event.blocker() == brief.id:
            return Outlook.UNRESOLVED
        exists = self.apart_from(brief)

        def known(source: str) -> bool:
            return exists(source) or event.names(source)

        outlook = event.outlook(self.world)
        sound = event.cited(brief.text, fill.text) and self_grounded(fill.context, known)
        return outlook if sound and holds(fill.text, known) else Outlook.UNRESOLVED

    def waiting(self, brief: InboxBrief, fill: Fill) -> Promotion | None:
        """A fill held for an outside event: to blocked/ with its blocker, to ready/ if it has happened.

        A brief that already holds blockers, or an event that cannot be vouched for, is left alone.
        """
        event = fill.event
        outlook = self.vouched(brief, fill, event) if event else Outlook.UNRESOLVED
        if event is None or outlook is Outlook.UNRESOLVED or _holds_blockers(brief):
            print(f"triage: {brief.id}: wait event not vouched for, left in inbox", file=sys.stderr)
            return None
        held = (event.blocker(),) if outlook is Outlook.PENDING else ()
        candidate = apply_fill(brief, dataclasses.replace(fill, blocked_by=held))
        candidate = candidate.with_field("blocked_by", f"[{', '.join(held)}]")
        reason = f"waiting on {event.blocker()}" if held else f"{SEARCH_FILL} (waiting event over)"
        ok = not candidate.missing and (bool(held) or self.complete(candidate))
        return Promotion(brief, candidate, reason, held) if ok else None

    def searched(self, brief: InboxBrief, fill: Fill) -> Promotion | None:
        if fill.basis is Basis.WAITING:
            return self.waiting(brief, fill)
        candidate = apply_fill(brief, fill)
        reason = f"{SEARCH_FILL} ({fill.basis})"
        ok = self.complete(candidate) and self.backed(brief, fill)
        return Promotion(brief, candidate, reason) if ok else None

    def needs_fill(self, brief: InboxBrief) -> bool:
        """Missing fields or no dependency declaration, but cites a live source a fill could ground its context in."""
        return _incomplete(brief) and bool(self.live_sources(brief))

    def needs_search(self, brief: InboxBrief, today: str) -> bool:
        """Incomplete, citing nothing live or unverified, not waiting on her answer, nor searched within the cooldown."""
        fresh = not _searched_recently(brief, today) and not awaiting_answer(brief)
        nothing_cited = not self.live_sources(brief) and not self.cites_unverified(brief)
        return _incomplete(brief) and fresh and nothing_cited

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
                (outcome.waiting if promotion.blocked_by else outcome.promotions).append(promotion)
        return outcome


def already_triaged(brief: InboxBrief, root: pathlib.Path) -> bool:
    """A same-id brief already sits in a brief folder; find_brief prefers it to the inbox copy."""
    twin = find_brief(brief.id, root)
    return twin is not None and twin.parent.name in BRIEF_DIRS


def record(unsettled: Unsettled, root: pathlib.Path, today: str) -> bool:
    """Stamp the search, and any question, into the brief, unless it changed since it was read."""
    return rewrite(unsettled.brief, unsettled.written(today), root)


def rewrite(read: InboxBrief, written: InboxBrief, root: pathlib.Path) -> bool:
    """Write `written` over the brief, unless it changed since it was `read`."""
    with require_lock(root):
        if not read.path.exists() or read.path.read_text() != read.text:
            return False
        atomic_write(read.path, written.text)
    return True


def answered(brief: InboxBrief, root: pathlib.Path, today: str) -> InboxBrief | None:
    """The brief with each settled question's answer in its notes, and in the goal or criteria it lacked.

    It is searchable again; None if none settled.
    """
    asked = [Asked.read(root, b) for b in question_blockers(brief)]
    settled = [a for a in asked if a.settled]
    if not settled:
        return None
    noted = functools.reduce(lambda b, a: b.with_note(a.note(today)), settled, brief)
    said = " ".join(a.answer for a in settled if a.supplies)
    filled = with_answer(noted, said) if said else noted
    waiting = tuple(a.blocker for a in asked if not a.settled)
    return with_blockers(filled, waiting).without_field(SEARCHED)


def promote(p: Promotion, root: pathlib.Path, today: str) -> bool:
    """Move the candidate to ready/ (blocked/ with its blockers), unless the brief changed since it was read.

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
        p.target,
        root,
        blocked_by=list(p.blocked_by) or None,
        log=f"{PROMOTED_LOG}: {p.reason}",
        today=today,
        only_if=lambda: p.original.path.read_text() == p.candidate.text,
    )
    return True
