"""Tests for triage_questions.py: a search's question reaches the store, and its answer comes back."""

import pytest
import triage
from git_sync import SyncResult
from triage_brief import NOTES, InboxBrief
from triage_questions import (
    Asked,
    State,
    question_blockers,
    question_store,
    store_poster,
    with_blockers,
)
from triage_questions import _store as load_store

from tests.queue_helpers import inbox_text, make_inbox

TODAY = "2026-12-03"


def _brief(tmp_path, extra="", notes=""):
    text = inbox_text("b", title="Clear down open PRs", extra=extra)
    text += f"\n## {NOTES}\n\n{notes}\n" if notes else ""
    return InboxBrief(tmp_path / "b.md", text)


def _script(tmp_path, name, body):
    script = tmp_path / f"{name}.py"
    script.write_text(body)
    return script


RECORDING_STORE = """
import types
calls = []

def post(session_id, session_title, question, context=None, blocks=(), **kw):
    calls.append(dict(session_id=session_id, question=question, context=context, blocks=blocks))
    return types.SimpleNamespace(id="abc123def456", created=True, default="close")
"""


def test_a_posted_question_is_named_by_its_store_id(tmp_path):
    script = _script(tmp_path, "recording_store", RECORDING_STORE)
    brief = _brief(tmp_path)
    assert store_poster(script)(brief, "Close or merge? Recommendation: close.") == "q-abc123def456"


def test_the_store_is_asked_without_blocking_the_brief_itself(tmp_path):
    script = _script(tmp_path, "blocks_store", RECORDING_STORE)
    store_poster(script)(_brief(tmp_path), "Which?")
    (call,) = load_store(script).calls
    assert call["blocks"] == () and call["question"] == "Which?" and "`b`" in call["context"]


def test_an_absent_store_keeps_the_question_in_the_notes_and_says_so(tmp_path, capsys):
    assert store_poster(tmp_path / "missing.py")(_brief(tmp_path), "Which?") is None
    assert "missing.py is absent" in capsys.readouterr().err


def test_a_failing_store_keeps_the_question_in_the_notes_and_says_so(tmp_path, capsys):
    script = _script(tmp_path, "broken_store", "def post(*a, **kw):\n    raise OSError('disk')\n")
    assert store_poster(script)(_brief(tmp_path), "Which?") is None
    assert "broken_store.py failed: disk" in capsys.readouterr().err


def test_only_question_blockers_are_waited_on_for_an_answer(tmp_path):
    brief = _brief(tmp_path, extra="blockers: [q-a, other-brief, q-b]\n")
    assert question_blockers(brief) == ("q-a", "q-b")


def test_clearing_the_last_blocker_removes_the_line(tmp_path):
    brief = _brief(tmp_path, extra="blockers: [q-a]\n")
    assert "blockers:" not in with_blockers(brief, ()).text
    assert "blockers: [q-a, q-b]" in with_blockers(brief, ("q-a", "q-b")).text


def _question(root, folder, qid, answer="", outcome=""):
    (root / folder).mkdir(parents=True, exist_ok=True)
    recorded = f"outcome: {outcome}\n" if outcome else ""
    (root / folder / f"{qid}.md").write_text(
        f"---\nid: {qid}\ntype: question\nstatus: {folder}\n{recorded}---\n\n"
        f"## Question\n\nClose or merge?\n\n## Context\n\n\n\n"
        f"## Default answer\n\nclose\n\n## Answer\n\n{answer}\n\n"
    )


def test_a_closed_question_carries_its_answer_flattened(tmp_path):
    _question(tmp_path, "done", "q-x", "Merge it,\nthen close.")
    asked = Asked.read(tmp_path, "q-x")
    assert asked.state is State.CLOSED and asked.settled and asked.answer == "Merge it, then close."
    assert asked.note(TODAY) == f"- Answered {TODAY} (q-x): Merge it, then close."


