"""
route_score.py: score a brief against each route's names and terms.

A title hit counts three, a body hit one. A brief is strong on a route at three points; it moves
when exactly one route scores and it is strong there, and it is ambiguous when several score or
the one that does is weak. A brief strong on the queue's shared terms and on no route stays put.
"""

import dataclasses
import re
from collections.abc import Iterable

from route_config import Route, unique_terms
from triage_brief import InboxBrief

TITLE_WEIGHT = 3
STRONG = 3
SHARED = "shared"  # scored like a route, but never a destination


@dataclasses.dataclass(frozen=True)
class Score:
    slug: str
    points: int
    terms: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class Verdict:
    brief: InboxBrief
    scores: tuple[Score, ...]
    shared: Score = Score(SHARED, 0, ())
    placed: str = ""  # the project this brief was decided for, which outranks its scores

    @property
    def strong(self) -> list[Score]:
        return [s for s in self.scores if s.points >= STRONG]

    @property
    def scored(self) -> list[Score]:
        """The routes this brief scored on at all."""
        return [s for s in self.scores if s.points]

    @property
    def about_shared(self) -> bool:
        """Strong on the shared terms and on no route: a passing mention of a project is not ownership."""
        return self.shared.points >= STRONG and not self.strong

    @property
    def move_to(self) -> str:
        """The route decided for the brief, else the one route it is strongly and solely about."""
        hits = self.scored
        scored = (
            hits[0].slug if len(hits) == 1 and self.strong and self.shared.points < STRONG else ""
        )
        return self.placed or scored

    @property
    def ambiguous(self) -> bool:
        return not self.move_to and not self.about_shared and bool(self.scored)


def _hit(term: str, text: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(term)}(?!\w)", text, re.I) is not None


def _weight(term: str, brief: InboxBrief) -> int:
    """The headline carries the file name, which a brief with no `id:` line does not repeat in its text."""
    if _hit(term, brief.headline):
        return TITLE_WEIGHT
    return 1 if _hit(term, brief.text) else 0


def weigh(brief: InboxBrief, slug: str, words: Iterable[str]) -> Score:
    found = [(t, w) for t in words if (w := _weight(t, brief))]
    return Score(slug, sum(w for _, w in found), tuple(t for t, _ in found))


def verdict_of(brief: InboxBrief, routes: Iterable[Route], shared_terms: Iterable[str]) -> Verdict:
    """The brief scored against every route and the queue's shared terms."""
    scores = tuple(weigh(brief, r.project, r.words) for r in routes)
    return Verdict(brief, scores, weigh(brief, SHARED, unique_terms(shared_terms)))
