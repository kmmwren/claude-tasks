#!/usr/bin/env python3
"""
triage_route.py: ask the queue's own routes whether a just-promoted brief belongs to a project.

Routing runs here, in the async triage at promotion, and never in the capture path, so capture stays
a plain write. The route modules own the scoring, the registry and the move (`route.py` is their
command line); this module reads their plan and applies it in-process, so there is one router.

A brief the router places in a project queue is routed, whatever that route's mode: a host-mode
route lands by the command its `[[route]]` declares, which `route.py land` runs, so no pull request
is opened or waited on. Triage starts the land detached and returns while it runs. A brief the router
cannot place stays in the general queue, where the judge decides and alerts on it. Triage never loses
work: nothing is dropped or parked silently, and a router that fails leaves every brief where it is.
A queue that declares no `[[route]]` tables routes nothing and says nothing.

Stdlib only.
"""

import dataclasses
import enum
import functools
import os
import pathlib
import sys
from collections.abc import Iterable, Mapping, Sequence
from typing import Protocol

from _paths import ENV_VAR, warn
from headless import spawn_detached
from route_apply import APPLY_ERRORS, apply
from route_plan import Plan, plan
from route_state import Desk
from triage_brief import InboxBrief

ROUTE_SCRIPT = pathlib.Path(__file__).resolve().with_name("route.py")
ROUTER_LOG = pathlib.Path.home() / ".claude" / "logs" / "claude-tasks-router.log"


class Outcome(enum.StrEnum):
    ROUTE = "route"
    UNSURE = "unsure"


@dataclasses.dataclass(frozen=True)
class Decision:
    """What the router said about one promoted brief; `projects` is where it goes, or where it might."""

    brief_id: str
    title: str
    outcome: Outcome
    projects: tuple[str, ...]

    @property
    def named(self) -> str:
        return ", ".join(self.projects)


@dataclasses.dataclass(frozen=True)
class RouterPlan:
    """The routing plan keyed by brief id: the project each brief would move to and the ones it is unsure of."""

    moves: Mapping[str, str]
    ambiguous: Mapping[str, tuple[str, ...]]

    @classmethod
    def of(cls, found: Plan) -> "RouterPlan":
        moves = {v.candidate.id: v.move_to for v in found.moves}
        ambiguous = {
            v.candidate.id: tuple(s.slug for s in v.scores if s.points) for v in found.ambiguous
        }
        return cls(moves, ambiguous)

    def decide(self, brief: InboxBrief) -> Decision | None:
        """None when the router has no view: the brief is already routed, judged, or belongs nowhere."""
        project = self.moves.get(brief.id)
        if project:
            return Decision(brief.id, brief.title, Outcome.ROUTE, (project,))
        if brief.id in self.ambiguous:
            return Decision(brief.id, brief.title, Outcome.UNSURE, self.ambiguous[brief.id])
        return None

    def decide_all(self, briefs: Iterable[InboxBrief]) -> list[Decision]:
        found = (self.decide(b) for b in briefs)
        return [d for d in found if d is not None]


class Router(Protocol):
    def plan(self) -> RouterPlan | None: ...

    def apply(self, project: str, ids: Sequence[str]) -> bool: ...

    def land(self) -> None: ...


@dataclasses.dataclass(frozen=True)
class RouteLaunch:
    """Starts `route.py` under the current interpreter, in the shape `spawn_detached` takes."""

    script: pathlib.Path = ROUTE_SCRIPT

    def argv(self, args: Sequence[str]) -> list[str]:
        return [sys.executable, str(self.script), *args]

    def env(self, reason: str) -> dict[str, str]:
        """The caller's environment with this interpreter's bin directory first on PATH.

        A scheduled caller's PATH lacks it, and a host route's land command may need the tools there.
        """
        bin_dir = os.path.dirname(sys.executable)
        inherited = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p and p != bin_dir]
        return {**os.environ, "PATH": os.pathsep.join([bin_dir, *inherited])}


@dataclasses.dataclass(frozen=True)
class InProcessRouter:
    """The route modules run against one queue; every failure warns and returns None or False, never raises."""

    root: pathlib.Path
    launch: RouteLaunch = dataclasses.field(default_factory=RouteLaunch)

    def plan(self) -> RouterPlan | None:
        try:
            desk = Desk.of(self.root)
            if not desk.table.takers:
                return RouterPlan({}, {})
            return RouterPlan.of(plan(desk))
        except OSError as err:
            _unrouted(f"routing plan failed: {err}")
            return None

    def apply(self, project: str, ids: Sequence[str]) -> bool:
        try:
            apply(Desk.of(self.root), project, ids)
        except (*APPLY_ERRORS, OSError) as err:
            _unrouted(f"routing to {project} failed: {type(err).__name__}: {err}")
            return False
        return True

    def land(self) -> None:
        """Start `route.py land` detached, so triage returns while a host route's land command runs."""
        env = {ENV_VAR: str(self.root)}
        try:
            spawn_detached(self.launch, ["land"], "route land", ROUTER_LOG, self.root, env)
        except OSError as err:
            _unrouted(f"route land did not start: {err}")


@dataclasses.dataclass(frozen=True)
class PlanOnce:
    """A router that plans once per run: routing before promotion and the decisions after it read one plan."""

    inner: Router

    @functools.cached_property
    def _plan(self) -> RouterPlan | None:
        return self.inner.plan()

    def plan(self) -> RouterPlan | None:
        return self._plan

    def apply(self, project: str, ids: Sequence[str]) -> bool:
        return self.inner.apply(project, ids)

    def land(self) -> None:
        self.inner.land()


def _unrouted(why: str) -> None:
    warn(f"{why}; promoted briefs stay in the general queue", prefix="triage")


def routes_by_project(decisions: Iterable[Decision]) -> dict[str, list[str]]:
    """The briefs to hand the router, grouped by the project each belongs to."""
    grouped: dict[str, list[str]] = {}
    for d in decisions:
        if d.outcome is Outcome.ROUTE:
            grouped.setdefault(d.projects[0], []).append(d.brief_id)
    return grouped


def routes_plan(decisions: Sequence[Decision]) -> str:
    """The routing a dry run would do: one line per decision."""
    lines = [f"{len(decisions)} promoted briefs the router has a view on"]
    return "\n".join(lines + [f"  {d.brief_id}: {d.outcome} {d.named}" for d in decisions])
