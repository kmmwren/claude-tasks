"""
route_score.py: score a brief against each route's names and terms.

A title hit counts three, a body hit one. A brief is strong on a route at three points; it moves
when exactly one route scores and it is strong there, and it is ambiguous when several score or
the one that does is weak. A brief strong on the queue's shared terms and on no route stays put.
"""

import dataclasses
import hashlib
import pathlib
import re
from collections.abc import Iterable

from deps import fm
from route_config import Route, unique_terms

TITLE_WEIGHT = 3
STRONG = 3
SHARED = "shared"  # scored like a route, but never a destination


@dataclasses.dataclass(frozen=True)
class Candidate:
    """A brief file read for routing."""

    path: pathlib.Path
    status: str
    front: dict[str, str]
    text: str

    @classmethod
    def read(cls, path: pathlib.Path) -> "Candidate | None":
        """None for a brief moved or closed since it was listed: another writer's move is not a failure."""
        try:
            text = path.read_text(errors="replace")
        except FileNotFoundError:
            return None
        return cls(path, path.parent.name, fm(text), text)

    @property
    def id(self) -> str:
        return self.path.stem

    @property
    def title(self) -> str:
        return self.front.get("title", "").strip('"')

    @property
    def tags(self) -> tuple[str, ...]:
        raw = self.front.get("tags", "").strip("[]")
        return tuple(t.strip().strip("'\"") for t in raw.split(",") if t.strip())

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()[:16]

    @property
    def headline(self) -> str:
        return f"{self.id} {self.title} {' '.join(self.tags)}"


@dataclasses.dataclass(frozen=True)
class Score:
    slug: str
    points: int
    terms: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class Verdict:
    candidate: Candidate
    scores: tuple[Score, ...]
    shared: Score = Score(SHARED, 0, ())

    @property
    def strong(self) -> list[Score]:
        return [s for s in self.scores if s.points >= STRONG]

    @property
    def about_shared(self) -> bool:
        """Strong on the shared terms and on no route: a passing mention of a project is not ownership."""
        return self.shared.points >= STRONG and not self.strong

    @property
    def move_to(self) -> str:
        """The one route a brief belongs to without judgement: strong there, silent elsewhere, not also shared."""
        hits = [s for s in self.scores if s.points]
        return (
            hits[0].slug if len(hits) == 1 and self.strong and self.shared.points < STRONG else ""
        )

    @property
    def ambiguous(self) -> bool:
        return not self.move_to and not self.about_shared and any(s.points for s in self.scores)


def _hit(term: str, text: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(term)}(?!\w)", text, re.I) is not None


def _weight(term: str, candidate: Candidate) -> int:
    """The headline carries the file name, which a brief with no `id:` line does not repeat in its text."""
    if _hit(term, candidate.headline):
        return TITLE_WEIGHT
    return 1 if _hit(term, candidate.text) else 0


def weigh(candidate: Candidate, slug: str, words: Iterable[str]) -> Score:
    found = [(t, w) for t in words if (w := _weight(t, candidate))]
    return Score(slug, sum(w for _, w in found), tuple(t for t, _ in found))


def verdict_of(
    candidate: Candidate, routes: Iterable[Route], shared_terms: Iterable[str]
) -> Verdict:
    """The brief scored against every route and the queue's shared terms."""
    scores = tuple(weigh(candidate, r.project, r.words) for r in routes)
    return Verdict(candidate, scores, weigh(candidate, SHARED, unique_terms(shared_terms)))
