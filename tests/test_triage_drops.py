"""Tests for triage_drops.py: a model-suggested drop is a question to Katherine, and only her answer closes it."""

import dataclasses
import json
import pathlib

import drain
import pytest
import triage
from class_log import BriefClass, Verdict
from git_sync import SyncResult
from triage_brief import NOTES, InboxBrief
from triage_close import Reason
from triage_drops import HER_CALL_TAG, DropAsk, drop_move, drops_plan, plan_drops
from triage_questions import Asked

from tests.queue_helpers import inbox_text, make_inbox

BC = BriefClass
TODAY = "2026-12-03"
LATER = "2026-12-10"
REASON = "raw Marvin capture with no goal or criteria"


@pytest.fixture(autouse=True)
def committed(monkeypatch):
    calls = []
    monkeypatch.setattr(
        triage,
        "sync_commit",
        lambda msg, root, ids, paths=(): (
            calls.append((msg, sorted(ids), list(paths))) or SyncResult.COMMITTED
        ),
    )
    return calls


class Store:
    """A question store that files each question as an open brief in blocked/, as the real one does."""

    def __init__(self, root: pathlib.Path, works: bool = True) -> None:
        self.root, self.works, self.asked = root, works, []

    def __call__(self, brief: InboxBrief, question: str) -> str | None:
        if not self.works:
            return None
        self.asked.append((brief.id, question))
        blocker = f"q-{len(self.asked):012d}"
        self.file(blocker, "blocked", "open", "")
        return blocker

    def file(self, blocker: str, folder: str, outcome: str, answer: str) -> None:
        (self.root / folder).mkdir(exist_ok=True)
        (self.root / folder / f"{blocker}.md").write_text(
            f"---\nid: {blocker}\ntype: question\noutcome: {outcome}\n---\n\n"
            f"## Question\n\nDrop it?\n\n## Default answer\n\ndrop\n\n## Answer\n\n{answer}\n\n"
        )

    def answer(self, blocker: str, text: str, outcome: str = "answered") -> None:
        (self.root / "blocked" / f"{blocker}.md").unlink()
        self.file(blocker, "done", outcome, text)


class Bell:
    def __init__(self) -> None:
        self.texts: list[str] = []

    def __call__(self, text: str) -> bool:
        self.texts.append(text)
        return True


def _queue(tmp_path):
    return make_inbox(tmp_path, {"junk": inbox_text("junk", blocked_by="[]")})


def _opts(root, store, apply=True, today=TODAY):
    classify = lambda briefs, examples: {  # noqa: E731
        b.id: triage.Call(BC.DROP, REASON) for b in briefs
    }
    base = triage.Options(
        root,
        apply,
        triage.Gate(lambda source: False),
        None,
        batch_size=5,
        jobs=1,
        limit=None,
        today=today,
    )
    return dataclasses.replace(base, classify=classify, ask=store, notify=Bell())


def test_a_drop_is_posted_to_the_store_and_its_brief_waits_on_the_question(tmp_path):
    root = _queue(tmp_path)
    store = Store(root)
    report = triage.run(_opts(root, store))
    [(brief_id, question)] = store.asked
    assert brief_id == "junk"
    assert question.splitlines() == [
        "Drop inbox brief `junk` (Title of junk)?",
        "[her-call: domain]",
        f"Recommendation: drop, {REASON}",
    ]
    text = (root / "inbox" / "junk.md").read_text()
    assert "blockers: [q-000000000001]" in text
    assert "- Asked 2026-12-03 (q-000000000001): Drop inbox brief `junk` (Title of junk)?" in text
    assert [a.brief_id for a in report.drop_questions] == ["junk"] and report.alerts == []


def test_a_posted_drop_raises_no_session_alert_and_reaches_drain_as_awaiting_an_answer(tmp_path):
    root = _queue(tmp_path)
    opts = _opts(root, Store(root))
    triage.run(opts)
    assert opts.notify.texts == [] and not (root / ".triage-alerts.json").exists()
    assert drain._awaits_answer(root, root / "inbox" / "junk.md")


