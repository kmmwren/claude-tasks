#!/usr/bin/env python3
"""
prioritise.py — rank the ready/ queue, dependency-aware: "what should I do next?"

Two scorers, chosen by `[priority] scorer` in tasks.toml (default "additive") or `--scorer`:

  additive  due urgency + importance + quick-win (low effort) + lead-time bonus
            + unlock bonus + config tag weights. The original ranking.
  wsjf      Weighted Shortest Job First: cost of delay / job size + aging, where
            cost of delay = importance value + time criticality + goal (milestone) weight
            + tag weights + leverage (the longest chain of live briefs waiting on this one).
            A blocker inherits the score of the highest brief waiting on it, and a class of
            service (`cos:` field or `cos:<lane>` tag) picks the lane: expedite (capped),
            fixed-date (once its due date is near), standard, or chore (a reserved share).

Under either scorer each typed work signal a brief carries (`multiplier`, `ships-pr`,
`clears-blocker`, matched by `[priority.signals]`) adds its weight for the scope kind being ranked
(`[priority.scope_weights]`): the whole queue favours multipliers, a project favours shipping PRs
and clearing blockers. `--scope` also filters the briefs ranked; `--ids` narrows to named briefs
across ready/, in-progress/ and blocked/, so a session can rank its own open ledger.

Under either scorer a brief whose `clears: <id>` names an active or unverified fleet blocker
(record in tasks.toml `fleet_blockers_dir`) sorts first, in the uncapped `fleet-blocker` lane.

Both scores and both ranks are always computed and emitted in --json, so a replay can
compare them before the default moves. Every wsjf weight lives in `[priority]`.

Dependencies are real: a brief lists `blockers:` (ids or external text) and/or
`depends:<id>` tags. A dependency counts as MET only once its target brief is `done`, so
the queue self-unblocks as work completes. A brief is *actionable* when it is `autonomy:
full`, unblocked, and runnable in the current context.

Usage:
  python scripts/prioritise.py                 # ranked table (all of ready/, flagged)
  python scripts/prioritise.py --actionable    # only the auto-actionable ones
  python scripts/prioritise.py --top 5 --json  # machine-readable, top 5, with the "why"
  python scripts/prioritise.py --scorer wsjf   # rank by WSJF for this call
  python scripts/prioritise.py --context cloud # exclude briefs needing local/other-repo access
  python scripts/prioritise.py --scope project:app --json      # a project's queue, project weights
  python scripts/prioritise.py --scope session:<id> --ids a,b   # rank a session's ledger briefs
"""

import argparse
import dataclasses
import datetime
import enum
import json
import pathlib
import sys
from collections.abc import Callable
from typing import Any

from _paths import known_roots, require_queue, resolve_root
from config import load_config_or_defaults
from deps import Brief, brief_id, dependency_edges, done_ids, fm, load_queue, read_briefs, unmet
from fleet_blockers import FleetBlockers
from milestones import project_order
from scope import SCOPE_HELP, AllScope, Scope, parse_scope
from signals import Signal, SignalWeights, Subject

EFFORT_RANK = {"xs": 40, "s": 30, "m": 20, "l": 10, "xl": 5, "": 15}
SIZE_ORDER = ("xs", "s", "m", "l", "xl")
EFFORT_DAYS = {"xs": 0.125, "s": 0.5, "m": 2, "l": 7, "xl": 14}
UNLOCK_WEIGHT = 150
INDEX_DIRS = ("ready", "in-progress", "blocked", "parked", "done")
LIVE_DIRS = ("ready", "in-progress", "blocked")
DEFAULT_IMPORTANCE = 3
DEFECT_TAG = "queue-tooling-defect"

