"""
triage_runs: one line per applied triage run, so drain.py can say what triage did over several days.

`maintain/triage-runs.jsonl` in the queue root is append-only: {at, host, <the counts>}. The counts
are the ones that say how a brief got into ready (as filed, enriched, searched), how many went to
blocked/ to wait for an event, and what it cost the owner (questions asked, searches left unsettled). Stdlib only.
"""

import _compat  # noqa: F401  - version guard; must run before the imports and annotations below

# isort: split
import dataclasses
import datetime as dt
import fcntl
import json
import pathlib
import socket
from collections.abc import Collection
from typing import Protocol

from _dates import parse_moment
from _paths import warn

RUNS_FILE = pathlib.PurePosixPath("maintain/triage-runs.jsonl")
COUNTS = (
    "promoted_as_filed",
    "promoted_enriched",
    "promoted_searched",
    "moved_waiting",
    "questions_asked",
    "search_unsettled",
)


class Counted(Protocol):
    promoted_as_filed: int
    promoted_enriched: int
    promoted_searched: int
    moved_waiting: int
    questions_asked: int
    search_unsettled: int


@dataclasses.dataclass(frozen=True)
class RunTotals:
    """The recorded counts summed over some days, with how many runs that was."""

    runs: int = 0
    promoted_as_filed: int = 0
    promoted_enriched: int = 0
    promoted_searched: int = 0
    moved_waiting: int = 0
    questions_asked: int = 0
    search_unsettled: int = 0

    @property
    def needs_info_to_ready(self) -> int:
        """Briefs that were not complete as filed and reached ready through a fill or a search."""
        return self.promoted_enriched + self.promoted_searched


def record_run(root: pathlib.Path, report: Counted) -> None:
    """Append this run's line; a queue that cannot take it loses the line, never the run."""
    row = {
        "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "host": socket.gethostname().split(".")[0],
        **{name: getattr(report, name) for name in COUNTS},
    }
    path = root / RUNS_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            fh.write(json.dumps(row) + "\n")
    except OSError as e:
        warn(f"cannot record this run in {path}: {e}", "triage")


def _count(row: dict[str, object], name: str) -> int:
    value = row.get(name, 0)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _row(line: str) -> tuple[dt.datetime, dict[str, object]] | None:
    try:
        row = json.loads(line)
        at = parse_moment(row["at"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    return (at, row) if at and isinstance(row, dict) else None


def totals(root: pathlib.Path, days: Collection[dt.date], tz: dt.tzinfo | None = None) -> RunTotals:
    """Sum the runs recorded on `days` (local dates in `tz`); no file means no runs, not an error."""
    path = root / RUNS_FILE
    if not path.exists():
        return RunTotals()
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError as e:
        warn(f"cannot read {path}: {e}; no runs counted", "drain")
        return RunTotals()
    kept = [
        r for r in map(_row, filter(str.strip, lines)) if r and r[0].astimezone(tz).date() in days
    ]
    sums = {name: sum(_count(row, name) for _, row in kept) for name in COUNTS}
    return RunTotals(len(kept), **sums)
