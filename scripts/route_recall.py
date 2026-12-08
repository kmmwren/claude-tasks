"""
route_recall.py: undo a route that has landed.

The brief returns to its folder in the source queue and its copy in the project queue is removed. The
brief is restored and the recall recorded before the copy is removed, so a removal the route's delivery
cannot publish leaves the brief in both places, and running the same recall again finishes it.
"""

import dataclasses
import pathlib
import re

from route_apply import commit_source
from route_config import Route
from route_deliver import delivery_for, today
from route_landing import Landing
from route_plan import PLANNED
from route_state import GENERIC, Desk, Refused, RouteNotCommitted, RouteRow
from triage_brief import InboxBrief

LOGGED = re.compile(r"\n\n\d{4}-\d{2}-\d{2}: routed from [^\n]* into project [^\n]*\.\n\Z")


def unlogged(text: str) -> str:
    """The brief without the `routed from ...` line the copy gained."""
    return LOGGED.sub("\n", text)


def untagged(text: str, milestone: str) -> str:
    """The brief without the `milestone:` line the copy gained; a block that held only it goes too."""
    found = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
    lines = found.group(1).splitlines() if found else []
    if not found or not milestone or not lines or lines[-1] != f"milestone: {milestone}":
        return text
    rest = text[found.end() :]
    return "---\n" + "\n".join(lines[:-1]) + "\n---\n" + rest if lines[:-1] else rest


@dataclasses.dataclass(frozen=True)
class Recall:
    desk: Desk
    row: RouteRow
    route: Route
    landing: Landing

    @classmethod
    def of(cls, desk: Desk, brief_id: str) -> "Recall":
        rows = [r for r in desk.ledger.rows() if r.id == brief_id and r.event != "closed"]
        if not rows:
            raise Refused(f"{brief_id} was never routed, so there is nothing to recall")
        row = rows[-1]
        route = desk.table.find(row.project)
        if route is None:
            raise Refused(
                f"{row.project} is no longer a route of this queue, so {brief_id} cannot be recalled"
            )
        landing = Landing.of(row.queue)
        if landing is None:
            raise Refused(f"cannot fetch {row.project}'s queue, so {brief_id} cannot be recalled")
        return cls(desk, row, route, landing)

    @property
    def message(self) -> str:
        return f"route: recall {self.row.id} from {self.row.project}"

    def run(self) -> RouteRow:
        held = self.landing.landed_path(pathlib.Path(self.row.to))
        if held and pathlib.PurePosixPath(held).parent.name not in PLANNED:
            both = (
                "; it is back here as well, so one copy must go by hand"
                if self.row.event == "recalled"
                else ""
            )
            raise Refused(
                f"{self.row.id} is at {held} in {self.row.project}; "
                f"only a brief still in {', '.join(PLANNED)} can be recalled{both}"
            )
        if self.row.event == "settled":
            self.restore(held)
        elif self.row.event != "recalled":
            raise Refused(
                f"{self.row.id} has not landed in {self.row.project} yet; `land` settles it first"
            )
        if held:
            self.withdraw(held)
        return self.row

    def restore(self, held: str | None) -> None:
        """Puts the brief back where it came from, drops its pointer, and records the recall and a generic decision."""
        if not held:
            raise Refused(
                f"{self.row.id} is no longer in {self.row.project}; "
                f"only a brief still in {', '.join(PLANNED)} can be recalled"
            )
        desk, row = self.desk, self.row
        target = desk.root / pathlib.PurePosixPath(row.source).parent.name / f"{row.id}.md"
        if target.exists():
            raise Refused(f"{target} already exists; {row.id} not recalled")
        marker = desk.pointer(row)
        kept = marker.read_text() if marker.exists() else None
        ended = row.ended("recalled", today())
        with desk.ledger.locked():
            target.parent.mkdir(exist_ok=True)
            target.write_text(
                untagged(unlogged(self.landing.read(held) or ""), self.route.milestone)
            )
            marker.unlink(missing_ok=True)
            desk.ledger.append([ended])
            if not commit_source(self.message, [target, marker, desk.ledger.log], desk.root):
                target.unlink()
                if kept is not None:
                    marker.write_text(kept)
                desk.ledger.retract([ended])
                raise RouteNotCommitted(
                    f"{desk.root} did not commit the recall of {row.id}; nothing changed"
                )
        restored = InboxBrief.read(target)
        desk.decisions.record([(restored, GENERIC)] if restored else [])

    def withdraw(self, held: str) -> None:
        """Removes the landed copy and publishes the removal the way the copy was published."""
        target = self.landing.top / held
        target.unlink(missing_ok=True)
        if not delivery_for(self.route).publish([target], self.message):
            raise RouteNotCommitted(
                f"{self.row.project} did not publish the removal; {self.row.id} is back here and "
                "running the recall again removes the copy"
            )


def recall(desk: Desk, brief_id: str) -> RouteRow:
    return Recall.of(desk, brief_id).run()