PRIORITY_DEFAULTS: dict[str, Any] = {
    "scorer": "additive",
    "importance_values": {"1": 2500, "2": 1000, "3": 300, "4": 100, "5": 30},
    "job_size": {"xs": 1, "s": 2, "m": 3, "l": 5, "xl": 8, "": 3},
    "due_curve": [[-1, 1000], [3, 500], [7, 200], [36500, 50]],
    "lead_time_weight": 300,
    "leverage_weight": 150,
    "milestone_weight": 200,
    "aging_per_day": 2,
    "aging_cap": 120,
    "expedite_cap": 2,
    "chore_share": 0.2,
    "fixed_date_horizon_days": 7,
    "human_tags": ["tier:human"],
    "tag_weights": {},
    "lane_tags": {DEFECT_TAG: "expedite"},
    "signals": {
        Signal.MULTIPLIER.value: {"tags": ["multiplier", "tax", "fleet"]},
        Signal.SHIPS_PR.value: {"tags": ["tier:quick", "tier:smoke", "pr"], "fields": ["pr"]},
        Signal.CLEARS_BLOCKER.value: {"tags": ["blocker"], "fields": ["clears"], "min_leverage": 1},
    },
    "scope_weights": {
        kind: {
            Signal.MULTIPLIER.value: 1500,
            Signal.SHIPS_PR.value: 800,
            Signal.CLEARS_BLOCKER.value: 800,
        }
        for kind in ("all", "tag", "session", "ids")
    }
    | {
        "project": {
            Signal.SHIPS_PR.value: 2000,
            Signal.CLEARS_BLOCKER.value: 2000,
            Signal.MULTIPLIER.value: 500,
        }
    },
}

# A context excludes briefs declaring a requires-* field it cannot satisfy.
CONTEXT_EXCLUSIONS = {
    # cloud: only this repo is available; no local-machine files, no other repos
    "cloud": {"requires-local", "requires-repo"},
}


class Scorer(enum.Enum):
    ADDITIVE = "additive"
    WSJF = "wsjf"


class Lane(enum.Enum):
    FLEET_BLOCKER = "fleet-blocker"  # derived from `clears:`, never declared with `cos:`
    EXPEDITE = "expedite"
    FIXED_DATE = "fixed-date"
    STANDARD = "standard"
    CHORE = "chore"


DECLARABLE_LANES = tuple(lane for lane in Lane if lane is not Lane.FLEET_BLOCKER)


class Move(enum.Enum):
    EXECUTE = "execute"
    DEFANG = "de-fang"
    ASK = "ask"
    BLOCKED = "blocked"


def _merged(overrides: dict[str, Any], base: dict[str, Any] = PRIORITY_DEFAULTS) -> dict[str, Any]:
    """`base` under `overrides`, merging tables at every depth; any other value replaces."""
    out = dict(base)
    for key, value in overrides.items():
        under = out.get(key)
        out[key] = (
            _merged(value, under) if isinstance(under, dict) and isinstance(value, dict) else value
        )
    return out


