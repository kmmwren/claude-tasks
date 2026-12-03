"""Tests for the frontmatter-aware brief merge: per key, in memory and as a git merge driver."""

import pathlib
import subprocess

import queue_git_setup
from _brief_merge import merge_briefs
from deps import duplicate_keys

BASE = """---
id: b
title: T
updated: 2026-12-01
importance: 3
autonomy: full
tags: [a, b]
blocked_by: [x]
---

## Goal

g

## Execution log

2026-12-01: captured.
"""


def edit(text: str, **changes: str) -> str:
    """BASE with each `key: value` line replaced by the given value."""
    for key, value in changes.items():
        line = next(ln for ln in text.splitlines() if ln.startswith(f"{key}: "))
        text = text.replace(line, f"{key}: {value}")
    return text


def test_edits_to_different_keys_are_both_kept_in_one_block():
    ours = edit(BASE, importance="2", updated="2026-12-02")
    theirs = edit(BASE, autonomy="needs-input", updated="2026-12-03")

    merged = merge_briefs(BASE, ours, theirs)

    assert merged.clean
    assert merged.text == edit(BASE, importance="2", autonomy="needs-input", updated="2026-12-03")
    assert not duplicate_keys(merged.text)


def test_list_keys_take_what_either_side_added():
    merged = merge_briefs(BASE, edit(BASE, tags="[a, b, c]"), edit(BASE, tags="[a, b, d]"))

    assert merged.clean
    assert "tags: [a, b, c, d]" in merged.text


def test_list_keys_keep_what_a_side_removed():
    merged = merge_briefs(BASE, edit(BASE, blocked_by="[]"), edit(BASE, blocked_by="[x, y]"))

    assert "blocked_by: [y]" in merged.text


def test_a_scalar_both_sides_changed_takes_the_later_updated():
    ours = edit(BASE, importance="2", updated="2026-12-02")
    theirs = edit(BASE, importance="1", updated="2026-12-03")

    assert "importance: 1" in merge_briefs(BASE, ours, theirs).text
    assert "importance: 1" in merge_briefs(BASE, theirs, ours).text


def test_a_scalar_both_sides_changed_on_the_same_day_is_a_conflict():
    merged = merge_briefs(BASE, edit(BASE, importance="2"), edit(BASE, importance="1"))

    assert not merged.clean


def test_ids_that_disagree_are_a_conflict():
    assert not merge_briefs(BASE, BASE, edit(BASE, id="c", importance="2")).clean


def test_body_edits_merge_as_log_appends_beside_a_frontmatter_edit():
    ours = edit(BASE, importance="2") + "2026-12-02: ours.\n"
    theirs = edit(BASE, autonomy="needs-input") + "2026-12-02: theirs.\n"

    merged = merge_briefs(BASE, ours, theirs)

    assert merged.clean
    assert merged.text.endswith("2026-12-01: captured.\n2026-12-02: ours.\n2026-12-02: theirs.\n")


def test_a_body_conflict_carries_markers_and_is_not_clean():
    merged = merge_briefs(
        BASE, BASE.replace("\ng\n", "\nours\n"), BASE.replace("\ng\n", "\ntheirs\n")
    )

    assert not merged.clean
    assert "<<<<<<< ours" in merged.text


# ── the same scenario through git: a plain union merge corrupts, the driver does not ──


def git(repo: pathlib.Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


def two_branches(tmp_path: pathlib.Path, wire) -> pathlib.Path:
    """A repo whose branches `x` and `y` edit different frontmatter keys of ready/b.md; HEAD is on `y`."""
    repo = tmp_path / "repo"
    (repo / "ready").mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    for key, value in (("user.email", "t@t.t"), ("user.name", "t"), ("commit.gpgsign", "false")):
        git(repo, "config", key, value)
    git(
        repo, "config", "core.hooksPath", str(repo / ".git" / "hooks")
    )  # never the machine's shared hooks
    (repo / "tasks.toml").write_text('name = "q"\n')
    wire(repo)
    (repo / "ready" / "b.md").write_text(BASE)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    for branch, changes in (
        ("x", {"importance": "2", "updated": "2026-12-02"}),
        ("y", {"autonomy": "needs-input", "updated": "2026-12-03"}),
    ):
        git(repo, "checkout", "-q", "-b", branch, "main")
        (repo / "ready" / "b.md").write_text(edit(BASE, **changes))
        git(repo, "commit", "-qam", branch)
    return repo


def use_union(repo: pathlib.Path) -> None:
    (repo / ".gitattributes").write_text("ready/*.md merge=union\n")


def test_plain_union_interleaves_the_two_frontmatter_versions(tmp_path):
    repo = two_branches(tmp_path, use_union)

    merged = git(repo, "merge", "x")

    assert merged.returncode == 0  # git reports no conflict ...
    assert duplicate_keys((repo / "ready" / "b.md").read_text())  # ... and ships doubled keys


def test_the_driver_keeps_both_edits_in_one_frontmatter_block(tmp_path):
    repo = two_branches(tmp_path, queue_git_setup.install)

    merged = git(repo, "merge", "x")

    text = (repo / "ready" / "b.md").read_text()
    assert merged.returncode == 0, merged.stdout
    assert not duplicate_keys(text)
    assert text.count("---\n") == 2  # one frontmatter block: an opening and a closing fence
    assert text == edit(BASE, importance="2", autonomy="needs-input", updated="2026-12-03")


def test_the_driver_also_runs_when_a_rebase_replays_the_edit(tmp_path):
    repo = two_branches(tmp_path, queue_git_setup.install)

    rebased = git(repo, "rebase", "x")

    assert rebased.returncode == 0, rebased.stdout + rebased.stderr
    assert not duplicate_keys((repo / "ready" / "b.md").read_text())
