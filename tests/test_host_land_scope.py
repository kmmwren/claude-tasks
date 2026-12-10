"""A queue in a subdirectory of its host repo ships its own paths and nothing else the host holds.

A land that ships every pending file of the host, rather than the queue's own, pushes the brief together
with every untracked file around it: worktree gitlinks, prototype folders, a sibling queue's sync lock.
"""

import pathlib
import subprocess

import add_task
import git_sync
import pytest
import transition

from tests.queue_helpers import make_queue
from tests.remote_queue import push
from tests.test_git_sync import git, make_repo

BRIEF_ID = "rotate-the-api-key"
QUEUE_DIR = "experiments/lite"
LOCK = ".tasks-sync.lock"
LOCK_CASES = pytest.mark.parametrize(
    "queue_ignores_lock", [True, False], ids=["lock-ignored", "lock-unignored"]
)


def _host_with_subdirectory_queue(
    tmp_path: pathlib.Path, *, queue_ignores_lock: bool
) -> tuple[pathlib.Path, pathlib.Path, str]:
    """A pushed host repo whose queue sits two levels down, as `.tasks` does in a larger repo; with its seed sha."""
    repo = make_repo(tmp_path)
    queue = make_queue(repo, {BRIEF_ID: {}}, project_name=QUEUE_DIR)
    if not queue_ignores_lock:
        (queue / ".gitignore").unlink()
    seed = push(repo, "seed the host with its queue")
    return repo, queue, seed


def _litter_the_host_outside_the_queue(repo: pathlib.Path) -> None:
    """What a working checkout holds besides the queue: loose files, a nested git repo, a sibling queue's lock."""
    (repo / "scratch.txt").write_text("notes")
    (repo / "module-config-prototype").mkdir()
    (repo / "module-config-prototype" / "extract.py").write_text("print()")
    nested = repo / ".claude" / "worktrees" / "agent-a1"
    nested.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(nested)], check=True)
    subprocess.run(
        ["git", "-C", str(nested), "-c", "user.name=t", "-c", "user.email=t@t"]
        + ["commit", "-q", "-m", "x", "--allow-empty"],
        check=True,
    )
    sibling = repo / "projects" / "inventory-api" / ".tasks"
    sibling.mkdir(parents=True)
    (sibling / LOCK).write_text("")


def _shipped_since(repo: pathlib.Path, base: str) -> list[str]:
    """Name-status of every change origin's main took after `base`, one line each."""
    git(repo, "fetch", "-q", "origin")
    log = git(repo, "log", "--no-renames", "--name-status", "--format=", f"{base}..origin/main")
    return sorted(line for line in log.stdout.splitlines() if line)


@LOCK_CASES
def test_a_brief_move_ships_only_the_brief_from_a_subdirectory_queue(tmp_path, queue_ignores_lock):
    repo, queue, seed = _host_with_subdirectory_queue(
        tmp_path, queue_ignores_lock=queue_ignores_lock
    )
    _litter_the_host_outside_the_queue(repo)
    (queue / LOCK).write_text("")

    transition.main(["move", BRIEF_ID, "in-progress", "--root", str(queue)])

    brief_dir = f"{QUEUE_DIR}/.tasks"
    assert _shipped_since(repo, seed) == [
        f"A\t{brief_dir}/in-progress/{BRIEF_ID}.md",
        f"D\t{brief_dir}/ready/{BRIEF_ID}.md",
    ]
    assert git(repo, "rev-list", "--count", f"{seed}..origin/main").stdout.strip() == "1"
    untracked = git(repo, "status", "--porcelain", "--untracked-files=normal").stdout
    assert "?? scratch.txt" in untracked and "?? module-config-prototype/" in untracked


@LOCK_CASES
def test_the_sweep_ships_only_the_queues_pending_files_from_a_subdirectory_queue(
    tmp_path, queue_ignores_lock
):
    repo, queue, seed = _host_with_subdirectory_queue(
        tmp_path, queue_ignores_lock=queue_ignores_lock
    )
    _litter_the_host_outside_the_queue(repo)
    (queue / "inbox" / "fresh.md").write_text("a straggler")
    (queue / LOCK).write_text("")

    assert git_sync.sweep(queue) is True

    assert _shipped_since(repo, seed) == [f"A\t{QUEUE_DIR}/.tasks/inbox/fresh.md"]