@dataclasses.dataclass(frozen=True)
class Weights:
    """The `[priority]` table of tasks.toml, typed."""

    scorer: Scorer
    importance: dict[int, float]
    job_size: dict[str, float]
    due_curve: tuple[tuple[int, float], ...]
    lead_time: float
    leverage: float
    milestone: float
    aging_per_day: float
    aging_cap: float
    expedite_cap: int
    chore_share: float
    fixed_date_horizon_days: int
    human_tags: frozenset[str]
    tags: dict[str, int]
    lane_tags: dict[str, Lane]
    signals: SignalWeights

    @classmethod
    def from_priority(cls, table: dict[str, Any]) -> "Weights":
        p = _merged(table)
        return cls(
            scorer=Scorer(p["scorer"]),
            importance={int(k): float(v) for k, v in p["importance_values"].items()},
            job_size={str(k): float(v) for k, v in p["job_size"].items()},
            due_curve=tuple((int(d), float(v)) for d, v in p["due_curve"]),
            lead_time=float(p["lead_time_weight"]),
            leverage=float(p["leverage_weight"]),
            milestone=float(p["milestone_weight"]),
            aging_per_day=float(p["aging_per_day"]),
            aging_cap=float(p["aging_cap"]),
            expedite_cap=int(p["expedite_cap"]),
            chore_share=float(p["chore_share"]),
            fixed_date_horizon_days=int(p["fixed_date_horizon_days"]),
            human_tags=frozenset(p["human_tags"]),
            tags=dict(p["tag_weights"]),
            lane_tags={str(t): Lane(v) for t, v in p["lane_tags"].items()},
            signals=SignalWeights.from_tables(p["signals"], p["scope_weights"]),
        )

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> "Weights":
        """A bad setting falls back to the defaults, keeping tag_weights, rather than failing."""
        table = config.get("priority", {})
        try:
            return cls.from_priority(table)
        except (ValueError, TypeError, AttributeError) as err:
            print(
                f"prioritise: ignoring [priority] settings in tasks.toml ({err}); "
                "using defaults with tag_weights",
                file=sys.stderr,
            )
            return cls.from_priority({"tag_weights": table.get("tag_weights", {})})

    def importance_value(self, raw: str) -> float:
        level = int(raw) if raw.strip().isdigit() else DEFAULT_IMPORTANCE
        return self.importance.get(level, self.importance[DEFAULT_IMPORTANCE])

    def __post_init__(self) -> None:
        if min(self.job_size.values()) <= 0:
            raise ValueError(f"job_size values must be positive: {self.job_size}")
        if undeclarable := set(self.lane_tags.values()) - set(DECLARABLE_LANES):
            raise ValueError(f"lane_tags cannot name {sorted(lane.value for lane in undeclarable)}")

    def size(self, effort: str) -> float:
        return self.job_size.get(effort, self.job_size[""])

    def due_value(self, days: int | None) -> float:
        if days is None:
            return 0.0
        return next((v for limit, v in self.due_curve if days <= limit), 0.0)


DEFAULT_WEIGHTS = Weights.from_priority({})


@dataclasses.dataclass(frozen=True)
class Factors:
    """One brief's WSJF score, factor by factor, so the ranking can always say why."""

    importance: float
    time_criticality: float
    goal: float
    tags: float
    leverage: float
    size: float
    age: float
    signals: dict[str, float] = dataclasses.field(default_factory=dict)

    @property
    def signal_total(self) -> float:
        return sum(self.signals.values())

    @property
    def cost_of_delay(self) -> float:
        return (
            self.importance
            + self.time_criticality
            + self.goal
            + self.tags
            + self.leverage
            + self.signal_total
        )

    @property
    def total(self) -> float:
        return round(self.cost_of_delay / self.size + self.age, 1)

    def why(self) -> dict[str, float]:
        return {**dataclasses.asdict(self), "cost_of_delay": self.cost_of_delay}


def subject(brief: dict[str, Any], leverage: int = 0) -> Subject:
    return Subject(brief, frozenset(_parse_tags(brief)), leverage)


def _parse_tags(brief: dict[str, Any]) -> set[str]:
    raw = (brief.get("tags", "") or "").strip().strip("[]")
    return {t.strip() for t in raw.split(",") if t.strip()}


def _date(raw: str) -> datetime.date | None:
    try:
        return datetime.date.fromisoformat(raw[:10])
    except ValueError:
        return None


def days_until_due(brief: dict[str, Any], today: datetime.date) -> int | None:
    due = _date(brief.get("due", "") or "")
    return (due - today).days if due else None


def not_before(brief: dict[str, Any], today: datetime.date) -> datetime.date | None:
    """The `not_before:` date while still in the future; a brief gated on a date cannot start before it."""
    start = _date(brief.get("not_before", "") or "")
    return start if start and start > today else None


def age_days(brief: dict[str, Any], today: datetime.date) -> int:
    """Days since `created:`, else since the date an id like 2026-11-04-x starts with."""
    born = _date(brief.get("created", "") or "") or _date(brief.get("id", "") or "")
    return max(0, (today - born).days) if born else 0


def parse_deps(brief: dict[str, Any]) -> set[str]:
    """Dependency ids: `blocked_by` ids, every `blockers:` token, and each `depends:<id>` tag."""
    b = Brief("", "", brief)
    return b.declared_ids | b.legacy_tokens


