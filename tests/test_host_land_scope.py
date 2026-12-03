"""A queue inside another repo lands only the briefs and paths its write names; the sweep lands the rest."""

import pathlib

import git_sync

from tests.test_git_sync import git, make_repo


def _hosted_queue(tmp_path: pathlib.Path) -> pathlib.Path:
    queue = make_repo(tmp_path) / "project" / ".tasks"
    for status in ("ready", "done"):
        (queue / status).mkdir(parents=True)
    return queue


def _on_origin(tmp_path: pathlib.Path) -> set[str]:
    return set(git(tmp_path / "remote", "ls-tree", "-r", "--name-only", "main").stdout.split())


def _land(queue: pathlib.Path, *ids: str, paths: tuple[str, ...] = ()) -> None:
    result = git_sync.sync_commit("land", queue, ids=ids, paths=paths)
    assert result is git_sync.SyncResult.HOSTED


def test_a_named_brief_lands_and_another_writers_pending_brief_does_not(tmp_path):
    queue = _hosted_queue(tmp_path)
    (queue / "ready" / "mine.md").write_text("mine")
    (queue / "ready" / "theirs.md").write_text("half-edited by another session")

    _land(queue, "mine")

    assert _on_origin(tmp_path) >= {"project/.tasks/ready/mine.md"}
    assert "project/.tasks/ready/theirs.md" not in _on_origin(tmp_path)
    assert (queue / "ready" / "theirs.md").read_text() == "half-edited by another session"


def test_a_named_brief_that_moved_lands_its_new_file_and_removes_its_old_one(tmp_path):
    queue = _hosted_queue(tmp_path)
    (queue / "ready" / "moved.md").write_text("v1")
    (queue / "ready" / "theirs.md").write_text("another writer")
    _land(queue, "moved", "theirs")
    (queue / "ready" / "moved.md").rename(queue / "done" / "moved.md")
    (queue / "ready" / "theirs.md").write_text("another writer, edited since")

    _land(queue, "moved")

    shipped = git(tmp_path / "remote", "show", "main:project/.tasks/ready/theirs.md").stdout
    assert shipped == "another writer"
    assert "project/.tasks/done/moved.md" in _on_origin(tmp_path)
    assert "project/.tasks/ready/moved.md" not in _on_origin(tmp_path)


def test_a_named_path_lands_and_an_unnamed_file_beside_it_does_not(tmp_path):
    queue = _hosted_queue(tmp_path)
    (queue / "moves.log").write_text("moved")
    (queue / "ready" / "theirs.md").write_text("another writer")

    _land(queue, paths=("moves.log",))

    assert "project/.tasks/moves.log" in _on_origin(tmp_path)
    assert "project/.tasks/ready/theirs.md" not in _on_origin(tmp_path)


def test_the_sweep_lands_every_pending_brief(tmp_path):
    queue = _hosted_queue(tmp_path)
    (queue / "ready" / "mine.md").write_text("mine")
    (queue / "ready" / "theirs.md").write_text("another writer")

    assert git_sync.sweep(queue) is True

    assert _on_origin(tmp_path) >= {
        "project/.tasks/ready/mine.md",
        "project/.tasks/ready/theirs.md",
    }
