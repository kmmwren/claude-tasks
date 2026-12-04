#!/usr/bin/env python3
"""
daily_report.py: a Markdown report of what the queue did on one local day, from files alone.

  python -m scripts.daily_report --root PATH [--day YYYY-MM-DD] [--no-commit]

Sources: closed.jsonl (briefs moved to done, with the reason and evidence recorded), maintain/runs/
and the run logs (runs `maintain` started, with the cost when a log holds `claude -p --output-format
json` output), the briefs themselves (arrivals and promotions) and maintain/last-run/ (budget
refusals). Nothing is summarised by a model and nothing leaves the machine but git_sync's push.

The maintain tick calls `tick` once; with `[report] daily = true` in tasks.toml the first tick after
local midnight writes yesterday's report and later ticks that day find it and write nothing.

Stdlib only.
"""

import pathlib
import sys

# `python -m scripts.daily_report` starts outside scripts/, whose modules import each other flat.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import _compat  # noqa: E402, F401  - version guard; must run before the imports and annotations below

# isort: split
import argparse  # noqa: E402
import dataclasses  # noqa: E402
import datetime as dt  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
from collections.abc import Callable, Iterator, Mapping, Sequence  # noqa: E402
from typing import Any  # noqa: E402

from _concurrency import atomic_write  # noqa: E402
from _paths import TASK_DIRS, require_queue, warn  # noqa: E402
from config import load_config_or_defaults  # noqa: E402
from deps import brief_id, fm, read_briefs  # noqa: E402
from git_sync import SyncResult, sync_commit  # noqa: E402
from maintain_state import LAST_RUN_DIR, RUN_LOG_DIR, RUNS_DIR  # noqa: E402
from picks import state_dir  # noqa: E402

CALLER = "daily-report"
REPORT_DIR = "reports/daily"
LATEST = "latest.md"
MOVE_LOG = "closed.jsonl"
PROMOTED = "promoted"

Committer = Callable[..., SyncResult]
Clock = Callable[[], dt.datetime]


@dataclasses.dataclass(frozen=True)
class ReportSettings:
    """The `[report]` table of tasks.toml; off unless a queue turns it on."""

    daily: bool = False

    @classmethod
    def load(cls, root: pathlib.Path) -> "ReportSettings":
        table = load_config_or_defaults(root, CALLER).get("report", {})
        daily = table.get("daily", False) if isinstance(table, dict) else table
        if not isinstance(daily, bool):
            warn(f"[report] daily is not true or false ({daily!r}); using false", CALLER)
            return cls()
        return cls(daily)


@dataclasses.dataclass(frozen=True)
class Closure:
    """One brief that moved to done, with what the move recorded."""

    brief_id: str
    title: str
    reason: str
    evidence: str


@dataclasses.dataclass(frozen=True)
class Result:
    """What `claude -p --output-format json` printed at the end of a run."""

    cost_usd: float
    turns: int | None
    duration_ms: int | None
    outcome: str

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> "Result | None":
        cost = raw.get("total_cost_usd")
        if isinstance(cost, bool) or not isinstance(cost, int | float):
            return None
        outcome = "error" if raw.get("is_error") else str(raw.get("subtype") or "completed")
        return cls(
            float(cost), _count(raw.get("num_turns")), _count(raw.get("duration_ms")), outcome
        )


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


@dataclasses.dataclass(frozen=True)
class Run:
    """One wake `maintain` started: the brief, when, and how it ended."""

    brief_id: str
    at: dt.datetime
    outcome: str
    result: Result | None = None


@dataclasses.dataclass(frozen=True)
class Flow:
    arrived: int
    promoted: int
    done: int


@dataclasses.dataclass(frozen=True)
class Refusal:
    tier: str
    text: str


@dataclasses.dataclass(frozen=True)
class DayFacts:
    day: dt.date
    closures: tuple[Closure, ...]
    runs: tuple[Run, ...]
    flow: Flow
    refusals: tuple[Refusal, ...]


def on_day(stamp: str, day: dt.date) -> bool:
    """True when the ISO timestamp falls on `day` in local time."""
    try:
        return dt.datetime.fromisoformat(stamp).astimezone().date() == day
    except (ValueError, TypeError):
        return False


def _json_objects(path: pathlib.Path) -> Iterator[Mapping[str, Any]]:
    """Each JSON object on its own line of `path`; a missing file or a bad line yields nothing."""
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            yield row


