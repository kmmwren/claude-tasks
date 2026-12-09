"""
route_deliver.py: put a routed brief's copy into its project's queue and get it published.

A `direct` route commits and pushes the copy as soon as it is written. A `host` route leaves the copy
on disk and publishes it from `land`, running the route's `refresh` and `gate` commands first and its
`land` command after (host_land when it names none), because a host repo may need generated files
rebuilt or checks passed before anything reaches its branch. The commands run in the route's
`land_dir`; a gate that names an uncommitted copy has it removed when the gate then passes without
it, so the rest still land.
"""

import abc
import dataclasses
import datetime
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence

import git_sync
import host_land
from _paths import TASK_DIRS, warn
from _queue_scope import toplevel
from route_config import PREFIX, Mode, Route
from route_state import Refused, RouteRow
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


def source_digest(text: str, milestone: str, path: pathlib.Path) -> str:
    """The digest of the source a copy's `text` was made from, with what the copy gained taken off."""
    return InboxBrief(path, untagged(unlogged(text), milestone)).digest


def copy_body(text: str, milestone: str) -> str:
    """What a copy of the source `text` reads as, before the line it gains."""
    return tagged(text, milestone).rstrip("\n") + "\n"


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
        return copy_body(self.brief.text, self.route.milestone)

    def _logged(self, today: str) -> str:
        return log_line(self.brief, self.route.project, today)

    def holder(self) -> pathlib.Path | None:
        """A file named like the brief in any status folder of the route's queue, which would shadow the copy."""
        names = (self.route.queue / folder / self.brief.path.name for folder in TASK_DIRS)
        return next((p for p in names if p.exists()), None)

    def write(self) -> None:
        """FileExistsError when the queue already holds the id, so a copy never shadows the project's own work."""
        held = self.holder()
        if held:
            raise FileExistsError(f"{held} already exists; {self.brief.id} not moved")
        self.target.parent.mkdir(parents=True, exist_ok=True)
        self.target.write_text(self.body + self._logged(self.today))

    def rewrite(self, row: RouteRow) -> bool:
        """Puts the brief's current text over the copy `row` made; True when that changed it, Refused when the file is not that copy."""
        if not self.target.is_file() or not row.routed_copy(self.target.read_text()):
            raise Refused(
                f"{self.target} is not the copy routed from {row.source}; {row.id} not updated"
            )
        if self.target.read_text().startswith(self.body):
            return False
        if self.edited_since(row):
            raise Refused(
                f"{self.target} was edited in {row.project} since it was copied; {row.id} not updated"
            )
        self.target.write_text(self.body + self._logged(self.today))
        return True

    def edited_since(self, row: RouteRow) -> bool:
        """True when the copy no longer reads as the source the router last wrote into it; a row with no digest never does."""
        now = source_digest(self.target.read_text(), self.route.milestone, self.target)
        return bool(row.digest) and now != row.copy_digest

    def stands(self) -> bool:
        """True when the target is the copy an earlier run made of this brief, whatever day it made it."""
        if not self.target.is_file():
            return False
        logged = re.escape(self._logged("@@")).replace("@@", r"\d{4}-\d{2}-\d{2}")
        text = self.target.read_text()
        return (
            text.startswith(self.body) and re.fullmatch(logged, text[len(self.body) :]) is not None
        )


@dataclasses.dataclass(frozen=True)
class StepResult:
    """One command a route runs, with everything it printed."""

    ok: bool
    output: str

    @classmethod
    def of(cls, argv: Sequence[str], cwd: pathlib.Path) -> "StepResult":
        try:
            done = subprocess.run(
                argv, cwd=cwd, capture_output=True, text=True, timeout=STEP_TIMEOUT_S
            )
        except (OSError, subprocess.TimeoutExpired) as err:
            return cls(False, f"{type(err).__name__}: {err}")
        return cls(done.returncode == 0, f"{done.stdout}\n{done.stderr}".strip())

    @property
    def tail(self) -> str:
        return "\n".join(self.output.splitlines()[-5:])

    def naming(self, copy: pathlib.Path) -> str | None:
        """The output line that names `copy` by its filename, a path to it included, if any."""
        pattern = re.compile(rf"(?<![\w.-]){re.escape(copy.name)}(?![\w-])")
        return next(
            (line.strip() for line in self.output.splitlines() if pattern.search(line)), None
        )


