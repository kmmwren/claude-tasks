"""The resume prompt opens with the root goal of the work it resumes: title, the user's words, milestones, bind line."""

import json
import pathlib
import re

import bound_goals
import goal_checklist
import pytest
import resume_prompt

from tests.goal_helpers import goal_queue, route

SID = "sess-old"


def ledger(root: pathlib.Path, *rows: dict[str, object]) -> pathlib.Path:
    folder = root / SID
    folder.mkdir(parents=True)
    for row in rows:
        (folder / f"{row['id']}.json").write_text(json.dumps(row))
    return root


def open_item(brief: pathlib.Path) -> dict[str, object]:
    return {
        "id": "1",
        "subject": "task",
        "status": "in_progress",
        "metadata": {"brief": str(brief)},
    }


@pytest.fixture(autouse=True)
def bind_script(tmp_path, monkeypatch):
    """The host's binding script exists, so the goal block can print the command that runs it."""
    script = tmp_path / "goal_binding.py"
    script.write_text("")
    monkeypatch.setenv("GOAL_BINDING_SCRIPT", str(script))
    return script


@pytest.fixture
def prompt(tmp_path):
    """A prompt for a ledger whose one open item is `kid`, a child of a root carrying milestone m1."""
    queue = goal_queue(
        tmp_path,
        "pack",
        {
            "root": {"milestone": "m1", "status": "in-progress"},
            "kid": {"parent": "root", "status": "in-progress"},
            "later": {"milestone": "m2", "status": "done"},
        },
    )
    rows = ledger(tmp_path / "tasks", open_item(queue / "in-progress" / "kid.md"))
    goal = resume_prompt.goal_of_work(resume_prompt.open_items(SID, rows), [])
    return resume_prompt.render(SID, None, resume_prompt.open_items(SID, rows), [], [goal])


def test_the_goal_block_names_title_words_and_every_milestone_with_its_state(prompt):
    assert "Goal: Alpha goal" in prompt
    assert 'Definition of done (verbatim): "Alpha is done when m1 and m2 are"' in prompt
    assert "- [~] m1 First milestone" in prompt
    assert "- [x] m2 Second milestone" in prompt


def test_the_goal_block_ends_with_the_bind_line(prompt):
    assert re.search(r"^bind: python3 \S+ bind alpha$", prompt, re.M)
    assert prompt.index("bind: ") < prompt.index("Each item's queue brief")


def test_a_goal_block_whose_binding_script_is_missing_omits_the_bind_line_and_warns(
    tmp_path, bind_script, capsys
):
    queue = goal_queue(tmp_path, "pack", {"root": {"milestone": "m1", "status": "in-progress"}})
    rows = ledger(tmp_path / "tasks", open_item(queue / "in-progress" / "root.md"))
    items = resume_prompt.open_items(SID, rows)
    bind_script.unlink()

    prompt = resume_prompt.render(SID, None, items, [], [resume_prompt.goal_of_work(items, [])])

    assert "Goal: Alpha goal" in prompt and "bind:" not in prompt
    assert f"{bind_script} is not a file" in capsys.readouterr().err


def test_the_goal_block_comes_above_the_ledger_items(prompt):
    assert prompt.index("Goal: Alpha goal") < prompt.index("- #1 [in_progress]")
    assert prompt.index("bind: ") < prompt.index("Each item's queue brief")


def test_a_prompt_without_a_goal_is_unchanged(tmp_path):
    rows = ledger(
        tmp_path / "tasks", {"id": "1", "subject": "task", "status": "pending", "metadata": {}}
    )
    items = resume_prompt.open_items(SID, rows)

    assert resume_prompt.render(SID, None, items) == resume_prompt.render(SID, None, items, [], [])
    assert "Goal:" not in resume_prompt.render(SID, None, items)
    assert resume_prompt.goal_of_work(items, []) is None