def is_runnable_in_context(brief: dict[str, Any], context: str) -> bool:
    """False if the brief declares a requires-* field the context cannot satisfy."""
    for field in CONTEXT_EXCLUSIONS.get(context, set()):
        val = (brief.get(field, "") or "").strip()
        if val and val.lower() not in ("false", "[]"):
            return False
    return True


def lead_time_urgent(brief: dict[str, Any], today: datetime.date) -> bool:
    """True if the effort lead time means this must START now even though the due date is 'soon'."""
    days = days_until_due(brief, today)
    effort_days = EFFORT_DAYS.get(brief.get("estimated-effort", ""), 0.5)
    return days is not None and 0 <= days <= effort_days


def score(
    brief: dict[str, Any],
    today: datetime.date,
    *,
    unlocks: int = 0,
    tag_weights: dict[str, int] | None = None,
    signals: float = 0.0,
) -> float:
    """The additive score: the original ranking plus the scope's signal weights."""
    due_score = 0
    if brief.get("due"):
        try:
            days = (datetime.date.fromisoformat(brief["due"]) - today).days
            due_score = 1000 if days < 0 else 500 if days <= 3 else 200 if days <= 7 else 50
        except ValueError:
            pass
    try:
        imp = int(brief.get("importance", "3"))
    except ValueError:
        imp = 3
    importance_score = (5 - imp) * 100
    effort_score = EFFORT_RANK.get(brief.get("estimated-effort", ""), 15)
    lead_bonus = 300 if lead_time_urgent(brief, today) else 0
    tags = _parse_tags(brief)
    tag_score = sum(w for t, w in (tag_weights or {}).items() if t in tags)
    return (
        due_score
        + importance_score
        + effort_score
        + lead_bonus
        + tag_score
        + unlocks * UNLOCK_WEIGHT
        + signals
    )


def factors(
    brief: dict[str, Any],
    today: datetime.date,
    *,
    leverage: int = 0,
    weights: Weights = DEFAULT_WEIGHTS,
    scope_kind: str = AllScope.name,
) -> Factors:
    tags = _parse_tags(brief)
    lead = weights.lead_time if lead_time_urgent(brief, today) else 0.0
    return Factors(
        importance=weights.importance_value(brief.get("importance", "") or ""),
        time_criticality=weights.due_value(days_until_due(brief, today)) + lead,
        goal=weights.milestone if (brief.get("milestone", "") or "").strip() else 0.0,
        tags=float(sum(w for t, w in weights.tags.items() if t in tags)),
        leverage=leverage * weights.leverage,
        size=weights.size(brief.get("estimated-effort", "") or ""),
        age=min(weights.aging_cap, age_days(brief, today) * weights.aging_per_day),
        signals=weights.signals.values(subject(brief, leverage), scope_kind),
    )


def wsjf_score(
    brief: dict[str, Any],
    today: datetime.date,
    *,
    leverage: int = 0,
    weights: Weights = DEFAULT_WEIGHTS,
    scope_kind: str = AllScope.name,
) -> float:
    return factors(brief, today, leverage=leverage, weights=weights, scope_kind=scope_kind).total


def index_queue(root: pathlib.Path) -> tuple[dict[str, str], dict[str, int]]:
    """Map every brief id to its status folder, and count how many briefs depend on each id."""
    status_by_id: dict[str, str] = {}
    edges: set[tuple[str, str]] = set()
    blocks_edges: set[tuple[str, str]] = set()
    for d in INDEX_DIRS:
        for f, text in read_briefs(root / d):
            b = fm(text)
            bid = brief_id(b, f.stem)
            status_by_id[bid] = d
            edges |= {(dep, bid) for dep in parse_deps(b)}
            blocks_edges |= {(bid, waiter) for waiter in Brief(bid, d, b).blocks}
    # A `blocks:` edge only counts while the brief it names is still open.
    edges |= {(blocker, w) for blocker, w in blocks_edges if status_by_id.get(w) in LIVE_DIRS}
    unlocks: dict[str, int] = {}
    for blocker, _ in edges:
        unlocks[blocker] = unlocks.get(blocker, 0) + 1
    return status_by_id, unlocks


