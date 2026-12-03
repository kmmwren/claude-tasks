"""Tests for triage_questions.py: a search's question reaches the store, and its answer comes back."""

from triage_brief import NOTES, InboxBrief
from triage_questions import Asked, State, question_blockers, store_poster, with_blockers
from triage_questions import _store as load_store

from tests.queue_helpers import inbox_text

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


def _question(root, folder, qid, answer=""):
    (root / folder).mkdir(parents=True, exist_ok=True)
    (root / folder / f"{qid}.md").write_text(
        f"---\nid: {qid}\ntype: question\nstatus: {folder}\n---\n\n"
        f"## Question\n\nClose or merge?\n\n## Context\n\n\n\n"
        f"## Default answer\n\nclose\n\n## Answer\n\n{answer}\n\n"
    )


def test_a_closed_question_carries_its_answer_flattened(tmp_path):
    _question(tmp_path, "done", "q-x", "Merge it,\nthen close.")
    asked = Asked.read(tmp_path, "q-x")
    assert asked.state is State.CLOSED and asked.settled and asked.answer == "Merge it, then close."
    assert asked.note(TODAY) == f"- Answered {TODAY} (q-x): Merge it, then close."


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
