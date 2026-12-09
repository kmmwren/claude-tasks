"""A hand `git commit` meets done_guard through the plugin's pre-commit hook, and git_sync installs the hook."""

import os
import pathlib
import re
import shutil

import git_sync
import hooks_path
import pytest
from _paths import TASK_DIRS
from brief_growth import MAX_BRIEF_BYTES

from tests.test_done_guard import OPEN, TICKED, brief, question, seed, with_frontmatter
from tests.test_git_sync import committed_files, git, make_repo


def hooked_repo(tmp_path) -> pathlib.Path:
    repo = make_repo(tmp_path)
    assert hooks_path.ensure(repo)
    return repo


def hand_commit(repo: pathlib.Path, folder: str, bid: str, text: str):
    """`git mv` a committed brief into done/, rewrite it, and commit by hand."""
    git(repo, "mv", f"{folder}/{bid}.md", f"done/{bid}.md")
    (repo / "done" / f"{bid}.md").write_text(text)
    git(repo, "add", "-A")
    return git(repo, "commit", "-qm", f"hand: {bid}")


def test_a_hand_commit_of_a_brief_renamed_into_done_with_an_open_criterion_is_refused(tmp_path):
    repo = hooked_repo(tmp_path)
    seed(repo, "in-progress", "sneaky", OPEN)
    head = git(repo, "rev-parse", "HEAD").stdout

    result = hand_commit(repo, "in-progress", "sneaky", brief("sneaky", OPEN, "done"))

    assert result.returncode != 0
    assert (
        "done/sneaky.md: not done, 1 success criteria still open (landed on main)" in result.stderr
    )
    assert "transition.py move <id> done --settle-with" in result.stderr
    assert git(repo, "rev-parse", "HEAD").stdout == head


def test_a_hand_commit_with_every_criterion_ticked_is_allowed(tmp_path):
    repo = hooked_repo(tmp_path)
    seed(repo, "ready", "clean", TICKED)

    result = hand_commit(repo, "ready", "clean", brief("clean", TICKED, "done"))

    assert result.returncode == 0, result.stderr


def test_a_hand_commit_with_a_closing_basis_is_allowed_though_a_criterion_is_open(tmp_path):
    repo = hooked_repo(tmp_path)
    seed(repo, "ready", "dropped", OPEN)
    text = with_frontmatter(brief("dropped", OPEN, "done"), "closed_reason: wont-do")

    result = hand_commit(repo, "ready", "dropped", text)

    assert result.returncode == 0, result.stderr


def test_a_hand_commit_of_a_question_the_store_closed_is_allowed(tmp_path):
    repo = hooked_repo(tmp_path)
    seed(repo, "ready", "q-abc", TICKED)

    result = hand_commit(repo, "ready", "q-abc", question("answered", "2026-12-03T22:11:19Z"))

    assert result.returncode == 0, result.stderr


def test_a_hand_commit_of_a_parked_brief_with_no_reason_is_refused(tmp_path):
    repo = hooked_repo(tmp_path)
    seed(repo, "ready", "shelved", TICKED)
    git(repo, "mv", "ready/shelved.md", "parked/shelved.md")

    result = git(repo, "commit", "-qm", "hand park")

    assert result.returncode != 0 and "parked/shelved.md: not parked" in result.stderr


def test_the_hook_reads_the_staged_brief_not_the_working_tree(tmp_path):
    repo = hooked_repo(tmp_path)
    seed(repo, "ready", "sneaky", OPEN)
    git(repo, "mv", "ready/sneaky.md", "done/sneaky.md")
    (repo / "done" / "sneaky.md").write_text(brief("sneaky", OPEN, "done"))
    git(repo, "add", "done/sneaky.md")
    (repo / "done" / "sneaky.md").write_text(brief("sneaky", TICKED, "done"))

    assert git(repo, "commit", "-qm", "hand").returncode != 0


def test_a_brief_already_in_done_is_not_checked_again(tmp_path):
    repo = make_repo(tmp_path)
    seed(repo, "done", "old", OPEN)  # filed before the hook was installed
    assert hooks_path.ensure(repo)
    (repo / "done" / "old.md").write_text(brief("old", OPEN, "done") + "\nnote\n")
    git(repo, "add", "-A")

    assert git(repo, "commit", "-qm", "edit").returncode == 0


def test_a_stale_hooks_path_is_repointed(tmp_path):
    repo = make_repo(tmp_path)
    git(repo, "config", "core.hooksPath", str(tmp_path / "gone" / ".git" / "hooks"))

    assert hooks_path.ensure(repo)

    assert git(repo, "config", "core.hooksPath").stdout.strip() == str(hooks_path.HOOKS_DIR)


def test_an_unset_hooks_path_is_set(tmp_path):
    repo = make_repo(tmp_path)

    assert hooks_path.ensure(repo)

    assert git(repo, "config", "core.hooksPath").stdout.strip() == str(hooks_path.HOOKS_DIR)


def test_a_hooks_path_naming_a_live_directory_is_left_alone_with_a_warning(tmp_path, capsys):
    repo = make_repo(tmp_path)
    theirs = tmp_path / "their-hooks"
    theirs.mkdir()
    git(repo, "config", "core.hooksPath", str(theirs))

    assert not hooks_path.ensure(repo)

    assert git(repo, "config", "core.hooksPath").stdout.strip() == str(theirs)
    assert f"uses git hooks from {theirs}" in capsys.readouterr().err


