#!/usr/bin/env python3
"""
triage.py: keep the queue clean by collapsing bulk filings, promoting what passes the gate and closing what is done.

triage.py: keep the queue clean by collapsing bulk filings, promoting what passes the gate and closing what is done.

    triage.py promote [--llm] [--dry-run | --apply]    # default: dry run, no writes
    triage.py reopen <id>                              # put a brief triage closed back
    triage.py reopen-decided-drops [--apply]           # put back briefs closed on a drop Claude decided

Every inbox brief also gets a class (ready, needs-info, duplicate or drop) and a reason, in the
report; --apply logs them, and logs a correction when the owner has since moved a brief against
its class; a brief a model was asked about and left unanswered gets none and is counted as
unclassified. A brief that does not pass stays in the inbox exactly as it was; only evidence or a
fingerprinted duplicate closes one, and judgement raises an alert instead.

Stdlib only.
"""

import argparse
import collections
import dataclasses
import datetime
import json
import pathlib
import sys
from collections.abc import Collection, Iterable, Mapping, Sequence

from _paths import resolve_root
from class_log import BriefClass, ClassLog, Verdict
from fingerprint import index
from git_sync import SyncResult, sync_commit
from headless import TALLY, configured_launch, no_capacity, reset_capacity
from triage_alerts import (
    ALERT_STATE,
    Alert,
    AlertLedger,
    Notifier,
    alert_text,
    alerts_plan,
    refusal_alerts,
    session_alert_notifier,
    undelivered,
    undelivered_text,
    verdict_alerts,
)
from triage_brief import InboxBrief, load_folder, load_inbox
from triage_classify import (
    EXAMPLE_LIMIT,
    Call,
    ClassifyFn,
    classify,
    claude_classify,
    duplicate_map,
    fixed_calls,
    reconcile,
    unchecked_duplicate_map,
)
from triage_close import (
    MOVE_LOG,
    Applied,
    CloseRules,
    Move,
    capped,
    evidence_moves,
    plan_text,
    reopen,
    settle_moves,
    verdict_moves,
)
from triage_collapse import Collapse, apply_collapse, plan_collapses
from triage_decided_drops import decided_drops, reopen_all
from triage_decided_drops import plan_text as decided_drops_text
from triage_declare import declare_empty
from triage_drops import DropAsk, drop_move, drops_plan, plan_drops
from triage_enrich import Fill, PredictFn, claude_predict, claude_search
from triage_events import World
from triage_evidence import PrStates, cited_pulls
from triage_promote import (
    Gate,
    Promotion,
    SearchOutcome,
    Unsettled,
    answered,
    promote,
    record,
    rewrite,
)
from triage_quality import Finding, Quality, recheck
from triage_questions import Poster, question_store, store_poster, unposted
from triage_route import (
    Decision,
    InProcessRouter,
    PlanOnce,
    Router,
    routes_by_project,
    routes_plan,
)
from triage_runs import record_run
from triage_sources import LiveSources
from triage_unchecked import clear_checked, load_unchecked, repeat_moves

EX_TEMPFAIL = 75  # sysexits.h: temporary failure, the caller should retry later
SEARCH_BATCH = 5  # a searching call reads sources per brief, so it takes fewer briefs than a fill


@dataclasses.dataclass
class Report:
    inbox_before: int = 0
    ready_before: int = 0
    collapsed_groups: int = 0
    collapsed_children: int = 0
    promoted_as_filed: int = 0
    enrich_candidates: int = 0
    promoted_enriched: int = 0
    search_candidates: int = 0
    promoted_searched: int = 0
    moved_waiting: int = 0
    questions_asked: int = 0
    questions_posted: int = 0
    answers_folded: int = 0
    quality_held: dict[str, int] = dataclasses.field(default_factory=dict)
    drop_questions: list[DropAsk] = dataclasses.field(default_factory=list)
    search_unsettled: int = 0
    changed_underfoot: int = 0
    duplicates: int = 0
    ready_checked: int = 0
    corrections_logged: int = 0
    unclassified: int = 0
    classes: dict[str, int] = dataclasses.field(default_factory=dict)
    verdicts: list[dict[str, str]] = dataclasses.field(default_factory=list)
    moves: list[Move] = dataclasses.field(default_factory=list)
    closed: dict[str, int] = dataclasses.field(default_factory=dict)
    alerts: list[Alert] = dataclasses.field(default_factory=list)
    alerts_held: int = 0
    alerts_delivered: bool = False
    alert_notice: str = ""
    routes: list[Decision] = dataclasses.field(default_factory=list)
    routed: list[str] = dataclasses.field(default_factory=list)
    route_notice: str = ""
    closes_deferred: int = 0
    closes_changed_underfoot: int = 0
    closes_refused: int = 0
    inbox_after: int = 0
    ready_after: int = 0
    committed: bool = False
    declared_empty: int = 0
    held_for_fill: int = 0
    llm_calls: int = 0
    llm_failed: int = 0
    llm_skipped: int = 0


