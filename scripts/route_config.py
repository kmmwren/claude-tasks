"""
route_config.py: the routes a queue's tasks.toml declares, as typed objects.

  [routing]
  shared_terms = ["router", "hook"]   # a brief strong on these and on no route stays put
  judge = "my-judge --flag"           # optional command that decides the ambiguous briefs
  unrouted_titles = ["^PR [\\w.-]+#\\d+: "]  # regexes: a brief whose title matches one is never routed

  [[route]]
  project = "checkout"
  queue = "~/code/shop/.tasks"        # the queue that takes the briefs
  names = ["Checkout rewrite"]
  terms = ["cart-api", "PAY-1042"]    # absent: the target queue's own `[routing] terms`
  mode = "direct"                     # "direct" writes into the queue and pushes; "host" lands it
  status = "active"                   # "parked" takes nothing
  hold = ""                           # a reason: takes nothing, and the plan shows why
  milestone = ""                      # tag each copy with this milestone; dropped, with a warning, when
                                      # the target queue declares milestones and does not list it
  land = ""                           # host mode: a command that lands the copies
  gate = ""                           # host mode: a command that must pass before landing; a copy its
                                      # output names is removed (its source stays) and the rest land
  refresh = ""                        # host mode: a command that regenerates derived files
  land_dir = ""                       # host mode: where those commands run, relative to the queue ("~" expands)
  lifecycle = "standing"              # "session": fed only by the session below; "folded": handed back
  session = ""                        # the CLAUDE_CODE_SESSION_ID that owns a session route

A malformed route warns and is skipped; a missing section means no routes.
"""

import dataclasses
import enum
import os
import pathlib
import re
import shlex
from collections.abc import Iterable, Mapping
from typing import Any

from _paths import is_queue, warn
from config import load_config, load_config_or_defaults
from milestones import MilestonesError, milestone_titles

PREFIX = "route"


class Mode(enum.StrEnum):
    DIRECT = "direct"
    HOST = "host"


class Standing(enum.StrEnum):
    ACTIVE = "active"
    PARKED = "parked"


class Lifecycle(enum.StrEnum):
    """Who feeds a route's queue: this queue's briefs, one session's work, or nobody once folded."""

    STANDING = "standing"
    SESSION = "session"
    FOLDED = "folded"


def unique_terms(every: Iterable[str]) -> tuple[str, ...]:
    """Matching ignores case, so "api" and "API" are one term and score once."""
    seen: dict[str, str] = {}
    for term in every:
        seen.setdefault(term.lower(), term)
    return tuple(seen.values())


def _text(row: Mapping[str, Any], key: str, default: str = "") -> str:
    value = row.get(key, default)
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string")
    return value.strip()


def _words(row: Mapping[str, Any], key: str) -> tuple[str, ...] | None:
    value = row.get(key)
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ValueError(f"{key} must be a list of non-empty strings")
    return tuple(v.strip() for v in value)


def _argv(row: Mapping[str, Any], key: str) -> tuple[str, ...]:
    """A command split for running with no shell, so a leading `~` is expanded here or the program is not found."""
    return tuple(os.path.expanduser(word) for word in shlex.split(_text(row, key)))


def listed_milestone(milestone: str, queue: pathlib.Path, project: str) -> str:
    """`milestone`, or "" with a warning when the queue declares milestones and does not list it.

    An unknown tag fails the target queue's own milestone check, so an untagged copy is the lesser
    failure; a queue with no milestones file, or one that cannot be read, is taken at its word.
    """
    if not milestone:
        return ""
    try:
        titles = milestone_titles(queue)
    except (MilestonesError, OSError, ValueError):
        return milestone
    if titles and milestone not in titles:
        warn(
            f"{project} milestone {milestone!r} is not in the milestones file of {queue}; "
            "routed briefs are left without a milestone",
            PREFIX,
        )
        return ""
    return milestone


def own_terms(queue: pathlib.Path) -> tuple[str, ...]:
    """The `[routing] terms` a target queue declares about itself; none when it declares none."""
    try:
        section = load_config(queue).get("routing")
    except (OSError, ValueError):
        return ()
    terms = section.get("terms") if isinstance(section, dict) else None
    return tuple(t for t in terms if isinstance(t, str)) if isinstance(terms, list) else ()


