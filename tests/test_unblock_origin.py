"""The unblock sweep acts on a brief where origin's default branch files it, not on a stale local folder."""

import init_queue
import unblock

from tests.queue_helpers import brief_text
from tests.test_git_sync import _clone_other, git, make_repo

TODAY = "2026-06-02"


def _queue_with_a_releasable_brief(tmp_path):
    """A pushed queue whose `w` waits in blocked/ on a done `dep`."""
    repo = make_repo(tmp_path)
    init_queue.init_queue(repo, name="demo")
    (repo / "done" / "dep.md").write_text(brief_text("dep", status="done"))
    (repo / "blocked" / "w.md").write_text(brief_text("w", status="blocked", blocked_by="[dep]"))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "seed briefs")
    git(repo, "push", "-q", "origin", "main")
    return repo


def _park_on_origin(tmp_path, brief_id):
    """Another clone moves the brief out of blocked/ and pushes, as a restructure does."""
    other = _clone_other(tmp_path)
    git(other, "mv", f"blocked/{brief_id}.md", f"parked/{brief_id}.md")
    git(other, "commit", "-qm", "park")
    git(other, "push", "-q", "origin", "main")


def test_a_brief_origin_has_moved_out_of_blocked_is_not_released_from_the_stale_folder(tmp_path):
    repo = _queue_with_a_releasable_brief(tmp_path)
    _park_on_origin(tmp_path, "w")
    git(repo, "fetch", "-q", "origin")

    assert unblock.release_unblocked(repo, today=TODAY) == []

    assert (repo / "blocked" / "w.md").exists() and not (repo / "ready" / "w.md").exists()


def test_the_sweep_command_fetches_origin_before_it_decides(tmp_path):
    repo = _queue_with_a_releasable_brief(tmp_path)
    _park_on_origin(tmp_path, "w")

    unblock.main(["--root", str(repo), "--no-sync"])

    assert (repo / "blocked" / "w.md").exists() and not (repo / "ready" / "w.md").exists()


def test_a_brief_origin_also_holds_in_blocked_is_still_released(tmp_path):
    repo = _queue_with_a_releasable_brief(tmp_path)
    git(repo, "fetch", "-q", "origin")

    assert unblock.release_unblocked(repo, today=TODAY) == ["w"]


def test_a_brief_origin_has_never_seen_is_still_released(tmp_path):
    repo = _queue_with_a_releasable_brief(tmp_path)
    (repo / "blocked" / "fresh.md").write_text(
        brief_text("fresh", status="blocked", blocked_by="[dep]")
    )

    assert unblock.release_unblocked(repo, today=TODAY) == ["fresh", "w"]


def test_a_queue_with_no_origin_is_swept_from_its_own_folders(tmp_path):
    repo = _queue_with_a_releasable_brief(tmp_path)
    git(repo, "remote", "remove", "origin")

    assert unblock.release_unblocked(repo, today=TODAY) == ["w"]
