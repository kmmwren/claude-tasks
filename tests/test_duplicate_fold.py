"""A brief id filed in two folders, one copy done and the other a stub, folds into the done brief."""

import pathlib
import runpy

import duplicate_fold as df
import hygiene
import pytest
from git_sync import SyncResult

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


def seeded_pair(clone, bid):
    put(clone, "done", bid, DONE_BRIEF.format(bid=bid))
    stub = put(clone, "inbox", bid, STUB)
    git(clone, "add", "done")
    git(clone, "commit", "-qm", f"seed {bid}")
    return stub


def commit_count(clone) -> int:
    return int(git(clone, "rev-list", "--count", "HEAD").stdout.strip())


def test_a_stub_that_was_never_tracked_still_yields_a_commit_with_the_append(tmp_path):
    clone = make_repo(tmp_path)
    stub = seeded_pair(clone, "dup")
    before = commit_count(clone)
    df.fold_duplicates(clone, today=TODAY)
    assert not stub.exists() and commit_count(clone) == before + 1
    assert git(clone, "show", "--name-status", "--format=", "HEAD").stdout.split() == [
        "M",
        "done/dup.md",
    ]


def test_a_deferred_commit_warns_that_nothing_was_committed(root, monkeypatch, capsys):
    put(root, "done", "dup", DONE_BRIEF.format(bid="dup"))
    put(root, "inbox", "dup", STUB)
    monkeypatch.setattr(df, "sync_commit", lambda *a, **k: SyncResult.DEFERRED)
    df.fold_duplicates(root, today=TODAY)
    assert "nothing was committed" in capsys.readouterr().err


def test_the_done_brief_is_written_before_the_stub_is_removed(root, monkeypatch):
    done = put(root, "done", "dup", DONE_BRIEF.format(bid="dup"))
    stub = put(root, "inbox", "dup", STUB)

    real_unlink = pathlib.Path.unlink

    def refuse(self, *a, **k):
        if self.parent.name == "inbox":
            raise OSError("cannot unlink")
        real_unlink(self, *a, **k)

    monkeypatch.setattr(pathlib.Path, "unlink", refuse)
    with pytest.raises(OSError):
        df.fold_duplicates(root, today=TODAY, sync=False)
    assert "pick this up after the migration" in done.read_text() and stub.exists()


def test_folds_done_before_an_exception_are_still_committed(tmp_path, monkeypatch):
    clone = make_repo(tmp_path)
    seeded_pair(clone, "a")
    seeded_pair(clone, "b")
    real_write, calls = df.atomic_write, []

    def second_write_fails(path, text):
        calls.append(path)
        if len(calls) == 2:
            raise OSError("disk full")
        real_write(path, text)

    monkeypatch.setattr(df, "atomic_write", second_write_fails)
    before = commit_count(clone)
    with pytest.raises(OSError):
        df.fold_duplicates(clone, today=TODAY)
    assert commit_count(clone) == before + 1
    assert git(clone, "show", "--name-only", "--format=", "HEAD").stdout.split() == ["done/a.md"]


def test_a_stub_with_an_open_checkbox_is_substantive(root):
    put(root, "done", "dup", DONE_BRIEF.format(bid="dup"))
    stub = put(root, "inbox", "dup", "remember this\n- [ ] ring the vendor\n")
    report = df.fold_duplicates(root, today=TODAY, sync=False)
    assert stub.exists() and [d.brief_id for d in report.unmerged] == ["dup"]


def test_a_copy_of_more_than_five_lines_is_substantive(root):
    put(root, "done", "dup", DONE_BRIEF.format(bid="dup"))
    stub = put(root, "inbox", "dup", "\n".join(f"line {n}" for n in range(6)) + "\n")
    report = df.fold_duplicates(root, today=TODAY, sync=False)
    assert stub.exists() and [d.brief_id for d in report.unmerged] == ["dup"]


def test_five_lines_amid_blank_ones_is_still_a_stub(root):
    put(root, "done", "dup", DONE_BRIEF.format(bid="dup"))
    stub = put(root, "inbox", "dup", "\n\n".join(f"line {n}" for n in range(5)) + "\n\n\n")
    report = df.fold_duplicates(root, today=TODAY, sync=False)
    assert not stub.exists() and [f.brief_id for f in report.folded] == ["dup"]


def test_a_lock_timeout_warns_and_exits_cleanly(root, monkeypatch, capsys):
    def timed_out(*a, **k):
        raise TimeoutError("queue lock not acquired")

    monkeypatch.setattr(df, "fold_duplicates", timed_out)
    df.main(["--root", str(root)])
    captured = capsys.readouterr()
    assert "queue lock not acquired" in captured.err and captured.out == ""