@dataclasses.dataclass(frozen=True)
class Options:
    root: pathlib.Path
    apply: bool
    gate: Gate
    predict: PredictFn | None
    batch_size: int
    jobs: int
    limit: int | None
    today: str
    classify: ClassifyFn | None = None
    search: PredictFn | None = None
    log: ClassLog | None = None
    rules: CloseRules = CloseRules()
    states: PrStates = dataclasses.field(default_factory=PrStates.offline)
    notify: Notifier = undelivered
    router: Router | None = None
    ask: Poster = unposted


def _count(root: pathlib.Path, folder: str) -> int:
    return sum(1 for _ in (root / folder).glob("*.md"))


def _plan_collapses(opts: Options, report: Report) -> list[Collapse]:
    plans = plan_collapses(load_inbox(opts.root), opts.root)
    report.collapsed_groups = len(plans)
    report.collapsed_children = sum(len(p.children) for p in plans)
    return plans


def _evidence(opts: Options, retired: Collection[str]) -> list[Move]:
    """Moves for briefs in inbox/ and ready/ whose evidence says they are finished."""
    folders = {
        "inbox": [b for b in load_inbox(opts.root) if b.id not in retired],
        "ready": load_folder(opts.root, "ready"),
    }
    opts.states.prefetch(p for briefs in folders.values() for b in briefs for p in cited_pulls(b))
    return [
        m for folder, briefs in folders.items() for m in evidence_moves(briefs, folder, opts.states)
    ]


@dataclasses.dataclass(frozen=True)
class Candidates:
    filed: list[Promotion]
    filled: list[Promotion]
    searched: SearchOutcome
    folds: list[Move] = dataclasses.field(default_factory=list)

    @property
    def waiting(self) -> list[Promotion]:
        return self.searched.waiting

    @property
    def promotions(self) -> list[Promotion]:
        return [*self.filed, *self.filled, *self.searched.promotions]


def _candidates(opts: Options, report: Report, skip: Collection[str]) -> Candidates:
    inbox = [b for b in load_inbox(opts.root) if b.id not in skip]
    filed = [p for p in map(opts.gate.as_filed, inbox) if p is not None]
    to_fill = [b for b in inbox if opts.gate.needs_fill(b)][: opts.limit]
    report.enrich_candidates = len(to_fill)
    filled = (
        opts.gate.enrich_all(to_fill, opts.predict, opts.batch_size, opts.jobs)
        if opts.predict
        else []
    )
    return _vet(opts, report, Candidates(filed, filled, _search(opts, report, inbox)))


def _vet(opts: Options, report: Report, found: Candidates) -> Candidates:
    """Keep the candidates with no quality defect, routed first; each held brief stays in the inbox with its reason."""
    if not found.promotions:
        return found
    quality = Quality.open(opts.root, opts.router)
    filed, filled, searched = (
        quality.vet(p) for p in (found.filed, found.filled, found.searched.promotions)
    )
    held = [*filed.held, *filled.held, *searched.held]
    _log_held(report, held)
    report.promoted_as_filed, report.promoted_enriched = len(filed.passed), len(filled.passed)
    report.promoted_searched = len(searched.passed)
    outcome = dataclasses.replace(found.searched, promotions=searched.passed)
    return Candidates(
        filed.passed, filled.passed, outcome, [*filed.folds, *filled.folds, *searched.folds]
    )