def test_a_second_run_does_not_ask_again_while_the_question_is_open(tmp_path):
    root = _queue(tmp_path)
    store = Store(root)
    triage.run(_opts(root, store))
    again = triage.run(_opts(root, store, today=LATER))
    assert len(store.asked) == 1 and again.drop_questions == [] and again.alerts == []


def test_a_dry_run_lists_the_question_and_posts_nothing(tmp_path):
    root = _queue(tmp_path)
    store = Store(root)
    before = (root / "inbox" / "junk.md").read_text()
    report = triage.run(_opts(root, store, apply=False))
    assert [a.brief_id for a in report.drop_questions] == ["junk"] and store.asked == []
    assert (root / "inbox" / "junk.md").read_text() == before
    assert drops_plan(report.drop_questions).splitlines() == [
        "1 drop questions to ask (briefs stay until she answers)",
        f"  junk: {REASON}",
    ]


def test_a_store_that_takes_nothing_falls_back_to_the_session_alert(tmp_path):
    root = _queue(tmp_path)
    opts = _opts(root, Store(root, works=False))
    report = triage.run(opts)
    [text] = opts.notify.texts
    assert "model-suggested drop (1):" in text and f"- junk: Title of junk ({REASON})" in text
    assert (
        report.drop_questions == [] and "blockers:" not in (root / "inbox" / "junk.md").read_text()
    )


def _asked_and_answered(tmp_path, text, outcome="answered"):
    root = _queue(tmp_path)
    store = Store(root)
    triage.run(_opts(root, store))
    store.answer("q-000000000001", text, outcome)
    return root, store


def test_an_answer_of_drop_closes_the_brief_with_her_question_as_the_evidence(tmp_path):
    root, store = _asked_and_answered(tmp_path, "Drop it, it is noise.")
    report = triage.run(_opts(root, store, today=LATER))
    assert not (root / "inbox" / "junk.md").exists()
    text = (root / "done" / "junk.md").read_text()
    assert "closed_reason: wont-do" in text
    assert "closed_evidence: q-000000000001: she answered drop" in text
    assert "closed_from: inbox" in text
    assert report.closed == {"wont-do": 1} and len(store.asked) == 1


def test_a_close_on_her_drop_is_logged_and_one_command_puts_it_back(tmp_path):
    root, store = _asked_and_answered(tmp_path, "drop")
    triage.run(_opts(root, store, today=LATER))
    [row] = [json.loads(line) for line in (root / "closed.jsonl").read_text().splitlines()]
    assert (row["id"], row["from"], row["to"], row["reason"]) == (
        "junk",
        "inbox",
        "done",
        "wont-do",
    )
    assert triage.reopen("junk", root, LATER) == "inbox"
    assert (root / "inbox" / "junk.md").exists()
    triage.run(_opts(root, store, today="2026-12-17"))
    assert (root / "inbox" / "junk.md").exists() and not (root / "done" / "junk.md").exists()


def test_the_commit_names_the_dropped_brief_and_the_move_log(tmp_path, committed):
    root, store = _asked_and_answered(tmp_path, "drop")
    committed.clear()
    triage.run(_opts(root, store, today=LATER))
    [(message, ids, paths)] = committed
    assert ids == ["junk"] and "closed.jsonl" in paths and "close 1" in message


@pytest.mark.parametrize("answer", ["keep", "Don't drop this", "Dropping that is wrong"])
def test_any_other_answer_is_folded_into_the_brief_and_nothing_is_closed(tmp_path, answer):
    root, store = _asked_and_answered(tmp_path, answer)
    report = triage.run(_opts(root, store, today=LATER))
    text = (root / "inbox" / "junk.md").read_text()
    assert f"- Answered {LATER} (q-000000000001): {answer}" in text
    assert report.answers_folded == 1 and report.closed == {}
    assert not (root / "done" / "junk.md").exists() and not (root / "closed.jsonl").exists()


