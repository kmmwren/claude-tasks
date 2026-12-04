"""A brief serves the goal of its root; claiming it binds the session to that goal."""

import stat
import subprocess

import pytest
import session_goal
from session_goal import Goal

from tests.goal_helpers import goal_queue, route

BIND_STUB = """#!/usr/bin/env python3
import os, sys
open(os.environ["BIND_LOG"], "a").write(" ".join(sys.argv[1:]) + "\\n")
sys.exit(int(os.environ.get("BIND_EXIT", "0")))
"""


@pytest.fixture
def binder(tmp_path, monkeypatch):
    script = tmp_path / "goal_binding.py"
    script.write_text(BIND_STUB)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "bind.log"
    monkeypatch.setenv("GOAL_BINDING_SCRIPT", str(script))
    monkeypatch.setenv("BIND_LOG", str(log))
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    return log


def test_goals_are_read_from_the_project_toml(tmp_path):
    queue = goal_queue(tmp_path, "pack")

    goals = Goal.read_all(queue)

    assert [g.id for g in goals] == ["alpha", "beta"]
    assert goals[0].title == "Alpha goal"
    assert goals[0].words == "Alpha is done when m1 and m2 are"
    assert goals[0].milestones == ("m1", "m2")


def test_a_queue_without_a_project_toml_has_no_goals(tmp_path):
    queue = goal_queue(tmp_path, "pack")
    (queue / "project.toml").unlink()

    assert Goal.read_all(queue) == []


def test_an_unparsable_project_toml_has_no_goals_and_warns(tmp_path, capsys):
    queue = goal_queue(tmp_path, "pack", project="[[goals]\nid =")

    assert Goal.read_all(queue) == []
    assert "project.toml: cannot be read" in capsys.readouterr().err


def test_milestone_titles_come_from_the_milestones_table(tmp_path):
    goal = Goal.read_all(goal_queue(tmp_path, "pack"))[0]

    assert goal.milestone_titles() == {"m1": "First milestone", "m2": "Second milestone"}


def test_a_title_keeps_a_hash_inside_it(tmp_path):
    queue = goal_queue(tmp_path, "pack", {"pr": {}})
    path = queue / "ready" / "pr.md"
    path.write_text(path.read_text().replace("title: Title of pr", 'title: "Review PR #42 now"'))

    located = session_goal.QueueIndex().find("pr", queue)

    assert located is not None and located.title == "Review PR #42 now"


def test_a_missing_binding_script_gives_no_bind_command_and_a_warning(tmp_path, binder):
    warnings: list[str] = []
    (tmp_path / "goal_binding.py").unlink()

    assert session_goal.bind_command("alpha", warnings.append) is None
    assert "is not a file" in warnings[0]


def test_the_root_brief_names_the_goal(tmp_path):
    queue = goal_queue(tmp_path, "pack", {"root": {"milestone": "m2"}})

    assert session_goal.goal_of_brief("root", queue, [queue]).id == "alpha"


def test_a_child_serves_the_goal_of_its_root_not_its_own_milestone(tmp_path):
    queue = goal_queue(
        tmp_path,
        "pack",
        {
            "root": {"milestone": "m1"},
            "mid": {"parent": "root"},
            "leaf": {"parent": "mid", "milestone": "m3"},
        },
    )

    assert session_goal.root_of("leaf", queue, [queue]).brief.id == "root"
    assert session_goal.goal_of_brief("leaf", queue, [queue]).id == "alpha"


def test_the_goal_is_picked_by_the_roots_milestone(tmp_path):
    queue = goal_queue(tmp_path, "pack", {"root": {"milestone": "m3"}, "kid": {"parent": "root"}})

    assert session_goal.goal_of_brief("kid", queue, [queue]).id == "beta"


def test_the_walk_follows_a_routed_stub_into_the_queue_it_names(tmp_path):
    work = goal_queue(tmp_path, "work", {"kid": {"parent": "root"}}, project="")
    pack = goal_queue(tmp_path, "pack", {"root": {"milestone": "m1"}})
    route(work, "root", "pack")

    assert session_goal.goal_of_brief("kid", work, [work, pack]).id == "alpha"


def test_a_stub_naming_an_unknown_queue_stops_the_walk_at_the_last_brief_found(tmp_path):
    work = goal_queue(tmp_path, "work", {"kid": {"parent": "root", "milestone": "m1"}}, project="")
    route(work, "root", "nowhere")

    assert session_goal.root_of("kid", work, [work]).brief.id == "kid"
    assert session_goal.goal_of_brief("kid", work, [work]) is None


def test_a_parent_cycle_ends_the_walk(tmp_path):
    queue = goal_queue(tmp_path, "pack", {"a": {"parent": "b"}, "b": {"parent": "a"}})

    assert session_goal.goal_of_brief("a", queue, [queue]) is None


def test_a_stub_that_points_back_at_its_own_queue_ends_the_walk(tmp_path):
    queue = goal_queue(tmp_path, "pack", {"kid": {"parent": "ghost"}})
    route(queue, "ghost", "pack")

    assert session_goal.root_of("kid", queue, [queue]).brief.id == "kid"


def test_a_root_without_a_milestone_serves_no_goal(tmp_path):
    queue = goal_queue(tmp_path, "pack", {"root": {}})

    assert session_goal.goal_of_brief("root", queue, [queue]) is None


