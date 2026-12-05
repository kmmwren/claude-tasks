"""A git_sync run that finds nothing says so, and names the queue beside it that holds the work.

The symptom: run from inside a project queue with a shell-wide $CLAUDE_TASKS_DIR naming another queue,
git_sync resolved the other queue, found nothing pending, printed nothing and exited 0.
"""

import os
import pathlib
import subprocess
import sys

import _paths
import _queue_scope as scope
import git_sync

SCRIPT = pathlib.Path(git_sync.__file__)


def _git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout


def _queue(path: pathlib.Path) -> pathlib.Path:
    path.mkdir(parents=True)
    (path / _paths.CONFIG_FILE).write_text("name = 'q'\n")
    (path / "ready").mkdir()
    return path


def _repo_with_two_queues(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    repo = tmp_path / "repo"
    host = _queue(repo / ".tasks")
    nested = _queue(repo / "x" / ".tasks")
    _git(tmp_path, "init", "-q", "-b", "main", str(repo))
    _git(repo, "config", "user.email", "t@t.t")
    _git(repo, "config", "user.name", "t")
    (nested / "ready" / "a.md").write_text("a\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "seed")
    return host, nested


def _run_sync(cwd: pathlib.Path, queue_env: pathlib.Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, _paths.ENV_VAR: str(queue_env)}
    env.pop(_paths.SESSION_ENV, None)
    return subprocess.run(
        [sys.executable, str(SCRIPT), "msg"], cwd=cwd, env=env, capture_output=True, text=True
    )


def test_running_from_a_nested_queue_syncs_that_queue_not_the_shell_wide_one(tmp_path):
    host, nested = _repo_with_two_queues(tmp_path)
    elsewhere = _queue(tmp_path / "work-tasks")
    (nested / "ready" / "a.md").write_text("changed\n")

    run = _run_sync(nested, elsewhere)

    assert run.returncode == 0
    assert f"git_sync: {nested}: 1 changed paths" in run.stdout
    assert str(elsewhere) not in run.stdout


def test_a_run_with_nothing_pending_names_its_root_and_the_queue_that_holds_the_work(tmp_path):
    host, nested = _repo_with_two_queues(tmp_path)
    (nested / "ready" / "a.md").write_text("changed\n")
    (host / "ready" / "b.md").write_text("b\n")
    _git(host.parent, "add", "-A", "--", str(host / "ready"))
    _git(host.parent, "commit", "-qm", "host")

    run = _run_sync(host, host)

    assert run.returncode == 0
    assert f"git_sync: {host}: nothing to commit" in run.stdout
    assert f"{nested} has 1 uncommitted paths" in run.stderr


def test_pending_count_counts_only_paths_under_the_queue(tmp_path):
    host, nested = _repo_with_two_queues(tmp_path)
    (nested / "ready" / "a.md").write_text("changed\n")
    (host / "ready" / "new.md").write_text("n\n")

    assert scope.pending_count(host) == 1
    assert scope.pending_count(nested) == 1


def test_pending_count_is_zero_outside_a_repo(tmp_path):
    assert scope.pending_count(_queue(tmp_path / "loose")) == 0


def test_no_warnings_outside_a_repo(tmp_path):
    assert scope.elsewhere_warnings(_queue(tmp_path / "loose")) == []


def test_no_warning_when_the_other_queues_are_clean(tmp_path):
    host, _ = _repo_with_two_queues(tmp_path)
    assert scope.elsewhere_warnings(host) == []


def test_a_rename_is_one_changed_path_not_two(tmp_path):
    host, nested = _repo_with_two_queues(tmp_path)
    _git(nested.parent, "mv", ".tasks/ready/a.md", ".tasks/ready/b.md")

    assert scope.elsewhere_warnings(host) == [
        f"{nested} has 1 uncommitted paths this run did not sync (it used {host}). "
        f"Run it from inside {nested} to sync them."
    ]


def test_pending_line_says_nothing_to_commit_for_zero(tmp_path):
    assert scope.pending_line(tmp_path, 0) == f"git_sync: {tmp_path}: nothing to commit"
    assert scope.pending_line(tmp_path, 3) == f"git_sync: {tmp_path}: 3 changed paths"


def test_main_warns_on_stderr_about_the_queue_that_holds_the_work(tmp_path, monkeypatch, capsys):
    host, nested = _repo_with_two_queues(tmp_path)
    (nested / "ready" / "a.md").write_text("changed\n")
    monkeypatch.setattr(git_sync, "sync_commit", lambda msg, ids: None)
    monkeypatch.chdir(host)

    git_sync.main(["msg"])

    seen = capsys.readouterr()
    assert f"git_sync: {host}: nothing to commit" in seen.out
    assert f"{nested} has 1 uncommitted paths" in seen.err


def _repo_with_a_queue_nested_in_a_queue(
    tmp_path: pathlib.Path,
) -> tuple[pathlib.Path, pathlib.Path]:
    repo = tmp_path / "repo"
    parent = _queue(repo / "q")
    nested = _queue(parent / "projects" / "y" / ".tasks")
    _git(tmp_path, "init", "-q", "-b", "main", str(repo))
    _git(repo, "config", "user.email", "t@t.t")
    _git(repo, "config", "user.name", "t")
    (nested / "ready" / "a.md").write_text("a\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "seed")
    (nested / "ready" / "a.md").write_text("changed\n")
    (nested / "ready" / "b.md").write_text("b\n")
    return parent.resolve(), nested.resolve()


def test_a_run_from_the_nested_queue_counts_its_own_paths_and_warns_of_nothing(tmp_path):
    parent, nested = _repo_with_a_queue_nested_in_a_queue(tmp_path)

    assert scope.pending_count(nested) == 2
    assert scope.elsewhere_warnings(nested) == []


def test_a_run_from_the_parent_queue_does_not_count_the_nested_queues_paths_as_its_own(tmp_path):
    parent, nested = _repo_with_a_queue_nested_in_a_queue(tmp_path)

    assert scope.pending_count(parent) == 0
    assert scope.elsewhere_warnings(parent) == [
        f"{nested} has 2 uncommitted paths this run did not sync (it used {parent}). "
        f"Run it from inside {nested} to sync them."
    ]
