"""check_deps.py — one id is one brief: duplicates are findings, and a merge may not drop an id."""

import check_deps
import pytest

from tests.queue_helpers import brief_text, make_queue
from tests.test_git_sync import git


def _host(tmp_path):
    """A git repo (no remote) that will hold queues as `<project>/.tasks`."""
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.email", "ids@example.test")
    git(tmp_path, "config", "user.name", "ids")
    git(tmp_path, "config", "commit.gpgsign", "false")
    return tmp_path


def _commit(repo, message):
    git(repo, "add", "-A")
    assert git(repo, "commit", "-qm", message).returncode == 0


def _findings(root, kind, **kw):
    return [(p.brief, p.detail) for p in check_deps.check(root, **kw) if p.kind == kind]


def test_an_id_filed_in_two_state_folders_of_one_queue_is_a_finding(tmp_path):
    root = make_queue(tmp_path, {"a": {}, "b": {}})
    (root / "done" / "a.md").write_text(brief_text("a", status="done"))

    assert _findings(root, "duplicate-brief-id") == [("a", "filed in done, ready")]


def test_an_id_filed_in_two_queues_of_one_host_repo_is_a_finding_in_each(tmp_path):
    repo = _host(tmp_path)
    alpha = make_queue(repo, {"shared": {}, "only-alpha": {}}, project_name="alpha")
    beta = make_queue(repo, {"shared": {"status": "parked"}}, project_name="beta")

    expected = [("shared", "filed in alpha/.tasks/ready, beta/.tasks/parked")]
    assert _findings(alpha, "duplicate-brief-id") == expected
    assert _findings(beta, "duplicate-brief-id") == expected


def test_distinct_ids_across_the_queues_of_a_host_repo_are_clean(tmp_path):
    repo = _host(tmp_path)
    alpha = make_queue(repo, {"a": {}}, project_name="alpha")
    make_queue(repo, {"b": {}}, project_name="beta")

    assert _findings(alpha, "duplicate-brief-id") == []


def test_queues_in_separate_repos_may_reuse_an_id(tmp_path):
    first = make_queue(tmp_path / "one", {"a": {}})
    second = make_queue(tmp_path / "two", {"a": {}})

    assert _findings(first, "duplicate-brief-id") == []
    assert _findings(second, "duplicate-brief-id") == []


@pytest.fixture
def conflicted(tmp_path):
    """A merge stopped on rename/delete: one side parked `moved`, the other deleted it."""
    repo = _host(tmp_path)
    root = make_queue(repo, {"kept": {}, "moved": {}}, project_name="proj")
    _commit(repo, "base")
    git(repo, "checkout", "-qb", "side")
    (root / "ready" / "moved.md").rename(root / "parked" / "moved.md")
    _commit(repo, "park moved")
    git(repo, "checkout", "-q", "main")
    (root / "ready" / "moved.md").unlink()
    _commit(repo, "delete moved")
    assert git(repo, "merge", "--no-edit", "side").returncode != 0
    return repo, root


def _resolve(repo, *git_args):
    """Settle the stopped merge the way `git status` suggests, then commit it."""
    git(repo, *git_args)
    assert git(repo, "commit", "-qm", "merge").returncode == 0


def _lost(root):
    return _findings(root, "lost-brief-id", against=["HEAD^1", "HEAD^2"])


def test_a_merge_resolved_by_deleting_an_id_one_parent_filed_is_reported(conflicted):
    repo, root = conflicted
    _resolve(repo, "rm", "-q", "--", str(root / "parked" / "moved.md"))

    assert _lost(root) == [("moved", "filed in parked at HEAD^2, filed nowhere now")]


def test_a_merge_that_keeps_every_id_is_clean(conflicted):
    repo, root = conflicted
    _resolve(repo, "add", "--", str(root / "parked" / "moved.md"))

    assert _lost(root) == []


def test_an_id_that_moved_to_done_is_not_lost(conflicted):
    repo, root = conflicted
    (root / "parked" / "moved.md").rename(root / "done" / "moved.md")
    _resolve(repo, "add", "-A")

    assert _lost(root) == []


def test_a_queue_absent_at_a_ref_has_nothing_to_lose(tmp_path):
    repo = _host(tmp_path)
    (repo / "README").write_text("x")
    _commit(repo, "empty")
    root = make_queue(repo, {"a": {}}, project_name="proj")

    assert _findings(root, "lost-brief-id", against=["HEAD"]) == []


def test_no_refs_means_no_conservation_check(conflicted):
    repo, root = conflicted
    _resolve(repo, "rm", "-q", "--", str(root / "parked" / "moved.md"))

    assert _findings(root, "lost-brief-id") == []


def test_the_command_line_takes_each_ref_to_check_against(conflicted, capsys):
    repo, root = conflicted
    _resolve(repo, "rm", "-q", "--", str(root / "parked" / "moved.md"))

    with pytest.raises(SystemExit) as stop:
        check_deps.main(["--root", str(root), "--against", "HEAD^1", "--against", "HEAD^2"])

    assert stop.value.code == 1
    assert "lost-brief-id" in capsys.readouterr().out


def test_a_ref_git_cannot_resolve_stops_the_check_instead_of_passing_it(conflicted):
    repo, root = conflicted
    _resolve(repo, "add", "--", str(root / "parked" / "moved.md"))

    with pytest.raises(SystemExit, match="check_deps: git archive"):
        check_deps.main(["--root", str(root), "--against", "no-such-ref"])