def untracked(queue: pathlib.Path, paths: Sequence[pathlib.Path]) -> list[pathlib.Path]:
    """The paths git has never seen, which are all of them when `queue` is in no repository: only these may be culled.

    A git failure inside a repository leaves nothing cullable, since a copy may be tracked.
    """
    try:
        if toplevel(queue) is None:
            return list(paths)
        done = subprocess.run(
            ["git", "-C", str(queue), "ls-files", "--others", "--exclude-standard"],
            capture_output=True,
            text=True,
            timeout=STEP_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if done.returncode != 0:
        return []
    listed = set(done.stdout.splitlines())
    return [p for p in paths if os.path.relpath(p, queue) in listed]


class SetAside:
    """Copies moved out of the queue while the gate reruns; they come back unless the gate then passes."""

    def __init__(self) -> None:
        self._dir = pathlib.Path(tempfile.mkdtemp(prefix="route-aside-"))
        self._held: dict[pathlib.Path, pathlib.Path] = {}
        self.lines: dict[pathlib.Path, str] = {}

    def take(self, named: Mapping[pathlib.Path, str]) -> None:
        for copy, line in named.items():
            held = self._dir / str(len(self._held))
            shutil.move(copy, held)
            self._held[copy] = held
            self.lines[copy] = line

    def restore(self) -> None:
        for copy, held in self._held.items():
            if held.exists():
                shutil.move(held, copy)
        self._held.clear()

    def discard(self) -> None:
        shutil.rmtree(self._dir, ignore_errors=True)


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
        kept = self._gated(paths)
        if kept is None or (paths and not kept):
            return False
        if route.land:
            return self._passes("land", route.land)
        return host_land.land_host_queue(route.queue, message)

    def _gated(self, paths: Sequence[pathlib.Path]) -> list[pathlib.Path] | None:
        """The copies left once refresh and gate have passed, None when a step failed.

        A copy the gate's output names, and git has never seen, is set aside and refresh and gate
        rerun without it. It is removed (its source stays, so a later land re-makes it) only if that
        rerun passes; otherwise it is restored and the gate's own failure is reported.
        """
        route, live = self.route, list(paths)
        cullable = untracked(route.queue, live) if route.gate else []
        aside = SetAside()
        try:
            return self._rerun_without(live, cullable, aside)
        finally:
            aside.discard()

    def _rerun_without(
        self, live: list[pathlib.Path], cullable: Sequence[pathlib.Path], aside: SetAside
    ) -> list[pathlib.Path] | None:
        route = self.route
        while True:
            if route.refresh and not self._passes("refresh", route.refresh):
                aside.restore()
                return None
            if not route.gate:
                return live
            run = StepResult.of(route.gate, route.step_dir)
            if run.ok:
                self._announce_culled(aside, live)
                return live
            named = {p: line for p in cullable if p in live and (line := run.naming(p))}
            if not named or not self._set_aside(named, aside):
                aside.restore()
                self._report("gate", run)
                return None
            live = [p for p in live if p not in named]

    @staticmethod
    def _set_aside(named: Mapping[pathlib.Path, str], aside: SetAside) -> bool:
        try:
            aside.take(named)
        except OSError:
            return False
        return True

    def _announce_culled(self, aside: SetAside, live: Sequence[pathlib.Path]) -> None:
        rest = " and the rest land" if live else ""
        for copy, line in aside.lines.items():
            print(
                f"route: {self.route.project} gate rejected {copy.stem}; it stays in its source "
                f"queue{rest}: {line}",
                file=sys.stderr,
            )

    def _passes(self, name: str, argv: Sequence[str]) -> bool:
        run = StepResult.of(argv, self.route.step_dir)
        if not run.ok:
            self._report(name, run)
        return run.ok

    def _report(self, name: str, run: StepResult) -> None:
        print(f"route: {self.route.project} {name} failed: {run.tail}", file=sys.stderr)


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
            try:
                Copy(as_routed(row, source, root), route, stamp, target).write()
            except FileExistsError as err:
                warn(f"{row.id} not re-copied: {err}", PREFIX)
        if target.exists():
            found.append(target)
    return found


def as_routed(row: RouteRow, source: InboxBrief, root: pathlib.Path) -> InboxBrief:
    """The source's current text at the path the row recorded, so its copy names the folder the route began in."""
    return dataclasses.replace(source, path=root / row.source)


def refresh(route: Route, rows: Sequence[RouteRow], root: pathlib.Path) -> list[RouteRow]:
    """Re-copies each source edited since it was copied over its copy; returns the rows whose copy now holds a new text.

    A copy that is gone or is no longer the routed copy is warned about and left out, so its source stays.
    """
    stamp = today()
    fresh = []
    for row in rows:
        source = InboxBrief.read(row.current(root))
        if source is None or not row.edited(source):
            continue
        try:
            changed = Copy(
                as_routed(row, source, root), route, stamp, pathlib.Path(row.to)
            ).rewrite(row)
        except Refused as err:
            warn(f"{row.id} not re-copied: {err}", PREFIX)
            continue
        if changed:
            warn(f"{row.id} was edited after it was copied; re-copied into {row.project}", PREFIX)
        if row.copy_digest != source.digest:
            fresh.append(row.recopied(source, stamp))
    return fresh
