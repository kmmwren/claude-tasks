"""
route_judge.py: place the briefs the scores could not, by asking the `[routing] judge` command.

The command receives a JSON list of briefs on stdin (`id`, `title`, `status`, `text`, `candidates`)
and answers `{id: project | "generic" | "unsure"}` on stdout. A project the brief scored in moves it;
`generic` is recorded so it stays put and is not asked again. `unsure`, or a project that is not one
of the brief's candidates, is recorded as `alerted` and raised once. A judge that fails, times out,
answers nothing or leaves a brief out decides nothing, so the next tick asks again, and the brief is
alerted through the same ledger, at most once per `[triage] stale_days`. No judge configured: no-op.
"""

import dataclasses
import datetime
import json
import pathlib
import subprocess
import sys
from collections.abc import Iterator, Mapping, Sequence

from route_apply import apply_each
from route_plan import Plan
from route_score import Verdict
from route_state import ALERTED, GENERIC, Desk
from triage_alerts import (
    Alert,
    AlertLedger,
    AlertReason,
    Notifier,
    alert_text,
    session_alert_notifier,
    undelivered_text,
)
from triage_close import CloseRules

UNSURE = "unsure"
BATCH = 15
TIMEOUT_S = 600  # ten minutes: a judge command may run an LLM session over a batch
EXCERPT_CHARS = 1500
ROUTE_ALERT_STATE = "alerts.json"


def chunks(items: Sequence[Verdict], size: int = BATCH) -> Iterator[Sequence[Verdict]]:
    """A judge call carries a bounded number of briefs, so a long backlog never overruns its input."""
    return (items[i : i + size] for i in range(0, len(items), size))


def candidates_of(verdict: Verdict) -> list[str]:
    return [s.slug for s in verdict.scored]


def brief_json(verdict: Verdict, desk: Desk) -> dict[str, object]:
    brief = verdict.brief
    return {
        "id": brief.id,
        "title": brief.title,
        "status": brief.status,
        "text": brief.text[:EXCERPT_CHARS],
        "candidates": [
            {
                "project": slug,
                "names": list(route.names) if (route := desk.table.find(slug)) else [],
            }
            for slug in candidates_of(verdict)
        ],
    }


@dataclasses.dataclass(frozen=True)
class Reply:
    """What one call of the judge command said, or why it said nothing."""

    answers: Mapping[str, str] = dataclasses.field(default_factory=dict)
    error: str = ""

    @classmethod
    def ask(
        cls, argv: Sequence[str], briefs: Sequence[Mapping[str, object]], cwd: pathlib.Path
    ) -> "Reply":
        try:
            done = subprocess.run(
                argv,
                input=json.dumps(briefs),
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=TIMEOUT_S,
            )
        except (OSError, subprocess.TimeoutExpired) as err:
            return cls(error=f"{type(err).__name__}: {err}")
        if done.returncode != 0:
            tail = (done.stderr.strip().splitlines() or [""])[-1]
            return cls(error=f"exit {done.returncode}: {tail}")
        return cls.parse(done.stdout)

    @classmethod
    def parse(cls, stdout: str) -> "Reply":
        try:
            found = json.loads(stdout)
        except ValueError:
            return cls(error="its answer was not JSON")
        if not isinstance(found, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in found.items()
        ):
            return cls(error="its answer was not an object of id to project")
        if not found:
            return cls(error="it answered nothing")
        return cls(found)


@dataclasses.dataclass(frozen=True)
class JudgedBatch:
    """A batch's briefs by what the judge said: where each goes, which stay, which need a human."""

    moves: Mapping[str, tuple[str, ...]]
    generic: tuple[Verdict, ...]
    alerted: tuple[tuple[Verdict, Alert], ...]
    unanswered: tuple[Verdict, ...]

    @classmethod
    def of(cls, batch: Sequence[Verdict], reply: Reply) -> "JudgedBatch":
        moves: dict[str, list[str]] = {}
        generic: list[Verdict] = []
        alerted: list[tuple[Verdict, Alert]] = []
        unanswered: list[Verdict] = []
        for v in batch:
            said = reply.answers.get(v.brief.id, "").strip()
            if not said:
                unanswered.append(v)
            elif said in candidates_of(v):
                moves.setdefault(said, []).append(v.brief.id)
            elif said.lower() == GENERIC:
                generic.append(v)
            else:
                alerted.append((v, unplaced(v, said)))
        return cls(
            {p: tuple(ids) for p, ids in moves.items()},
            tuple(generic),
            tuple(alerted),
            tuple(unanswered),
        )