@dataclasses.dataclass(frozen=True)
class BriefFacts:
    """What the day's report needs of one brief: its title and whether it arrived or was promoted that day."""

    ident: str
    title: str
    arrived: bool
    promoted: bool


def brief_facts(root: pathlib.Path, day: dt.date) -> tuple[BriefFacts, ...]:
    promoted = re.compile(rf"^{day.isoformat()}: {PROMOTED}\b", re.MULTILINE)
    found = []
    for folder in TASK_DIRS:
        for path, text in read_briefs(root / folder):
            fields = fm(text)
            found.append(
                BriefFacts(
                    brief_id(fields, path.stem),
                    fields.get("title", ""),
                    fields.get("created") == day.isoformat(),
                    promoted.search(text) is not None,
                )
            )
    return tuple(found)


def closures(root: pathlib.Path, day: dt.date, titles: Mapping[str, str]) -> tuple[Closure, ...]:
    rows = (r for r in _json_objects(root / MOVE_LOG) if r.get("to") == "done")
    return tuple(
        Closure(
            str(r.get("id", "")),
            titles.get(str(r.get("id", "")), ""),
            str(r.get("reason", "")),
            str(r.get("evidence", "")),
        )
        for r in rows
        if on_day(str(r.get("ts", "")), day)
    )


def result_in(log: str) -> Result | None:
    """The last JSON object in `log` that carries a cost; the log is a mix of launcher lines and output."""
    decoder = json.JSONDecoder()
    found = None
    for start in re.finditer(r"^\{", log, re.MULTILINE):
        try:
            raw, _ = decoder.raw_decode(log, start.start())
        except ValueError:
            continue
        found = (isinstance(raw, dict) and Result.from_json(raw)) or found
    return found


def exit_outcome(log: str) -> str:
    codes = re.findall(r"\(exit (\d+)\)", log)
    return f"exit {codes[-1]}" if codes else "outcome not recorded"


def _run(root: pathlib.Path, record: pathlib.Path, raw: Mapping[str, Any]) -> Run:
    ident = str(raw.get("key", "")).partition("|")[0]
    at = dt.datetime.fromisoformat(str(raw["at"]))
    try:
        log = (state_dir(root) / RUN_LOG_DIR / f"{record.stem}.log").read_text(errors="replace")
    except OSError:
        return Run(ident, at, "no log found")
    result = result_in(log)
    return Run(ident, at, result.outcome if result else exit_outcome(log), result)


def runs(root: pathlib.Path, day: dt.date) -> tuple[Run, ...]:
    started = []
    for record in sorted((root / RUNS_DIR).glob("*.json")):
        try:
            raw = json.loads(record.read_text())
            if on_day(str(raw["at"]), day):
                started.append(_run(root, record, raw))
        except (OSError, ValueError, KeyError, TypeError) as e:
            warn(f"ignoring unreadable {record} ({e})", CALLER)
    return tuple(sorted(started, key=lambda r: r.at))


def refusals(root: pathlib.Path, day: dt.date) -> tuple[Refusal, ...]:
    """Refusal lines in the day's tier records; an absent directory or field means none."""
    found: list[Refusal] = []
    for path in sorted((root / LAST_RUN_DIR).glob("*.json")):
        try:
            raw = json.loads(path.read_text())
            if not on_day(str(raw.get("at", "")), day):
                continue
            lines = (*raw.get("reports", ()), *raw.get("refusals", ()))
        except (OSError, ValueError, AttributeError, TypeError):
            continue
        found += (Refusal(path.stem, str(t)) for t in lines if "refus" in str(t).lower())
    return tuple(dict.fromkeys(found))


def collect(root: pathlib.Path, day: dt.date) -> DayFacts:
    briefs = brief_facts(root, day)
    titles = {b.ident: b.title for b in briefs}
    done = closures(root, day, titles)
    flow = Flow(sum(b.arrived for b in briefs), sum(b.promoted for b in briefs), len(done))
    return DayFacts(day, done, runs(root, day), flow, refusals(root, day))


def _plural(n: int, noun: str) -> str:
    return f"{n} {noun}" + ("" if n == 1 else "s")


def _closure_line(c: Closure) -> str:
    title = f": {c.title}" if c.title else ""
    evidence = f"; evidence: {c.evidence}" if c.evidence else ""
    return f"- `{c.brief_id}`{title} (reason: {c.reason}{evidence})"