STAGED_ID = "unblock-the-hop"


def _host_with_a_staged_unblock(
    tmp_path: pathlib.Path,
) -> tuple[pathlib.Path, pathlib.Path, str, str]:
    """A host whose queue holds a blocked brief another write has `git mv`d to ready/ and edited."""
    repo = make_repo(tmp_path)
    queue = make_queue(
        repo, {BRIEF_ID: {}, STAGED_ID: {"status": "blocked"}}, project_name=QUEUE_DIR
    )
    seed = push(repo, "seed the host with its queue")
    git(repo, "mv", f"{QUEUE_DIR}/.tasks/blocked/{STAGED_ID}.md", f"{QUEUE_DIR}/.tasks/ready/")
    staged = queue / "ready" / f"{STAGED_ID}.md"
    staged.write_text(staged.read_text().replace("status: blocked", "status: ready"))
    return repo, queue, seed, f"{QUEUE_DIR}/.tasks/ready/{STAGED_ID}.md"


def test_a_move_records_only_its_own_brief_not_renames_another_write_left_staged(tmp_path):
    repo, queue, seed, staged_path = _host_with_a_staged_unblock(tmp_path)

    transition.main(["move", BRIEF_ID, "in-progress", "--root", str(queue)])

    assert _shipped_since(repo, seed) == [
        f"A\t{QUEUE_DIR}/.tasks/in-progress/{BRIEF_ID}.md",
        f"D\t{QUEUE_DIR}/.tasks/ready/{BRIEF_ID}.md",
    ]
    held = git(repo, "status", "--porcelain").stdout
    assert staged_path in held and f"blocked/{STAGED_ID}.md" in held


def test_syncing_a_brief_after_another_writes_land_never_records_it_deleted(tmp_path):
    repo, queue, seed, staged_path = _host_with_a_staged_unblock(tmp_path)

    transition.main(["move", BRIEF_ID, "in-progress", "--root", str(queue)])
    git_sync.sync_commit(f"unblock {STAGED_ID}", queue, ids=[STAGED_ID])

    assert (repo / staged_path).is_file()
    assert [line for line in _shipped_since(repo, seed) if line.startswith("D")] == [
        f"D\t{QUEUE_DIR}/.tasks/blocked/{STAGED_ID}.md",
        f"D\t{QUEUE_DIR}/.tasks/ready/{BRIEF_ID}.md",
    ]


def test_a_named_brief_gone_from_disk_beside_an_unchanged_twin_is_not_recorded_deleted(
    tmp_path, capsys
):
    repo, queue, seed = _host_with_subdirectory_queue(tmp_path, queue_ignores_lock=True)
    twin = queue / "blocked" / f"{BRIEF_ID}.md"
    twin.write_text("an older copy")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "an older copy filed under blocked/")
    (queue / "ready" / f"{BRIEF_ID}.md").unlink()

    assert git_sync.sync_commit("sync", queue, ids=[BRIEF_ID]) is git_sync.SyncResult.HOSTED

    assert not any(line.startswith("D") for line in _shipped_since(repo, seed))
    assert "held back: 1 deletion(s)" in capsys.readouterr().out


def test_a_capture_records_exactly_the_captured_brief_while_other_queue_files_are_dirty_or_staged(
    tmp_path,
):
    repo, queue, seed, staged_path = _host_with_a_staged_unblock(tmp_path)
    (queue / ".triage-alerts.json").write_text("{}")
    (queue / "ready" / f"{BRIEF_ID}.md").write_text("an unrelated edit")

    add_task.main(["--title", "Capture one thing", "--root", str(queue)])

    brief_dir = f"{QUEUE_DIR}/.tasks"
    assert _shipped_since(repo, seed) == [f"A\t{brief_dir}/inbox/capture-one-thing.md"]
    held = git(repo, "status", "--porcelain").stdout
    assert staged_path in held and ".triage-alerts.json" in held and f"M {brief_dir}/ready" in held
