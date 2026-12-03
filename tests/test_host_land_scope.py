"""A queue in a subdirectory of its host repo ships its own paths and nothing else the host holds.

A land that ships every pending file of the host, rather than the queue's own, pushes the brief together
with every untracked file around it: worktree gitlinks, prototype folders, a sibling queue's sync lock.
"""

import pathlib
import subprocess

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
