"""
route_apply.py: copy briefs into a project's queue, then settle each one once its copy has landed.

The source brief stays where it is until its copy reaches the project queue's upstream; settling then
replaces it with a pointer under routed/ and records the end of the route. A brief that finishes in
its source queue before its copy lands closes its route instead, leaving no pointer. A source queue
that is in no git repository has nothing to commit, so its changes stay on disk.
"""

import dataclasses
import pathlib
import sys
from collections.abc import Iterable, Mapping, Sequence

import git_sync
from _paths import warn
from requirements_check import cited_in
from route_config import Route
from route_deliver import Copy, copy_body, delivery_for, materialise, refresh, relative_to, today
from route_landing import Landing
from route_plan import routable, unroutable
from route_state import (
    POINTERS,
    Desk,
    LedgerBusy,
    Refused,
    RouteNotCommitted,
    RouteRow,
)
from triage_brief import InboxBrief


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


@dataclasses.dataclass
class Copies:
    """What copying one batch did: each brief now in the queue, the paths this run wrote, and each that could not."""

    done: list[InboxBrief] = dataclasses.field(default_factory=list)
    written: list[pathlib.Path] = dataclasses.field(default_factory=list)
    failed: dict[str, str] = dataclasses.field(default_factory=dict)


def copy_each(desk: Desk, route: Route, chosen: Sequence[InboxBrief]) -> Copies:
    """Copies each brief on its own and records its route at once, so one conflict strands no other copy."""
    result = Copies()
    for brief in chosen:
        copy = Copy.of(brief, route, today())
        try:
            copy.write()
            result.written.append(copy.target)
        except FileExistsError as err:
            if not copy.stands():
                result.failed[brief.id] = str(err)
                continue
        row = RouteRow(
            brief.id,
            f"{brief.status}/{brief.path.name}",
            route.project,
            str(copy.target),
            copy.today,
            digest=brief.digest,
        )
        with desk.ledger.locked():
            desk.ledger.append([row])
        result.done.append(brief)
    return result


def refuse_unroutable(desk: Desk, ids: Sequence[str]) -> None:
    """Raises before anything is copied when a requested id would be dropped, so a mistyped batch never exits 0 having moved nothing."""
    skipped = unroutable(desk, ids)
    if skipped:
        named = "; ".join(f"{i!r} ({why})" for i, why in skipped.items())
        raise Refused(f"will not route {len(skipped)} of {len(set(ids))} requested id(s): {named}")


def apply(desk: Desk, project: str, ids: Sequence[str], commit: bool = True) -> list[pathlib.Path]:
    """Copy briefs into a project's queue; the source goes only when settle sees the copy landed."""
    route = desk.table.find(project)
    if route is None:
        raise Refused(f"no route for project {project!r} in {desk.root / 'tasks.toml'}")
    if not route.takes_briefs:
        raise Refused(route.refusal())
    refuse_unroutable(desk, ids)
    wanted = set(ids)
    chosen = [c for c in routable(desk) if c.id in wanted]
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


def pointer_text(row: RouteRow, landing: Landing, requirements: Sequence[str]) -> str:
    """The stub left in routed/; it carries the brief's `requirements:` ids so a register still counts them."""
    carried = f"requirements: [{', '.join(requirements)}]\n" if requirements else ""
    return (
        f"---\nid: {row.id}\nrouted-to: {row.project}\nrouted-on: {row.date}\n{carried}---\n\n"
        f"Moved from {row.source} into project {row.project}.\n\n"
        f"{landing.url(row)}\n"
    )


def milestone_of(desk: Desk, row: RouteRow) -> str:
    """The milestone the row's route tags its copies with; a route the queue no longer declares tags none."""
    route = desk.table.find(row.project)
    return route.milestone if route else ""


def holds_source(desk: Desk, landing: Landing, row: RouteRow) -> bool:
    """True when the upstream holds the copy as the source reads now; a row with no digest, or no source left, holds on provenance."""
    source = InboxBrief.read(row.current(desk.root))
    if source is None or not row.digest:
        return landing.holds(row)
    return landing.holds_content(row, copy_body(source.text, milestone_of(desk, row)))


def landed(desk: Desk) -> list[tuple[RouteRow, Landing]]:
    """The pending routes whose copy, as of the source they settle on, the project queue's upstream holds."""
    landings: dict[pathlib.Path, Landing | None] = {}
    found = []
    for row in desk.ledger.pending():
        if row.queue not in landings:
            landings[row.queue] = Landing.of(row.queue)
        landing = landings[row.queue]
        if landing and holds_source(desk, landing, row) and not row.stale(desk.root):
            found.append((row, landing))
    return found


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


def by_project(rows: Iterable[RouteRow]) -> dict[str, list[RouteRow]]:
    grouped: dict[str, list[RouteRow]] = {}
    for row in rows:
        grouped.setdefault(row.project, []).append(row)
    return grouped


def _recopy_edited(desk: Desk) -> None:
    """Re-copies each pending route's source edited since its copy, which a source that settled would lose."""
    for project, rows in by_project(desk.ledger.pending()).items():
        route = desk.table.find(project)
        if route:
            desk.ledger.append(refresh(route, rows, desk.root))


def settle(desk: Desk, commit: bool = True) -> list[RouteRow]:
    """Replace each landed brief with a pointer to where it now lives, in one named commit.

    A source edited since it was copied is kept and re-copied; the next land delivers the edit.
    """
    with desk.ledger.locked():
        _close_finished(desk, commit)
        _recopy_edited(desk)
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
        desk.pointer(row).write_text(pointer_text(row, landing, cited_in(kept.get(row.id, ""))))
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


def _record_published(desk: Desk, route: Route) -> None:
    """Records, for each copy on disk the project queue's upstream now holds, that the published digest is its own."""
    waiting = [r for r in desk.ledger.pending() if r.project == route.project and r.unpublished]
    landing = Landing.of(route.queue) if waiting else None
    held = [r.published(today()) for r in waiting]
    held = [r for r in held if landing and holds_source(desk, landing, r)]
    if held:
        with desk.ledger.locked():
            desk.ledger.append(held)


def _publish(desk: Desk, project: str, rows: Sequence[RouteRow]) -> bool:
    """True when the project's copied briefs were made and published."""
    route = desk.table.find(project)
    if route is None:
        return False
    recopied = refresh(route, rows, desk.root)
    if recopied:
        with desk.ledger.locked():
            desk.ledger.append(recopied)
    paths = materialise(route, rows, desk.root)
    if not paths:
        return False
    published = delivery_for(route).publish(paths, f"route: landing {len(paths)} brief(s)")
    if published:
        _record_published(desk, route)
    return published


def land_routes(desk: Desk) -> list[str]:
    """Publishes every project's copied-but-unlanded briefs, then settles whatever reached its upstream."""
    held = {r.id for r, _ in landed(desk)}
    waiting = by_project(r for r in desk.ledger.pending() if r.id not in held)
    published = []
    for project, rows in waiting.items():
        try:
            if _publish(desk, project, rows):
                published.append(project)
        except (OSError, LedgerBusy) as err:
            warn(f"{project} could not be landed: {type(err).__name__}: {err}", "route")
    settle_quietly(desk)
    return published
