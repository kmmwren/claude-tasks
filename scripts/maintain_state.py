#!/usr/bin/env python3
"""
maintain_state.py: what `maintain` records in the queue repo, so any trigger can read it.

  maintain/last-run/<tier>.json   when that tier last completed a tick, what it claimed and reported
  maintain/runs/<digest>.json     one file per wake already run; written in the claim commit, so a
                                  wake is recorded exactly when its claim is published

One file per tier and per run key means two trackers never write the same path, so their commits
never conflict.

Stdlib only.
"""

import _compat  # noqa: F401  - version guard; must run before the imports and annotations below

# isort: split
import dataclasses
import datetime as dt
import json
import pathlib

from _concurrency import atomic_write
from _paths import warn
from wake import RunKey

STATE_DIR = "maintain"
LAST_RUN_DIR = f"{STATE_DIR}/last-run"
RUNS_DIR = f"{STATE_DIR}/runs"
# A peer's clock may run this far ahead; a record stamped beyond it has not happened yet.
CLOCK_SKEW = dt.timedelta(seconds=30)


@dataclasses.dataclass(frozen=True)
class LastRun:
    """The last tick a tier finished: when, which briefs it claimed and what it reported."""

    tier: str
    at: dt.datetime
    claimed: tuple[str, ...] = ()
    reports: tuple[str, ...] = ()

    @staticmethod
    def path(root: pathlib.Path, tier: str) -> pathlib.Path:
        return root / LAST_RUN_DIR / f"{tier}.json"

    @classmethod
    def read(cls, root: pathlib.Path, tier: str) -> "LastRun | None":
        """The tier's record, or None when there is none or it cannot be read (a stale tick is only a retry)."""
        path = cls.path(root, tier)
        try:
            raw = json.loads(path.read_text())
            return cls(
                tier,
                dt.datetime.fromisoformat(raw["at"]),
                tuple(raw.get("claimed", ())),
                tuple(raw.get("reports", ())),
            )
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError) as e:
            warn(f"ignoring unreadable {path} ({e})", "maintain")
            return None

    def write(self, root: pathlib.Path, now: dt.datetime | None = None) -> None:
        """Newest wins: a newer record already there stays, unless it is stamped beyond `now` plus the clock skew."""
        held = self.read(root, self.tier)
        if held is not None and self.at < held.at <= (now or self.at) + CLOCK_SKEW:
            return
        body = {"at": self.at.isoformat(), "claimed": self.claimed, "reports": self.reports}
        atomic_write(self.path(root, self.tier), json.dumps(body, indent=2) + "\n")

    def fresh(self, now: dt.datetime, interval: dt.timedelta) -> bool:
        """True while the record is younger than `interval`; one stamped beyond the clock skew ahead is ignored."""
        return -CLOCK_SKEW <= now - self.at < interval


@dataclasses.dataclass(frozen=True)
class RunLedger:
    """The wakes that have run, by key."""

    root: pathlib.Path

    def path(self, key: RunKey) -> pathlib.Path:
        return self.root / RUNS_DIR / f"{key.slug}.json"

    def has(self, key: RunKey) -> bool:
        return self.path(key).exists()

    def record(self, key: RunKey, holder: str, at: dt.datetime) -> pathlib.Path:
        """Write the wake's file; the claim commit carries it to origin."""
        body = {"key": str(key), "holder": holder, "at": at.isoformat()}
        atomic_write(self.path(key), json.dumps(body, indent=2) + "\n")
        return self.path(key)

    def started(self) -> list[dt.datetime]:
        """When each recorded run was claimed; a file that cannot be read is not counted (and warns)."""
        runs = (self.root / RUNS_DIR).glob("*.json")
        return [at for path in sorted(runs) if (at := self._claimed_at(path)) is not None]

    @staticmethod
    def _claimed_at(path: pathlib.Path) -> dt.datetime | None:
        try:
            return dt.datetime.fromisoformat(json.loads(path.read_text())["at"])
        except (OSError, ValueError, KeyError, TypeError) as e:
            warn(f"ignoring unreadable {path} ({e})", "maintain")
            return None
