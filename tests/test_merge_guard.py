"""Tests for the brief-id guard on automated rebases, the post-merge hook and the queue wiring."""

import io
import pathlib
import subprocess
import sys

import _merge_guard
import git_sync
import pytest
import queue_git_setup
import queue_merge_check

from tests.test_git_sync import _clone_other, git, make_repo

BRIEF = "---\nid: {id}\nstatus: {status}\nblocked_by: []\n---\n\n## Goal\n\ng\n"


def brief(bid: str, status: str = "ready") -> str:
    return BRIEF.format(id=bid, status=status)


def seed(tmp_path):
    """A queue repo and a second writer, both holding ready/b.md, with origin at that state."""
    repo = make_repo(tmp_path)
    (repo / "tasks.toml").write_text('name = "q"\n')
    (repo / "ready" / "b.md").write_text(brief("b"))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "seed b")
    git(repo, "push", "-q", "origin", "main")
    return repo, _clone_other(tmp_path)


def origin_deletes_b(other):
    git(other, "pull", "-q", "origin", "main")
    git(other, "rm", "-q", "ready/b.md")
    git(other, "commit", "-qm", "drop b")
    git(other, "push", "-q", "origin", "main")


def sync_a(repo):
    (repo / "inbox" / "a.md").write_text(brief("a", "inbox"))
    return git_sync.sync_commit_and_push("brief(a): add", root=repo, ids=["a"])


def test_a_sync_whose_rebase_drops_a_brief_is_refused(tmp_path, capsys):
    repo, other = seed(tmp_path)
    origin_deletes_b(other)

    assert sync_a(repo) is False

    git(repo, "fetch", "-q", "origin")
    assert "inbox/a.md" not in git(repo, "ls-tree", "-r", "--name-only", "origin/main").stdout
    assert (repo / "ready" / "b.md").read_text() == brief("b")  # the files stay on disk
    shown = capsys.readouterr().out
    assert "b (filed in ready at local HEAD, filed nowhere now)" in shown


def test_the_same_sync_ships_the_loss_when_the_guard_is_off(tmp_path, monkeypatch):
    """Red without the wiring: what the guard prevents."""
    repo, other = seed(tmp_path)
    origin_deletes_b(other)
    monkeypatch.setattr(_merge_guard, "refusal", lambda *_: None)

    assert sync_a(repo) is True

    git(repo, "fetch", "-q", "origin")
    assert "ready/b.md" not in git(repo, "ls-tree", "-r", "--name-only", "origin/main").stdout


def test_a_sync_that_loses_nothing_still_pushes(tmp_path):
    repo, other = seed(tmp_path)
    (other / "inbox" / "c.md").write_text(brief("c", "inbox"))
    git(other, "add", "-A")
    git(other, "commit", "-qm", "add c")
    git(other, "push", "-q", "origin", "main")

    assert sync_a(repo) is True


def test_a_tree_that_files_one_id_in_two_states_is_refused(tmp_path):
    repo, _ = seed(tmp_path)
    before = git(repo, "rev-parse", "HEAD").stdout.strip()
    (repo / "in-progress" / "b.md").write_text(brief("b", "in-progress"))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "b filed twice")

    why = _merge_guard.refusal(repo, {"local HEAD": before, "upstream": before})

    assert why is not None and "b (now filed in " in why and "in-progress" in why


def test_a_tree_that_loses_and_duplicates_nothing_is_not_refused(tmp_path):
    repo, _ = seed(tmp_path)
    head = git(repo, "rev-parse", "HEAD").stdout.strip()

    assert _merge_guard.refusal(repo, {"local HEAD": head, "upstream": head}) is None


def test_a_guard_that_errors_warns_and_lets_the_rebase_through(tmp_path, capsys, monkeypatch):
    repo, other = seed(tmp_path)
    origin_deletes_b(other)

    def broken(*_):
        raise OSError("disk gone")

    monkeypatch.setattr(_merge_guard, "lost_since", broken)

    assert sync_a(repo) is True
    assert "brief-id check skipped (disk gone)" in capsys.readouterr().err