def _log_held(report: Report, held: Sequence[Finding]) -> None:
    report.quality_held = dict(collections.Counter(str(f.defect) for f in held))
    for f in held:
        print(f"triage: {f.brief.id}: held in inbox ({f.defect}): {f.detail}", file=sys.stderr)


def _search(opts: Options, report: Report, inbox: Sequence[InboxBrief]) -> SearchOutcome:
    """Search for the briefs that cite nothing live, within what `--limit` leaves after the fills."""
    left = None if opts.limit is None else max(0, opts.limit - report.enrich_candidates)
    to_search = [b for b in inbox if opts.gate.needs_search(b, opts.today)][:left]
    report.search_candidates = len(to_search)
    if not opts.search:
        return SearchOutcome()
    outcome = opts.gate.search_all(to_search, opts.search, SEARCH_BATCH, opts.jobs)
    report.promoted_searched = len(outcome.promotions)
    return outcome


def _record_unsettled(unsettled: Sequence[Unsettled], opts: Options, report: Report) -> list[str]:
    """Stamp each brief the search left, sending its question to Katherine; a dry run writes nothing."""
    sent = [u.posted(opts.ask) for u in unsettled] if opts.apply else list(unsettled)
    written = {u.brief.id for u in sent if opts.apply and record(u, opts.root, opts.today)}
    kept = [u for u in sent if not opts.apply or u.brief.id in written]
    report.search_unsettled = len(kept)
    report.questions_asked = sum(1 for u in kept if u.question)
    report.questions_posted = sum(1 for u in kept if u.blocker)
    report.changed_underfoot += len(unsettled) - len(kept)
    return sorted(written)


def _name_gaps(folded: Iterable[InboxBrief]) -> None:
    """Say what each folded brief still lacks, since the answer alone does not make it ready."""
    for brief in folded:
        if brief.missing:
            print(
                f"triage: {brief.id}: answer folded, still missing {', '.join(brief.missing)}",
                file=sys.stderr,
            )


def _fold_answers(opts: Options, report: Report) -> tuple[list[str], list[Move]]:
    """Bring each settled question's answer into the brief waiting on it, so the search takes it up.

    A brief she answered "drop" is not folded: it is returned as a move to close instead.
    """
    inbox = load_inbox(opts.root)
    drops = {m.brief_id: m for b in inbox if (m := drop_move(b, opts.root))}
    folds = [
        (b, f) for b in inbox if b.id not in drops and (f := answered(b, opts.root, opts.today))
    ]
    written = [b.id for b, f in folds if opts.apply and rewrite(b, f, opts.root)]
    _name_gaps(f for _, f in folds)
    report.answers_folded = len(written) if opts.apply else len(folds)
    return written, list(drops.values())


def _promote_all(promotions: Sequence[Promotion], opts: Options, report: Report) -> list[Promotion]:
    moved = [p for p in promotions if _promote_one(p, opts)]
    report.changed_underfoot = len(promotions) - len(moved)
    return moved


def _park_waiting(opts: Options, report: Report, waiting: Sequence[Promotion]) -> list[str]:
    """Move each brief held for an outside event to blocked/, where its blocker frees it; a dry run only counts."""
    if not opts.apply:
        report.moved_waiting = len(waiting)
        return []
    moved = [p for p in waiting if _promote_one(p, opts)]
    report.moved_waiting = len(moved)
    report.changed_underfoot += len(waiting) - len(moved)
    return [p.original.id for p in moved]


def _promote_one(p: Promotion, opts: Options) -> bool:
    try:
        return promote(p, opts.root, opts.today)
    except ValueError:
        return False


def _classify(
    opts: Options,
    report: Report,
    log: ClassLog,
    fixed: Mapping[str, Call],
    found: Sequence[Promotion],
    inbox: Sequence[InboxBrief],
) -> list[Verdict]:
    promoted = {p.original.id: p.reason for p in found}
    verdicts = classify(
        inbox,
        fixed,
        promoted,
        opts.classify,
        log.examples(EXAMPLE_LIMIT),
        opts.batch_size,
        opts.jobs,
        log.latest(),
    )
    report.unclassified = len(inbox) - len(verdicts)
    report.classes = dict(collections.Counter(v.cls.value for v in verdicts))
    report.verdicts = [
        {"id": v.brief_id, "class": v.cls.value, "reason": v.reason} for v in verdicts
    ]
    return verdicts


