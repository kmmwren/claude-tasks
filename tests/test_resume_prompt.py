"""Tests for resume_prompt.py: the successor prompt rebuilt from a session's ledger and mission."""

import json
import pathlib
import re

import pytest
import resume_prompt

SID = "new-id"


def ledger(root: pathlib.Path, *rows: dict[str, object]) -> pathlib.Path:
    folder = root / SID
    folder.mkdir(parents=True)
    for row in rows:
        (folder / f"{row['id']}.json").write_text(json.dumps(row))
    return root


def item(id_: str, status: str, **meta: str) -> dict[str, object]:
    return {"id": id_, "subject": f"task {id_}", "status": status, "metadata": meta}


@pytest.fixture
def rows(tmp_path: pathlib.Path) -> pathlib.Path:
    return ledger(
        tmp_path / "tasks",
        item("1", "completed", brief="done/a.md"),
        item("2", "pending", brief="inbox/b.md"),
        item("3", "in_progress", brief="inbox/c.md", blocker="waits on CI"),
        item("10", "in_progress", brief="ready/d.md"),
        item("4", "pending"),
    )


def test_open_items_put_in_progress_first_unblocked_first_then_ledger_order(
    rows: pathlib.Path,
) -> None:
    assert [i.id for i in resume_prompt.open_items(SID, rows)] == ["10", "3", "2", "4"]


def test_line_names_the_brief_blocker_and_a_missing_brief(rows: pathlib.Path) -> None:
    lines = [i.line() for i in resume_prompt.open_items(SID, rows)]
    assert "- #3 [in_progress] task 3; brief inbox/c.md; blocked: waits on CI" in lines
    assert "- #4 [pending] task 4; no brief yet: file one first" in lines


def test_mission_is_found_by_a_previous_session_id(tmp_path: pathlib.Path) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "sessions": [
                    {
                        "id": "current",
                        "name": "Checkout",
                        "mission": "Ship checkout.",
                        "previous_ids": [SID],
                    }
                ]
            }
        )
    )
    found = resume_prompt.Mission.lookup(SID, registry, tmp_path / "jobs")
    assert found == resume_prompt.Mission("Checkout", "Ship checkout.")


def test_mission_is_found_by_the_roster_entrys_job_short_id(tmp_path: pathlib.Path) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps({"sessions": [{"id": "x", "name": "PRs", "mission": "Zero.", "job": SID[:8]}]})
    )
    found = resume_prompt.Mission.lookup(SID, registry, tmp_path / "jobs")
    assert found == resume_prompt.Mission("PRs", "Zero.")


def test_pinned_session_off_the_roster_takes_its_job_name(tmp_path: pathlib.Path) -> None:
    job = tmp_path / "jobs" / SID[:8]
    job.mkdir(parents=True)
    (job / "state.json").write_text(json.dumps({"name": "Checkout"}))
    mission = resume_prompt.Mission.lookup(SID, tmp_path / "missing.json", tmp_path / "jobs")
    assert (
        resume_prompt.header(SID, mission) == f'Resume long-running session "Checkout" (was {SID}).'
    )