@dataclasses.dataclass(frozen=True)
class WaitGraph:
    """Which live briefs wait on which: the edges leverage and priority inheritance walk."""

    waiters: dict[str, tuple[str, ...]]

    @classmethod
    def build(cls, briefs: list[Brief]) -> "WaitGraph":
        known = {b.id for b in briefs}
        live = [b for b in briefs if b.status in LIVE_DIRS]
        live_ids = {b.id for b in live}
        pairs = [(dep, b.id) for b in live for dep in sorted(dependency_edges(b, known))]
        pairs += [(b.id, w) for b in live for w in sorted(b.blocks & live_ids)]
        edges: dict[str, list[str]] = {}
        for blocker, waiter in dict.fromkeys(pairs):
            edges.setdefault(blocker, []).append(waiter)
        return cls({dep: tuple(ws) for dep, ws in edges.items()})

    def fold(self, base: Callable[[str], float], step: float) -> Callable[[str], float]:
        """value(n) = max(base(n), value(w) + step for every waiter w), cycle-safe."""
        memo: dict[str, float] = {}

        def value(node: str, path: frozenset[str] = frozenset()) -> float:
            if node not in memo:
                seen = path | {node}
                kids = [value(w, seen) + step for w in self.waiters.get(node, ()) if w not in seen]
                memo[node] = max([base(node), *kids])
            return memo[node]

        return value

    def depth(self) -> Callable[[str], float]:
        return self.fold(lambda _: 0.0, 1.0)

    def inherited(self, own: dict[str, float]) -> Callable[[str], float]:
        return self.fold(lambda bid: own.get(bid, 0.0), 0.0)


def is_blocked(brief: dict[str, Any], done_ids: set[str]) -> tuple[bool, list[str]]:
    """A brief is blocked if autonomy is blocked, or any dependency is not yet `done`."""
    if brief.get("autonomy") == "blocked":
        return True, []
    pending = unmet(Brief("", "", brief), done_ids)
    return bool(pending), pending


def declared_lane(brief: dict[str, Any], weights: Weights = DEFAULT_WEIGHTS) -> Lane:
    """The `cos:` lane; with none, the lane a tag maps to in `weights.lane_tags`; else standard."""
    raw = (brief.get("cos", "") or "").strip() or next(
        (t[4:] for t in sorted(_parse_tags(brief)) if t.startswith("cos:")), ""
    )
    tagged = next(
        (weights.lane_tags[t] for t in sorted(_parse_tags(brief)) if t in weights.lane_tags), None
    )
    named = next((lane for lane in DECLARABLE_LANES if lane.value == raw), Lane.STANDARD)
    return named if raw or tagged is None else tagged


def lane_of(brief: dict[str, Any], today: datetime.date, weights: Weights) -> Lane:
    """The declared lane; a fixed-date brief stays standard until its due date is near."""
    lane = declared_lane(brief, weights)
    days = days_until_due(brief, today)
    near = days is not None and days <= weights.fixed_date_horizon_days
    return Lane.STANDARD if lane is Lane.FIXED_DATE and not near else lane


def move_of(brief: dict[str, Any], blocked: bool, weights: Weights) -> Move:
    """What to do with it: run it, ask the user, make it safe for Claude to run, or wait."""
    autonomy = brief.get("autonomy", "")
    if blocked:
        return Move.BLOCKED
    if autonomy == "needs-input":
        return Move.ASK
    human = bool(_parse_tags(brief) & weights.human_tags)
    return Move.EXECUTE if autonomy == "full" and not human else Move.DEFANG


