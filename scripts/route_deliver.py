"""
route_deliver.py: put a routed brief's copy into its project's queue and get it published.

A `direct` route commits and pushes the copy as soon as it is written. A `host` route leaves the copy
on disk and publishes it from `land`, running the route's `refresh` and `gate` commands first and its
`land` command after (host_land when it names none), because a host repo may need generated files
rebuilt or checks passed before anything reaches its branch.
"""

import abc
import dataclasses
import datetime
import os
import pathlib
import re
import subprocess
import sys
from collections.abc import Sequence

import git_sync
import host_land
from route_config import Mode, Route
from route_state import RouteRow
from triage_brief import InboxBrief


def today() -> str:
    return datetime.date.today().isoformat()


STEP_TIMEOUT_S = 600  # ten minutes: a gate command may run a project's test suite before it lands


def relative_to(root: pathlib.Path, paths: Sequence[pathlib.Path]) -> list[str]:
    """The paths as git_sync names them, relative to the queue; its scope checks match a deleted file only that way."""
    return [os.path.relpath(p, root) for p in paths]


def log_line(brief: InboxBrief, project: str, today: str) -> str:
    return f"\n{today}: routed from {brief.status}/{brief.path.name} into project {project}.\n"


def tagged(text: str, milestone: str) -> str:
    """The brief with `milestone: <id>` in its frontmatter unless it already names one.

    An empty or commented field counts as unnamed; text without frontmatter gains a block holding only
    the milestone.
    """
    if not milestone:
        return text
    found = re.match(r"^---\n(.*?)\n---", text, re.DOTALL)
    if not found:
        return f"---\nmilestone: {milestone}\n---\n{text}"
    lines = found.group(1).splitlines()

    def unnamed(line: str) -> bool:
        return re.fullmatch(r"milestone:\s*(#.*)?", line) is not None

    if any(line.startswith("milestone:") and not unnamed(line) for line in lines):
        return text
    kept = [line for line in lines if not unnamed(line)]
    return "---\n" + "\n".join([*kept, f"milestone: {milestone}"]) + text[found.end(1) :]


@dataclasses.dataclass(frozen=True)
class Copy:
    """The copy of one brief at one path of a route's queue."""

    brief: InboxBrief
    route: Route
    today: str
    target: pathlib.Path

    @classmethod
    def of(cls, brief: InboxBrief, route: Route, today: str) -> "Copy":
        """The copy in the folder the brief sits in, under the route's queue."""
        target = route.queue / brief.status / brief.path.name
        return cls(brief, route, today, target)

    @property
    def body(self) -> str:
        return tagged(self.brief.text, self.route.milestone).rstrip("\n") + "\n"

    def _logged(self, today: str) -> str:
        return log_line(self.brief, self.route.project, today)

    def write(self) -> None:
        """FileExistsError when the target is there, so a copy never overwrites the project's own work."""
        if self.target.exists():
            raise FileExistsError(f"{self.target} already exists; {self.brief.id} not moved")
        self.target.parent.mkdir(parents=True, exist_ok=True)
        self.target.write_text(self.body + self._logged(self.today))

    def stands(self) -> bool:
        """True when the target is the copy an earlier run made of this brief, whatever day it made it."""
        logged = re.escape(self._logged("@@")).replace("@@", r"\d{4}-\d{2}-\d{2}")
        text = self.target.read_text()
        return (
            text.startswith(self.body) and re.fullmatch(logged, text[len(self.body) :]) is not None
        )


@dataclasses.dataclass(frozen=True)
class StepResult:
    """One command a route runs in its queue."""

    ok: bool
    tail: str

    @classmethod
    def of(cls, argv: Sequence[str], cwd: pathlib.Path) -> "StepResult":
        try:
            done = subprocess.run(
                argv, cwd=cwd, capture_output=True, text=True, timeout=STEP_TIMEOUT_S
            )
        except (OSError, subprocess.TimeoutExpired) as err:
            return cls(False, f"{type(err).__name__}: {err}")
        tail = (done.stdout + done.stderr).strip().splitlines()[-5:]
        return cls(done.returncode == 0, "\n".join(tail))


class Delivery(abc.ABC):
    """How one route's copies reach its queue's published branch."""

    def __init__(self, route: Route) -> None:
        self.route = route

    @abc.abstractmethod
    def at_apply(self, written: Sequence[pathlib.Path], message: str) -> bool:
        """Delivery done as the copies are written; True also when it is left to `publish`."""

    @abc.abstractmethod
    def publish(self, paths: Sequence[pathlib.Path], message: str) -> bool:
        """True when the copies reached the queue's published branch."""


class Direct(Delivery):
    def at_apply(self, written: Sequence[pathlib.Path], message: str) -> bool:
        return self.publish(written, message)

    def publish(self, paths: Sequence[pathlib.Path], message: str) -> bool:
        return git_sync.sync_commit_and_push(
            message, self.route.queue, paths=relative_to(self.route.queue, paths)
        )


class Host(Delivery):
    def at_apply(self, written: Sequence[pathlib.Path], message: str) -> bool:
        return True

    def publish(self, paths: Sequence[pathlib.Path], message: str) -> bool:
        """Refresh, gate, then land; a step that fails stops the rest and is reported."""
        route = self.route
        for name, argv in (("refresh", route.refresh), ("gate", route.gate)):
            if argv and not self._passes(name, argv):
                return False
        if route.land:
            return self._passes("land", route.land)
        return host_land.land_host_queue(route.queue, message)

    def _passes(self, name: str, argv: Sequence[str]) -> bool:
        run = StepResult.of(argv, self.route.queue)
        if not run.ok:
            print(f"route: {self.route.project} {name} failed: {run.tail}", file=sys.stderr)
        return run.ok


def delivery_for(route: Route) -> Delivery:
    return Host(route) if route.mode is Mode.HOST else Direct(route)


def materialise(route: Route, rows: Sequence[RouteRow], root: pathlib.Path) -> list[pathlib.Path]:
    """The copy of each unlanded row, re-made from its source when absent, so fixing a brief in its source is enough.

    The copy goes where the row recorded it, since that is the path landing is judged by; a row whose
    source and copy are both gone is skipped.
    """
    stamp = today()
    found = []
    for row in rows:
        target = pathlib.Path(row.to)
        source = InboxBrief.read(row.current(root))
        if not target.exists() and source is not None:
            Copy(source, route, stamp, target).write()
        if target.exists():
            found.append(target)
    return found
