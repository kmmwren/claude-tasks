#!/usr/bin/env python3
"""
maintain_config.py: the `[maintain]` table of tasks.toml, read into typed settings.

  [maintain]
  lease_ttl_minutes = 120
  max_claims_per_tick = 3               # 0 runs the hygiene phases only and claims no brief
  max_attempts = 3
  hygiene_interval_minutes = 240
  deterministic_interval_minutes = 30   # the no-Claude hygiene phase; defaults to hygiene_interval_minutes
  run_args = ["--dangerously-skip-permissions"]   # add "--output-format json", "--max-turns N", "--model X" to record and bound cost
  claim_ready = false                   # true: also claim ready/ briefs whose `autonomy` is exactly `full`
  max_runs_per_day = 48                 # runs started per local day, wake and ready together; absent means no cap
  claim_spacing_minutes = 30            # least gap between two claims; absent means none
  pressure_file = "~/.cache/pressure.json"   # JSON with a `pressure` field; absent means no check
  pressure_allowed = ["normal"]         # the `pressure` values that let a claim through
  stop_files = ["~/.claude/STOP"]       # any that exists is a kill switch; absent means none
  [maintain.laptop]
  interval_minutes = 5
  [maintain.cloud]
  interval_minutes = 60
  capabilities = ["slack"]     # what a cloud run can serve; "*" means everything

An absent or unreadable value warns and takes its default, so a vanilla queue works unconfigured.
"""

import _compat  # noqa: F401  - version guard; must run before the imports and annotations below

# isort: split
import dataclasses
import datetime as dt
import enum
import math
import os
import pathlib
from collections.abc import Callable, Mapping
from typing import Any, TypeVar

from _paths import warn
from config import load_config_or_defaults
from wake import EVERYTHING


class Tier(enum.Enum):
    LAPTOP = "laptop"
    CLOUD = "cloud"


T = TypeVar("T")

DEFAULT_INTERVAL_MINUTES = {Tier.LAPTOP: 5.0, Tier.CLOUD: 60.0}
# A laptop has the user's whole environment; a cloud run serves only what the queue declares.
DEFAULT_CAPABILITIES = {Tier.LAPTOP: frozenset({EVERYTHING}), Tier.CLOUD: frozenset[str]()}
DEFAULT_LEASE_TTL_MINUTES = 120.0
DEFAULT_MAX_CLAIMS = 3
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_HYGIENE_INTERVAL_MINUTES = 240.0
# The coordinator's own headless runs of action-task use the same flag.
DEFAULT_RUN_ARGS = ("--dangerously-skip-permissions",)
DEFAULT_PRESSURE_ALLOWED = ("normal",)


@dataclasses.dataclass(frozen=True)
class BudgetSettings:
    """What a claim must stay inside; the defaults refuse nothing."""

    max_runs_per_day: int | None = None
    claim_spacing: dt.timedelta = dt.timedelta(0)
    pressure_file: pathlib.Path | None = None
    pressure_allowed: tuple[str, ...] = DEFAULT_PRESSURE_ALLOWED
    stop_files: tuple[pathlib.Path, ...] = ()

    @classmethod
    def from_table(cls, table: Mapping[str, Any]) -> "BudgetSettings":
        return cls(
            _cap(table, "max_runs_per_day"),
            dt.timedelta(minutes=_non_negative(table, "claim_spacing_minutes", 0)),
            next(iter(_paths(table, "pressure_file")), None),
            _words(table, "pressure_allowed", DEFAULT_PRESSURE_ALLOWED),
            _paths(table, "stop_files"),
        )


@dataclasses.dataclass(frozen=True)
class TierSettings:
    interval: dt.timedelta
    capabilities: frozenset[str]