@dataclasses.dataclass(frozen=True)
class _RankContext:
    """Everything one ranking pass reads once: the queue's graph, scores and settings."""

    today: datetime.date
    context: str
    scope: Scope
    weights: Weights
    tag_weights: dict[str, int]
    unlocks: dict[str, int]
    depth: Callable[[str], float]
    scored: dict[str, Factors]
    done_ids: set[str]
    inherited: Callable[[str], float]
    fleet: FleetBlockers
    milestones: dict[str, int]

    @classmethod
    def load(
        cls,
        root: pathlib.Path,
        today: datetime.date,
        context: str,
        scope: Scope,
        weights: Weights,
        tag_weights: dict[str, int],
        fleet: FleetBlockers,
    ) -> "_RankContext":
        queue = load_queue(root)
        graph = WaitGraph.build(queue)
        depth = graph.depth()
        scored = {
            b.id: factors(
                b.fields, today, leverage=int(depth(b.id)), weights=weights, scope_kind=scope.name
            )
            for b in queue
            if b.status in LIVE_DIRS
        }
        return cls(
            today,
            context,
            scope,
            weights,
            tag_weights,
            index_queue(root)[1],
            depth,
            scored,
            done_ids(root, known_roots(root)),
            graph.inherited({bid: f.total for bid, f in scored.items()}),
            fleet,
            project_order(root),
        )

    def milestone_position(self, brief: dict[str, Any]) -> int:
        """Where the brief's milestone sits in project.toml; unlisted ones last, 0 when none declared."""
        if not self.milestones:
            return 0
        return self.milestones.get((brief.get("milestone", "") or "").strip(), len(self.milestones))

    def wsjf(self, bid: str) -> tuple[Factors, float]:
        """The brief's own factors and its score after inheriting from its waiters."""
        own = self.scored[bid]
        return own, max(own.total, round(self.inherited(bid), 1))


def _annotate(f: pathlib.Path, b: dict[str, Any], ctx: _RankContext) -> dict[str, Any]:
    bid = b["id"]
    blocked, pending = is_blocked(b, ctx.done_ids)
    own, wsjf = ctx.wsjf(bid)
    blocker = None if blocked else ctx.fleet.clearing(b)
    why: dict[str, Any] = {
        **own.why(),
        "inherited": round(wsjf - own.total, 1),
        "scope": ctx.scope.key,
    }
    if blocker:
        why["fleet_blocker"] = blocker.label()
    b.update(
        {
            "_score_additive": score(
                b,
                ctx.today,
                unlocks=ctx.unlocks.get(bid, 0),
                tag_weights=ctx.tag_weights,
                signals=own.signal_total,
            ),
            "_score_wsjf": wsjf,
            "_why": why,
            "_unlocks": ctx.unlocks.get(bid, 0),
            "_leverage": int(ctx.depth(bid)),
            "_milestone_pos": ctx.milestone_position(b),
            "_lead_urgent": lead_time_urgent(b, ctx.today),
            "_blocked": blocked,
            "_unmet": pending,
            "_file": f.name,
            "_lane": Lane.FLEET_BLOCKER if blocker else lane_of(b, ctx.today, ctx.weights),
            "_move": move_of(b, blocked, ctx.weights),
            "_not_before": not_before(b, ctx.today),
            "_actionable": b.get("autonomy") == "full"
            and not blocked
            and not not_before(b, ctx.today)
            and is_runnable_in_context(b, ctx.context),
        }
    )
    return b


def _size_position(brief: dict[str, Any]) -> int:
    """Where the brief's effort sits from xs up; a missing or unknown one sorts after xl."""
    effort = brief.get("estimated-effort", "")
    return SIZE_ORDER.index(effort) if effort in SIZE_ORDER else len(SIZE_ORDER)


