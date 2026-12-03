"""A retired queue refuses new briefs and transitions, and names the queue that replaced it."""

import pathlib

import add_task
import config
import init_queue
import pytest
import transition

from tests.queue_helpers import brief_text

SUCCESSOR = "../successor/.tasks"


@pytest.fixture
def retired(tmp_path):
    queue = init_queue.init_queue(tmp_path / "old" / ".tasks", name="old")
    (queue / "ready" / "kept.md").write_text(brief_text("kept"))
    with (queue / "tasks.toml").open("a") as toml:
        toml.write(f'retired_into = "{SUCCESSOR}"\n')
    return queue


def _successor(queue: pathlib.Path) -> pathlib.Path:
    return (queue / SUCCESSOR).resolve()


def test_a_queue_names_the_queue_it_was_retired_into(retired):
    assert config.retired_into(retired) == _successor(retired)


def test_a_live_queue_is_retired_into_nothing(tmp_path):
    assert config.retired_into(init_queue.init_queue(tmp_path / "live", name="live")) is None


def test_a_folded_session_queue_is_retired_into_its_parent(tmp_path):
    queue = init_queue.init_queue(tmp_path / "s", name="s")
    parent = tmp_path / "parent"
    (queue / "tasks.toml").write_text(
        f'[session]\nid = "abc"\nlifecycle = "folded"\nfold_to = "{parent}"\n'
    )

    assert config.retired_into(queue) == parent


def test_add_task_refuses_a_retired_queue_and_names_the_live_one(retired):
    with pytest.raises(SystemExit) as refused:
        add_task.main(["--title", "New work", "--root", str(retired), "--no-sync"])

    assert str(_successor(retired)) in str(refused.value)
    assert [p.name for p in (retired / "inbox").glob("*.md")] == []


def test_transition_refuses_to_move_a_brief_in_a_retired_queue(retired):
    with pytest.raises(SystemExit) as refused:
        transition.main(["move", "kept", "done", "--root", str(retired), "--no-sync"])

    assert str(_successor(retired)) in str(refused.value)
    assert (retired / "ready" / "kept.md").exists()


def test_transition_refuses_to_declare_dependencies_in_a_retired_queue(retired):
    with pytest.raises(SystemExit) as refused:
        transition.main(["declare", "kept", "--no-deps", "--root", str(retired), "--no-sync"])

    assert str(_successor(retired)) in str(refused.value)


def test_transition_still_resolves_a_brief_in_a_retired_queue(retired, capsys):
    transition.main(["resolve", "kept", "--root", str(retired)])

    assert "kept" in capsys.readouterr().out
