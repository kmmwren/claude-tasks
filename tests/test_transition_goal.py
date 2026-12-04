"""Claiming a brief binds the session to its root's goal; every move refreshes the goal checklists."""

import stat

import pytest
import transition

from tests.goal_helpers import goal_queue, route

BIND_STUB = """#!/usr/bin/env python3
import os, sys
open(os.environ["BIND_LOG"], "a").write(" ".join(sys.argv[1:]) + "\\n")
"""


@pytest.fixture
def host(tmp_path, monkeypatch):
    """A binding script that logs its arguments, a session id, and a checklists folder of its own."""
    script = tmp_path / "goal_binding.py"
    script.write_text(BIND_STUB)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("GOAL_BINDING_SCRIPT", str(script))
    monkeypatch.setenv("BIND_LOG", str(tmp_path / "bind.log"))
    monkeypatch.setenv("CLAUDE_SESSION_ID", "sess-9")
    monkeypatch.setenv("CLAUDE_CHECKLISTS_DIR", str(tmp_path / "checklists"))
    return tmp_path


def claim(queue, brief_id, *extra):
    transition.main(
        [
            "move",
            brief_id,
            "in-progress",
            "--root",
            str(queue),
            "--no-sync",
            "--assignee",
            "me",
            *extra,
        ]
    )


def bound(host):
    log = host / "bind.log"
    return log.read_text().split("\n")[:-1] if log.exists() else []


def test_a_claim_binds_the_session_to_the_goal_of_the_roots_milestone(host):
    queue = goal_queue(host, "pack", {"root": {"milestone": "m3"}, "kid": {"parent": "root"}})

    claim(queue, "kid")

    assert bound(host) == ["bind beta sess-9"]


def test_a_claim_walks_through_a_routed_stub_to_the_root(host, monkeypatch):
    work = goal_queue(host, "work", {"kid": {"parent": "root"}}, project="")
    pack = goal_queue(host, "pack", {"root": {"milestone": "m1"}})
    route(work, "root", "pack")
    monkeypatch.setenv("CLAUDE_TASKS_ROOTS", str(pack))

    claim(work, "kid")

    assert bound(host) == ["bind alpha sess-9"]


def test_a_claim_says_which_goal_it_bound(host, capsys):
    queue = goal_queue(host, "pack", {"root": {"milestone": "m1"}})

    claim(queue, "root")

    assert "goal: alpha" in capsys.readouterr().out


def test_a_move_without_an_assignee_binds_nothing(host):
    queue = goal_queue(host, "pack", {"root": {"milestone": "m1"}})

    transition.main(["move", "root", "in-progress", "--root", str(queue), "--no-sync"])

    assert bound(host) == []


def test_a_move_to_another_state_binds_nothing(host):
    queue = goal_queue(host, "pack", {"root": {"milestone": "m1"}})

    transition.main(
        ["move", "root", "ready", "--root", str(queue), "--no-sync", "--assignee", "me"]
    )

    assert bound(host) == []


def test_a_claim_without_a_session_id_warns_and_still_moves(host, monkeypatch, capsys):
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    queue = goal_queue(host, "pack", {"root": {"milestone": "m1"}})

    claim(queue, "root")

    assert (queue / "in-progress" / "root.md").is_file()
    assert "not bound" in capsys.readouterr().err
    assert bound(host) == []


def test_a_claim_on_a_brief_with_no_goal_binds_nothing_and_says_nothing(host, capsys):
    queue = goal_queue(host, "pack", {"loose": {}})

    claim(queue, "loose")

    assert bound(host) == []
    assert "goal" not in capsys.readouterr().err


def test_a_failure_finding_the_goal_warns_and_does_not_undo_the_move(host, monkeypatch, capsys):
    queue = goal_queue(host, "pack", {"root": {"milestone": "m1"}})
    monkeypatch.setattr(
        "session_goal.goal_of_brief", lambda *a, **k: (_ for _ in ()).throw(OSError("disk gone"))
    )

    claim(queue, "root")

    assert (queue / "in-progress" / "root.md").is_file()
    err = capsys.readouterr().err
    assert "goal not bound" in err and "OSError" in err


MOVES = {
    "in-progress": (["--assignee", "me"], "~"),
    "done": (["--settle-with", "shipped"], "x"),
    "ready": ([], " "),
}


@pytest.mark.parametrize("status", MOVES)
def test_every_move_refreshes_the_checklist(host, status):
    queue = goal_queue(host, "pack", {"root": {"milestone": "m1"}})
    args, marker = MOVES[status]

    transition.main(["move", "root", status, "--root", str(queue), "--no-sync", *args])

    assert f"- [{marker}] m1 First milestone" in (host / "checklists" / "alpha.md").read_text()


def test_a_checklist_failure_warns_and_does_not_undo_the_move(host, monkeypatch, capsys):
    queue = goal_queue(host, "pack", {"root": {"milestone": "m1"}})
    blocker = host / "file"
    blocker.write_text("not a folder")
    monkeypatch.setenv("CLAUDE_CHECKLISTS_DIR", str(blocker / "sub"))

    claim(queue, "root")

    assert (queue / "in-progress" / "root.md").is_file()
    assert "checklist not refreshed" in capsys.readouterr().err
