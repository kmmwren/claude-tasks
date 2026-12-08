"""
route_apply.py: copy briefs into a project's queue, then settle each one once its copy has landed.

The source brief stays where it is until its copy reaches the project queue's upstream; settling then
replaces it with a pointer under routed/ and records the end of the route. A brief that finishes in
its source queue before its copy lands closes its route instead, leaving no pointer. A source queue
that is in no git repository has nothing to commit, so its changes stay on disk.
"""

import dataclasses
import datetime
import pathlib
import sys
from collections.abc import Mapping, Sequence

import git_sync
from _paths import warn
from deps import fm
from route_config import Route
from route_deliver import Copy, delivery_for, materialise, relative_to
from route_landing import Landing
from route_plan import routable
from route_score import Candidate
from route_state import (
    POINTERS,
    Desk,
    LedgerBusy,
    Refused,
    RouteNotCommitted,
    RouteRow,
)


class ApplyConflict(FileExistsError):
    """Some briefs of a batch could not be copied; the rest were, and are recorded."""

    def __init__(self, failed: Mapping[str, str]) -> None:
        super().__init__("; ".join(failed.values()))
        self.failed = dict(failed)


APPLY_ERRORS = (Refused, FileExistsError, RouteNotCommitted, LedgerBusy)


def commit_source(message: str, paths: Sequence[pathlib.Path], root: pathlib.Path) -> bool:
    """Commit and push `paths` in the source queue; True when it is in no repository and has nothing to commit."""
    if not git_sync.owns_repo(root) and git_sync.host_repo_name(root) is None:
        return True
    return git_sync.sync_commit_and_push(message, root, paths=relative_to(root, paths))


def today() -> str:
    return datetime.date.today().isoformat()


@dataclasses.dataclass
class Copies:
    """What copying one batch did: each brief now in the queue, the paths this run wrote, and each that could not."""

    done: list[Candidate] = dataclasses.field(default_factory=list)
    written: list[pathlib.Path] = dataclasses.field(default_factory=list)
    failed: dict[str, str] = dataclasses.field(default_factory=dict)


def copy_each(desk: Desk, route: Route, chosen: Sequence[Candidate]) -> Copies:
    """Copies each brief on its own and records its route at once, so one conflict strands no other copy."""
    result = Copies()
    for candidate in chosen:
        copy = Copy.of(candidate, route, today())
        try:
            copy.write()
            result.written.append(copy.target)
        except FileExistsError as err:
            if not copy.stands():
                result.failed[candidate.id] = str(err)
                continue
        row = RouteRow(
            candidate.id,
            f"{candidate.status}/{candidate.path.name}",
            route.project,
            str(copy.target),
            copy.today,
        )
        with desk.ledger.locked():
            desk.ledger.append([row])
        result.done.append(candidate)
    return result


def apply(desk: Desk, project: str, ids: Sequence[str], commit: bool = True) -> list[pathlib.Path]:
    """Copy briefs into a project's queue; the source goes only when settle sees the copy landed."""
    route = desk.table.find(project)
    if route is None:
        raise Refused(f"no route for project {project!r} in {desk.root / 'tasks.toml'}")
    if not route.takes_briefs:
        raise Refused(route.refusal())
    chosen = [c for c in routable(desk) if c.id in set(ids)]
    copies = copy_each(desk, route, chosen)
    if commit and copies.done:
        names = ", ".join(c.id for c in copies.done)
        if not delivery_for(route).at_apply(copies.written, f"route: copying {names}"):
            print(
                f"route: {project} did not publish {names}; the next land retries", file=sys.stderr
            )
        message = f"route({project}): copying {names}; sources stay until the copy lands"
        if not commit_source(message, [desk.ledger.log], desk.root):
            raise RouteNotCommitted(f"{desk.root} did not commit the copy record for {names}")
        settle_quietly(desk)
    if copies.failed:
        raise ApplyConflict(copies.failed)
    return copies.written


def apply_each(desk: Desk, moves: Mapping[str, Sequence[str]]) -> dict[str, str]:
    """Applies each project's briefs and returns every brief that did not move with its error; one never stops the rest."""
    failed: dict[str, str] = {}
    for project, ids in moves.items():
        try:
            apply(desk, project, ids)
        except ApplyConflict as err:
            failed |= {i: f"{project}: FileExistsError: {why}" for i, why in err.failed.items()}
        except (*APPLY_ERRORS, OSError) as err:
            failed |= {i: f"{project}: {type(err).__name__}: {err}" for i in ids}
    for brief_id, why in failed.items():
        print(f"route: could not apply {brief_id}: {why}", file=sys.stderr)
    return failed


