"""brief_growth refuses a commit that grows a brief past a limit, and lets every shrink or move of one through."""

import pre_commit
from brief_growth import MAX_BRIEF_BYTES, BriefGrowth, Staged

from tests.test_done_guard import TICKED, brief, seed
from tests.test_git_sync import git, make_repo

PAD = "x" * 80 + "\n"


def padded(bid: str, size: int, folder: str = "ready", extra: str = "") -> str:
    base = brief(bid, TICKED, folder) + extra
    return base + PAD * ((size - len(base)) // len(PAD) + 1)


def committed(tmp_path, text: str, folder: str = "ready", bid: str = "big"):
    repo = make_repo(tmp_path)
    seed(repo, folder, bid, TICKED)
    (repo / folder / f"{bid}.md").write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base", "--no-verify")
    return repo


def stage(repo, rel: str, text: str):
    (repo / rel).write_text(text)
    git(repo, "add", "-A")


def test_refuses_a_brief_grown_past_the_cap_and_says_to_compact(tmp_path):
    repo = committed(tmp_path, brief("big", TICKED))
    stage(repo, "ready/big.md", padded("big", MAX_BRIEF_BYTES))

    [message] = BriefGrowth(repo).staged_refusals()

    assert message.startswith("ready/big.md: ") and "Compact it to current state" in message


def test_refuses_a_new_brief_filed_over_the_cap(tmp_path):
    repo = make_repo(tmp_path)
    stage(repo, "inbox/huge.md", padded("huge", MAX_BRIEF_BYTES))

    assert BriefGrowth(repo).staged_refusals()


def test_lets_an_oversized_brief_shrink(tmp_path):
    repo = committed(tmp_path, padded("big", MAX_BRIEF_BYTES * 3))
    stage(repo, "ready/big.md", padded("big", MAX_BRIEF_BYTES * 2))

    assert BriefGrowth(repo).staged_refusals() == []


def test_lets_an_oversized_brief_move_folders_unchanged(tmp_path):
    repo = committed(tmp_path, padded("big", MAX_BRIEF_BYTES * 2))
    git(repo, "mv", "ready/big.md", "done/big.md")

    assert BriefGrowth(repo).staged_refusals() == []


def test_refuses_a_second_handoff_section(tmp_path):
    one = brief("h", TICKED) + "\n## Handoff 2026-12-08\n- state\n"
    repo = committed(tmp_path, one, bid="h")
    stage(repo, "ready/h.md", one + "\n## Handoff 2026-12-09\n- more state\n")

    [message] = BriefGrowth(repo).staged_refusals()

    assert "2 '## Handoff' sections" in message


def test_lets_a_handoff_be_replaced_in_place(tmp_path):
    repo = committed(tmp_path, brief("h", TICKED) + "\n## Handoff 2026-12-08\n- old\n", bid="h")
    stage(repo, "ready/h.md", brief("h", TICKED) + "\n## Handoff 2026-12-09\n- new\n")

    assert BriefGrowth(repo).staged_refusals() == []


def test_ignores_files_outside_the_queue_folders(tmp_path):
    repo = make_repo(tmp_path)
    stage(repo, "README.md", PAD * (MAX_BRIEF_BYTES // len(PAD) + 1))

    assert BriefGrowth(repo).staged_refusals() == []


def test_parse_reads_a_rename_source_before_its_target():
    fields = ["M", "ready/a.md", "R100", "ready/b.md", "done/b.md", "A", "inbox/c.md"]

    assert Staged.parse(fields) == [
        Staged("ready/a.md", "ready/a.md"),
        Staged("done/b.md", "ready/b.md"),
        Staged("inbox/c.md", "inbox/c.md"),
    ]


def test_pre_commit_main_refuses_a_grown_brief(tmp_path, monkeypatch, capsys):
    repo = committed(tmp_path, brief("big", TICKED))
    stage(repo, "ready/big.md", padded("big", MAX_BRIEF_BYTES))
    monkeypatch.chdir(repo)

    assert pre_commit.main() == 1

    assert "pre-commit refused: ready/big.md: " in capsys.readouterr().err