def _record(log: ClassLog, verdicts: Sequence[Verdict], moved: Collection[str]) -> None:
    """Log each verdict; a ready one only once its brief has actually moved."""
    for v in verdicts:
        if v.cls is not BriefClass.READY or v.brief_id in moved:
            log.record_verdict(v)


def _close(opts: Options, report: Report, planned: Sequence[Move]) -> Applied:
    """Make up to the cap's worth of `planned` moves and return the attempts; a dry run makes none."""
    selected, report.closes_deferred = capped(planned, opts.rules.max_moves)
    applied = (
        settle_moves(selected, opts.root, opts.today, opts.states) if opts.apply else Applied(())
    )
    shown = applied.landed if opts.apply else selected
    report.moves = list(shown)
    report.closed = dict(collections.Counter(str(m.reason) for m in shown))
    report.closes_changed_underfoot = len(selected) - len(shown)
    report.closes_refused = len(applied.refused)
    return applied


def _alert(opts: Options, report: Report, flagged: Sequence[Alert]) -> bool:
    """Raise one alert for the flagged briefs not alerted lately; True when the ledger was written."""
    today = datetime.date.fromisoformat(opts.today)
    ledger = AlertLedger(opts.root)
    due, held = ledger.due(flagged, today, opts.rules.stale_days)
    report.alerts, report.alerts_held = due, len(held)
    if not (opts.apply and due):
        return False
    report.alerts_delivered = opts.notify(alert_text(due, opts.rules.stale_days))
    if not report.alerts_delivered:
        report.alert_notice = undelivered_text(due)
        return False
    ledger.save(flagged, {a.brief_id for a in due}, today)
    return True


@dataclasses.dataclass(frozen=True)
class Standing:
    """What is left to act on once collapses and evidence closes are set aside."""

    verdicts: list[Verdict]
    inbox: dict[str, InboxBrief]
    dupes: Mapping[str, str]
    written: list[str]
    routable: list[InboxBrief]
    ready_repeats: Mapping[str, str]
    folds: list[Move] = dataclasses.field(default_factory=list)


def _ask_drops(opts: Options, report: Report, standing: Standing) -> tuple[list[str], set[str]]:
    """Ask Katherine about each model-suggested drop; returns the briefs written and those needing no alert.

    A drop the store did not take is left out of both, so it falls back to a session alert.
    """
    fresh = {b.id: b for b in load_inbox(opts.root)}
    plan = plan_drops(standing.verdicts, fresh)
    sent = [a.posted(fresh[a.brief_id], opts.ask) for a in plan.asks] if opts.apply else plan.asks
    kept = [
        a
        for a in sent
        if not opts.apply or (a.blocker and a.recorded(fresh[a.brief_id], opts.root, opts.today))
    ]
    report.drop_questions = kept
    written = [a.brief_id for a in kept] if opts.apply else []
    return written, {*plan.settled, *(a.brief_id for a in kept)}


def _declare(opts: Options, report: Report) -> list[str]:
    """Declare the briefs with no blockers; returns those written (none on a dry run)."""
    declarations = declare_empty(opts.root, opts.apply, opts.today)
    report.declared_empty, report.held_for_fill = len(declarations.declared), len(declarations.held)
    return list(declarations.declared) if opts.apply else []


def _collapse(opts: Options, report: Report) -> tuple[list[str], set[str]]:
    """Collapse bulk filings; returns the briefs written and the child ids now retired."""
    plans = _plan_collapses(opts, report)
    retired = {c.id for p in plans for c in p.children}
    plans_to_apply = plans if opts.apply else []
    written = [i for p in plans_to_apply for i in apply_collapse(p, opts.root, opts.today)]
    return written, retired


