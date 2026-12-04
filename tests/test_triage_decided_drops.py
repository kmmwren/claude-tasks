"""Tests for triage_decided_drops.py: briefs closed on a drop Claude decided go back, waiting on her."""

import pathlib

import pytest
import triage
from git_sync import SyncResult
from triage_brief import load_inbox
from triage_close import Move, Reason, settle_moves
from triage_decided_drops import decided_drops, plan_text, reopen_all
from triage_drops import drop_move

from tests.queue_helpers import inbox_text, make_inbox

TODAY = "2026-12-04"
DECIDED_BASIS = "Claude decided drop, in her veto digest"


class FakeStore:
    def __init__(self, known: set[str]) -> None:
        self.known, self.reopened = known, []

    def reopen_for_her(self, qid: str) -> dict | None:
        if qid not in self.known:
            return None
        self.reopened.append(qid)
        return {"id": qid}


def _question(root: pathlib.Path, qid: str, folder: str, outcome: str, answer: str) -> None:
    (root / folder).mkdir(exist_ok=True)
    (root / folder / f"{qid}.md").write_text(
        f"---\nid: {qid}\ntype: question\noutcome: {outcome}\n---\n\n"
        f"## Question\n\nDrop it?\n\n## Answer\n\n{answer}\n\n"
    )


def _closed(tmp_path, briefs: dict[str, tuple[str, str]]):
    """A queue whose briefs were closed on a question, each (question id, outcome); the way 341c0765 did."""
    root = make_inbox(tmp_path, {b: inbox_text(b, blocked_by="[]") for b in briefs})
    for brief, (qid, outcome) in briefs.items():
        _question(root, qid, "done", outcome, "drop it")
        basis = DECIDED_BASIS if outcome == "decided" else "she answered drop"
        move = Move(brief, brief, "inbox", Reason.DROPPED, f"{qid}: {basis}")
        assert settle_moves([move], root, TODAY).landed
    return root


@pytest.fixture(autouse=True)
def committed(monkeypatch):
    calls = []
    monkeypatch.setattr(
        triage,
        "sync_commit",
        lambda msg, root, ids, paths=(): calls.append((msg, sorted(ids))) or SyncResult.COMMITTED,
    )
    return calls


def test_only_a_close_on_a_decided_drop_is_listed(tmp_path):
    root = _closed(
        tmp_path,
        {"a": ("q-00000000000a", "decided"), "b": ("q-00000000000b", "answered")},
    )
    drops = decided_drops(root)
    assert [(d.brief_id, d.question_id) for d in drops] == [("a", "q-00000000000a")]
    assert (
        plan_text(drops).splitlines()[0] == "1 briefs to reopen, 1 questions to reopen as her-call"
    )


def test_a_dry_run_lists_the_briefs_and_writes_nothing(tmp_path, capsys, committed):
    root = _closed(tmp_path, {"a": ("q-00000000000a", "decided")})
    before = sorted(p.name for p in root.rglob("*.md"))
    triage.main(["reopen-decided-drops", "--root", str(root)])
    assert "1 briefs to reopen" in capsys.readouterr().out
    assert sorted(p.name for p in root.rglob("*.md")) == before and committed == []


def test_reopening_waits_on_the_question_and_only_her_drop_closes_it_again(tmp_path):
    root = _closed(tmp_path, {"a": ("q-00000000000a", "decided")})
    store = FakeStore({"q-00000000000a"})
    done = reopen_all(decided_drops(root), root, TODAY, store)
    assert [d.brief_id for d in done] == ["a"] and store.reopened == ["q-00000000000a"]
    text = (root / "inbox" / "a.md").read_text()
    assert "blockers: [q-00000000000a]" in text and "closed_reason: wont-do" not in text
    assert "reopened:" not in text and not (root / "done" / "a.md").exists()
    assert decided_drops(root) == []
    # Her answer closes it; the default the store took does not.
    (root / "done" / "q-00000000000a.md").unlink()
    _question(root, "q-00000000000a", "done", "decided", "drop it")
    [brief] = [b for b in load_inbox(root) if b.id == "a"]
    assert drop_move(brief, root) is None
    _question(root, "q-00000000000a", "done", "answered", "drop it")
    assert drop_move(brief, root) is not None


def test_a_question_the_store_lacks_leaves_its_brief_closed(tmp_path, capsys):
    root = _closed(tmp_path, {"a": ("q-00000000000a", "decided")})
    assert reopen_all(decided_drops(root), root, TODAY, FakeStore(set())) == []
    assert (root / "done" / "a.md").exists() and "not reopened" in capsys.readouterr().err


def test_apply_reopens_and_commits_the_briefs_and_their_questions(tmp_path, monkeypatch, committed):
    root = _closed(tmp_path, {"a": ("q-00000000000a", "decided")})
    store = FakeStore({"q-00000000000a"})
    monkeypatch.setattr(triage, "question_store", lambda: store)
    triage.main(["reopen-decided-drops", "--apply", "--root", str(root)])
    assert (root / "inbox" / "a.md").exists()
    assert committed == [("triage: reopen 1 decided drops", ["a", "q-00000000000a"])]
