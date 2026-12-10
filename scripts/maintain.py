#!/usr/bin/env python3
"""
maintain.py: the one entry point that wakes due briefs, whatever triggers it.

  python scripts/maintain.py --tier laptop|cloud [--root PATH] [--skip-if-fresh MINUTES]

A tick reads its tier's last-run record and exits at once while it is younger than the tier's
interval. Otherwise it finds the briefs that are due (`not_before` passed or `wake_probe` clear),
skips those its tier cannot serve (`needs:`), claims each with a git-pushed lease, hands the claimed
brief to a detached headless run through the launcher, and records the tick. With `claim_ready = true`
it also claims ready/ briefs marked `autonomy: full`, best first. Every claim first passes the budget
(`maintain_budget.py`); a refusal is recorded as a `budget-refused` line and nothing is claimed. A LaunchAgent, a cloud
routine or a person can call it; nothing here assumes the laptop.

`--skip-if-fresh` widens that check to every tier's record, so a cloud routine stands down while the
laptop has ticked within the window; it prints `fresh, skipping` and writes nothing.

Report lines go to stdout, one per brief that needs a person: `overdue`, `overdue-needs-<cap>`.
A malformed brief or a failing probe warns and is skipped. The exit status is 0 for a clean tick or one
skipped because a run is fresh or another runner holds the lease, 75 (EX_TEMPFAIL) when the judgement
phase was deferred for want of credits, and 1 when hygiene failed, lapsed or was refused or the tick crashed.

Stdlib only.
"""

import _compat  # noqa: F401  - version guard; must run before the imports and annotations below

# isort: split
import argparse
import dataclasses
import datetime as dt
import functools
import itertools
import os
import pathlib
import socket
import sys
from collections.abc import Callable, Iterable, Iterator

from _paths import require_queue, resolve_root, warn
from claim import IN_PROGRESS, Claim, Claimer, Lease, Target
from deps import Brief, brief_id, done_ids, fm, read_briefs, unmet
from headless import Launch, ScriptLaunch, launcher_script, rank_table, spawn_detached
from hygiene import Engine, Hygiene, HygieneResult
from hygiene_lease import HygieneLeaser
from maintain_budget import Budget, CapacityCheck
from maintain_capacity import has_capacity, switch_home
from maintain_config import MaintainSettings, Tier
from maintain_report import Report, ReportKind
from maintain_state import LastRun, RunLedger
from picks import state_dir
from prioritise import rank
from readiness import brief_missing_fields
from wake import Due, MalformedWake, ProbeRunner, Reading, RunKey, Wake, ready_key

WAKE_FOLDERS = ("ready", "inbox")
CALLER = "claude-tasks-maintain"
ACTION_SKILL = "/claude-tasks:action-task"
SPAWN_REASON = "scheduled-wake"
RUN_LOG_DIR = "maintain-runs"
EX_TEMPFAIL = 75  # sysexits.h: skipped, the caller should retry later
EX_FAILED = 1
FAILING_REPORTS = frozenset(
    {ReportKind.HYGIENE_FAILED, ReportKind.HYGIENE_LAPSED, ReportKind.HYGIENE_REFUSED}
)

Clock = Callable[[], dt.datetime]
Spawn = Callable[..., int]
Probe = Callable[[str], Reading]


@dataclasses.dataclass(frozen=True)
class Candidate:
    """A brief this tier may claim now."""

    target: Target
    wake: Wake | None = None  # None: a ready brief with no wake, claimed under the ready source

    @property
    def reason(self) -> str:
        ident = self.target.brief_id
        if self.wake is None:
            return f"brief {ident} is ready and marked `autonomy: full`"
        return f"the wake {self.target.key} of brief {ident} is due"


@dataclasses.dataclass(frozen=True)
class TickResult:
    ran: bool
    claimed: tuple[str, ...] = ()
    reports: tuple[Report, ...] = ()
    deferred: tuple[str, ...] = ()

    @property
    def exit_status(self) -> int:
        """What a scheduler sees: failed, skipped to retry later, or fine (including skipped as fresh)."""
        if any(r.kind in FAILING_REPORTS for r in self.reports):
            return EX_FAILED
        return EX_TEMPFAIL if self.deferred else 0


