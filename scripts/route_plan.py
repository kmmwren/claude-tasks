"""
route_plan.py: which of a queue's briefs belong in a route, and which need a judge.

The plan is JSON: `moves` (id, status, title, project, queue_mode, scores) are the briefs that go
without judgement, `ambiguous` the ones that score on more than one route or weakly, `shared` the
ids that stay because they are about the queue's own shared terms, and `generic` how many briefs
no route claims. A brief already decided at its current content is left out; one in flight is too.
"""

import dataclasses
import pathlib
from typing import Any

from _paths import TASK_DIRS
from deps import read_briefs
from route_score import Verdict, verdict_of
from route_state import Desk
from triage_brief import InboxBrief

PLANNED = tuple(d for d in TASK_DIRS if d != "in-progress" and d != "done")  # live work never moves


def candidates(root: pathlib.Path) -> list[InboxBrief]:
    found = [
        InboxBrief(path, text) for status in PLANNED for path, text in read_briefs(root / status)
    ]
    return sorted(found, key=lambda brief: brief.path)


def routable(desk: Desk) -> list[InboxBrief]:
    """A brief whose copy has not landed stays in place but is never routed twice."""
    flying = {r.id for r in desk.ledger.pending()}
    return [c for c in candidates(desk.root) if c.id not in flying]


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
            "scores": {
                s.slug: {"points": s.points, "terms": list(s.terms)} for s in v.scores if s.points
            },
        }


def plan(desk: Desk, only: str = "") -> Plan:
    """The undecided briefs scored against every route that takes briefs; `only` keeps one project's."""
    takers = desk.table.takers
    shared = desk.table.routing.shared_terms
    verdicts = [
        verdict_of(c, takers, shared) for c in routable(desk) if not desk.decisions.judged(c)
    ]
    moves = [v for v in verdicts if v.move_to and (not only or v.move_to == only)]
    ambiguous = [
        v
        for v in verdicts
        if v.ambiguous and (not only or any(s.slug == only and s.points for s in v.scores))
    ]
    loose = [v for v in verdicts if not v.move_to and not v.ambiguous]
    return Plan(
        tuple(moves),
        tuple(ambiguous),
        tuple(v for v in loose if v.about_shared and not only),
        len(loose),
    )