def test_a_handed_off_brief_names_the_goal_when_no_open_item_does(tmp_path):
    queue = goal_queue(tmp_path, "pack", {"root": {"milestone": "m3"}, "kid": {"parent": "root"}})
    handed = [resume_prompt.Handoff(queue / "ready" / "kid.md", "subject")]

    assert resume_prompt.goal_of_work([], handed).id == "beta"


def test_the_goal_is_found_through_a_routed_stub(tmp_path, monkeypatch):
    work = goal_queue(
        tmp_path, "work", {"kid": {"parent": "root", "status": "in-progress"}}, project=""
    )
    pack = goal_queue(tmp_path, "pack", {"root": {"milestone": "m1"}})
    route(work, "root", "pack")
    monkeypatch.setenv("CLAUDE_TASKS_ROOTS", str(pack))
    rows = ledger(tmp_path / "tasks", open_item(work / "in-progress" / "kid.md"))

    assert resume_prompt.goal_of_work(resume_prompt.open_items(SID, rows), []).id == "alpha"


def test_an_item_with_a_relative_brief_path_names_no_goal(tmp_path):
    rows = ledger(
        tmp_path / "tasks",
        {"id": "1", "subject": "t", "status": "pending", "metadata": {"brief": "ready/a.md"}},
    )

    assert resume_prompt.goal_of_work(resume_prompt.open_items(SID, rows), []) is None


def test_main_prints_the_goal_block(tmp_path, monkeypatch, capsys):
    queue = goal_queue(tmp_path, "pack", {"root": {"milestone": "m1", "status": "in-progress"}})
    rows = ledger(tmp_path / "tasks", open_item(queue / "in-progress" / "root.md"))
    monkeypatch.setenv("CLAUDE_TASKS_LEDGER_ROOT", str(rows))
    monkeypatch.setenv("LONG_RUNNING_REGISTRY", str(tmp_path / "none.json"))
    monkeypatch.setenv("LONG_RUNNING_JOBS", str(tmp_path / "no-jobs"))
    monkeypatch.setenv("CLAUDE_PROJECTS_ROOT", str(tmp_path / "no-projects"))

    assert resume_prompt.main([SID]) == 0

    assert "Goal: Alpha goal" in capsys.readouterr().out


HAND_KEPT = "# Walkthrough\n\n- [ ] first\n  - [x] done child\n  - [>] in review\n- [x] shipped\n- [!] stuck\n"


def prompt_with_checklists(tmp_path, monkeypatch, hand_kept=None):
    queue = goal_queue(tmp_path, "pack", {"root": {"milestone": "m1", "status": "in-progress"}})
    folder = tmp_path / "lists"
    monkeypatch.setenv("CLAUDE_CHECKLISTS_DIR", str(folder))
    folder.mkdir()
    if hand_kept is not None:
        (folder / "alpha-walkthrough.md").write_text(hand_kept)
    rows = ledger(tmp_path / "tasks", open_item(queue / "in-progress" / "root.md"))
    monkeypatch.setenv("CLAUDE_TASKS_LEDGER_ROOT", str(rows))
    monkeypatch.setenv("LONG_RUNNING_REGISTRY", str(tmp_path / "none.json"))
    monkeypatch.setenv("LONG_RUNNING_JOBS", str(tmp_path / "no-jobs"))
    monkeypatch.setenv("CLAUDE_PROJECTS_ROOT", str(tmp_path / "no-projects"))
    return folder


def test_the_prompt_names_the_open_milestones_and_orders_a_ledger_item_for_each(
    tmp_path, monkeypatch, capsys
):
    prompt_with_checklists(tmp_path, monkeypatch)

    resume_prompt.main([SID])
    out = capsys.readouterr().out

    assert "Open milestones: m1, m2" in out
    assert (
        "create a ledger item for each open milestone and for each unticked checklist item" in out
    )
    assert out.index("Before working anything") < out.index("bind: ")