def test_a_kept_brief_is_not_asked_about_again_nor_alerted(tmp_path):
    root, store = _asked_and_answered(tmp_path, "keep")
    opts = _opts(root, store, today=LATER)
    triage.run(opts)
    again = triage.run(dataclasses.replace(opts, today="2026-12-17"))
    assert len(store.asked) == 1 and again.alerts == [] and opts.notify.texts == []


def test_a_question_that_expired_on_its_default_is_not_her_answer(tmp_path):
    root, store = _asked_and_answered(tmp_path, "drop, " + REASON, outcome="expired")
    report = triage.run(_opts(root, store, today=LATER))
    assert (root / "inbox" / "junk.md").exists() and not (root / "done" / "junk.md").exists()
    assert report.answers_folded == 1 and report.closed == {}


def test_an_expired_drop_question_is_asked_again_so_the_brief_never_sits_unseen(tmp_path):
    root, store = _asked_and_answered(tmp_path, "drop, " + REASON, outcome="expired")
    report = triage.run(_opts(root, store, today=LATER))
    text = (root / "inbox" / "junk.md").read_text()
    assert f"- Expired unanswered, default taken {LATER} (q-000000000001)" in text
    assert len(store.asked) == 2 and [a.brief_id for a in report.drop_questions] == ["junk"]
    assert "blockers: [q-000000000002]" in text and report.alerts == []


def test_a_dry_run_plans_the_close_on_her_drop_and_moves_nothing(tmp_path):
    root, store = _asked_and_answered(tmp_path, "drop")
    report = triage.run(_opts(root, store, apply=False, today=LATER))
    assert [(m.brief_id, m.reason) for m in report.moves] == [("junk", Reason.DROPPED)]
    assert (root / "inbox" / "junk.md").exists() and not (root / "closed.jsonl").exists()


def test_a_claimed_brief_is_not_closed_on_her_drop(tmp_path):
    root, store = _asked_and_answered(tmp_path, "drop")
    path = root / "inbox" / "junk.md"
    path.write_text(path.read_text().replace("status: inbox", "status: inbox\nassignee: me", 1))
    triage.run(_opts(root, store, today=LATER))
    assert path.exists() and not (root / "done" / "junk.md").exists()


def _brief(tmp_path, notes_extra="", extra=""):
    text = inbox_text("junk", blocked_by="[]", extra=extra)
    return InboxBrief(tmp_path / "junk.md", text + notes_extra)


def _verdict(cls=BC.DROP, reason="  raw\ncapture "):
    return Verdict("junk", cls, reason, "Title of junk")


def test_only_an_eligible_unasked_drop_is_planned_and_its_reason_is_flattened(tmp_path):
    brief = _brief(tmp_path)
    plan = plan_drops([_verdict()], {"junk": brief})
    assert plan.asks == [DropAsk("junk", "Title of junk", "raw capture")] and not plan.settled


@pytest.mark.parametrize("cls", [BC.NEEDS_INFO, BC.READY, BC.DUPLICATE])
def test_other_verdicts_plan_nothing(tmp_path, cls):
    plan = plan_drops([_verdict(cls)], {"junk": _brief(tmp_path)})
    assert plan.asks == [] and not plan.settled


def test_a_claimed_reopened_or_missing_brief_plans_nothing(tmp_path):
    claimed = _brief(tmp_path, extra="assignee: me\n")
    assert plan_drops([_verdict()], {"junk": claimed}).asks == []
    assert plan_drops([_verdict()], {}).asks == []


def test_a_brief_already_waiting_on_a_question_is_settled_not_asked(tmp_path):
    waiting = _brief(tmp_path, extra="blockers: [q-a]\n")
    plan = plan_drops([_verdict()], {"junk": waiting})
    assert plan.asks == [] and plan.settled == {"junk"}


def test_a_missing_reason_is_said_so(tmp_path):
    [ask] = plan_drops([_verdict(reason="")], {"junk": _brief(tmp_path)}).asks
    assert ask.reason == "no reason given"