def _classify_and_promote(
    opts: Options, report: Report, log: ClassLog, retired: Collection[str], finished: Sequence[Move]
) -> Standing:
    finished_inbox = {m.brief_id for m in finished if m.source == "inbox"}
    groups = index(opts.root)
    dupes = duplicate_map(groups)
    fixed = fixed_calls(dupes, log.sent_back())
    report.duplicates = len(dupes)
    found = _candidates(opts, report, {*fixed, *finished_inbox})
    waiting = {p.original.id for p in found.waiting}
    inbox = [b for b in load_inbox(opts.root) if b.id not in {*finished_inbox, *waiting}]
    verdicts = _classify(opts, report, log, fixed, found.promotions, inbox)
    promoted = _promote_and_record(opts, report, log, verdicts, found.promotions)
    stamped = _record_unsettled(found.searched.unsettled, opts, report)
    parked = _park_waiting(opts, report, found.waiting)
    standing = [v for v in verdicts if v.brief_id not in retired]
    routable = _routable(found.promotions, promoted, opts.apply)
    ready_repeats = unchecked_duplicate_map(groups)
    return Standing(
        standing,
        {b.id: b for b in inbox},
        dupes,
        [*promoted, *stamped, *parked],
        routable,
        ready_repeats,
        found.folds,
    )


def _routable(
    candidates: Sequence[Promotion], promoted: Collection[str], apply: bool
) -> list[InboxBrief]:
    """The briefs to ask the router about: those promoted, or on a dry run those that would be."""
    return [p.candidate for p in candidates if not apply or p.original.id in promoted]


def _route(opts: Options, report: Report, standing: Standing) -> list[Decision]:
    """Ask the router about the promoted briefs; this decides and moves nothing."""
    if not (opts.router and standing.routable):
        return []
    plan = opts.router.plan()
    if plan is None:
        report.route_notice = "router unavailable; promoted briefs stay in the general queue"
        return []
    report.routes = plan.decide_all(standing.routable)
    return report.routes


def _apply_routes(opts: Options, report: Report, decisions: Sequence[Decision]) -> None:
    """Hand the router the briefs bound for projects after triage's own commit, then start the land."""
    if not (opts.apply and opts.router):
        return
    for project, ids in routes_by_project(decisions).items():
        if opts.router.apply(project, ids):
            report.routed += ids
        else:
            report.route_notice = f"router could not route to {project}; {len(ids)} stay in ready"
    if report.routed:
        opts.router.land()


def _promote_and_record(
    opts: Options,
    report: Report,
    log: ClassLog,
    verdicts: Sequence[Verdict],
    candidates: Sequence[Promotion],
) -> list[str]:
    """Promote the candidates, then log the verdicts; a dry run writes and logs nothing."""
    if not opts.apply:
        return []
    promoted = [p.original.id for p in _promote_all(candidates, opts, report)]
    _record(log, verdicts, promoted)
    return promoted


def _check_ready(opts: Options, report: Report, planned: Sequence[Move]) -> list[str]:
    """Mark the capture-filed ready briefs with no move pending as checked; a dry run marks none.

    Read afresh, since a merge in this run may have added to a survivor.
    """
    pending = {m.brief_id for m in planned}
    cleared = clear_checked(load_unchecked(opts.root), pending) if opts.apply else []
    report.ready_checked = len(cleared)
    return cleared


def _alert_and_commit(
    opts: Options,
    report: Report,
    touched: list[str],
    applied: Applied,
    standing: Standing,
    no_alert: Collection[str],
) -> None:
    today = datetime.date.fromisoformat(opts.today)
    alertable = [v for v in standing.verdicts if v.brief_id not in no_alert]
    flagged = verdict_alerts(alertable, standing.inbox, opts.rules, today)
    flagged += refusal_alerts(applied.refused)
    alerted = _alert(opts, report, flagged)
    report.committed = (bool(touched) or alerted) and (
        sync_commit(
            f"triage: collapse {report.collapsed_children} into {report.collapsed_groups}, "
            f"promote {report.promoted_as_filed + report.promoted_enriched + report.promoted_searched} "
            f"inbox briefs to ready, ask {report.questions_asked + len(report.drop_questions)}, fold {report.answers_folded}, "
            f"wait {report.moved_waiting}, "
            f"close {len(applied.landed)}, alert {len(report.alerts) if alerted else 0}",
            opts.root,
            ids=sorted(set(touched)),
            paths=[*([MOVE_LOG] if applied.landed else []), *([ALERT_STATE] if alerted else [])],
        )
        is not SyncResult.DEFERRED
    )