def test_an_unknown_brief_serves_no_goal(tmp_path):
    queue = goal_queue(tmp_path, "pack", {})

    assert session_goal.goal_of_brief("missing", queue, [queue]) is None


def test_roots_default_to_the_ones_the_environment_lists(tmp_path, monkeypatch):
    work = goal_queue(tmp_path, "work", {"kid": {"parent": "root"}}, project="")
    pack = goal_queue(tmp_path, "pack", {"root": {"milestone": "m3"}})
    route(work, "root", "pack")
    monkeypatch.setenv("CLAUDE_TASKS_ROOTS", str(pack))

    assert session_goal.goal_of_brief("kid", work).id == "beta"


def test_binding_runs_goal_binding_with_the_goal_and_the_session_id(tmp_path, binder, monkeypatch):
    goal = Goal.read_all(goal_queue(tmp_path, "pack"))[0]
    monkeypatch.setenv("CLAUDE_SESSION_ID", "sess-1")

    assert session_goal.bind(goal) is True
    assert binder.read_text().strip() == "bind alpha sess-1"


def test_binding_falls_back_to_claude_code_session_id(tmp_path, binder, monkeypatch):
    goal = Goal.read_all(goal_queue(tmp_path, "pack"))[0]
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-2")

    session_goal.bind(goal)

    assert binder.read_text().strip() == "bind alpha sess-2"


def test_binding_without_a_session_id_warns_and_carries_on(tmp_path, binder):
    goal = Goal.read_all(goal_queue(tmp_path, "pack"))[0]
    warnings: list[str] = []

    assert session_goal.bind(goal, warnings.append) is False
    assert not binder.exists()
    assert len(warnings) == 1 and "alpha" in warnings[0] and "CLAUDE_SESSION_ID" in warnings[0]


def test_a_failing_binding_script_warns_and_returns_false(tmp_path, binder, monkeypatch):
    goal = Goal.read_all(goal_queue(tmp_path, "pack"))[0]
    monkeypatch.setenv("CLAUDE_SESSION_ID", "sess-1")
    monkeypatch.setenv("BIND_EXIT", "3")
    warnings: list[str] = []

    assert session_goal.bind(goal, warnings.append) is False
    assert "exited 3" in warnings[0]


def test_a_missing_binding_script_warns_and_returns_false(tmp_path, binder, monkeypatch):
    goal = Goal.read_all(goal_queue(tmp_path, "pack"))[0]
    monkeypatch.setenv("CLAUDE_SESSION_ID", "sess-1")
    monkeypatch.setenv("GOAL_BINDING_SCRIPT", str(tmp_path / "absent.py"))
    warnings: list[str] = []

    assert session_goal.bind(goal, warnings.append) is False
    assert len(warnings) == 1 and "alpha" in warnings[0]


def test_the_bind_command_names_the_script_and_goal(binder):
    assert session_goal.bind_command("alpha").endswith("goal_binding.py bind alpha")


def test_the_cli_prints_the_goal_id(tmp_path, capsys):
    queue = goal_queue(tmp_path, "pack", {"root": {"milestone": "m1"}})

    assert session_goal.main(["--root", str(queue), "root"]) == 0
    assert capsys.readouterr().out.strip() == "alpha"


def test_the_cli_prints_nothing_when_no_goal(tmp_path, capsys):
    queue = goal_queue(tmp_path, "pack", {"root": {}})

    assert session_goal.main(["--root", str(queue), "root"]) == 0
    assert capsys.readouterr().out == ""


def test_a_queue_prefixed_parent_is_followed_into_the_named_known_queue(tmp_path):
    work = goal_queue(tmp_path, "work", {"kid": {"parent": "pack:root"}}, project="")
    pack = goal_queue(tmp_path, "pack", {"root": {"milestone": "m3"}})

    assert session_goal.goal_of_brief("kid", work, [work, pack]).id == "beta"


def test_a_queue_prefixed_parent_naming_no_known_queue_stops_the_walk_at_the_child(tmp_path):
    work = goal_queue(tmp_path, "work", {"kid": {"parent": "nowhere:root"}}, project="")

    assert session_goal.goal_of_brief("kid", work, [work]) is None


def test_a_binding_script_that_cannot_start_warns_and_returns_false(tmp_path, binder, monkeypatch):
    goal = Goal.read_all(goal_queue(tmp_path, "pack"))[0]
    monkeypatch.setenv("CLAUDE_SESSION_ID", "sess-1")

    def hang(*args, **kwargs):
        raise subprocess.TimeoutExpired("goal_binding.py", 10)

    monkeypatch.setattr(subprocess, "run", hang)
    warnings: list[str] = []

    assert session_goal.bind(goal, warnings.append) is False
    assert "did not run" in warnings[0]


def test_a_routed_stub_that_cannot_be_read_ends_the_walk(tmp_path):
    work = goal_queue(tmp_path, "work", {"kid": {"parent": "root"}}, project="")
    pack = goal_queue(tmp_path, "pack", {"root": {"milestone": "m3"}})
    route(work, "root", "pack")
    (work / "routed" / "root.md").write_bytes(b"\xff\xfe\x00")

    assert session_goal.goal_of_brief("root", work, [work, pack]) is None