def default_holder(tier: Tier) -> str:
    """Who a lease names: the tier, this host and this process."""
    return f"{tier.value}@{socket.gethostname().split('.')[0]}:{os.getpid()}"


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


@dataclasses.dataclass
class Scanner:
    """Finds the briefs a tick may claim and the ones it must report instead."""

    root: pathlib.Path
    settings: MaintainSettings
    tier: Tier
    probe: Probe
    reports: list[Report] = dataclasses.field(default_factory=list)

    def candidates(self, now: dt.datetime) -> Iterator[Candidate]:
        for folder in (*WAKE_FOLDERS, IN_PROGRESS):
            for path, text in read_briefs(self.root / folder):
                yield from self._candidate(folder, path, text, now)

    def _candidate(
        self, folder: str, path: pathlib.Path, text: str, now: dt.datetime
    ) -> Iterator[Candidate]:
        try:
            ident = brief_id(fm(text), path.stem)
            wake = Wake.parse(ident, text)
            if wake is not None and self._claimable(
                Brief(ident, folder, fm(text)), text, wake, now
            ):
                yield Candidate(Target(ident, folder, wake.key), wake)
        except (OSError, MalformedWake) as e:
            warn(f"skipping {path.name}: {e}", "maintain")

    @functools.cached_property
    def _done(self) -> set[str]:
        try:
            return done_ids(self.root)
        except OSError as e:
            warn(
                f"cannot read the queue ({e}); id dependencies count as unmet this tick", "maintain"
            )
            return set()

    def _claimable(self, brief: Brief, text: str, wake: Wake, now: dt.datetime) -> bool:
        if wake.lapsed(now):
            self.reports.append(
                Report(ReportKind.OVERDUE, wake.brief_id, "past valid_until; not run")
            )
            return False
        if not self._served(wake, now):
            return False
        if brief.status == IN_PROGRESS:
            return self._reclaimable(text, wake, now)
        return (
            wake.unattended
            and not unmet(brief, self._done, now.date())
            and not RunLedger(self.root).has(wake.key)
            and wake.due(now, self.probe) is Due.DUE
        )

    def _served(self, wake: Wake, now: dt.datetime) -> bool:
        """False when this tier lacks a capability the brief needs; the report asks for it once `escalate_after` passes."""
        missing = wake.missing(self.settings.tiers[self.tier].capabilities)
        if missing and wake.escalated(now):
            self.reports.extend(
                Report(ReportKind.OVERDUE_NEEDS, wake.brief_id, f"needs {cap}", cap)
                for cap in missing
            )
        return not missing

    def _reclaimable(self, text: str, wake: Wake, now: dt.datetime) -> bool:
        lease = Lease.from_fields(fm(text))
        if lease is None or lease.live(now, self.settings.lease_ttl):
            return False
        if lease.attempts >= self.settings.max_attempts:
            self.reports.append(
                Report(
                    ReportKind.EXHAUSTED,
                    wake.brief_id,
                    f"{lease.attempts} attempts, last held by {lease.holder}",
                )
            )
            return False
        return True


@dataclasses.dataclass
class ReadySource:
    """Ready briefs a tick may claim without a wake: `autonomy` exactly `full`, ready by the readiness gate, deps met, best first."""

    root: pathlib.Path

    def candidates(self, now: dt.datetime) -> Iterator[Candidate]:
        try:
            ranked = rank(self.root, today=now.astimezone().date())
        except (OSError, ValueError) as e:
            warn(f"cannot rank ready/ ({e}); no ready brief is claimed this tick", "maintain")
            return
        for row in ranked:
            if row["_actionable"]:
                yield from self._candidate(row["id"], self.root / "ready" / row["_file"])

    def _candidate(self, ident: str, path: pathlib.Path) -> Iterator[Candidate]:
        try:
            text = path.read_text()
            key = ready_key(ident, fm(text))
            if Wake.parse(ident, text) is None and self._claimable(key, text):
                yield Candidate(Target(ident, "ready", key))
        except (OSError, MalformedWake) as e:
            warn(f"skipping {path.name}: {e}", "maintain")

    def _claimable(self, key: RunKey, text: str) -> bool:
        return not brief_missing_fields(text) and not RunLedger(self.root).has(key)