@dataclasses.dataclass(frozen=True)
class MaintainSettings:
    tiers: Mapping[Tier, TierSettings]
    lease_ttl: dt.timedelta
    max_claims: int
    max_attempts: int
    run_args: tuple[str, ...]
    hygiene_interval: dt.timedelta = dt.timedelta(minutes=DEFAULT_HYGIENE_INTERVAL_MINUTES)
    deterministic_interval: dt.timedelta = dt.timedelta(minutes=DEFAULT_HYGIENE_INTERVAL_MINUTES)
    claim_ready: bool = False
    budget: BudgetSettings = BudgetSettings()

    @classmethod
    def load(cls, root: str | os.PathLike[str]) -> "MaintainSettings":
        table = load_config_or_defaults(root, "maintain").get("maintain", {})
        table = table if isinstance(table, dict) else _bad("[maintain]", table, {})
        hygiene = _positive(table, "hygiene_interval_minutes", DEFAULT_HYGIENE_INTERVAL_MINUTES)
        return cls(
            {tier: _tier_settings(tier, table) for tier in Tier},
            dt.timedelta(minutes=_positive(table, "lease_ttl_minutes", DEFAULT_LEASE_TTL_MINUTES)),
            int(_non_negative(table, "max_claims_per_tick", DEFAULT_MAX_CLAIMS)),
            int(_positive(table, "max_attempts", DEFAULT_MAX_ATTEMPTS)),
            _words(table, "run_args", DEFAULT_RUN_ARGS),
            dt.timedelta(minutes=hygiene),
            dt.timedelta(minutes=_positive(table, "deterministic_interval_minutes", hygiene)),
            _flag(table, "claim_ready"),
            BudgetSettings.from_table(table),
        )


def _bad(name: str, value: object, default: T) -> T:
    warn(f"{name} is not valid here ({value!r}); using the default", "maintain")
    return default


def _positive(table: Mapping[str, Any], key: str, default: float) -> float:
    return _number(table, key, default, lambda v: v > 0)


def _non_negative(table: Mapping[str, Any], key: str, default: float) -> float:
    """Zero is meaningful for a count: it switches the work off while hygiene keeps running."""
    return _number(table, key, default, lambda v: v >= 0)


def _number(
    table: Mapping[str, Any], key: str, default: float, valid: Callable[[float], bool]
) -> float:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int | float) or not valid(value):
        return _bad(key, value, default)
    return float(value)


def _words(table: Mapping[str, Any], key: str, default: tuple[str, ...]) -> tuple[str, ...]:
    value = table.get(key, default)
    if not isinstance(value, list | tuple) or not all(isinstance(v, str) for v in value):
        return _bad(key, value, default)
    return tuple(value)


def _cap(table: Mapping[str, Any], key: str) -> int | None:
    """A whole-number ceiling; absent, or invalid (which warns), means no ceiling."""
    return math.ceil(_positive(table, key, 0)) or None if key in table else None


def _flag(table: Mapping[str, Any], key: str) -> bool:
    value = table.get(key, False)
    return value if isinstance(value, bool) else _bad(key, value, False)


def _paths(table: Mapping[str, Any], key: str) -> tuple[pathlib.Path, ...]:
    """Paths from a string or a list of strings, `~` expanded; a bad value warns and gives none."""
    value = table.get(key, ())
    words = (value,) if isinstance(value, str) else value
    if not isinstance(words, list | tuple) or not all(isinstance(w, str) and w for w in words):
        return _bad(key, value, ())
    return tuple(pathlib.Path(w).expanduser() for w in words)


def _tier_settings(tier: Tier, table: Mapping[str, Any]) -> TierSettings:
    own = table.get(tier.value, {})
    own = own if isinstance(own, dict) else _bad(f"[maintain.{tier.value}]", own, {})
    minutes = _positive(own, "interval_minutes", DEFAULT_INTERVAL_MINUTES[tier])
    capabilities = _words(own, "capabilities", tuple(DEFAULT_CAPABILITIES[tier]))
    return TierSettings(dt.timedelta(minutes=minutes), frozenset(capabilities))
