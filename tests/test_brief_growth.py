"""brief_growth refuses a commit that grows a brief past a limit, and lets every shrink or move of one through."""

import git_sync
import pre_commit
import transition
from brief_growth import HARD_CEILING, MAX_BRIEF_BYTES, OVER_CAP_SLACK, BriefGrowth, Staged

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


def test_lets_an_oversized_brief_take_a_real_move(tmp_path):
    repo = committed(tmp_path, padded("big", MAX_BRIEF_BYTES * 2))
    before = (repo / "ready" / "big.md").stat().st_size

    transition.move_brief("big", "in-progress", repo, assignee="me", today="2026-12-09")
    git(repo, "add", "-A")

    assert (repo / "in-progress" / "big.md").stat().st_size > before
    assert BriefGrowth(repo).staged_refusals() == []


def test_refuses_an_oversized_brief_that_grows_by_more_than_the_move_slack(tmp_path):
    repo = committed(tmp_path, padded("big", MAX_BRIEF_BYTES * 2))
    grown = padded("big", MAX_BRIEF_BYTES * 2) + "x" * (OVER_CAP_SLACK + 1)
    stage(repo, "ready/big.md", grown)

    assert BriefGrowth(repo).staged_refusals()


def test_stops_an_oversized_brief_creeping_up_by_the_move_slack_each_commit(tmp_path):
    text = padded("big", MAX_BRIEF_BYTES * 2)
    repo = committed(tmp_path, text)
    for _ in range(HARD_CEILING // OVER_CAP_SLACK):
        text += "x" * OVER_CAP_SLACK
        stage(repo, "ready/big.md", text)
        if BriefGrowth(repo).staged_refusals():
            break
        git(repo, "commit", "-qm", "grow", "--no-verify")

    assert BriefGrowth(repo).staged_refusals()
    assert len(git(repo, "show", "HEAD:ready/big.md").stdout.encode()) <= HARD_CEILING


def test_lets_an_oversized_brief_with_many_open_criteria_close(tmp_path):
    open_ten = "\n".join(f"- [ ] criterion {n}" for n in range(10))
    big = brief("big", open_ten) + PAD * (MAX_BRIEF_BYTES * 2 // len(PAD))
    repo = committed(tmp_path, big)

    transition.move_brief(
        "big",
        "done",
        repo,
        settle_with="PR #12 merged, https://github.com/kmmwren/claude-tasks/pull/12",
    )
    git(repo, "add", "-A")

    assert BriefGrowth(repo).staged_refusals() == []


def test_sync_lands_the_fine_brief_and_unstages_the_overgrown_one(tmp_path, capsys):
    repo = make_repo(tmp_path)
    seed(repo, "ready", "big", TICKED)
    seed(repo, "ready", "fine", TICKED)
    (repo / "ready" / "big.md").write_text(padded("big", MAX_BRIEF_BYTES))
    (repo / "ready" / "fine.md").write_text(brief("fine", TICKED) + "one more line\n")

    git_sync.sync_commit("brief: sync both", root=repo, ids=["big", "fine"])

    assert "one more line" in git(repo, "show", "HEAD:ready/fine.md").stdout
    assert len(git(repo, "show", "HEAD:ready/big.md").stdout) < MAX_BRIEF_BYTES
    out = capsys.readouterr().out
    assert "WARNING" in out and "ready/big.md" in out and "brief cap" in out
    assert "ready/fine.md" not in out


def test_sync_keeps_an_overgrown_moved_brief_at_its_source(tmp_path, capsys):
    repo = make_repo(tmp_path)
    seed(repo, "ready", "big", TICKED)
    git(repo, "mv", "ready/big.md", "done/big.md")
    (repo / "done" / "big.md").write_text(padded("big", MAX_BRIEF_BYTES, "done"))

    git_sync.sync_commit("brief(big): done", root=repo, ids=["big"])

    files = git(repo, "ls-tree", "-r", "--name-only", "HEAD").stdout.splitlines()
    assert "ready/big.md" in files and "done/big.md" not in files
    assert "WARNING" in capsys.readouterr().out


def test_lets_a_brief_already_past_the_ceiling_move_but_not_grow_in_place(tmp_path):
    repo = committed(tmp_path, padded("big", HARD_CEILING + MAX_BRIEF_BYTES))

    transition.move_brief("big", "in-progress", repo, assignee="me", today="2026-12-09")
    git(repo, "add", "-A")
    assert BriefGrowth(repo).staged_refusals() == []

    git(repo, "commit", "-qm", "move", "--no-verify")
    grown = (repo / "in-progress" / "big.md").read_text() + "x" * 40
    stage(repo, "in-progress/big.md", grown)
    assert BriefGrowth(repo).staged_refusals()
