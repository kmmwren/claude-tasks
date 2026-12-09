"""fan_out.py: dispatch every handed-off brief from frontmatter alone, claiming it as the caller's session."""

import fan_out
import pytest
from deps import fm
from git_sync import SyncResult
from picks import PickLog

from tests.queue_helpers import make_queue

SESSION = "29ebb5d1-e5fb-4c69-9709-d8600408a3ab"
JOB_ID = "0742d521"
ME = "session 29ebb5d1"


def planned(root, *ids, session=SESSION):
    return fan_out.plan(list(ids), root, session, sync=False)


def assignee(root, folder, bid):
    return fm((root / folder / f"{bid}.md").read_text()).get("assignee")


def test_a_runnable_brief_is_claimed_and_dispatched_by_id_and_path(tmp_path):
    root = make_queue(tmp_path, {"a": {}})
    [only] = planned(root, "a")
    assert isinstance(only, fan_out.Dispatch)
    assert only.id == "a" and only.path == root / "in-progress" / "a.md"
    assert assignee(root, "in-progress", "a") == ME


def test_the_claim_names_the_session_the_worktree_registry_resolves_never_the_job_id(tmp_path):
    root = make_queue(tmp_path, {"a": {}})
    planned(root, "a")
    held = assignee(root, "in-progress", "a")
    assert held == f"session {SESSION[:8]}" and JOB_ID not in held


def test_a_brief_this_session_already_holds_is_dispatched_without_another_started_line(tmp_path):
    root = make_queue(tmp_path, {"a": {}})
    planned(root, "a")
    [again] = planned(root, "a")
    assert isinstance(again, fan_out.Dispatch)
    assert (root / "in-progress" / "a.md").read_text().count("started") == 1


def test_a_brief_held_by_another_session_is_held_not_stolen(tmp_path):
    root = make_queue(tmp_path, {"a": {}})
    planned(root, "a", session="deadbeef-0000")
    [held] = planned(root, "a")
    assert isinstance(held, fan_out.Hold) and "deadbeef" in held.reason
    assert assignee(root, "in-progress", "a") == "session deadbeef"


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"autonomy": "needs-input"}, "needs-input"),
        ({"blocked_by": "[other]"}, "other"),
        ({"blocked_by": "[external:vendor reply]"}, "vendor reply"),
        ({"status": "done"}, "done"),
    ],
)
def test_a_brief_that_cannot_start_is_held_with_its_reason_and_left_alone(tmp_path, kwargs, reason):
    root = make_queue(tmp_path, {"a": kwargs, "other": {}})
    [held] = planned(root, "a")
    assert isinstance(held, fan_out.Hold) and reason in held.reason
    assert assignee(root, kwargs.get("status", "ready"), "a") is None


def test_an_unknown_or_malformed_id_is_held(tmp_path):
    root = make_queue(tmp_path, {})
    unknown, odd = planned(root, "nope", "../x")
    assert isinstance(unknown, fan_out.Hold) and isinstance(odd, fan_out.Hold)


def test_the_report_carries_no_brief_body(tmp_path, capsys):
    root = make_queue(
        tmp_path, {"a": {"body": "## Goal\n\nSECRET-BODY-TEXT\n"}, "b": {"autonomy": "needs-input"}}
    )
    assert fan_out.main(["a", "b", "--root", str(root), "--session", SESSION, "--no-sync"]) == 0
    out = capsys.readouterr().out
    assert "SECRET-BODY-TEXT" not in out
    assert f"dispatch: a {root / 'in-progress' / 'a.md'}" in out
    assert "[hold: b " in out


def test_without_a_session_nothing_is_claimed(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    root = make_queue(tmp_path, {"a": {}})
    assert fan_out.main(["a", "--root", str(root), "--no-sync"]) == 2
    assert (root / "ready" / "a.md").exists()


def test_a_claim_is_recorded_as_a_pick_like_a_transition_move(tmp_path):
    root = make_queue(tmp_path, {"a": {}})
    planned(root, "a")
    assert [(c.kind, c.brief_id) for c in PickLog(root).choices()] == [("pick", "a")]


@pytest.mark.parametrize(
    "error", [ValueError("claimed by another actor"), RuntimeError("lock timed out")]
)
def test_a_claim_that_fails_holds_that_brief_and_still_reports_the_others(
    tmp_path, monkeypatch, error
):
    root = make_queue(tmp_path, {"a": {}, "b": {}})
    real_move = fan_out.move_brief

    def move(brief_id, *args, **kwargs):
        if brief_id == "a":
            raise error
        return real_move(brief_id, *args, **kwargs)

    monkeypatch.setattr(fan_out, "move_brief", move)
    held, claimed = planned(root, "a", "b")
    assert isinstance(held, fan_out.Hold) and str(error) in held.reason
    assert isinstance(claimed, fan_out.Dispatch)


def test_the_claim_is_committed_under_the_queue_lock_and_a_deferred_commit_is_announced(
    tmp_path, monkeypatch, capsys
):
    root = make_queue(tmp_path, {"a": {}})
    commits = []

    def deferred(message, root, ids):
        commits.append((message, ids))
        return SyncResult.DEFERRED

    monkeypatch.setattr(fan_out, "sync_commit", deferred)
    fan_out.plan(["a"], root, SESSION)
    assert commits == [("brief(a): → in-progress", ["a"])]
    assert "nothing was committed" in capsys.readouterr().err
