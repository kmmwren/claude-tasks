"""A retired queue refuses every writer, and names the queue that replaced it."""

import dataclasses
import pathlib

import add_task
import append_log
import config
import host_land
import init_queue
import pytest
import transition
import triage
import triage_route

from tests.queue_helpers import brief_text, inbox_text
from tests.test_git_sync import git, make_repo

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


def test_triage_refuses_a_retired_queue_and_leaves_its_inbox_alone(retired, monkeypatch):
    monkeypatch.setattr(triage, "LiveSources", lambda root, prs=None: set().__contains__)
    (retired / "inbox" / "filed.md").write_text(inbox_text("filed"))

    with pytest.raises(SystemExit) as refused:
        triage.main(["promote", "--root", str(retired), "--apply"])

    assert str(_successor(retired)) in str(refused.value)
    assert (retired / "inbox" / "filed.md").read_text() == inbox_text("filed")


def test_handoff_refuses_to_log_into_a_brief_of_a_retired_queue(retired):
    before = (retired / "ready" / "kept.md").read_text()

    with pytest.raises(SystemExit) as refused:
        append_log.main(["kept", "handed off", "--root", str(retired)])

    assert str(_successor(retired)) in str(refused.value)
    assert (retired / "ready" / "kept.md").read_text() == before


class RecordingRouter:
    """Counts the briefs handed to it, so a refusal shows as none."""

    def __init__(self):
        self.applied: list[tuple[str, list[str]]] = []
        self.landed = 0

    def plan(self):
        return None

    def apply(self, project, ids):
        self.applied.append((project, list(ids)))
        return True

    def land(self):
        self.landed += 1


def test_the_router_is_handed_nothing_from_a_retired_queue(retired):
    router = RecordingRouter()
    opts = dataclasses.replace(
        triage.Options(
            retired, True, triage.Gate(set().__contains__), None, 5, 1, None, "2026-12-03"
        ),
        router=router,
    )
    routed = triage_route.Decision("kept", "Kept", triage_route.Outcome.ROUTE, ("alpha",))

    with pytest.raises(SystemExit) as refused:
        triage._apply_routes(opts, triage.Report(), [routed])

    assert str(_successor(retired)) in str(refused.value)
    assert router.applied == [] and router.landed == 0


def test_host_land_ships_nothing_from_a_retired_queue(tmp_path):
    queue = init_queue.init_queue(make_repo(tmp_path) / "project" / ".tasks", name="old")
    with (queue / "tasks.toml").open("a") as toml:
        toml.write(f'retired_into = "{SUCCESSOR}"\n')
    (queue / "ready" / "kept.md").write_text(brief_text("kept"))

    with pytest.raises(SystemExit) as refused:
        host_land.land_host_queue(queue)

    assert str(_successor(queue)) in str(refused.value)
    remote_files = git(tmp_path / "remote", "ls-tree", "-r", "--name-only", "main").stdout
    assert "project/.tasks/ready/kept.md" not in remote_files.split()