def test_a_hook_already_in_the_default_hooks_dir_is_not_shadowed(tmp_path, capsys):
    repo = make_repo(tmp_path)
    own = repo / ".git" / "hooks" / "pre-commit"
    own.write_text("#!/bin/sh\nexit 0\n")

    assert not hooks_path.ensure(repo)

    assert git(repo, "config", "core.hooksPath").stdout.strip() == ""
    assert "has its own pre-commit hook" in capsys.readouterr().err


def test_sync_commit_installs_the_hook_in_a_queue_that_has_none(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "inbox" / "mine.md").write_text("new")

    git_sync.sync_commit("brief(mine): captured", root=repo, ids=["mine"])

    assert git(repo, "config", "core.hooksPath").stdout.strip() == str(hooks_path.HOOKS_DIR)


def test_the_shipped_hook_is_executable_and_degrades_without_its_script(tmp_path):
    assert os.access(hooks_path.HOOKS_DIR / "pre-commit", os.X_OK)
    repo = make_repo(tmp_path)
    marker = stubbed_hook(tmp_path, repo)
    (tmp_path / "plugin" / "scripts" / "pre_commit.py").unlink()
    (repo / "done" / "x.md").write_text("new")
    git(repo, "add", "-A")

    assert git(repo, "commit", "-qm", "filed").returncode == 0
    assert not marker.exists()


def test_no_verify_is_the_deliberate_way_past_the_hook(tmp_path):
    repo = hooked_repo(tmp_path)
    seed(repo, "ready", "sneaky", OPEN)
    git(repo, "mv", "ready/sneaky.md", "done/sneaky.md")

    assert git(repo, "commit", "-qm", "hand", "--no-verify").returncode == 0


def stubbed_hook(tmp_path: pathlib.Path, repo: pathlib.Path) -> pathlib.Path:
    """The shipped hook beside a pre_commit.py that only records that it ran, and refuses."""
    plugin = tmp_path / "plugin"
    (plugin / "githooks").mkdir(parents=True)
    (plugin / "scripts").mkdir()
    shutil.copy(hooks_path.HOOKS_DIR / "pre-commit", plugin / "githooks" / "pre-commit")
    marker = tmp_path / "python-ran"
    (plugin / "scripts" / "pre_commit.py").write_text(
        f"import pathlib, sys\npathlib.Path({str(marker)!r}).touch()\nsys.exit(1)\n"
    )
    git(repo, "config", "core.hooksPath", str(plugin / "githooks"))
    return marker


def test_a_commit_that_stages_no_queue_folder_file_never_starts_python(tmp_path):
    repo = make_repo(tmp_path)
    marker = stubbed_hook(tmp_path, repo)
    (repo / "notes.md").write_text("new")
    git(repo, "add", "-A")

    assert git(repo, "commit", "-qm", "outside the queue").returncode == 0
    assert not marker.exists()


@pytest.mark.parametrize("folder", ["inbox", "ready", "in-progress", "blocked", "done", "parked"])
def test_a_commit_that_stages_a_brief_into_any_queue_folder_always_runs_python(tmp_path, folder):
    repo = make_repo(tmp_path)
    marker = stubbed_hook(tmp_path, repo)
    (repo / folder).mkdir(exist_ok=True)
    (repo / folder / "x.md").write_text("new")
    git(repo, "add", "-A")

    assert git(repo, "commit", "-qm", "filed").returncode != 0
    assert marker.exists()


def test_a_git_sync_commit_cannot_file_an_unticked_brief_into_done(tmp_path):
    repo = make_repo(tmp_path)
    seed(repo, "in-progress", "sneaky", OPEN)
    git_sync.sync_commit("queue: sync", root=repo, ids=["sneaky"])  # installs the hook
    git(repo, "mv", "in-progress/sneaky.md", "done/sneaky.md")
    (repo / "done" / "sneaky.md").write_text(brief("sneaky", OPEN, "done"))

    git_sync.sync_commit("brief(sneaky): done", root=repo, ids=["sneaky"])

    assert "done/sneaky.md" not in committed_files(repo)
    assert git(repo, "config", "core.hooksPath").stdout.strip() == str(hooks_path.HOOKS_DIR)


def test_a_hand_commit_of_an_inbox_brief_over_the_size_cap_is_refused(tmp_path):
    repo = hooked_repo(tmp_path)
    (repo / "inbox").mkdir(exist_ok=True)
    bloated = brief("bloated", OPEN, "inbox") + "x" * MAX_BRIEF_BYTES
    (repo / "inbox" / "bloated.md").write_text(bloated)
    git(repo, "add", "-A")

    result = git(repo, "commit", "-qm", "hand: bloated")

    assert result.returncode != 0
    assert "inbox/bloated.md" in result.stderr
    assert "brief cap" in result.stderr


def test_the_hook_watches_exactly_the_queue_folders():
    hook = (hooks_path.HOOKS_DIR / hooks_path.HOOK_NAME).read_text()
    [listed] = re.findall(r"--diff-filter=AMR -- ((?:[\w-]+/ )+)2>", hook)

    assert tuple(f.rstrip("/") for f in listed.split()) == TASK_DIRS
