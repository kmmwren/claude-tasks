#!/usr/bin/env python3
"""
drain.py: does work flow through the queue? Counted from its git history and files, never assumed.

The owner's tests, each from his own words:
  the inbox is cleared down to zero most days
  ready briefs move through the queue into Done regularly
and a third, that neither number is gamed: a brief is not closed into Done, or deleted, to tidy a count.

  inbox, oldest_days            briefs in inbox/ now, and the age of the oldest (first commit into inbox/)
  awaiting_answer               inbox briefs blocked on an open question to the owner; not aged, automation cannot move them
  arrived_24h, left_24h         briefs that entered / left inbox/ in the last 24 hours
  window_days, days             the complete local days measured, one row each, plus today (`partial`)
  inbox_zero_days               complete days that ended with an empty inbox
  ready_in_window               briefs that arrived in ready/ (not bounced back from in-progress or blocked)
  ready_done_window             briefs that went from ready, in-progress or blocked to done as finished work
  ready_closed_other_window     the same moves, closed as won't-do, superseded or a duplicate: not throughput
  questions_expired_unanswered  questions that moved to done by expiring with no default answer: no work claimed,
                                so counted here and not as a done move without a reference
  triage_runs                   what triage did over the window, from maintain/triage-runs.jsonl: briefs promoted as
                                filed, enriched or searched, needs_info_to_ready (enriched + searched), questions asked
                                and searches left unsettled
  problems, problem             what is wrong; `problem` is the same list joined by "; ", or null

A move between folders usually rewrites the brief's status line, so git rename detection misses it.
Within one commit a delete and an add of the same id are paired instead: that is a move; an add alone
is a new filing; a delete alone is a delete. End-of-day depth is rebuilt backwards from today's file
count minus the net flow after that day.

Exit 0 when there is no problem, 1 when there is, 2 when git or a file cannot be read (a reading
failure is never reported as green).

  python scripts/drain.py [--root ROOT] [--json]
"""

import _compat  # noqa: F401  - version guard; must run before the imports and annotations below

# isort: split
import argparse
import collections
import dataclasses
import datetime as dt
import json
import pathlib
import re
import sys
from collections.abc import Collection, Iterable, Iterator, Sequence

from _dates import parse_moment
from _paths import TASK_DIRS, resolve_root, warn
from deps import fm, parse_list
from drain_evidence import DONE, Briefs, DrainError
from drain_merges import merged_in_commit, run_git
from triage_runs import RunTotals, totals

MAX_OLDEST_DAYS = 14  # assumed limit, awaiting a ruling: how old the oldest inbox brief may be
WINDOW_DAYS = 7
DAY = dt.timedelta(days=1)
INBOX, READY = "inbox", "ready"
OPEN_FOLDERS = tuple(f for f in TASK_DIRS if f != DONE)
IN_FLIGHT = ("in-progress", "blocked")  # a bounce back to ready from here is not a new arrival
FINISHABLE = (READY, *IN_FLIGHT)  # a move from here into done is throughput, if it was finished
NOT_THROUGHPUT = ("wont-do", "superseded", "duplicate")  # closed without the work being done
NEW, DELETED = "new", "deleted"  # a filing has no source folder, a delete no destination
_COMMIT = "\x01"  # prefixes the commit-time line of `git log --format`
QUESTION_ID = re.compile(r"q-[0-9a-f]{12}")  # questions_store names one q-<uuid4 hex[:12]>
OPEN_QUESTIONS = "blocked"  # a question is open while blocked/<id>.md exists, closed once in done/


@dataclasses.dataclass(frozen=True)
class Move:
    """One brief that went from `source` to `target` in one commit; either may be NEW or DELETED."""

    brief: str
    at: dt.datetime
    source: str
    target: str
    commit: str


@dataclasses.dataclass(frozen=True)
class Day:
    """One local day of flow. `inbox_end` and `ready_end` are depths at the end of that day."""

    date: str
    inbox_end: int
    ready_end: int
    inbox_in: int
    inbox_out: dict[str, int]
    ready_in: int
    done_in: dict[str, int]
    done_basis: dict[str, int]
    ready_done: int
    ready_closed_other: int
    done_without_reference: list[str]
    questions_expired_unanswered: list[str]
    deleted_unexplained: list[str]
    partial: bool = False