@pytest.mark.parametrize(
    ("outcome", "verb"),
    [("decided", "Decided on its default"), ("expired", "Expired unanswered, default taken")],
)
def test_a_question_closed_on_its_default_says_how(tmp_path, outcome, verb):
    _question(tmp_path, "done", "q-x", "close", outcome)
    asked = Asked.read(tmp_path, "q-x")
    assert asked.settled and not asked.supplies
    assert asked.note(TODAY) == f"- {verb} {TODAY} (q-x): close"


def test_an_open_question_is_not_settled(tmp_path):
    _question(tmp_path, "blocked", "q-x")
    assert not Asked.read(tmp_path, "q-x").settled


def test_a_vanished_question_is_settled_so_the_brief_never_waits_forever(tmp_path):
    asked = Asked.read(tmp_path, "q-gone")
    assert asked.state is State.GONE and asked.settled and "disappeared" in asked.note(TODAY)


def test_a_closed_question_without_an_answer_says_so(tmp_path):
    _question(tmp_path, "done", "q-x")
    assert Asked.read(tmp_path, "q-x").note(TODAY).endswith("_no answer recorded_")


def test_a_note_is_added_once_and_earlier_notes_are_kept(tmp_path):
    noted = _brief(tmp_path, notes="Keep this.").with_note("- Asked: Which?")
    again = noted.with_note("- Asked: Which?")
    assert again.text.count("- Asked: Which?") == 1 and "Keep this." in again.text


def test_a_note_replaces_the_none_placeholder(tmp_path):
    noted = _brief(tmp_path, notes="_none_").with_note("- Asked: Which?")
    assert "_none_" not in noted.text and "- Asked: Which?" in noted.text


def _asked_queue(tmp_path, answer, outcome="answered", **parent):
    """A queue whose parent waits on q-x, a question closed with `answer`; the parent's other fields are given."""
    extra = "blocked_by: []\nblockers: [q-x]\n"
    text = inbox_text("parent", title="Clear down open PRs", extra=extra, **parent)
    root = make_inbox(tmp_path, {"parent": text})
    _question(root, "done", "q-x", answer)
    path = root / "done" / "q-x.md"
    path.write_text(path.read_text().replace("status: done", f"status: done\noutcome: {outcome}"))
    return root


def _tick(root, monkeypatch):
    monkeypatch.setattr(triage, "sync_commit", lambda *a, **kw: SyncResult.COMMITTED)
    gate = triage.Gate({"o/r#2"}.__contains__)
    return triage.run(triage.Options(root, True, gate, None, 5, 1, None, "2026-12-03"))


GROUNDED = dict(context="Per o/r#2.", criteria=("It is merged.",))


def test_an_answer_fills_a_stub_goal_and_the_parent_promotes_on_the_same_tick(
    tmp_path, monkeypatch
):
    root = _asked_queue(tmp_path, "Merge o/r#2, then close the rest.", **GROUNDED)
    _tick(root, monkeypatch)
    assert not (root / "inbox" / "parent.md").exists()
    promoted = (root / "ready" / "parent.md").read_text()
    assert "## Goal\n\nMerge o/r#2, then close the rest." in promoted


def test_an_answer_that_leaves_the_gate_failing_keeps_the_parent_in_the_inbox_and_names_why(
    tmp_path, monkeypatch, capsys
):
    root = _asked_queue(tmp_path, "Merge it.")
    _tick(root, monkeypatch)
    assert not (root / "ready" / "parent.md").exists()
    assert "## Goal\n\nMerge it." in (root / "inbox" / "parent.md").read_text()
    assert "parent: answer folded, still missing context" in capsys.readouterr().err


def test_a_default_that_stood_is_not_her_answer_and_fills_nothing(tmp_path, monkeypatch):
    root = _asked_queue(tmp_path, "close", outcome="expired", **GROUNDED)
    _tick(root, monkeypatch)
    assert not (root / "ready" / "parent.md").exists()
    assert "## Goal\n\n# TODO" in (root / "inbox" / "parent.md").read_text()


def test_question_store_loads_the_module_at_the_script_it_is_given(tmp_path):
    script = tmp_path / "questions_store.py"
    script.write_text("MARK = 'loaded'\n")

    assert question_store(script).MARK == "loaded"