def test_the_prompt_points_at_the_rendered_checklist_and_the_hand_kept_one_with_unticked_counts(
    tmp_path, monkeypatch, capsys
):
    folder = prompt_with_checklists(tmp_path, monkeypatch, HAND_KEPT)

    resume_prompt.main([SID])
    out = capsys.readouterr().out

    assert (folder / "alpha.md").is_file()
    assert re.search(
        rf"^- {re.escape(str(folder / 'alpha.md'))} \(\d+ items, \d+ unticked\)$", out, re.M
    )
    assert f"- {folder / 'alpha-walkthrough.md'} (5 items, 3 unticked)" in out


def test_a_goal_with_everything_done_and_nothing_unticked_orders_no_ledger_items(
    tmp_path, monkeypatch, capsys
):
    queue = goal_queue(
        tmp_path,
        "pack",
        {"a": {"milestone": "m1", "status": "done"}, "b": {"milestone": "m2", "status": "done"}},
    )
    monkeypatch.setenv("CLAUDE_CHECKLISTS_DIR", str(tmp_path / "lists"))
    goal = resume_prompt.goal_of_work(
        [resume_prompt.Item.from_json(open_item(queue / "done" / "a.md"))], []
    )

    section = resume_prompt.goal_section(goal)

    assert "Before working anything" not in section
    assert "Open milestones" not in section


def test_an_unreadable_checklist_does_not_sink_the_prompt(tmp_path, monkeypatch, capsys):
    folder = prompt_with_checklists(tmp_path, monkeypatch, HAND_KEPT)
    (folder / "alpha-walkthrough.md").write_bytes(b"\xff\xfe not utf8 \x00")

    assert resume_prompt.main([SID]) == 0


FAKE_GOALS = """
def load(goals_dir=None, warn=None, stages=None):
    mine = [{"id": "m1", "title": "First"}, {"id": "m2", "title": "Second"}]
    return [
        {"slug": "alpha", "title": "Alpha goal", "definition_of_done": "Alpha words", "milestones": mine},
        {"slug": "other", "title": "Other goal", "definition_of_done": "", "milestones": mine},
    ]

def queue_dir(goal):
    return "projects/pack/.tasks"
"""

FAKE_BINDING = """
def is_bound(goal, session_id, transcript_path=None):
    return goal["slug"] == "alpha" and session_id == "sess-old"
"""


@pytest.fixture
def host_lib(tmp_path, monkeypatch):
    """A goal hooks library that binds session sess-old to goal alpha only, and a known queue named pack."""
    lib = tmp_path / "hooks-lib"
    lib.mkdir()
    (lib / "goals.py").write_text(FAKE_GOALS)
    (lib / "goal_binding.py").write_text(FAKE_BINDING)
    monkeypatch.setenv("GOAL_HOOKS_LIB", str(lib))
    queue = goal_queue(tmp_path, "pack", {"root": {"milestone": "m1", "status": "in-progress"}})
    monkeypatch.setenv("CLAUDE_TASKS_ROOTS", str(queue))
    return lib


def loose_ledger(tmp_path):
    return ledger(
        tmp_path / "tasks", {"id": "1", "subject": "t", "status": "pending", "metadata": {}}
    )


def test_with_no_goal_through_the_ledger_the_prompt_shows_each_goal_the_session_is_bound_to(
    tmp_path, host_lib
):
    rows = loose_ledger(tmp_path)
    items = resume_prompt.open_items(SID, rows)

    goals = resume_prompt.goals_of_session(items, [], SID)
    prompt = resume_prompt.render(SID, None, items, [], goals)

    assert [g.id for g in goals] == ["alpha"]
    assert "Goal: Alpha goal" in prompt
    assert 'Definition of done (verbatim): "Alpha words"' in prompt
    assert "- [~] m1 First" in prompt
    assert "Other goal" not in prompt


