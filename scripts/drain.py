#!/usr/bin/env python3
"""
drain.py: is the inbox draining? Counted from the queue's own git history and files, never assumed.

  inbox         briefs in inbox/ now
  oldest_days   age of the oldest of them, from its first commit into inbox/ (else its `created:` field)
  arrived_24h   briefs added to inbox/ in the last 24 hours
  left_24h      briefs that left inbox/ in the last 24 hours, to any folder
  problem       what is wrong, or null

Exit 0 when briefs leave at least as fast as they arrive and the oldest is within MAX_OLDEST_DAYS,
1 when not, 2 when git or a file cannot be read (a reading failure is never reported as green).

  python scripts/drain.py [--root ROOT] [--json]
"""

import _compat  # noqa: F401  - version guard; must run before the imports and annotations below

# isort: split
import argparse
import dataclasses
import datetime as dt
import json
import pathlib
import subprocess
import sys
from collections.abc import Iterable

from _dates import parse_moment
from _paths import resolve_root, warn
from deps import fm

MAX_OLDEST_DAYS = 14  # assumed limit, awaiting a ruling: how old the oldest inbox brief may be
WINDOW = dt.timedelta(hours=24)
INBOX = "inbox"
_COMMIT = "\x01"  # prefixes the commit-time line of `git log --format`


class DrainError(Exception):
    """The queue's history or files could not be read."""


@dataclasses.dataclass(frozen=True)
class Drain:
    inbox: int
    oldest_days: float
    arrived_24h: int
    left_24h: int
    problem: str | None

    @property
    def green(self) -> bool:
        return self.problem is None


@dataclasses.dataclass(frozen=True)
class Change:
    """One brief added to inbox/ or deleted from it (a move out is a delete here) in one commit."""

    brief: str
    at: dt.datetime
    arrived: bool


def _git_log(root: pathlib.Path, *args: str) -> list[str]:
    command = ["git", "-C", str(root), "log", "--no-renames", "--relative", *args, "--", INBOX]
    try:
        done = subprocess.run(command, capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError) as e:
        detail = getattr(e, "stderr", "") or str(e)
        raise DrainError(f"git log failed in {root}: {detail.strip()}") from e
    return done.stdout.splitlines()


def _moment(epoch: str) -> dt.datetime:
    return dt.datetime.fromtimestamp(int(epoch), dt.timezone.utc)


def _changes(root: pathlib.Path, since: dt.datetime) -> list[Change]:
    """Every add to and delete from inbox/ committed since `since`."""
    lines = _git_log(
        root, f"--since={int(since.timestamp())}", "--name-status", f"--format={_COMMIT}%ct"
    )
    changes: list[Change] = []
    at = since
    for line in lines:
        if line.startswith(_COMMIT):
            at = _moment(line[1:])
            continue
        status, _, path = line.partition("\t")
        if status in ("A", "D") and path.endswith(".md"):
            changes.append(Change(pathlib.PurePath(path).stem, at, status == "A"))
    return changes


def _first_filed(root: pathlib.Path) -> dict[str, dt.datetime]:
    """Each brief id's earliest commit into inbox/."""
    first: dict[str, dt.datetime] = {}
    at = None
    for line in _git_log(root, "--diff-filter=A", "--name-only", f"--format={_COMMIT}%ct"):
        if line.startswith(_COMMIT):
            at = _moment(line[1:])
        elif line.endswith(".md") and at is not None:
            brief = pathlib.PurePath(line).stem
            first[brief] = min(at, first.get(brief, at))
    return first


def _created(path: pathlib.Path) -> dt.datetime | None:
    try:
        return parse_moment(fm(path.read_text(encoding="utf-8")).get("created", ""))
    except (OSError, UnicodeDecodeError) as e:
        raise DrainError(f"cannot read {path}: {e}") from e


def _oldest_days(root: pathlib.Path, briefs: Iterable[pathlib.Path], now: dt.datetime) -> float:
    """Age in days of the oldest brief: its first commit into inbox/, else its `created:` field."""
    first = _first_filed(root)
    ages: list[float] = []
    for path in briefs:
        filed = first.get(path.stem) or _created(path)
        if filed is None:
            warn(f"{path.name} has no commit into inbox/ and no created: date; not aged", "drain")
        else:
            ages.append((now - filed).total_seconds() / 86400)
    return round(max(ages, default=0.0), 1)


def _problem(arrived: int, left: int, oldest_days: float) -> str | None:
    found = []
    if left < arrived:
        found.append(f"{left} left inbox in 24h but {arrived} arrived")
    if oldest_days > MAX_OLDEST_DAYS:
        found.append(f"oldest inbox brief is {oldest_days} days old (limit {MAX_OLDEST_DAYS})")
    return "; ".join(found) or None


def measure(root: pathlib.Path, now: dt.datetime | None = None) -> Drain:
    now = now or dt.datetime.now(dt.timezone.utc)
    briefs = sorted((root / INBOX).glob("*.md"))
    changes = [c for c in _changes(root, now - WINDOW) if c.at <= now]
    arrived = len({c.brief for c in changes if c.arrived})
    left = len({c.brief for c in changes if not c.arrived})
    oldest = _oldest_days(root, briefs, now)
    return Drain(len(briefs), oldest, arrived, left, _problem(arrived, left, oldest))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Report whether the queue's inbox is draining.")
    ap.add_argument("--root", default=None)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    root = pathlib.Path(a.root).expanduser() if a.root else resolve_root()
    try:
        result = measure(root)
    except DrainError as e:
        print(f"drain: {e}", file=sys.stderr)
        sys.exit(2)
    if a.json:
        print(json.dumps(dataclasses.asdict(result), indent=2))
    else:
        print(
            f"inbox {result.inbox}, oldest {result.oldest_days} days, "
            f"arrived {result.arrived_24h}, left {result.left_24h} (24h): {result.problem or 'ok'}"
        )
    sys.exit(0 if result.green else 1)


if __name__ == "__main__":
    main()  # pragma: no cover