# ── the post-merge hook and the wiring ──


def merge_losing_b(tmp_path) -> pathlib.Path:
    """A repo where merging `x` (which deleted b) into main leaves b filed nowhere."""
    repo, _ = seed(tmp_path)
    git(repo, "checkout", "-q", "-b", "x")
    git(repo, "rm", "-q", "ready/b.md")
    git(repo, "commit", "-qm", "drop b")
    git(repo, "checkout", "-q", "main")
    (repo / "inbox" / "a.md").write_text(brief("a", "inbox"))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "add a")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge x", "x")
    return repo


def test_the_post_merge_check_warns_about_a_lost_id_and_exits_zero(tmp_path, monkeypatch, capsys):
    repo = merge_losing_b(tmp_path)
    monkeypatch.chdir(repo)

    with pytest.raises(SystemExit) as done:
        queue_merge_check.main(["post-merge"])

    assert done.value.code == 0
    assert "lost-brief-id b: filed in ready at" in capsys.readouterr().err


def test_the_post_merge_check_is_silent_for_a_fast_forward(tmp_path, monkeypatch, capsys):
    repo, _ = seed(tmp_path)
    monkeypatch.chdir(repo)

    with pytest.raises(SystemExit):
        queue_merge_check.main(["post-merge"])

    assert capsys.readouterr().err == ""


def test_the_post_rewrite_check_compares_the_tip_before_and_the_base_after_a_rebase(
    tmp_path, monkeypatch, capsys
):
    repo, other = seed(tmp_path)
    origin_deletes_b(other)
    (repo / "inbox" / "a.md").write_text(brief("a", "inbox"))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "add a")
    git(repo, "pull", "-q", "--rebase", "origin", "main")
    monkeypatch.chdir(repo)
    new = git(repo, "rev-parse", "HEAD").stdout.strip()

    with pytest.raises(SystemExit):
        monkeypatch.setattr(sys, "stdin", io.StringIO(f"old {new}\n"))
        queue_merge_check.main(["post-rewrite", "rebase"])

    assert "lost-brief-id b" in capsys.readouterr().err


def test_a_check_that_cannot_run_still_exits_zero(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit) as done:
        queue_merge_check.main(["post-merge"])

    assert done.value.code == 0
    assert "brief-id check skipped" in capsys.readouterr().err


def test_install_wires_the_driver_attributes_and_both_hooks_once(tmp_path):
    repo = tmp_path / "q"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "core.hooksPath", str(repo / ".git" / "hooks"))
    (repo / "tasks.toml").write_text('name = "q"\n')
    (repo / ".gitattributes").write_text("*.png binary\n")

    assert queue_git_setup.install(repo) and queue_git_setup.install(repo)

    attributes = (repo / ".gitattributes").read_text().splitlines()
    assert attributes[0] == "*.png binary"
    assert attributes.count("ready/*.md merge=claude-tasks-brief") == 1
    assert "brief_merge_driver.py" in git(repo, "config", "merge.claude-tasks-brief.driver").stdout
    for hook in queue_git_setup.HOOKS:
        text = (repo / ".git" / "hooks" / hook).read_text()
        assert text.count("# claude-tasks: begin") == 1 and "queue_merge_check.py" in text


def test_install_does_nothing_outside_a_git_repository(tmp_path):
    assert queue_git_setup.install(tmp_path) is False


def test_the_driver_script_merges_the_three_files_git_hands_it(tmp_path):
    base, ours, theirs = (tmp_path / n for n in ("base", "ours", "theirs"))
    base.write_text(brief("b"))
    ours.write_text(brief("b").replace("blocked_by: []", "blocked_by: [x]"))
    theirs.write_text(brief("b").replace("status: ready", "status: parked"))
    script = pathlib.Path(queue_git_setup.__file__).with_name("brief_merge_driver.py")

    run = subprocess.run([sys.executable, str(script), str(base), str(ours), str(theirs), "b.md"])

    assert run.returncode == 0
    assert "blocked_by: [x]" in ours.read_text() and "status: parked" in ours.read_text()