def test_a_goal_found_through_the_ledger_is_not_joined_by_the_bound_ones(tmp_path, host_lib):
    queue = tmp_path / "pack" / ".tasks"
    rows = ledger(tmp_path / "tasks", open_item(queue / "in-progress" / "root.md"))

    goals = resume_prompt.goals_of_session(resume_prompt.open_items(SID, rows), [], SID)

    assert [g.id for g in goals] == ["alpha"]
    assert goals[0].title == "Alpha goal"


def test_a_session_bound_to_nothing_prints_no_goal_block(tmp_path, host_lib):
    items = resume_prompt.open_items(SID, loose_ledger(tmp_path))

    assert resume_prompt.goals_of_session(items, [], "someone-else") == []


@pytest.mark.parametrize("breakage", ["missing", "crashing"])
def test_an_unusable_hooks_library_leaves_the_prompt_without_goals(
    tmp_path, host_lib, breakage, capsys
):
    if breakage == "missing":
        (host_lib / "goal_binding.py").unlink()
    else:
        (host_lib / "goals.py").write_text("raise RuntimeError('boom')")
    items = resume_prompt.open_items(SID, loose_ledger(tmp_path))

    assert resume_prompt.goals_of_session(items, [], SID) == []
    err = capsys.readouterr().err
    assert "bound goals not read" in err
    assert ("is not a file" if breakage == "missing" else "HooksLibError") in err


def test_main_prints_a_goal_block_for_a_bound_goal_when_no_brief_has_one(
    tmp_path, monkeypatch, capsys, host_lib
):
    monkeypatch.setenv("CLAUDE_TASKS_LEDGER_ROOT", str(loose_ledger(tmp_path)))
    monkeypatch.setenv("CLAUDE_CHECKLISTS_DIR", str(tmp_path / "lists"))
    monkeypatch.setenv("LONG_RUNNING_REGISTRY", str(tmp_path / "none.json"))
    monkeypatch.setenv("LONG_RUNNING_JOBS", str(tmp_path / "no-jobs"))
    monkeypatch.setenv("CLAUDE_PROJECTS_ROOT", str(tmp_path / "no-projects"))

    assert resume_prompt.main([SID]) == 0

    assert "Goal: Alpha goal" in capsys.readouterr().out


def test_a_brief_whose_parent_names_another_queue_reaches_that_queues_goal(tmp_path, monkeypatch):
    work = goal_queue(
        tmp_path, "work", {"kid": {"parent": "pack:root", "status": "in-progress"}}, project=""
    )
    pack = goal_queue(tmp_path, "pack", {"root": {"milestone": "m1"}})
    monkeypatch.setenv("CLAUDE_TASKS_ROOTS", str(pack))
    rows = ledger(tmp_path / "tasks", open_item(work / "in-progress" / "kid.md"))

    assert resume_prompt.goal_of_work(resume_prompt.open_items(SID, rows), []).id == "alpha"


def test_a_checklist_that_cannot_be_read_is_skipped_with_a_warning(tmp_path, monkeypatch, capsys):
    prompt_with_checklists(tmp_path, monkeypatch)

    def denied(cls, path):
        raise PermissionError("denied")

    monkeypatch.setattr(goal_checklist.Checklist, "read", classmethod(denied))

    assert resume_prompt.main([SID]) == 0
    assert "skipping unreadable checklist" in capsys.readouterr().err


def test_a_bound_goal_whose_queue_is_unknown_warns_and_keeps_the_hosts_milestone_titles(
    tmp_path, capsys
):
    row = {
        "slug": "gamma",
        "queue_dir": str(tmp_path / "elsewhere" / ".tasks"),
        "milestones": [{"id": "m9", "title": "Nine"}],
    }

    goal = bound_goals.goal_of_row(row, [])

    assert goal.milestone_titles() == {"m9": "Nine"}
    assert "no known queue" in capsys.readouterr().err


def test_the_bound_goals_command_prints_the_ids_and_needs_a_session(host_lib, capsys):
    assert bound_goals.main([SID]) == 0
    assert capsys.readouterr().out.split() == ["alpha"]
    with pytest.raises(SystemExit, match="usage"):
        bound_goals.main([])