def _by(key: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Highest `key` first; ties go smallest first, then by id, so the order is deterministic."""
    return sorted(items, key=lambda b: (-b[key], _size_position(b), b["id"]))


def _interleave(
    main: list[dict[str, Any]], chores: list[dict[str, Any]], share: float
) -> list[dict[str, Any]]:
    """`main` with one chore after every N items, so a `share` of slots stays reserved."""
    if share <= 0:
        return main + chores
    gap, pending, out = max(1, round(1 / share) - 1), list(chores), []
    for i, item in enumerate(main, 1):
        out.append(item)
        if i % gap == 0 and pending:
            out.append(pending.pop(0))
    return out + pending


def _fleet_first(ordered: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Briefs clearing an open fleet blocker ahead of the rest, each group's order kept."""
    return sorted(ordered, key=lambda b: b["_lane"] is not Lane.FLEET_BLOCKER)


def order_lanes(items: list[dict[str, Any]], weights: Weights) -> list[dict[str, Any]]:
    """Fleet blockers (uncapped), then expedite (actionable, up to the cap), fixed-date, standard with chores."""
    ranked = _by("_score_wsjf", items)
    expedite = [b for b in ranked if b["_lane"] is Lane.EXPEDITE]
    held = {id(b) for b in [b for b in expedite if b["_actionable"]][: weights.expedite_cap]}
    for b in expedite:
        if id(b) not in held:
            b["_lane"] = Lane.STANDARD
    lane = {ln: [b for b in ranked if b["_lane"] is ln] for ln in Lane}
    return (
        lane[Lane.FLEET_BLOCKER]
        + lane[Lane.EXPEDITE]
        + lane[Lane.FIXED_DATE]
        + _interleave(_milestone_first(lane[Lane.STANDARD]), lane[Lane.CHORE], weights.chore_share)
    )


def _milestone_first(ordered: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Earlier project milestones ahead of later ones within a lane, each milestone's own order kept."""
    return sorted(ordered, key=lambda b: b.get("_milestone_pos", 0))


def _orders(items: list[dict[str, Any]], weights: Weights) -> dict[Scorer, list[dict[str, Any]]]:
    """Both orderings, each brief stamped with its rank under each."""
    orders = {
        Scorer.ADDITIVE: _fleet_first(_milestone_first(_by("_score_additive", items))),
        Scorer.WSJF: order_lanes(items, weights),
    }
    for scorer, ordered in orders.items():
        for i, b in enumerate(ordered, 1):
            b[f"_rank_{scorer.value}"] = i
    return orders


def _load_fields(path: pathlib.Path, text: str) -> dict[str, Any]:
    """The brief's frontmatter with `id` always set, so no row ever carries a null id."""
    fields: dict[str, Any] = dict(fm(text))
    fields["id"] = brief_id(fields, path.stem)
    return fields


def _briefs(
    root: pathlib.Path, ids: frozenset[str] | None
) -> list[tuple[pathlib.Path, dict[str, Any]]]:
    """ready/ briefs, or the named briefs wherever they are live, with their fields."""
    dirs = ("ready",) if ids is None else LIVE_DIRS
    loaded = ((f, _load_fields(f, text)) for d in dirs for f, text in read_briefs(root / d))
    return [(f, b) for f, b in loaded if ids is None or b["id"] in ids]


def rank(
    root: pathlib.Path,
    today: datetime.date | None = None,
    context: str = "",
    tag_weights: dict[str, int] | None = None,
    weights: Weights | None = None,
    scorer: Scorer | None = None,
    scope: Scope | None = None,
    ids: frozenset[str] | None = None,
    config: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """The scope's ready/ briefs (or the named live ones), scored both ways, in the scorer's order."""
    if config is None:  # read once here so a bad file warns once
        config = load_config_or_defaults(root, "prioritise")
    weights = weights or Weights.from_config(config)
    scope = scope or AllScope("")
    tags = weights.tags if tag_weights is None else tag_weights
    fleet = FleetBlockers.from_config(root, config)
    today = today or datetime.date.today()
    ctx = _RankContext.load(root, today, context, scope, weights, tags, fleet)
    items = [_annotate(f, b, ctx) for f, b in _briefs(root, ids) if scope.admits(subject(b))]
    chosen = scorer or weights.scorer
    for b in items:
        b["_score"] = b[f"_score_{chosen.value}"]
    return _orders(items, weights)[chosen]


def next_runnable(root: pathlib.Path) -> dict[str, Any] | None:
    """The brief the picker would start now: the top-ranked actionable one in ready/, None when none is."""
    return next((b for b in rank(root) if b["_actionable"]), None)


def _flags(b: dict[str, Any]) -> str:
    flags = ""
    if not b["_actionable"]:
        if b["_blocked"]:
            flags += f" ⛔blocked({', '.join(b['_unmet']) or b.get('autonomy', '')})"
        elif b.get("autonomy") != "full":
            flags += f" 🙋{b.get('autonomy', '')}"
        elif b.get("_not_before"):
            flags += f" ⏳not before {b['_not_before']}"
    if b["_lead_urgent"]:
        flags += " ⏱lead"
    if b["_unlocks"]:
        flags += f" →{b['_unlocks']}"
    return flags


def _why_text(why: dict[str, Any]) -> str:
    text = f"{why['cost_of_delay']:g}/{why['size']:g}"
    if why["age"]:
        text += f" +age {why['age']:g}"
    if why["inherited"]:
        text += f" +inh {why['inherited']:g}"
    for name, weight in why["signals"].items():
        text += f" +{name} {weight:g}"
    if why.get("fleet_blocker"):
        text += f" clears {why['fleet_blocker']}"
    return text


def _row(b: dict[str, Any]) -> str:
    return (
        f"{b['_score']:>7g}  {b['_lane'].value:<13} {b['_move'].value:<8} "
        f"{b.get('importance', '?'):<2} {b.get('due', '') or '-':<10} "
        f"{b.get('estimated-effort', '') or '-':<3} {b.get('id', '?')}{_flags(b)}"
        f"  [wsjf {_why_text(b['_why'])}]"
    )


SCHEMA_VERSION = 3


def _json_row(b: dict[str, Any]) -> dict[str, Any]:
    """Earlier keys keep their meaning; v3 adds `status`, `why.signals` and `why.scope`."""
    return {
        "id": b["id"],
        "score": b["_score"],
        "title": b.get("title", ""),
        "importance": b.get("importance"),
        "due": b.get("due", ""),
        "effort": b.get("estimated-effort", ""),
        "file": b["_file"],
        "status": b.get("status", ""),
        "blocked": b["_blocked"],
        "unmet": b["_unmet"],
        "unlocks": b["_unlocks"],
        "lead_urgent": b["_lead_urgent"],
        "actionable": b["_actionable"],
        "not_before": str(b["_not_before"] or ""),
        "score_additive": b["_score_additive"],
        "score_wsjf": b["_score_wsjf"],
        "rank_additive": b["_rank_additive"],
        "rank_wsjf": b["_rank_wsjf"],
        "lane": b["_lane"].value,
        "move": b["_move"].value,
        "leverage": b["_leverage"],
        "why": b["_why"],
        "schema_version": SCHEMA_VERSION,
    }


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Rank the ready queue (dependency-aware).")
    ap.add_argument("--top", type=int, default=0)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--actionable", action="store_true", help="only auto-actionable briefs")
    ap.add_argument("--context", default="", help="execution context, e.g. 'cloud'")
    ap.add_argument(
        "--scorer",
        choices=[s.value for s in Scorer],
        help="override tasks.toml [priority] scorer for this call",
    )
    ap.add_argument("--scope", default="all", help=SCOPE_HELP)
    ap.add_argument("--root", default=None, help="queue root (default: resolved, or the session's)")
    ap.add_argument("--ids", default="", help="comma-separated brief ids to rank, wherever live")
    a = ap.parse_args(argv)

    scope = parse_scope(a.scope)
    root = require_queue(pathlib.Path(a.root) if a.root else scope.root(resolve_root()))
    ids = frozenset(i.strip() for i in a.ids.split(",") if i.strip()) or None
    items = rank(
        root,
        context=a.context,
        scorer=Scorer(a.scorer) if a.scorer else None,
        scope=scope,
        ids=ids,
    )
    if a.actionable:
        items = [b for b in items if b["_actionable"]]
    if a.top:
        items = items[: a.top]

    if a.json:
        print(json.dumps([_json_row(b) for b in items], indent=2))
        return
    if not items:
        print("No briefs to show (try without --actionable, or add some to ready/).")
        return
    print(f"{'score':>7}  {'lane':<13} {'move':<8} {'P':<2} {'due':<10} {'eff':<3} id")
    for b in items:
        print(_row(b))


if __name__ == "__main__":
    main()  # pragma: no cover