def test_prompt_without_a_registry_entry_still_lists_the_work(
    rows: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    mission = resume_prompt.Mission.lookup(SID, tmp_path / "missing.json", tmp_path / "jobs")
    prompt = resume_prompt.render(SID, mission, resume_prompt.open_items(SID, rows))
    assert prompt.startswith(f"Resume the open work of session {SID}.")
    assert "run /claude-tasks:handoff" in prompt and "task 1;" not in prompt


def test_corrupt_registry_and_ledger_file_degrade_instead_of_crashing(
    rows: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    (rows / SID / "bad.json").write_text("{not json")
    registry = tmp_path / "registry.json"
    registry.write_text("[]")
    assert resume_prompt.Mission.lookup(SID, registry, tmp_path / "jobs") is None
    assert [i.id for i in resume_prompt.open_items(SID, rows)] == ["10", "3", "2", "4"]


def test_main_reads_session_id_from_the_environment(
    rows: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    monkeypatch.setenv("CLAUDE_TASKS_LEDGER_ROOT", str(rows))
    monkeypatch.setenv("LONG_RUNNING_REGISTRY", str(tmp_path / "none.json"))
    monkeypatch.setenv("LONG_RUNNING_JOBS", str(tmp_path / "no-jobs"))
    assert resume_prompt.main([]) == 0
    assert "- #10 [in_progress] task 10; brief ready/d.md" in capsys.readouterr().out


def test_a_live_subagent_is_named_under_the_item_it_serves(tmp_path: pathlib.Path) -> None:
    agent = {
        "kind": "agent",
        "name": "wc-8572 slim",
        "asked": "slim the PR down to the module list",
        "output": "/tmp/agents/slim.output",
        "collect": "Read the output file; re-run with the same prompt if it is missing",
    }
    served = item("5", "in_progress", brief="ready/e.md")
    served["metadata"] = {"brief": "ready/e.md", "agents": [agent, "junk", {"kind": "task"}]}
    rows = ledger(tmp_path / "tasks", served, item("6", "pending", brief="inbox/f.md"))
    prompt = resume_prompt.render(SID, None, resume_prompt.open_items(SID, rows))
    assert prompt.splitlines()[-4:] == [
        "- #5 [in_progress] task 5; brief ready/e.md",
        "  - running agent wc-8572 slim; asked: slim the PR down to the module list; "
        "output /tmp/agents/slim.output; "
        "collect: Read the output file; re-run with the same prompt if it is missing",
        "  - running task (unnamed)",
        "- #6 [pending] task 6; brief inbox/f.md",
    ]
    assert "junk" not in prompt


def test_an_item_with_no_agents_or_malformed_agents_prints_one_line(tmp_path: pathlib.Path) -> None:
    rows = ledger(
        tmp_path / "tasks",
        {
            **item("7", "pending", brief="inbox/g.md"),
            "metadata": {"brief": "inbox/g.md", "agents": "x"},
        },
    )
    (only,) = resume_prompt.open_items(SID, rows)
    assert only.lines() == ["- #7 [pending] task 7; brief inbox/g.md"]


def test_main_without_a_session_id_exits_with_a_usage_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    with pytest.raises(SystemExit) as raised:
        resume_prompt.main([])
    assert raised.value.code == 2


def test_an_item_closed_into_an_open_brief_prints_its_action_task_command(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_TASKS_DIR", str(tmp_path / "default-queue"))
    queue = tmp_path / "q"
    (queue / "ready").mkdir(parents=True)
    (queue / "ready" / "rel-dbt.md").write_text("x")
    (queue / "done").mkdir()
    (queue / "done" / "moved.md").write_text("x")
    rows = ledger(
        tmp_path / "tasks",
        item("1", "completed", handed_to=str(queue / "ready" / "rel-dbt.md")),
        item("2", "completed", handed_to=str(queue / "ready" / "moved.md")),
        item("3", "completed", brief="done/a.md"),
        item("4", "completed", handed_to="session_01AbCdEfGh"),
        item("5", "completed", evidence="https://example.com"),
    )
    handed = resume_prompt.handoffs(SID, rows)
    prompt = resume_prompt.render(SID, None, resume_prompt.open_items(SID, rows), handed)
    assert [h.brief.stem for h in handed] == ["rel-dbt"]
    assert "\n/claude-tasks:action-task rel-dbt\n- rel-dbt  (task 1; brief " in prompt
    assert "seed the next one" not in prompt


def _file(queue: pathlib.Path, folder: str, brief_id: str) -> None:
    (queue / folder).mkdir(parents=True, exist_ok=True)
    (queue / folder / f"{brief_id}.md").write_text("x")


def test_a_stale_brief_path_is_re_resolved_and_a_brief_now_in_done_is_skipped(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    queue = tmp_path / "q"
    _file(queue, "done", "shipped")
    _file(queue, "in-progress", "started")
    rows = ledger(
        tmp_path / "tasks",
        item("1", "completed", brief="~/q/ready/shipped.md"),
        item("2", "completed", brief="~/q/ready/started.md"),
        item("3", "completed", brief="~/q/ready/deleted.md"),
    )
    handed = resume_prompt.handoffs(SID, rows, tmp_path / "projects")
    assert [h.brief for h in handed] == [queue / "in-progress" / "started.md"]


def test_an_item_handed_to_a_brief_id_is_listed_with_that_brief_unless_it_is_done(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_TASKS_DIR", str(tmp_path / "default-queue"))
    queue = tmp_path / "q"
    _file(queue, "blocked", "waits")
    _file(queue, "ready", "queued")
    _file(queue, "done", "finished")
    stale = str(queue / "ready" / "origin.md")
    rows = ledger(
        tmp_path / "tasks",
        item("1", "completed", brief=stale, handed_to="waits"),
        item("2", "completed", brief=stale, handed_to="queued"),
        item("3", "completed", brief=stale, handed_to="finished"),
        item("4", "completed", brief=stale, handed_to="session 555da8a5 (ledger #33)"),
        item("5", "completed", handed_to="queued"),
    )
    handed = resume_prompt.handoffs(SID, rows, tmp_path / "projects")
    assert [h.brief for h in handed] == [
        queue / "blocked" / "waits.md",
        queue / "ready" / "queued.md",
    ]
    assert handed[0].line().startswith("- waits  (task 1; brief ")


def test_a_handoff_recorded_only_as_brief_ids_resolves_through_its_evidence_path(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_TASKS_DIR", str(tmp_path / "default-queue"))
    queue = tmp_path / "q"
    _file(queue, "ready", "moved-on")
    filed = str(queue / "inbox" / "moved-on.md")
    rows = ledger(
        tmp_path / "tasks",
        item("1", "completed", brief="moved-on", handed_to="moved-on", evidence=filed),
    )
    handed = resume_prompt.handoffs(SID, rows, tmp_path / "projects")
    assert [h.brief for h in handed] == [queue / "ready" / "moved-on.md"]


def test_a_bare_brief_id_with_no_path_is_found_in_the_default_queue_and_a_lost_one_warns(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    default = tmp_path / "default-queue"
    monkeypatch.setenv("CLAUDE_TASKS_DIR", str(default))
    _file(default, "blocked", "waiting-brief")
    rows = ledger(
        tmp_path / "tasks",
        item("1", "completed", handed_to="waiting-brief"),
        item("2", "completed", brief="vanished-brief"),
        item("3", "completed", handed_to="session_01AbCdEfGh"),
    )
    handed = resume_prompt.handoffs(SID, rows, tmp_path / "projects")
    assert [h.brief for h in handed] == [default / "blocked" / "waiting-brief.md"]
    assert (
        capsys.readouterr().err == f"resume_prompt: #2 handed to vanished-brief, not in {default}\n"
    )


def test_open_items_print_before_handoffs(rows: pathlib.Path) -> None:
    handed = [resume_prompt.Handoff(pathlib.Path("ready/x.md"), "task x")]
    prompt = resume_prompt.render(SID, None, resume_prompt.open_items(SID, rows), handed)
    assert prompt.index("- #10 [in_progress]") < prompt.index("/claude-tasks:action-task x")


def test_the_prompt_tells_the_successor_to_start_every_item_at_once(rows: pathlib.Path) -> None:
    handed = [resume_prompt.Handoff(pathlib.Path("ready/x.md"), "task x")]
    prompt = " ".join(
        resume_prompt.render(SID, None, resume_prompt.open_items(SID, rows), handed).split()
    )
    assert "start every item in your first message" in prompt
    assert "batched as parallel tool calls" in prompt
    assert "this session commits, pushes, opens the PRs and runs every CI watcher" in prompt
    assert "List order matters only where an item's brief lists blocked_by" in prompt
    assert "Start them all with the commands below" in prompt
    assert "in this order" not in prompt
    assert "—" not in prompt


def _turn(role: str, block: dict[str, object]) -> str:
    return json.dumps({"type": role, "message": {"role": role, "content": [block]}})


def test_a_completed_item_whose_file_is_gone_is_read_back_from_the_transcript(
    tmp_path: pathlib.Path,
) -> None:
    brief = tmp_path / "q" / "ready" / "rel-dbt.md"
    brief.parent.mkdir(parents=True)
    brief.write_text("x")
    refused = {
        "taskId": "29",
        "status": "completed",
        "metadata": {"handed_to": str(tmp_path / "q/ready/nope.md")},
    }
    accepted = {"taskId": "29", "status": "completed", "metadata": {"handed_to": str(brief)}}
    lines = [
        _turn("assistant", {"type": "tool_use", "id": "a", "name": "TaskUpdate", "input": refused}),
        _turn(
            "user",
            {"type": "tool_result", "tool_use_id": "a", "is_error": True, "content": "BLOCKED"},
        ),
        _turn(
            "assistant", {"type": "tool_use", "id": "b", "name": "TaskUpdate", "input": accepted}
        ),
        _turn("user", {"type": "tool_result", "tool_use_id": "b", "content": "Updated task #29"}),
    ]
    projects = tmp_path / "projects"
    (projects / "-cwd").mkdir(parents=True)
    (projects / "-cwd" / f"{SID}.jsonl").write_text("\n".join(lines) + "\nnot json\n")
    handed = resume_prompt.handoffs(SID, tmp_path / "tasks", projects)
    assert [str(h.brief) for h in handed] == [str(brief)]


def test_no_transcript_means_no_handoffs(tmp_path: pathlib.Path) -> None:
    assert resume_prompt.handoffs(SID, tmp_path / "tasks", tmp_path / "projects") == []


@pytest.mark.parametrize("line", ["not json", "[1, 2]", '"text"', '{"message": "plain"}'])
def test_a_transcript_line_that_is_not_a_message_object_has_no_blocks(line: str) -> None:
    assert resume_prompt._blocks(line) == []


def test_a_three_item_handoff_prints_one_command_that_starts_all_three(rows: pathlib.Path) -> None:
    handed = [
        resume_prompt.Handoff(pathlib.Path(f"ready/{n}.md"), f"task {n}")
        for n in ("aa", "bb", "cc")
    ]
    prompt = resume_prompt.render(SID, None, resume_prompt.open_items(SID, rows), handed)
    commands = [line for line in prompt.splitlines() if "/claude-tasks:action-task" in line]
    assert commands == ["/claude-tasks:action-task aa bb cc"]
    assert "dispatches one agent per brief in a single message" in " ".join(prompt.split())


def test_no_handoffs_means_no_fan_out_command(rows: pathlib.Path) -> None:
    prompt = resume_prompt.render(SID, None, resume_prompt.open_items(SID, rows), [])
    assert "/claude-tasks:action-task" not in prompt


def test_the_command_below_clause_appears_only_when_a_command_is_printed(
    rows: pathlib.Path,
) -> None:
    items = resume_prompt.open_items(SID, rows)
    handed = [resume_prompt.Handoff(pathlib.Path("ready/x.md"), "task x")]
    bare = " ".join(resume_prompt.render(SID, None, items, []).split())
    full = " ".join(resume_prompt.render(SID, None, items, handed).split())
    assert "commands below" not in bare
    assert "batched as parallel tool calls: each open item through its own action-task" in bare
    assert "commands below" in full
    assert "each other open item through its own action-task" in full


def test_the_item_agent_reads_the_brief_and_the_coordinating_session_does_not(
    rows: pathlib.Path,
) -> None:
    prompt = " ".join(resume_prompt.render(SID, None, resume_prompt.open_items(SID, rows)).split())
    assert "The agent working an item reads its brief and re-checks live state" in prompt
    assert "This session does not read brief bodies" in prompt
    assert "an item it works itself goes through action-task, which reads that brief" in prompt
    assert "Read the brief and re-check" not in prompt


# Mirrors gates.d/block-serial-queue-loop.py in claude-config: the Stop gate reads the prompt with these.
GATE_FAN_OUT = re.compile(
    r"^[ \t]*/claude-tasks:action-task((?:[ \t]+[a-z0-9][a-z0-9-]*[a-z0-9])+)[ \t]*$", re.MULTILINE
)
GATE_REFERENCE = re.compile(
    r"^[ \t]*-[ \t]+([a-z0-9][a-z0-9-]*[a-z0-9])[ \t]+(\(.*)$", re.MULTILINE
)


def _handed(*ids: str) -> list[resume_prompt.Handoff]:
    return [resume_prompt.Handoff(pathlib.Path(f"ready/{i}.md"), f"task {i}") for i in ids]


def _command_lines(prompt: str) -> list[str]:
    return [line for line in prompt.splitlines() if line.startswith("/claude-tasks:action-task")]


def test_a_well_formed_batch_prints_lines_the_stop_gate_parses(rows: pathlib.Path) -> None:
    ids = ("alpha-one", "b2", "queue-loop-dispatches-x")
    prompt = resume_prompt.render(SID, None, resume_prompt.open_items(SID, rows), _handed(*ids))
    commands = _command_lines(prompt)
    assert len(commands) == 1 and GATE_FAN_OUT.search(commands[0])
    assert GATE_FAN_OUT.search(commands[0]).group(1).split() == list(ids)
    assert [m.group(1) for m in GATE_REFERENCE.finditer(prompt)] == list(ids)


def test_an_odd_id_is_run_singly_and_leaves_the_fan_out_line_intact(rows: pathlib.Path) -> None:
    prompt = resume_prompt.render(
        SID, None, resume_prompt.open_items(SID, rows), _handed("good-one", "Odd_Id.v2", "good-two")
    )
    commands = _command_lines(prompt)
    assert commands == [
        "/claude-tasks:action-task good-one good-two",
        "/claude-tasks:action-task Odd_Id.v2",
    ]
    assert GATE_FAN_OUT.search(commands[0])


@pytest.mark.parametrize("odd", ["Upper", "snake_case", "dotted.id", "x"])
def test_each_kind_of_nonconforming_id_is_kept_off_the_fan_out_line(odd: str) -> None:
    handed = _handed("good-one", odd)
    assert resume_prompt.fan_out_command(handed) == "/claude-tasks:action-task good-one"
    assert resume_prompt.single_commands(handed) == [f"/claude-tasks:action-task {odd}"]


def test_a_batch_of_only_odd_ids_has_no_fan_out_line() -> None:
    assert resume_prompt.fan_out_command([]) == ""
    assert resume_prompt.fan_out_command(_handed("Odd")) == ""