def pointer_text(row: RouteRow, landing: Landing, front: Mapping[str, str]) -> str:
    """The stub left in routed/; it carries the brief's `requirements:` ids so a register still counts them."""
    requirements = front.get("requirements", "")
    carried = f"requirements: {requirements}\n" if requirements.strip("[] ") else ""
    return (
        f"---\nid: {row.id}\nrouted-to: {row.project}\nrouted-on: {row.date}\n{carried}---\n\n"
        f"Moved from {row.source} into project {row.project}.\n\n"
        f"{landing.url(pathlib.Path(row.to))}\n"
    )


def landed(desk: Desk) -> list[tuple[RouteRow, Landing]]:
    """The pending routes whose copy the project queue's upstream now holds."""
    landings: dict[pathlib.Path, Landing | None] = {}
    found = []
    for row in desk.ledger.pending():
        if row.queue not in landings:
            landings[row.queue] = Landing.of(row.queue)
        landing = landings[row.queue]
        if landing and landing.holds(pathlib.Path(row.to)):
            found.append((row, landing))
    return found


def close_finished(desk: Desk, commit: bool = True) -> list[RouteRow]:
    with desk.ledger.locked():
        return _close_finished(desk, commit)


def _close_finished(desk: Desk, commit: bool) -> list[RouteRow]:
    """Records a `closed` row for each pending route whose source is now in done/, so it stops waiting."""
    found = [r for r in desk.ledger.pending() if r.finished(desk.root)]
    if not found:
        return []
    rows = [r.ended("closed", today()) for r in found]
    desk.ledger.append(rows)
    names = ", ".join(f"{r.id} to {r.project}" for r in found)
    message = f"route: {len(found)} route(s) closed, their briefs finished here ({names})"
    if commit and not commit_source(message, [desk.ledger.log], desk.root):
        desk.ledger.retract(rows)
        raise RouteNotCommitted(f"{desk.root} did not commit the closing of {names}")
    return found


def settle(desk: Desk, commit: bool = True) -> list[RouteRow]:
    """Replace each landed brief with a pointer to where it now lives, in one named commit."""
    with desk.ledger.locked():
        _close_finished(desk, commit)
        return _settle(desk, commit)


def _settle(desk: Desk, commit: bool) -> list[RouteRow]:
    ready = landed(desk)
    if not ready:
        return []
    # Resolved before the unlink, which would send `current` back to the recorded path.
    sources = {r.id: r.current(desk.root) for r, _ in ready}
    kept = {r.id: sources[r.id].read_text() for r, _ in ready if sources[r.id].exists()}
    for row, landing in ready:
        desk.pointer(row).parent.mkdir(exist_ok=True)
        desk.pointer(row).write_text(pointer_text(row, landing, fm(kept.get(row.id, ""))))
        sources[row.id].unlink(missing_ok=True)
    rows = [r.ended("settled", today()) for r, _ in ready]
    desk.ledger.append(rows)
    names = ", ".join(f"{r.id} to {r.project}" for r, _ in ready)
    message = (
        f"route: {len(ready)} brief(s) landed in their project ({names}); pointers in {POINTERS}/"
    )
    paths = [p for r, _ in ready for p in (sources[r.id], desk.pointer(r))] + [desk.ledger.log]
    if commit and not commit_source(message, paths, desk.root):
        for row, _ in ready:
            desk.pointer(row).unlink(missing_ok=True)
            if row.id in kept:
                sources[row.id].write_text(kept[row.id])
        desk.ledger.retract(rows)
        raise RouteNotCommitted(
            f"{desk.root} did not commit the settle of {names}; sources restored"
        )
    return [r for r, _ in ready]


def settle_quietly(desk: Desk) -> list[RouteRow]:
    """Settling is retried by every run, so a source queue that will not commit it never stops the run in progress."""
    try:
        return settle(desk)
    except (RouteNotCommitted, LedgerBusy) as err:
        print(f"route: {err}; the next run settles it", file=sys.stderr)
        return []


def _publish(desk: Desk, project: str, rows: Sequence[RouteRow]) -> bool:
    """True when the project's copied briefs were made and published."""
    route = desk.table.find(project)
    paths = materialise(route, rows, desk.root) if route else []
    if not route or not paths:
        return False
    return delivery_for(route).publish(paths, f"route: landing {len(paths)} brief(s)")


def land_routes(desk: Desk) -> list[str]:
    """Publishes every project's copied-but-unlanded briefs, then settles whatever reached its upstream."""
    held = {r.id for r, _ in landed(desk)}
    waiting: dict[str, list[RouteRow]] = {}
    for row in desk.ledger.pending():
        if row.id not in held:
            waiting.setdefault(row.project, []).append(row)
    published = []
    for project, rows in waiting.items():
        try:
            if _publish(desk, project, rows):
                published.append(project)
        except OSError as err:
            warn(f"{project} could not be landed: {type(err).__name__}: {err}", "route")
    settle_quietly(desk)
    return published
