#!/usr/bin/env python3
"""
maintain_budget.py: the gates a claim must pass before `maintain` starts a run.

Each gate answers with a short reason when it refuses, or None. A claim goes ahead only when no gate
refuses; the reason becomes a line in the tick's last-run record. A gate whose setting is absent is
left out, so an unconfigured queue refuses nothing unless no Claude account has capacity.

Stdlib only.
"""

import _compat  # noqa: F401  - version guard; must run before the imports and annotations below

# isort: split
import dataclasses
import datetime as dt
import json
import pathlib
from collections.abc import Callable
from typing import Protocol

from maintain_capacity import has_capacity
from maintain_config import BudgetSettings
from maintain_state import RunLedger

CapacityCheck = Callable[[pathlib.Path, dt.datetime], bool]


class Gate(Protocol):
    def refusal(self, now: dt.datetime) -> str | None: ...


def local_day(moment: dt.datetime) -> dt.date:
    return moment.astimezone().date()


@dataclasses.dataclass(frozen=True)
class StopFiles:
    """The kill switch: any one of these paths existing stops every claim."""

    paths: tuple[pathlib.Path, ...]

    def refusal(self, now: dt.datetime) -> str | None:
        engaged = next((p for p in self.paths if p.exists()), None)
        return f"kill switch engaged ({engaged.name})" if engaged else None


@dataclasses.dataclass(frozen=True)
class Pressure:
    """The machine's load, read from a JSON file's `pressure` field; an unreadable file refuses (fail closed)."""

    path: pathlib.Path
    allowed: tuple[str, ...]

    def refusal(self, now: dt.datetime) -> str | None:
        try:
            level = json.loads(self.path.read_text())["pressure"]
        except (OSError, ValueError, KeyError, TypeError) as e:
            return f"pressure file unreadable ({type(e).__name__})"
        return None if level in self.allowed else f"pressure is {level!r}, not allowed"


@dataclasses.dataclass(frozen=True)
class CapacityGate:
    """Whether any Claude account can take a call now."""

    home: pathlib.Path
    check: CapacityCheck

    def refusal(self, now: dt.datetime) -> str | None:
        return None if self.check(self.home, now) else "no Claude account has capacity"


@dataclasses.dataclass(frozen=True)
class DailyCap:
    """At most `limit` runs started in the local day, wake and ready together."""

    ledger: RunLedger
    limit: int

    def refusal(self, now: dt.datetime) -> str | None:
        today = sum(local_day(at) == local_day(now) for at in self.ledger.started())
        return f"{today} runs started today, cap {self.limit}" if today >= self.limit else None


@dataclasses.dataclass(frozen=True)
class Spacing:
    """At least `gap` between two claims."""

    ledger: RunLedger
    gap: dt.timedelta

    def refusal(self, now: dt.datetime) -> str | None:
        last = max(self.ledger.started(), default=None)
        if last is None or now - last >= self.gap:
            return None
        minutes = int((now - last).total_seconds() // 60)
        return f"last claim {minutes}m ago, spacing is {self.gap}"


@dataclasses.dataclass(frozen=True)
class Budget:
    gates: tuple[Gate, ...]

    @classmethod
    def build(
        cls,
        root: pathlib.Path,
        settings: BudgetSettings,
        switch_home: pathlib.Path,
        capacity: CapacityCheck = has_capacity,
    ) -> "Budget":
        ledger = RunLedger(root)
        gates: list[Gate] = []
        if settings.stop_files:
            gates.append(StopFiles(settings.stop_files))
        if settings.pressure_file is not None:
            gates.append(Pressure(settings.pressure_file, settings.pressure_allowed))
        gates.append(CapacityGate(switch_home, capacity))
        if settings.max_runs_per_day is not None:
            gates.append(DailyCap(ledger, settings.max_runs_per_day))
        if settings.claim_spacing:
            gates.append(Spacing(ledger, settings.claim_spacing))
        return cls(tuple(gates))

    def refusal(self, now: dt.datetime) -> str | None:
        """The first gate's reason for refusing a claim at `now`, or None when every gate lets it through."""
        return next((why for gate in self.gates if (why := gate.refusal(now))), None)