@pytest.mark.parametrize(
    ("answer", "outcome", "drops"),
    [
        ("drop", "answered", True),
        ("Drop it", "answered", True),
        ("  drop, raw capture", "answered", True),
        ("DECIDED: drop. Artifacts are off", "answered", True),
        ("DECIDED: keep, drop later", "answered", False),
        ("keep", "answered", False),
        ("don't drop", "answered", False),
        ("dropping", "answered", False),
        ("drop", "decided", False),
        ("(a) drop it as stale", "decided", False),
        ("(a) drop it as stale", "answered", True),
        ("B: drop", "answered", True),
        ("a drop in coverage", "answered", False),
        ("drop", "expired", False),
        ("drop", "superseded", False),
        ("drop", "", False),
    ],
)
def test_only_her_answer_of_drop_counts(tmp_path, answer, outcome, drops):
    Store(tmp_path).file("q-x", "done", outcome, answer)
    assert Asked.read(tmp_path, "q-x").drops is drops


def test_an_open_or_vanished_question_never_drops(tmp_path):
    Store(tmp_path).file("q-open", "blocked", "answered", "drop")
    assert not Asked.read(tmp_path, "q-open").drops and not Asked.read(tmp_path, "q-gone").drops


def test_drop_move_names_the_answered_question(tmp_path):
    Store(tmp_path).file("q-x", "done", "answered", "drop")
    brief = _brief(tmp_path, extra="blockers: [q-other, q-x]\n")
    move = drop_move(brief, tmp_path)
    assert move is not None and move.detail == "q-x: she answered drop"
    assert (move.reason, move.source, move.wont_do) == (Reason.DROPPED, "inbox", move.detail)
    assert drop_move(_brief(tmp_path), tmp_path) is None


def test_a_drop_answer_already_folded_into_the_notes_still_closes_the_brief(tmp_path):
    Store(tmp_path).file("q-5ea4c4", "done", "answered", "DECIDED: drop. Out of scope")
    folded = "- Answered 2026-12-03 (q-5ea4c4): DECIDED: drop. Out of scope"
    move = drop_move(_brief(tmp_path).with_note(folded), tmp_path)
    assert move is not None and move.detail == "q-5ea4c4: she answered drop"


def test_a_search_question_answered_decided_drop_closes_the_brief(tmp_path):
    root, store = _asked_and_answered(tmp_path, "DECIDED: drop. Out of scope")
    report = triage.run(_opts(root, store, today=LATER))
    assert not (root / "inbox" / "junk.md").exists() and report.closed == {"wont-do": 1}


def test_a_drop_question_is_posted_as_her_call_so_the_store_never_decides_it():
    ask = DropAsk("junk", "Title of junk", REASON)
    assert HER_CALL_TAG in ask.question.splitlines()
    assert HER_CALL_TAG == "[her-call: domain]"


def test_a_decided_drop_closes_nothing_even_when_noted_in_the_brief(tmp_path):
    Store(tmp_path).file("q-00000000000a", "done", "decided", "(a) drop")
    note = f"- Decided on its default {TODAY} (q-00000000000a): (a) drop"
    brief = _brief(tmp_path, f"\n## {NOTES}\n\n{note}\n", extra="blockers: [q-00000000000a]\n")
    assert drop_move(brief, tmp_path) is None


def test_a_decided_drop_leaves_the_brief_in_the_inbox_and_asks_her_again(tmp_path):
    root, store = _asked_and_answered(tmp_path, "drop, " + REASON, outcome="decided")
    report = triage.run(_opts(root, store, today=LATER))
    text = (root / "inbox" / "junk.md").read_text()
    assert not (root / "done" / "junk.md").exists() and report.closed == {}
    assert f"- Decided on its default {LATER} (q-000000000001)" in text
    assert len(store.asked) == 2 and "blockers: [q-000000000002]" in text


def test_an_expired_drop_noted_in_the_brief_closes_nothing(tmp_path):
    Store(tmp_path).file("q-00000000000a", "done", "expired", "drop")
    note = f"- Expired unanswered, default taken {TODAY} (q-00000000000a): drop"
    assert drop_move(_brief(tmp_path, f"\n## {NOTES}\n\n{note}\n"), tmp_path) is None