def _unique(moves: Sequence[Move]) -> list[Move]:
    """One move per brief, the first planned: two rules may both fold the same repeat."""
    first: dict[str, Move] = {}
    for m in moves:
        first.setdefault(m.brief_id, m)
    return list(first.values())


def run(opts: Options) -> Report:
    opts = dataclasses.replace(opts, router=_planning(opts.router))
    log = opts.log or ClassLog(opts.root)
    report = Report(_count(opts.root, "inbox"), _count(opts.root, "ready"))
    report.corrections_logged = len(reconcile(opts.root, log)) if opts.apply else 0
    touched, retired = _collapse(opts, report)
    touched += _declare(opts, report)
    folded, dropped = _fold_answers(opts, report)
    touched += folded
    finished = [*dropped, *_evidence(opts, {*retired, *(m.brief_id for m in dropped)})]
    standing = _classify_and_promote(opts, report, log, retired, finished)
    touched += standing.written
    asked, no_alert = _ask_drops(opts, report, standing)
    touched += asked
    dupe_moves = verdict_moves(standing.verdicts, standing.inbox, standing.dupes)
    unchecked = load_unchecked(opts.root)
    ready_moves = repeat_moves(unchecked, standing.ready_repeats, {m.brief_id for m in finished})
    planned = _unique([*finished, *dupe_moves, *ready_moves, *standing.folds])
    applied = _close(opts, report, planned)
    touched += applied.touched
    touched += _check_ready(opts, report, planned)
    routing = _route(opts, report, standing)
    _alert_and_commit(opts, report, touched, applied, standing, no_alert)
    _apply_routes(opts, report, routing)
    report.inbox_after, report.ready_after = _count(opts.root, "inbox"), _count(opts.root, "ready")
    if opts.apply:
        record_run(opts.root, report)  # drain.py sums these to show what triage did over the week
    return report


def _progress(predict: PredictFn) -> PredictFn:
    def logged(briefs: Sequence[InboxBrief]) -> Mapping[str, Fill]:
        fills = predict(briefs)
        print(
            f"batch {briefs[0].id}..: {len(fills)}/{len(briefs)} filled",
            file=sys.stderr,
            flush=True,
        )
        return fills

    return logged


def _reopen(ap: argparse.ArgumentParser, brief_id: str | None, root: pathlib.Path) -> None:
    if not brief_id:
        ap.error("reopen needs a brief id")
    try:
        folder = reopen(brief_id, root, datetime.date.today().isoformat())
    except ValueError as err:
        print(f"error: {err}", file=sys.stderr)
        sys.exit(1)
    sync_commit(f"triage: reopen {brief_id}", root, ids=[brief_id], paths=[MOVE_LOG])
    print(f"{brief_id} -> {folder}/")


def _reopen_decided_drops(args: argparse.Namespace, root: pathlib.Path) -> None:
    drops = decided_drops(root)
    print(decided_drops_text(drops))
    if not args.apply:
        return
    today = datetime.date.today().isoformat()
    done = reopen_all(drops, root, today, question_store())
    ids = [i for d in done for i in (d.brief_id, d.question_id)]
    sync_commit(f"triage: reopen {len(done)} decided drops", root, ids=ids, paths=[MOVE_LOG])
    print(f"reopened {len(done)} of {len(drops)}")


def _add_mode(ap: argparse.ArgumentParser) -> None:
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write and commit (default: dry run)")
    mode.add_argument(
        "--dry-run", action="store_true", help="print the planned closes and alerts; writes nothing"
    )


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Collapse, promote and close inbox briefs.")
    ap.add_argument("command", choices=["promote", "reopen", "reopen-decided-drops", "recheck"])
    ap.add_argument("brief_id", nargs="?", help="the brief `reopen` puts back")
    ap.add_argument("--root", type=pathlib.Path)
    _add_mode(ap)
    ap.add_argument("--llm", action="store_true", help="fill missing fields with claude -p")
    ap.add_argument("--model", default="sonnet")
    ap.add_argument("--batch-size", type=int, default=15)
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument(
        "--limit", type=int, help="fill or search at most this many briefs between them"
    )
    return ap


