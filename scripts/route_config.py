"""
route_config.py: the routes a queue's tasks.toml declares, as typed objects.

  [routing]
  shared_terms = ["router", "hook"]   # a brief strong on these and on no route stays put
  judge = "my-judge --flag"           # optional command that decides the ambiguous briefs

  [[route]]
  project = "checkout"
  queue = "~/code/shop/.tasks"        # the queue that takes the briefs
  names = ["Checkout rewrite"]
  terms = ["cart-api", "PAY-1042"]    # absent: the target queue's own `[routing] terms`
  mode = "direct"                     # "direct" writes into the queue and pushes; "host" lands it
  status = "active"                   # "parked" takes nothing
  hold = ""                           # a reason: takes nothing, and the plan shows why
  milestone = ""                      # tag each copy with this milestone
  land = ""                           # host mode: a command that lands the copies
  gate = ""                           # host mode: a command that must pass before landing
  refresh = ""                        # host mode: a command that regenerates derived files
  lifecycle = "standing"              # "session": fed only by the session below; "folded": handed back
  session = ""                        # the CLAUDE_CODE_SESSION_ID that owns a session route

A malformed route warns and is skipped; a missing section means no routes.
"""

import dataclasses
import enum
import pathlib
import shlex
from collections.abc import Iterable, Mapping
from typing import Any

from _paths import is_queue, warn
from config import load_config, load_config_or_defaults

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
    return tuple(shlex.split(_text(row, key)))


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
            _text(row, "milestone"),
            _argv(row, "land"),
            _argv(row, "gate"),
            _argv(row, "refresh"),
            lifecycle,
            session,
        )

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

    def refusal(self) -> str:
        standing = self.status if self.status is not Standing.ACTIVE else self.lifecycle
        return f"{self.project} takes no briefs: " + (self.hold or f"it is {standing}")


@dataclasses.dataclass(frozen=True)
class Routing:
    shared_terms: tuple[str, ...] = ()
    judge: tuple[str, ...] = ()

    @classmethod
    def parse(cls, section: Mapping[str, Any]) -> "Routing":
        return cls(_words(section, "shared_terms") or (), _argv(section, "judge"))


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