@dataclasses.dataclass
class Maintainer:
    """One tier's tick over one queue."""

    root: pathlib.Path
    tier: Tier
    settings: MaintainSettings
    holder: str = ""
    clock: Clock = now_utc
    spawn: Spawn = spawn_detached
    probe: Probe | None = None
    claimer: Claimer | None = None
    launch: Launch | None = None
    engine: Engine | None = None
    capacity: CapacityCheck = has_capacity

    def tick(self) -> TickResult:
        """Run one tick, wake step then hygiene; returns at once, touching nothing, while the tier's last run is fresh."""
        now = self.clock()
        interval = self.settings.tiers[self.tier].interval
        last = LastRun.read(self.root, self.tier.value)
        if last is not None and last.fresh(now, interval):
            return TickResult(ran=False)
        result = self._work(now)
        try:
            result = self._with_hygiene(result, self._hygiene(now))
        finally:
            record = LastRun(self.tier.value, now, result.claimed, tuple(map(str, result.reports)))
            record.write(self.root, self.clock())
        return result

    @staticmethod
    def _with_hygiene(result: TickResult, hygiene: HygieneResult) -> TickResult:
        return dataclasses.replace(
            result,
            reports=(*result.reports, *hygiene.reports),
            deferred=tuple(p.value for p in hygiene.deferred),
        )

    def _claimer(self) -> Claimer:
        return self.claimer or Claimer(
            self.root, self.holder or default_holder(self.tier), self.settings.lease_ttl
        )

    def _hygiene(self, now: dt.datetime) -> HygieneResult:
        """The tidy-up steps after the wake step, under their own lease; a crash there never unrecords the wake step."""
        engine = self.engine or Engine.for_queue(self.root, self.clock)
        leaser = HygieneLeaser(self._claimer())
        return Hygiene(
            self.root,
            self.settings.hygiene_interval,
            engine,
            leaser,
            self.settings.deterministic_interval,
        ).run(now)

    def _work(self, now: dt.datetime) -> TickResult:
        if self.settings.max_claims == 0:
            return TickResult(
                ran=True
            )  # promotion-only: no scan, probe or missing-launcher warning
        launch = self.launch or _launcher(self.root)
        if launch is None:
            warn(
                "no launcher is configured ([rank] launcher or $CLAUDE_TASKS_LAUNCHER); nothing can be run",
                "maintain",
            )
            return TickResult(ran=True)
        claimer = self._claimer()
        if not claimer.refresh():
            warn(
                "could not bring the queue up to date with origin; working from the checkout as it is",
                "maintain",
            )
        scanner = Scanner(self.root, self.settings, self.tier, self.probe or ProbeRunner(self.root))
        due = list(
            scanner.candidates(now)
        )  # eager: the scan's reports are wanted even when no claim is allowed
        claimed, reports = self._claim_and_run(
            claimer, launch, itertools.chain(due, self._ready(now)), now
        )
        return TickResult(True, tuple(claimed), (*scanner.reports, *reports))

    def _ready(self, now: dt.datetime) -> Iterator[Candidate]:
        """Pulled lazily, so ranking ready/ is skipped when the budget refuses or the wakes fill the tick."""
        if self.settings.claim_ready:
            yield from ReadySource(self.root).candidates(now)

    def _budget(self) -> Budget:
        return Budget.build(self.root, self.settings.budget, switch_home(), self.capacity)

    def _claim_and_run(
        self, claimer: Claimer, launch: Launch, candidates: Iterable[Candidate], now: dt.datetime
    ) -> tuple[list[str], list[Report]]:
        claimed: list[str] = []
        reports: list[Report] = []
        budget, pending = self._budget(), iter(candidates)
        while len(claimed) < self.settings.max_claims:
            if refusal := budget.refusal(now):
                reports.append(Report(ReportKind.BUDGET_REFUSED, "claims", refusal))
                break
            if (candidate := next(pending, None)) is None:
                break
            claim = claimer.claim(candidate.target, now)
            report = self._after_claim(candidate, claim, launch)
            reports.append(report)
            if claim.won:
                claimed.append(candidate.target.brief_id)
        return claimed, [r for r in reports if r.kind is not ReportKind.CLAIMED]

    def _after_claim(self, candidate: Candidate, claim: Claim, launch: Launch) -> Report:
        ident = candidate.target.brief_id
        if not claim.won:
            return Report(ReportKind.NOT_CLAIMED, ident, claim.detail)
        try:
            self._spawn(candidate, launch)
        except OSError as e:
            return Report(
                ReportKind.SPAWN_FAILED,
                ident,
                f"{type(e).__name__}: {e}; the lease will lapse and it will be retried",
            )
        return Report(ReportKind.CLAIMED, ident, claim.detail)

    def _spawn(self, candidate: Candidate, launch: Launch) -> int:
        """Start the headless run for a published claim; the child outlives this tick."""
        ident = candidate.target.brief_id
        log = state_dir(self.root) / RUN_LOG_DIR / f"{candidate.target.key.slug}.log"
        env = {"CLAUDE_TASKS_DIR": str(self.root), "CLAUDE_ANY_CALLER": CALLER}
        args = (*self.settings.run_args, f"{ACTION_SKILL} {ident}\n\n{_context(candidate)}")
        return self.spawn(launch, args, SPAWN_REASON, log, self.root, env)