def unplaced(verdict: Verdict, said: str) -> Alert:
    brief = verdict.brief
    why = (
        "the judge was unsure"
        if said.lower() == UNSURE
        else f"the judge named {said!r}, which is none of its candidates"
    )
    return Alert(brief.id, brief.title, AlertReason.UNPLACED, f"{why}; place it by hand")


def failed_alert(verdict: Verdict, reply: Reply) -> Alert:
    brief = verdict.brief
    why = reply.error or "the judge left it out of its answer"
    return Alert(
        brief.id, brief.title, AlertReason.UNPLACED, f"no judgement: {why}; asked again next run"
    )


@dataclasses.dataclass(frozen=True)
class JudgeOutcome:
    """What one judge run did, for the tick report."""

    applied: tuple[str, ...] = ()
    generic: tuple[str, ...] = ()
    alerted: tuple[str, ...] = ()
    deferred: tuple[str, ...] = ()
    apply_failed: Mapping[str, str] = dataclasses.field(default_factory=dict)
    error: str = ""

    def plus(self, other: "JudgeOutcome") -> "JudgeOutcome":
        return JudgeOutcome(
            self.applied + other.applied,
            self.generic + other.generic,
            self.alerted + other.alerted,
            self.deferred + other.deferred,
            {**self.apply_failed, **other.apply_failed},
            self.error or other.error,
        )

    def to_json(self) -> dict[str, object]:
        found: dict[str, object] = {
            "applied": list(self.applied),
            "generic": list(self.generic),
            "alerted": list(self.alerted),
            "deferred": list(self.deferred),
            "apply_failed": dict(self.apply_failed),
        }
        return {**found, "error": self.error} if self.error else found


def judge_batch(desk: Desk, batch: Sequence[Verdict]) -> tuple[JudgeOutcome, list[Alert]]:
    """Asks once, records what was decided and copies what was placed; the alerts it wants raised come back."""
    reply = Reply.ask(desk.table.routing.judge, [brief_json(v, desk) for v in batch], desk.root)
    sorted_ = JudgedBatch.of(batch, reply)
    desk.decisions.record(
        [(v.brief, GENERIC) for v in sorted_.generic]
        + [(v.brief, ALERTED) for v, _ in sorted_.alerted]
    )
    failed = apply_each(desk, sorted_.moves)
    placed = tuple(i for ids in sorted_.moves.values() for i in ids if i not in failed)
    outcome = JudgeOutcome(
        applied=placed,
        generic=tuple(v.brief.id for v in sorted_.generic),
        alerted=tuple(a.brief_id for _, a in sorted_.alerted),
        deferred=tuple(v.brief.id for v in sorted_.unanswered),
        apply_failed=failed,
        error=reply.error,
    )
    alerts = [a for _, a in sorted_.alerted] + [failed_alert(v, reply) for v in sorted_.unanswered]
    return outcome, alerts


def raise_alerts(
    desk: Desk, alerts: Sequence[Alert], notifier: Notifier, today: datetime.date
) -> None:
    """One message for the run; a brief alerted within `stale_days` is held back, so a standing failure is not repeated."""
    ledger = AlertLedger(desk.ledger.dir, ROUTE_ALERT_STATE)
    if not alerts and not ledger.raised:
        return
    quiet = CloseRules.load(desk.root).stale_days
    due, _ = ledger.due(alerts, today, quiet)
    delivered = {a.brief_id for a in due} if due and notifier(alert_text(due, quiet)) else set()
    if due and not delivered:
        print(f"route: {undelivered_text(due)}", file=sys.stderr)
    ledger.save(alerts, delivered, today)


def judge(
    desk: Desk,
    plan: Plan,
    notifier: Notifier | None = None,
    today: datetime.date | None = None,
) -> JudgeOutcome:
    """Judge the plan's ambiguous briefs; a no-op without a configured judge or without ambiguous briefs."""
    if not desk.table.routing.judge or not plan.ambiguous:
        return JudgeOutcome()
    outcome = JudgeOutcome()
    alerts: list[Alert] = []
    for batch in chunks(plan.ambiguous):
        done, wanted = judge_batch(desk, batch)
        outcome, alerts = outcome.plus(done), alerts + wanted
    raise_alerts(desk, alerts, notifier or session_alert_notifier(), today or datetime.date.today())
    return outcome