def _run_cost(run: Run) -> str:
    r = run.result
    if r is None:
        return "cost not recorded"
    turns = None if r.turns is None else _plural(r.turns, "turn")
    minutes = None if r.duration_ms is None else f"{r.duration_ms / 60000:.1f} min"
    return ", ".join(p for p in (f"${r.cost_usd:.4f}", turns, minutes) if p)


def _run_line(run: Run) -> str:
    return f"- `{run.brief_id}` at {run.at.astimezone():%H:%M}: {run.outcome}; {_run_cost(run)}"


def _total_line(started: Sequence[Run]) -> str:
    costed = [r.result.cost_usd for r in started if r.result]
    if not costed:
        return "Total cost: cost not recorded"
    return f"Total cost: ${sum(costed):.4f} across {len(costed)} of {_plural(len(started), 'run')}"


def _section(heading: str, lines: Sequence[str], empty: str) -> list[str]:
    return ["", f"## {heading}", "", *(lines or [empty])]


def render(facts: DayFacts) -> str:
    run_lines = [_run_line(r) for r in facts.runs]
    flow = facts.flow
    lines = [
        f"# Queue report for {facts.day.isoformat()}",
        *_section(
            f"Done ({len(facts.closures)})",
            [_closure_line(c) for c in facts.closures],
            "Nothing reached done.",
        ),
        *_section(
            f"Maintain runs ({len(facts.runs)})",
            [*run_lines, "", _total_line(facts.runs)] if run_lines else [],
            "No maintain run started.",
        ),
        *_section(
            "Flow",
            [
                f"- arrived in inbox: {flow.arrived}",
                f"- promoted inbox to ready: {flow.promoted}",
                f"- reached done: {flow.done}",
            ],
            "",
        ),
        *_section(
            "Budget refusals",
            [f"- {r.tier}: {r.text}" for r in facts.refusals],
            "None recorded.",
        ),
    ]
    return "\n".join(lines) + "\n"


def build(root: pathlib.Path, day: dt.date) -> str:
    """The report for `day` as Markdown; a pure function of the queue's files."""
    return render(collect(root, day))


def report_path(root: pathlib.Path, day: dt.date) -> pathlib.Path:
    return root / REPORT_DIR / f"{day.isoformat()}.md"


def write(
    root: pathlib.Path, day: dt.date, commit: Committer | None = None, sync: bool = True
) -> bool:
    """Write the day's report and `latest.md`, then commit and push them; False when the commit deferred."""
    text = build(root, day)
    dated, latest = report_path(root, day), root / REPORT_DIR / LATEST
    for path in (dated, latest):
        atomic_write(path, text)
    if not sync:
        return True
    paths = [str(p.relative_to(root)) for p in (dated, latest)]
    result = (commit or sync_commit)(
        f"queue: daily report for {day.isoformat()}", root, paths=paths
    )
    return result is not SyncResult.DEFERRED


def yesterday(now: dt.datetime) -> dt.date:
    return now.astimezone().date() - dt.timedelta(days=1)


def tick(root: pathlib.Path, now: dt.datetime, commit: Committer | None = None) -> bool:
    """The maintain hook: write yesterday's report once when `[report] daily` is on; never raises."""
    try:
        day = yesterday(now)
        if not ReportSettings.load(root).daily or report_path(root, day).exists():
            return False
        return write(root, day, commit)
    except Exception as e:  # noqa: BLE001  - a report must never fail the tick that called it
        warn(f"daily report failed: {type(e).__name__}: {e}", CALLER)
        return False


def _parse_day(text: str) -> dt.date:
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a YYYY-MM-DD date") from None


def main(argv: list[str] | None = None, clock: Clock = dt.datetime.now) -> int:
    ap = argparse.ArgumentParser(description="Write the queue's report for one day.")
    ap.add_argument("--root", required=True, help="queue directory")
    ap.add_argument("--day", type=_parse_day, help="local day to report (default: yesterday)")
    ap.add_argument("--no-commit", action="store_true", help="write the files, skip git")
    a = ap.parse_args(argv)
    root = require_queue(pathlib.Path(a.root))
    day = a.day or yesterday(clock())
    ok = write(root, day, sync=not a.no_commit)
    print(report_path(root, day))
    return 0 if ok else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