@dataclasses.dataclass(frozen=True)
class Route:
    """One project a brief can be routed into, and what names it."""

    project: str
    queue: pathlib.Path
    names: tuple[str, ...] = ()
    terms: tuple[str, ...] = ()
    mode: Mode = Mode.DIRECT
    status: Standing = Standing.ACTIVE
    hold: str = ""
    milestone: str = ""
    land: tuple[str, ...] = ()
    gate: tuple[str, ...] = ()
    refresh: tuple[str, ...] = ()
    lifecycle: Lifecycle = Lifecycle.STANDING
    session: str = ""
    land_dir: str = ""

    @classmethod
    def parse(cls, row: Mapping[str, Any], root: pathlib.Path) -> "Route":
        """The route a `[[route]]` row declares; ValueError names what is wrong with it."""
        project, queue = _text(row, "project"), _text(row, "queue")
        if not project or not queue:
            raise ValueError("project and queue are required")
        path = pathlib.Path(queue).expanduser()
        path = path if path.is_absolute() else root / path
        if path.resolve() == root.resolve():
            raise ValueError("queue is the queue being routed from")
        if not is_queue(path):
            raise ValueError("queue is not a queue")
        terms = _words(row, "terms")
        lifecycle = Lifecycle(_text(row, "lifecycle", Lifecycle.STANDING))
        session = _text(row, "session")
        if lifecycle is Lifecycle.SESSION and not session:
            raise ValueError("a session route needs the session that owns it")
        return cls(
            project,
            path,
            _words(row, "names") or (),
            own_terms(path) if terms is None else terms,
            Mode(_text(row, "mode", Mode.DIRECT)),
            Standing(_text(row, "status", Standing.ACTIVE)),
            _text(row, "hold"),
            listed_milestone(_text(row, "milestone"), path, project),
            _argv(row, "land"),
            _argv(row, "gate"),
            _argv(row, "refresh"),
            lifecycle,
            session,
            _text(row, "land_dir"),
        )

    @property
    def step_dir(self) -> pathlib.Path:
        """Where refresh, gate and land run: the queue, or `land_dir` relative to it."""
        return self.queue / pathlib.Path(self.land_dir).expanduser()

    @property
    def words(self) -> tuple[str, ...]:
        """What a brief is scored against: the project, its names and its terms."""
        return unique_terms((self.project, *self.names, *self.terms))

    @property
    def files_handoffs(self) -> bool:
        """A session's project-specific work may be filed here; a hold does not stop it."""
        return self.status is Standing.ACTIVE and self.lifecycle is Lifecycle.STANDING

    @property
    def takes_briefs(self) -> bool:
        """Briefs of this queue may be routed here; a session route is fed only by its own session."""
        return self.files_handoffs and not self.hold

    def belongs_to(self, session: str) -> bool:
        return self.lifecycle is Lifecycle.SESSION and bool(session) and self.session == session

    def was_linked_by(self, session: str) -> bool:
        """True for a session route of `session`, live or folded; a standing route is never one."""
        return (
            self.lifecycle is not Lifecycle.STANDING and bool(session) and self.session == session
        )

    def refusal(self) -> str:
        standing = self.status if self.status is not Standing.ACTIVE else self.lifecycle
        return f"{self.project} takes no briefs: " + (self.hold or f"it is {standing}")


@dataclasses.dataclass(frozen=True)
class Routing:
    shared_terms: tuple[str, ...] = ()
    judge: tuple[str, ...] = ()
    unrouted_titles: tuple[str, ...] = ()

    @classmethod
    def parse(cls, section: Mapping[str, Any]) -> "Routing":
        titles = _words(section, "unrouted_titles") or ()
        for pattern in titles:
            try:
                re.compile(pattern)
            except re.error as err:
                raise ValueError(f"unrouted_titles {pattern!r} is not a regex: {err}") from err
        return cls(_words(section, "shared_terms") or (), _argv(section, "judge"), titles)

    def leaves(self, title: str) -> bool:
        """True when the title says the brief is not for routing, as a brief tracking a pull request says."""
        return any(re.search(pattern, title or "") for pattern in self.unrouted_titles)


def _routing(section: object) -> Routing:
    if not isinstance(section, dict):
        return Routing()
    try:
        return Routing.parse(section)
    except ValueError as err:
        warn(f"ignoring [routing]: {err}", PREFIX)
        return Routing()


def _routes(rows: object, root: pathlib.Path) -> tuple[Route, ...]:
    if not isinstance(rows, list):
        return ()
    found: dict[str, Route] = {}
    for n, row in enumerate(rows, 1):
        try:
            route = Route.parse(row if isinstance(row, dict) else {}, root)
            if route.project in found:
                raise ValueError("project is declared twice")
        except ValueError as err:
            warn(f"skipping [[route]] number {n}: {err}", PREFIX)
            continue
        found[route.project] = route
    return tuple(found.values())


@dataclasses.dataclass(frozen=True)
class RouteTable:
    """Everything a queue's tasks.toml says about routing out of it."""

    routing: Routing
    routes: tuple[Route, ...]

    @classmethod
    def from_queue(cls, root: pathlib.Path) -> "RouteTable":
        config = load_config_or_defaults(root, PREFIX)
        return cls(_routing(config.get("routing")), _routes(config.get("route"), root))

    @property
    def takers(self) -> tuple[Route, ...]:
        return tuple(r for r in self.routes if r.takes_briefs)

    @property
    def handoffs(self) -> tuple[Route, ...]:
        return tuple(r for r in self.routes if r.files_handoffs)

    def find(self, project: str) -> Route | None:
        return next((r for r in self.routes if r.project == project), None)

    def owned_by(self, session: str) -> tuple[Route, ...]:
        return tuple(r for r in self.routes if r.belongs_to(session))