@dataclasses.dataclass(frozen=True)
class Drain:
    inbox: int
    oldest_days: float
    awaiting_answer: int
    arrived_24h: int
    left_24h: int
    problems: tuple[str, ...]
    window_days: int
    days: tuple[Day, ...]
    inbox_zero_days: int
    ready_in_window: int
    ready_done_window: int
    ready_closed_other_window: int
    questions_expired_unanswered: int
    triage_runs: RunTotals

    @property
    def problem(self) -> str | None:
        return "; ".join(self.problems) or None

    @property
    def green(self) -> bool:
        return not self.problems

    def as_json(self) -> dict[str, object]:
        """The existing keys first, then the flow measures."""
        data = dataclasses.asdict(self)
        data["triage_runs"]["needs_info_to_ready"] = self.triage_runs.needs_info_to_ready
        legacy = {
            k: data.pop(k)
            for k in ("inbox", "oldest_days", "awaiting_answer", "arrived_24h", "left_24h")
        }
        return {**legacy, "problem": self.problem, **data}


# --- reading git ------------------------------------------------------------------------------


def _git_log(root: pathlib.Path, *args: str, paths: Sequence[str] = (INBOX,)) -> list[str]:
    return run_git(root, "log", "--no-renames", "--relative", *args, "--", *paths).splitlines()


def _moment(epoch: str) -> dt.datetime:
    return dt.datetime.fromtimestamp(int(epoch), dt.timezone.utc)


def _pair(at: dt.datetime, sha: str, entries: Iterable[tuple[str, str, str]]) -> Iterator[Move]:
    """The moves of one commit: its deletes and adds of one id are a move, alone a delete or a filing."""
    gone = {brief: folder for status, folder, brief in entries if status == "D"}
    added = {brief: folder for status, folder, brief in entries if status == "A"}
    for brief in sorted(gone.keys() | added.keys()):
        source, target = gone.get(brief, NEW), added.get(brief, DELETED)
        if source != target:
            yield Move(brief, at, source, target, sha)


def _entry(line: str) -> tuple[str, str, str] | None:
    """(status, folder, id) of an add or delete of a brief directly inside a state folder."""
    status, _, path = line.partition("\t")
    parts = pathlib.PurePath(path).parts
    if status in ("A", "D") and len(parts) == 2 and parts[0] in TASK_DIRS and path.endswith(".md"):
        return status, parts[0], pathlib.PurePath(path).stem
    return None


def _moves(root: pathlib.Path, since: dt.datetime) -> list[Move]:
    """Every move committed since `since`, oldest first, from one `git log`."""
    lines = _git_log(
        root,
        f"--since={int(since.timestamp())}",
        "--name-status",
        f"--format={_COMMIT}%ct %H",
        paths=TASK_DIRS,
    )
    commits: list[tuple[dt.datetime, str, list[tuple[str, str, str]]]] = []
    for line in lines:
        if line.startswith(_COMMIT):
            epoch, _, sha = line[1:].partition(" ")
            commits.append((_moment(epoch), sha, []))
        elif (entry := _entry(line)) and commits:
            commits[-1][2].append(entry)
    return [m for at, sha, entries in reversed(commits) for m in _pair(at, sha, entries)]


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


# --- the oldest brief -------------------------------------------------------------------------


