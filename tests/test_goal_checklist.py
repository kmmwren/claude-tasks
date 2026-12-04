"""The checklist for a goal is rendered from its milestones and the briefs that carry them."""

import goal_checklist
import pytest
from session_goal import Goal

from tests.goal_helpers import goal_queue


def render(queue, goal_id="alpha"):
    goal = next(g for g in Goal.read_all(queue) if g.id == goal_id)
    return goal_checklist.render(goal).splitlines()


def test_the_heading_is_the_goal_title_and_each_milestone_is_a_line(tmp_path):
    queue = goal_queue(tmp_path, "pack")

    assert render(queue) == [
        "# Alpha goal",
        "",
        "- [ ] m1 First milestone",
        "- [ ] m2 Second milestone",
    ]


def test_a_brief_shows_under_its_milestone_with_a_marker_for_its_state(tmp_path):
    queue = goal_queue(
        tmp_path,
        "pack",
        {
            "a": {"milestone": "m1", "status": "done"},
            "b": {"milestone": "m1", "status": "in-progress"},
            "c": {"milestone": "m1", "status": "ready"},
            "d": {"milestone": "m1", "status": "blocked", "blocked_by": "[external:legal]"},
        },
    )

    lines = render(queue)

    assert "  - [x] Title of a" in lines
    assert "  - [~] Title of b" in lines
    assert "  - [ ] Title of c" in lines
    assert "  - [!] Title of d" in lines


def test_a_brief_waiting_only_on_pull_requests_is_in_review(tmp_path):
    queue = goal_queue(
        tmp_path,
        "pack",
        {"a": {"milestone": "m1", "status": "blocked", "blocked_by": "[pr:org/repo#12]"}},
    )

    assert "  - [>] Title of a" in render(queue)


def test_a_blocker_that_is_not_a_pull_request_keeps_the_brief_blocked(tmp_path):
    queue = goal_queue(
        tmp_path,
        "pack",
        {
            "a": {
                "milestone": "m1",
                "status": "blocked",
                "blocked_by": "[pr:org/repo#12, external:legal]",
            }
        },
    )

    assert "  - [!] Title of a" in render(queue)


def test_a_parked_brief_is_left_out(tmp_path):
    queue = goal_queue(tmp_path, "pack", {"a": {"milestone": "m1", "status": "parked"}})

    assert render(queue)[2:] == ["- [ ] m1 First milestone", "- [ ] m2 Second milestone"]


def test_children_are_indented_two_spaces_under_their_parent(tmp_path):
    queue = goal_queue(
        tmp_path,
        "pack",
        {
            "top": {"milestone": "m1", "status": "in-progress"},
            "kid": {"milestone": "m1", "parent": "top", "status": "done"},
            "grandkid": {"parent": "kid", "status": "ready"},
        },
    )

    assert render(queue)[2:] == [
        "- [~] m1 First milestone",
        "  - [~] Title of top",
        "    - [x] Title of kid",
        "      - [ ] Title of grandkid",
        "- [ ] m2 Second milestone",
    ]


def test_a_child_with_another_milestone_shows_under_that_milestone_not_its_parent(tmp_path):
    queue = goal_queue(
        tmp_path,
        "pack",
        {"top": {"milestone": "m1"}, "kid": {"milestone": "m2", "parent": "top"}},
    )

    lines = render(queue)

    assert (
        lines.index("  - [ ] Title of top")
        < lines.index("- [ ] m2 Second milestone")
        < lines.index("  - [ ] Title of kid")
    )


def test_a_milestone_is_done_when_every_brief_is(tmp_path):
    queue = goal_queue(
        tmp_path,
        "pack",
        {"a": {"milestone": "m1", "status": "done"}, "b": {"milestone": "m1", "status": "done"}},
    )

    assert "- [x] m1 First milestone" in render(queue)


@pytest.mark.parametrize(
    ("statuses", "marker"),
    [
        (("done", "in-progress"), "~"),
        (("done", "ready"), " "),
        (("ready", "blocked"), "!"),
        (("in-progress", "blocked"), "~"),
    ],
)
def test_a_milestone_takes_the_state_of_its_most_active_brief(tmp_path, statuses, marker):
    briefs = {f"b{i}": {"milestone": "m1", "status": s} for i, s in enumerate(statuses)}
    queue = goal_queue(tmp_path, "pack", briefs)

    assert f"- [{marker}] m1 First milestone" in render(queue)


def test_a_milestone_whose_open_briefs_wait_on_review_is_in_review(tmp_path):
    queue = goal_queue(
        tmp_path,
        "pack",
        {
            "a": {"milestone": "m1", "status": "done"},
            "b": {"milestone": "m1", "status": "blocked", "blocked_by": "[pr:org/repo#3]"},
        },
    )

    assert "- [>] m1 First milestone" in render(queue)


def test_the_checklist_is_written_under_the_goal_id(tmp_path):
    queue = goal_queue(tmp_path, "pack", {"a": {"milestone": "m3", "status": "done"}})
    out = tmp_path / "out"

    written = goal_checklist.write_all(queue, out)

    assert [p.name for p in written] == ["alpha.md", "beta.md"]
    assert (out / "beta.md").read_text().splitlines()[0] == "# Beta goal"
    assert (out / "beta.md").read_text().endswith("\n")


def test_a_queue_without_goals_writes_nothing(tmp_path):
    queue = goal_queue(tmp_path, "pack", project="[project]\nslug = 'pack'\n")

    assert goal_checklist.write_all(queue, tmp_path / "out") == []
    assert not (tmp_path / "out").exists()


def test_refresh_warns_instead_of_raising_when_the_checklist_cannot_be_written(tmp_path):
    queue = goal_queue(tmp_path, "pack")
    blocker = tmp_path / "file"
    blocker.write_text("not a folder")
    warnings: list[str] = []

    goal_checklist.refresh(queue, warnings.append, out=blocker / "sub")

    assert len(warnings) == 1 and "checklist" in warnings[0]


def test_the_output_folder_defaults_to_the_environment(tmp_path, monkeypatch):
    queue = goal_queue(tmp_path, "pack")
    monkeypatch.setenv("CLAUDE_CHECKLISTS_DIR", str(tmp_path / "env-out"))

    goal_checklist.refresh(queue, lambda _m: None)

    assert (tmp_path / "env-out" / "alpha.md").is_file()


def test_the_cli_renders_one_named_goal(tmp_path, capsys):
    queue = goal_queue(tmp_path, "pack")
    out = tmp_path / "out"

    assert goal_checklist.main(["--root", str(queue), "--goal", "beta", "--out", str(out)]) == 0
    assert [p.name for p in out.iterdir()] == ["beta.md"]
    assert str(out / "beta.md") in capsys.readouterr().out


def test_the_cli_fails_on_an_unknown_goal(tmp_path, capsys):
    queue = goal_queue(tmp_path, "pack")

    assert (
        goal_checklist.main(["--root", str(queue), "--goal", "nope", "--out", str(tmp_path / "o")])
        == 1
    )
    assert "nope" in capsys.readouterr().err
