"""A queue write records only the files it names, and refuses an id that two queues file.

Regression: a `declare` on one brief committed 58 files a consolidation session had left pending in the
same queue directory, and a later move resurrected a done brief from a stray copy in a second queue.
"""

import os

import git_sync
import pytest
import transition
from queue_ambiguity import require_single_queue

from tests.queue_helpers import brief_text, make_queue
from tests.test_git_sync import _landed_files, _nested_queue, git, make_repo


def test_a_named_write_to_a_nested_queue_leaves_its_neighbours_pending(tmp_path):
    _, queue = _nested_queue(tmp_path)
    (queue / "ready" / "mine.md").write_text("mine")
    (queue / "ready" / "stray.md").write_text("a session's work in progress")

    result = git_sync.sync_commit("brief(mine): declare", root=queue, ids=["mine"])

    assert result is git_sync.SyncResult.HOSTED
    assert "project/.tasks/ready/mine.md" in _landed_files(tmp_path)
    assert "project/.tasks/ready/stray.md" not in _landed_files(tmp_path)
    assert (queue / "ready" / "stray.md").read_text() == "a session's work in progress"


def test_a_named_path_write_to_a_nested_queue_lands_only_that_path(tmp_path):
    _, queue = _nested_queue(tmp_path)
    (queue / "ready" / "stray.md").write_text("stray")
    (queue / "facts").mkdir()
    (queue / "facts" / "mine.toml").write_text("x = 1")

    git_sync.sync_commit("facts: mine", root=queue, paths=["facts/mine.toml"])

    assert _landed_files(tmp_path) >= {"project/.tasks/facts/mine.toml"}
    assert "project/.tasks/ready/stray.md" not in _landed_files(tmp_path)


def test_the_sweep_still_lands_everything_pending(tmp_path):
    _, queue = _nested_queue(tmp_path)
    (queue / "ready" / "a.md").write_text("a")
    (queue / "ready" / "b.md").write_text("b")

    git_sync.sync_commit("queue: sync uncommitted briefs", root=queue, paths=["."])

    assert {"project/.tasks/ready/a.md", "project/.tasks/ready/b.md"} <= _landed_files(tmp_path)


def test_a_path_staged_by_someone_else_is_not_swept_into_a_queue_commit(tmp_path, capsys):
    repo = make_repo(tmp_path)
    (repo / "ready" / "mine.md").write_text("mine")
    (repo / "ready" / "theirs.md").write_text("theirs")
    git(repo, "add", "ready/theirs.md")

    git_sync.sync_commit("brief(mine): captured", root=repo, ids=["mine"])

    committed = git(repo, "show", "--name-only", "--format=", "HEAD").stdout.split()
    assert committed == ["ready/mine.md"]
    assert git(repo, "diff", "--cached", "--name-only").stdout.split() == ["ready/theirs.md"]
    assert "1 staged path(s) this write did not name" in capsys.readouterr().out


def _two_queues(tmp_path, monkeypatch):
    mine = make_queue(tmp_path, {"twin": {"status": "ready"}}, project_name="mine")
    other = make_queue(tmp_path, {}, project_name="other")
    (other / "done" / "twin.md").write_text(brief_text("twin", status="done"))
    monkeypatch.setenv("CLAUDE_TASKS_ROOTS", os.pathsep.join([str(mine), str(other)]))
    return mine, other


def test_an_id_filed_in_two_queues_is_an_error_not_a_pick(tmp_path, monkeypatch):
    mine, other = _two_queues(tmp_path, monkeypatch)

    with pytest.raises(ValueError, match="more than one queue") as raised:
        require_single_queue("twin", mine)

    assert str(other) in str(raised.value)


def test_moving_an_id_filed_in_two_queues_changes_nothing(tmp_path, monkeypatch):
    mine, _ = _two_queues(tmp_path, monkeypatch)

    with pytest.raises(ValueError, match="more than one queue"):
        transition.move_brief("twin", "parked", mine)

    assert (mine / "ready" / "twin.md").exists()


def test_an_id_filed_in_one_queue_passes(tmp_path, monkeypatch):
    mine, _ = _two_queues(tmp_path, monkeypatch)
    (mine / "ready" / "solo.md").write_text(brief_text("solo"))

    require_single_queue("solo", mine)