def _fields(path: pathlib.Path) -> dict[str, str]:
    try:
        return fm(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as e:
        raise DrainError(f"cannot read {path}: {e}") from e


def _created(path: pathlib.Path) -> dt.datetime | None:
    return parse_moment(_fields(path).get("created", ""))


def _awaits_answer(root: pathlib.Path, path: pathlib.Path) -> bool:
    """True when a `blockers:` entry names a question still open (its file is in blocked/).

    Such a brief waits on the owner, so ageing it would measure her, not the automation; once the
    question is answered and moved to done/ the brief ages again, which exposes one stuck after.
    """
    names = parse_list(_fields(path).get("blockers", ""))
    return any(
        QUESTION_ID.fullmatch(n) and (root / OPEN_QUESTIONS / f"{n}.md").exists() for n in names
    )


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


# --- one day ----------------------------------------------------------------------------------


def _unexplained_deletes(moves: Sequence[Move], briefs: Briefs) -> set[Move]:
    """Deletes from an open folder that no log, folder now, re-filing or same-commit merge accounts for."""
    refiled = {m.brief: i for i, m in enumerate(moves) if m.target != DELETED}
    return {
        m
        for i, m in enumerate(moves)
        if m.target == DELETED
        and m.source in OPEN_FOLDERS
        and m.brief not in briefs.recorded
        and not briefs.exists(m.brief)
        and refiled.get(m.brief, -1) < i
        and not merged_in_commit(briefs.root, m.commit, m.brief)
    }


def _net(moves: Iterable[Move], folder: str) -> int:
    """How many more briefs went into `folder` than out of it."""
    return sum((m.target == folder) - (m.source == folder) for m in moves)


def _ids(moves: Iterable[Move]) -> list[str]:
    return list(dict.fromkeys(m.brief for m in moves))


def _day(
    date: dt.date,
    moves: Sequence[Move],
    depth: dict[str, int],
    briefs: Briefs,
    bad: Collection[Move],
) -> Day:
    into_done = [m for m in moves if m.target == DONE]
    basis = {m.brief: briefs.basis(m.brief) for m in into_done}
    finished = [m for m in into_done if m.source in FINISHABLE]
    closed = [m for m in into_done if m.source in OPEN_FOLDERS]
    unanswered = _ids(m for m in closed if briefs.expired_unanswered(m.brief))
    return Day(
        date=date.isoformat(),
        inbox_end=depth[INBOX],
        ready_end=depth[READY],
        inbox_in=sum(m.target == INBOX for m in moves),
        inbox_out=dict(collections.Counter(m.target for m in moves if m.source == INBOX)),
        ready_in=sum(m.target == READY and m.source not in IN_FLIGHT for m in moves),
        done_in=dict(collections.Counter(m.source for m in into_done)),
        done_basis=dict(collections.Counter(basis[m.brief] for m in into_done)),
        ready_done=sum(basis[m.brief] not in NOT_THROUGHPUT for m in finished),
        ready_closed_other=sum(basis[m.brief] in NOT_THROUGHPUT for m in finished),
        done_without_reference=_ids(
            m
            for m in closed
            if m.brief not in unanswered
            and not briefs.left_done(m.brief)
            and not briefs.has_reference(m.brief)
        ),
        questions_expired_unanswered=unanswered,
        deleted_unexplained=_ids(m for m in moves if m in bad),
    )


def _days(
    moves: Sequence[Move],
    dates: Sequence[dt.date],
    tz: dt.tzinfo | None,
    root: pathlib.Path,
    briefs: Briefs,
) -> list[Day]:
    """One row per date, depths rebuilt backwards from the files now; the last date is today."""
    by_date = collections.defaultdict(list)
    for m in moves:
        by_date[m.at.astimezone(tz).date()].append(m)
    bad = _unexplained_deletes(moves, briefs)
    depth = {f: sum(1 for _ in (root / f).glob("*.md")) for f in (INBOX, READY)}
    rows: list[Day] = []
    for date in reversed(dates):
        rows.append(_day(date, by_date[date], dict(depth), briefs, bad))
        depth = {f: n - _net(by_date[date], f) for f, n in depth.items()}
    rows.reverse()
    rows[-1] = dataclasses.replace(rows[-1], partial=True)  # today has not ended
    return rows


# --- problems ---------------------------------------------------------------------------------


def _problems(
    complete: Sequence[Day], today: Sequence[Day], oldest_days: float, window_days: int
) -> list[str]:
    days = [*complete, *today]
    zero = sum(d.inbox_end == 0 for d in complete)
    arrived, done = sum(d.ready_in for d in complete), sum(d.ready_done for d in complete)
    unreferenced = _ids_of(days, "done_without_reference")
    unexplained = _ids_of(days, "deleted_unexplained")
    found = []
    if zero * 2 <= window_days:
        found.append(f"inbox ended above zero on {window_days - zero} of {window_days} days")
    if done < arrived:
        found.append(f"ready grew: {arrived} arrived, {done} reached done in {window_days} days")
    if oldest_days > MAX_OLDEST_DAYS:
        found.append(f"oldest inbox brief is {oldest_days} days old (limit {MAX_OLDEST_DAYS})")
    if unreferenced:
        found.append(
            f"{len(unreferenced)} moved to done with no reference to the work: {', '.join(unreferenced)}"
        )
    if unexplained:
        found.append(
            f"{len(unexplained)} deleted with no routing or closing record: {', '.join(unexplained)}"
        )
    return found


def _ids_of(days: Iterable[Day], attribute: str) -> list[str]:
    return list(dict.fromkeys(i for d in days for i in getattr(d, attribute)))


# --- measuring --------------------------------------------------------------------------------


def _midnight(date: dt.date, tz: dt.tzinfo | None) -> dt.datetime:
    return dt.datetime.combine(date, dt.time.min, tzinfo=tz).astimezone(tz)


def measure(
    root: pathlib.Path, now: dt.datetime | None = None, tz: dt.tzinfo | None = None
) -> Drain:
    """The drain over the last WINDOW_DAYS complete local days (in `tz`, default the machine's) and today."""
    now = now or dt.datetime.now(dt.timezone.utc)
    today = now.astimezone(tz).date()
    dates = [today - k * DAY for k in range(WINDOW_DAYS, -1, -1)]
    moves = [m for m in _moves(root, _midnight(dates[0], tz)) if m.at <= now]
    briefs = Briefs(root)
    rows = _days(moves, dates, tz, root, briefs)
    complete, partial = rows[:-1], rows[-1:]
    recent = [m for m in moves if m.at > now - DAY]
    inbox_files = sorted((root / INBOX).glob("*.md"))
    awaiting = {p for p in inbox_files if _awaits_answer(root, p)}
    oldest = _oldest_days(root, [p for p in inbox_files if p not in awaiting], now)
    return Drain(
        inbox=len(inbox_files),
        oldest_days=oldest,
        awaiting_answer=len(awaiting),
        arrived_24h=len({m.brief for m in recent if m.target == INBOX}),
        left_24h=len({m.brief for m in recent if m.source == INBOX}),
        problems=tuple(_problems(complete, partial, oldest, WINDOW_DAYS)),
        window_days=WINDOW_DAYS,
        days=tuple(rows),
        inbox_zero_days=sum(d.inbox_end == 0 for d in complete),
        ready_in_window=sum(d.ready_in for d in complete),
        ready_done_window=sum(d.ready_done for d in complete),
        ready_closed_other_window=sum(d.ready_closed_other for d in complete),
        questions_expired_unanswered=len(_ids_of(rows, "questions_expired_unanswered")),
        triage_runs=totals(root, {dt.date.fromisoformat(d.date) for d in complete}, tz),
    )


def _summary(r: Drain) -> str:
    return (
        f"inbox {r.inbox} ({r.awaiting_answer} awaiting an answer), oldest {r.oldest_days} days, arrived {r.arrived_24h}, left {r.left_24h} (24h); "
        f"inbox empty {r.inbox_zero_days}/{r.window_days} days, ready +{r.ready_in_window} "
        f"done {r.ready_done_window} (closed other {r.ready_closed_other_window}), "
        f"{r.questions_expired_unanswered} questions expired unanswered: {r.problem or 'ok'}"
    )


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Report whether work is flowing through the queue.")
    ap.add_argument("--root", default=None)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    root = pathlib.Path(a.root).expanduser() if a.root else resolve_root()
    try:
        result = measure(root)
    except DrainError as e:
        print(f"drain: {e}", file=sys.stderr)
        sys.exit(2)
    print(json.dumps(result.as_json(), indent=2) if a.json else _summary(result))
    sys.exit(0 if result.green else 1)


if __name__ == "__main__":
    main()  # pragma: no cover