@dataclasses.dataclass(frozen=True)
class LlmCalls:
    predict: PredictFn | None = None
    classify: ClassifyFn | None = None
    search: PredictFn | None = None


def _llm_calls(args: argparse.Namespace, root: pathlib.Path) -> LlmCalls:
    """The fill, classify and search calls when `--llm` is set, all on the queue's configured launcher."""
    if not args.llm:
        return LlmCalls()
    launch = configured_launch(root)
    return LlmCalls(
        _progress(claude_predict(args.model, launch=launch)),
        claude_classify(args.model, launch=launch),
        _progress(claude_search(args.model, launch=launch)),
    )


def _planning(router: Router | None) -> Router | None:
    """The router asked for its plan once per run, whichever step reads it first."""
    return router if router is None or isinstance(router, PlanOnce) else PlanOnce(router)


def _recheck(opts: Options) -> None:
    """Re-judge the briefs already in ready/; with `--apply` fold the repeats, which is the one defect it settles."""
    found = recheck(opts.root, opts.router)
    print(found.text())
    if not opts.apply:
        return
    selected, _ = capped(found.folds, opts.rules.max_moves)
    applied = settle_moves(selected, opts.root, opts.today, opts.states)
    sync_commit(
        f"triage: recheck folds {len(applied.landed)} repeated ready briefs",
        opts.root,
        ids=sorted(set(applied.touched)),
        paths=[MOVE_LOG] if applied.landed else [],
    )
    print(f"folded {len(applied.landed)} of {len(found.folds)} repeats")


def _options(args: argparse.Namespace, root: pathlib.Path) -> Options:
    states = PrStates()
    today = datetime.date.today().isoformat()
    world = World(root, datetime.date.fromisoformat(today), states)
    live = LiveSources(root, prs=states)
    gate = Gate(live, world, live.unverified)
    calls = _llm_calls(args, root)
    base = Options(
        root, args.apply, gate, calls.predict, args.batch_size, args.jobs, args.limit, today
    )
    return dataclasses.replace(
        base,
        classify=calls.classify,
        search=calls.search,
        rules=CloseRules.load(root),
        states=states,
        notify=session_alert_notifier(),
        router=InProcessRouter(root),
        ask=store_poster(),
    )


def _tally(report: Report) -> None:
    report.llm_calls, report.llm_failed, report.llm_skipped = (
        TALLY.calls,
        TALLY.failed,
        TALLY.skipped,
    )
    if no_capacity():
        print(f"inbox-triage: no headless capacity; skipped {TALLY.skipped} calls", file=sys.stderr)


def main(argv: list[str] | None = None) -> None:
    ap = _parser()
    args = ap.parse_args(argv)
    root = args.root or resolve_root()
    if args.command == "reopen":
        return _reopen(ap, args.brief_id, root)
    if args.command == "reopen-decided-drops":
        return _reopen_decided_drops(args, root)
    reset_capacity()  # a latch lasts the process, so queues run in it share one
    opts = _options(args, root)
    if args.command == "recheck":
        return _recheck(opts)
    report = run(opts)
    _tally(report)
    if args.dry_run:
        print(plan_text(report.moves, report.closes_deferred, opts.rules.max_moves))
        print(drops_plan(report.drop_questions))
        print(alerts_plan(report.alerts, report.alerts_held))
        print(routes_plan(report.routes))
    else:
        print(json.dumps(dataclasses.asdict(report), indent=2))
    if no_capacity():
        # A scheduler tells "skipped, retry later" from "ran clean" and from "failed" by this status.
        sys.exit(EX_TEMPFAIL)
    if TALLY.all_failed:
        # A scheduled run that fills nothing still looked healthy; failing lets the watchdog see it.
        sys.exit(f"inbox-triage: all {TALLY.calls} headless claude calls failed")


if __name__ == "__main__":
    main()  # pragma: no cover
