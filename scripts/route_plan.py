"""
route_plan.py: which of a queue's briefs belong in a route, and which need a judge.

The plan is JSON: `moves` (id, status, title, project, queue_mode, scores) are the briefs that go
without judgement, `ambiguous` the ones that score on more than one route or weakly, `shared` the
ids that stay because they are about the queue's own shared terms, and `generic` how many briefs
no route claims. A brief decided for a project at its current content is a move there; one decided
to stay (`generic`, `alerted`) is left out, and so is one in flight.
"""

import dataclasses
import pathlib
from collections.abc import Iterable
from typing import Any

from _paths import TASK_DIRS, warn
from deps import read_briefs
from route_config import PREFIX
from route_score import Verdict, verdict_of
from route_state import KEPT, Desk
from triage_brief import InboxBrief

PLANNED = tuple(d for d in TASK_DIRS if d != "in-progress" and d != "done")  # live work never moves


def candidates(root: pathlib.Path) -> list[InboxBrief]:
    found = [
        InboxBrief(path, text) for status in PLANNED for path, text in read_briefs(root / status)
    ]
    return sorted(found, key=lambda brief: brief.path)


def routable(desk: Desk) -> list[InboxBrief]:
    """A brief whose copy has not landed stays in place but is never routed twice, and one whose title the routing config leaves is never routed."""
    flying = {r.id for r in desk.ledger.pending()}
    routing = desk.table.routing
    return [c for c in candidates(desk.root) if c.id not in flying and not routing.leaves(c.title)]


def unroutable(desk: Desk, ids: Iterable[str]) -> dict[str, str]:
    """Each requested id `routable` would drop, with why; an id that would be routed is absent."""
    briefs = {c.id: c for c in candidates(desk.root)}
    flying = {r.id for r in desk.ledger.pending()}
    reasons = {i: _why_unrouted(desk, briefs.get(i), i in flying) for i in dict.fromkeys(ids)}
    return {i: why for i, why in reasons.items() if why}


def _why_unrouted(desk: Desk, brief: InboxBrief | None, in_flight: bool) -> str:
    """The reason a brief is not routable, checked in the order `routable` applies them; empty when it is."""
    if in_flight:
        return "its copy is already in flight"
    if brief is None:
        return "no such brief in a folder that routes; in-progress and done never move"
    if desk.table.routing.leaves(brief.title):
        return "its title is left unrouted by [routing] unrouted_titles"
    return ""


@dataclasses.dataclass(frozen=True)
class Plan:
    moves: tuple[Verdict, ...]
    ambiguous: tuple[Verdict, ...]
    shared: tuple[Verdict, ...]
    generic: int

    def to_json(self, desk: Desk) -> dict[str, Any]:
        return {
            "moves": [self._row(v, v.move_to, desk) for v in self.moves],
            "ambiguous": [self._row(v, "", desk) for v in self.ambiguous],
            "shared": [v.brief.id for v in self.shared],
            "generic": self.generic,
        }

    @staticmethod
    def _row(v: Verdict, project: str, desk: Desk) -> dict[str, Any]:
        route = desk.table.find(project)
        return {
            "id": v.brief.id,
            "status": v.brief.status,
            "title": v.brief.title,
            "project": project,
            "queue_mode": route.mode.value if route else "",
            "scores": {s.slug: {"points": s.points, "terms": list(s.terms)} for s in v.scored},
        }


def open_verdicts(desk: Desk) -> list[Verdict]:
    """The scored briefs with no decision at their current content, and those decided for a project, which move there.

    A decision naming a project that takes no briefs now warns and leaves its brief undecided.
    """
    fresh = routable(desk)
    decided = desk.decisions.verdicts(fresh)
    takers = desk.table.takers
    projects = {r.project for r in takers}
    shared = desk.table.routing.shared_terms
    found = []
    for brief in fresh:
        said = decided.get(brief.id, "")
        if said in KEPT:
            continue
        if said and said not in projects:
            warn(
                f"{brief.id} was decided for {said!r}, which takes no briefs now; deciding it afresh",
                PREFIX,
            )
        placed = said if said in projects else ""
        found.append(dataclasses.replace(verdict_of(brief, takers, shared), placed=placed))
    return found


def plan(desk: Desk, only: str = "") -> Plan:
    """The undecided briefs scored against every route that takes briefs; `only` keeps one project's."""
    verdicts = open_verdicts(desk)
    moves = [v for v in verdicts if v.move_to and (not only or v.move_to == only)]
    ambiguous = [
        v for v in verdicts if v.ambiguous and (not only or any(s.slug == only for s in v.scored))
    ]
    loose = [v for v in verdicts if not v.move_to and not v.ambiguous]
    return Plan(
        tuple(moves),
        tuple(ambiguous),
        tuple(v for v in loose if v.about_shared and not only),
        len(loose),
    )
