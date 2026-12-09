"""
route_home.py: which project queue a session's work files into, so it never passes through this queue.

A session is scored like a brief, its name as the title, so routing and the handoff agree on
ownership. A session that owns a session route files there whatever the score says.
"""

import dataclasses
import pathlib
import subprocess
from typing import Any

from milestones import MilestonesError, milestone_specs
from route_config import Route, Standing
from route_score import Verdict, verdict_of
from route_state import Desk
from triage_brief import InboxBrief


def session_brief(name: str, text: str) -> InboxBrief:
    return InboxBrief(pathlib.Path("session.md"), f"---\ntitle: {name}\n---\n{name}\n{text}")


def repo_top(queue: pathlib.Path) -> pathlib.Path | None:
    """The top of the git repository holding `queue`, None when it is in none."""
    done = subprocess.run(
        ["git", "-C", str(queue), "rev-parse", "--show-toplevel"], capture_output=True, text=True
    )
    return pathlib.Path(done.stdout.strip()) if done.returncode == 0 else None


def milestone_ids(queue: pathlib.Path) -> list[str]:
    """The ids the queue's milestones file lists; none when it uses none or the file is unreadable."""
    try:
        return [m.id for m in milestone_specs(queue) or []]
    except MilestonesError:
        return []


@dataclasses.dataclass(frozen=True)
class Home:
    verdict: Verdict
    route: Route | None
    queue: pathlib.Path | None

    def to_json(self) -> dict[str, Any]:
        route, queue = self.route, self.queue
        top = repo_top(route.queue) if route else None
        return {
            "project": route.project if route else "",
            "queue": str(queue or ""),
            "sync_repo": str(top or ""),
            "queue_mode": route.mode.value if route else "",
            "milestones": milestone_ids(queue) if queue else [],
            "scores": {
                s.slug: {"points": s.points, "terms": list(s.terms)} for s in self.verdict.scored
            },
        }


def destination(route: Route, dest_root: pathlib.Path | None) -> pathlib.Path:
    """The route's queue, or its place in `dest_root`, a worktree of the repository holding it."""
    top = repo_top(route.queue)
    if dest_root is None or top is None:
        return route.queue
    return dest_root / route.queue.resolve().relative_to(top.resolve())


def owner_of(desk: Desk, session: str) -> Route | None:
    return next((r for r in desk.table.owned_by(session) if r.status is Standing.ACTIVE), None)


def resolve(
    desk: Desk, name: str, text: str, session: str, dest_root: pathlib.Path | None = None
) -> Home:
    """Where the session's project-specific work is filed: its own session route, else the best-scoring route."""
    handoffs = desk.table.handoffs
    verdict = verdict_of(session_brief(name, text), handoffs, desk.table.routing.shared_terms)
    scored = next((r for r in handoffs if r.project == verdict.move_to), None)
    route = owner_of(desk, session) or scored
    return Home(verdict, route, destination(route, dest_root) if route else None)