def _context(candidate: Candidate) -> str:
    return (
        f"This run was started by `maintain` because {candidate.reason}; "
        "the brief is already claimed and sits in in-progress/. "
        "Do the brief, then move it to done/ (or back with a log line saying what is left)."
    )


def _launcher(root: pathlib.Path) -> Launch | None:
    """The configured launcher script; the unattended run never falls back to bare `claude -p`."""
    script = launcher_script(rank_table(root).get("launcher"))
    return ScriptLaunch(str(script)) if script else None


def fresh_run(root: pathlib.Path, window: dt.timedelta, now: dt.datetime) -> LastRun | None:
    """The first tier's record younger than `window`, whichever tier wrote it."""
    records = (LastRun.read(root, tier.value) for tier in Tier)
    return next((r for r in records if r is not None and r.fresh(now, window)), None)


def positive_minutes(text: str) -> dt.timedelta:
    minutes = float(text)
    if minutes <= 0:
        raise argparse.ArgumentTypeError(f"{text} is not a positive number of minutes")
    return dt.timedelta(minutes=minutes)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Wake the briefs that are due, then record the tick.")
    ap.add_argument("--tier", required=True, choices=[t.value for t in Tier])
    ap.add_argument("--root", help="queue directory (default: the resolved queue)")
    ap.add_argument(
        "--skip-if-fresh",
        type=positive_minutes,
        metavar="MINUTES",
        help="exit 0 without running while any tier's last-run record is younger than this",
    )
    a = ap.parse_args(argv)
    root = require_queue(pathlib.Path(a.root) if a.root else resolve_root())
    if a.skip_if_fresh and (last := fresh_run(root, a.skip_if_fresh, now_utc())):
        print(f"fresh, skipping: {last.tier} ticked at {last.at:%H:%M}Z")
        return 0
    try:
        result = Maintainer(root, Tier(a.tier), MaintainSettings.load(root)).tick()
    except Exception as e:  # noqa: BLE001  - a scheduled tick reports and retries next time; it never crashes
        warn(f"tick failed: {type(e).__name__}: {e}", "maintain")
        return EX_FAILED
    for report in result.reports:
        print(report)
    return result.exit_status


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
