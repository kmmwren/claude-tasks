"""A brief id filed in two folders, one copy done and the other a stub, folds into the done brief."""

import pathlib
import runpy

import duplicate_fold as df
import hygiene
import pytest

from tests.test_git_sync import git, make_repo

TODAY = "2026-12-03"
DONE_BRIEF = (
    "---\nid: {bid}\ntitle: {bid}\nstatus: done\n---\n\n## Goal\n\nx\n\n"
    "## Execution log\n\n2026-11-01: captured.\n"
)
OPEN_BRIEF = "---\nid: {bid}\ntitle: {bid}\nstatus: ready\n---\n\n## Goal\n\ny\n"
STUB = "pick this up after the migration\nsee the thread\n"


@pytest.fixture()
def root(tmp_path):
    for folder in ("inbox", "ready", "in-progress", "parked", "blocked", "done"):
        (tmp_path / folder).mkdir()
    (tmp_path / "tasks.toml").write_text("")
    return tmp_path


def put(root: pathlib.Path, folder: str, bid: str, text: str) -> pathlib.Path:
    path = root / folder / f"{bid}.md"
    path.write_text(text)
    return path


def test_a_stub_copy_folds_into_the_done_briefs_execution_log_and_is_removed(root):
    done = put(root, "done", "dup", DONE_BRIEF.format(bid="dup"))
    stub = put(root, "inbox", "dup", STUB)
    report = df.fold_duplicates(root, today=TODAY, sync=False)
    text = done.read_text()
    assert not stub.exists() and [f.brief_id for f in report.folded] == ["dup"]
    assert text.index("## Execution log") < text.index("pick this up after the migration")
    assert "see the thread" in text and "folded duplicate stub from inbox/dup.md" in text
    assert report.unmerged == []


def test_a_stub_in_any_open_folder_folds(root):
    done = put(root, "done", "dup", DONE_BRIEF.format(bid="dup"))
    stub = put(root, "parked", "dup", STUB)
    df.fold_duplicates(root, today=TODAY, sync=False)
    assert not stub.exists() and "pick this up" in done.read_text()


def test_two_substantive_copies_are_reported_and_never_merged(root):
    done = put(root, "done", "dup", DONE_BRIEF.format(bid="dup"))
    other = put(root, "ready", "dup", OPEN_BRIEF.format(bid="dup"))
    before = (done.read_text(), other.read_text())
    report = df.fold_duplicates(root, today=TODAY, sync=False)
    assert (done.read_text(), other.read_text()) == before
    assert [d.brief_id for d in report.unmerged] == ["dup"] and report.folded == []


def test_a_stub_with_no_done_copy_is_reported_not_folded(root):
    ready = put(root, "ready", "dup", OPEN_BRIEF.format(bid="dup"))
    stub = put(root, "inbox", "dup", STUB)
    report = df.fold_duplicates(root, today=TODAY, sync=False)
    assert stub.exists() and ready.exists() and [d.brief_id for d in report.unmerged] == ["dup"]


def test_a_stub_with_a_heading_is_substantive(root):
    put(root, "done", "dup", DONE_BRIEF.format(bid="dup"))
    stub = put(root, "inbox", "dup", "## Notes\n\nreal content\n")
    report = df.fold_duplicates(root, today=TODAY, sync=False)
    assert stub.exists() and [d.brief_id for d in report.unmerged] == ["dup"]


def test_one_commit_holds_the_append_and_the_removal(tmp_path):
    clone = make_repo(tmp_path)
    put(clone, "done", "dup", DONE_BRIEF.format(bid="dup"))
    put(clone, "inbox", "dup", STUB)
    git(clone, "add", "-A")
    git(clone, "commit", "-qm", "seed duplicates")
    before = git(clone, "rev-list", "--count", "HEAD").stdout.strip()
    df.fold_duplicates(clone, today=TODAY)
    after = git(clone, "rev-list", "--count", "HEAD").stdout.strip()
    changed = git(clone, "show", "--name-status", "--format=", "HEAD").stdout.split()
    assert int(after) == int(before) + 1
    assert changed == ["M", "done/dup.md", "D", "inbox/dup.md"]
    assert git(clone, "status", "--porcelain").stdout.strip() == ""


def test_a_clean_queue_does_nothing(root, capsys):
    put(root, "done", "solo", DONE_BRIEF.format(bid="solo"))
    df.main(["--root", str(root), "--no-sync"])
    assert capsys.readouterr().out.strip() == "no duplicate brief ids"


def test_main_prints_each_fold_and_each_unmerged_duplicate(root, capsys):
    put(root, "done", "a", DONE_BRIEF.format(bid="a"))
    put(root, "inbox", "a", STUB)
    put(root, "done", "b", DONE_BRIEF.format(bid="b"))
    put(root, "ready", "b", OPEN_BRIEF.format(bid="b"))
    df.main(["--root", str(root), "--no-sync"])
    out = capsys.readouterr().out
    assert "folded inbox/a.md into done/a.md" in out
    assert "duplicate-brief-id b: filed in done, ready; not merged automatically" in out


def test_the_hygiene_tick_runs_the_fold():
    real = runpy.run_path(hygiene.__file__)
    assert "duplicate_fold.py" in {step.script for step in real["STEPS"]}
