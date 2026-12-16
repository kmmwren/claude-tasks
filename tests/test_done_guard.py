"""A brief never lands in done/ with an open success criterion: move_brief refuses, the commit backstop returns it."""

import pathlib

import git_sync
import pytest
import transition
from deps import parse_list
from done_guard import (
    RULES,
    DoneBackstop,
    NoClosingBasisError,
    UntickedCriteriaError,
    VendorEvidenceError,
    settle_criteria,
)

from tests.queue_helpers import make_queue
from tests.test_git_sync import committed_files, git, make_repo

OPEN = "- [x] tests green\n- [ ] landed on main"
TICKED = "- [x] tests green\n- [x] landed on main"


def brief(bid: str, criteria: str, status: str = "ready") -> str:
    return (
        f"---\nid: {bid}\ntitle: {bid}\ncreated: 2026-11-01\nupdated: 2026-11-01\nstatus: {status}\n"
        f"type: todo\nimportance: 2\nautonomy: full\nblocked_by: []\n---\n\n## Goal\n\nx\n\n"
        f"## Success criteria\n\n{criteria}\n\n## Context\n\nx\n\n## Execution log\n\n2026-11-01: captured.\n"
    )


@pytest.fixture()
def queue(tmp_path, monkeypatch):
    for d in ("inbox", "ready", "in-progress", "blocked", "parked", "done"):
        (tmp_path / d).mkdir()
    monkeypatch.setattr(transition, "sync_commit", lambda *a, **k: None)
    return tmp_path


def put(queue: pathlib.Path, folder: str, bid: str, criteria: str) -> pathlib.Path:
    path = queue / folder / f"{bid}.md"
    path.write_text(brief(bid, criteria, folder))
    return path


def test_move_to_done_refuses_an_open_criterion_and_moves_nothing(queue):
    src = put(queue, "ready", "open-one", OPEN)
    with pytest.raises(UntickedCriteriaError, match="1 unticked success criteria"):
        transition.move_brief("open-one", "done", queue)
    assert src.exists() and not (queue / "done" / "open-one.md").exists()


def test_settle_with_ticks_each_open_criterion_with_the_evidence(queue):
    put(queue, "ready", "merged-one", OPEN)
    transition.move_brief("merged-one", "done", queue, settle_with="PR 12 merged")
    text = (queue / "done" / "merged-one.md").read_text()
    assert "- [x] landed on main (PR 12 merged)" in text and "- [ ]" not in text


def test_settle_with_cannot_claim_a_supersession(queue):
    put(queue, "ready", "dup", OPEN)
    with pytest.raises(ValueError, match="cannot record a supersession"):
        transition.move_brief("dup", "done", queue, settle_with="duplicate of other")


def test_superseded_by_closes_only_when_a_successor_carries_the_criterion(queue):
    put(queue, "ready", "old-one", OPEN)
    put(queue, "ready", "new-one", "- [ ] work landed on main through the merge queue")
    transition.move_brief("old-one", "done", queue, superseded_by=["new-one"])
    assert "superseded: carried to new-one" in (queue / "done" / "old-one.md").read_text()


def test_superseded_by_refuses_an_uncarried_criterion(queue):
    put(queue, "ready", "old-two", "- [ ] rotate the credential vault keys")
    put(queue, "ready", "unrelated", "- [ ] paint the shed")
    with pytest.raises(ValueError, match="not carried"):
        transition.move_brief("old-two", "done", queue, superseded_by=["unrelated"])
    assert (queue / "ready" / "old-two.md").exists()


def _other_queue(tmp_path, monkeypatch, brief_id: str, criteria: str) -> pathlib.Path:
    other = make_queue(tmp_path, {brief_id: {"status": "ready"}}, project_name="elsewhere")
    (other / "ready" / f"{brief_id}.md").write_text(brief(brief_id, criteria))
    monkeypatch.setenv("CLAUDE_TASKS_ROOTS", str(other))
    return other


def test_superseded_by_accepts_a_successor_in_another_queue(queue, tmp_path, monkeypatch):
    _other_queue(
        tmp_path, monkeypatch, "far-one", "- [ ] work landed on main through the merge queue"
    )
    put(queue, "ready", "old-far", OPEN)
    transition.move_brief("old-far", "done", queue, superseded_by=["elsewhere:far-one"])
    text = (queue / "done" / "old-far.md").read_text()
    assert "superseded: carried to elsewhere:far-one" in text and "- [ ]" not in text


@pytest.mark.parametrize("ref", ["nowhere:far-one", "elsewhere:gone"])
def test_superseded_by_refuses_a_qualified_successor_that_names_nothing(
    queue, tmp_path, monkeypatch, ref
):
    _other_queue(tmp_path, monkeypatch, "far-one", "- [ ] landed on main")
    src = put(queue, "ready", "old-none", OPEN)
    with pytest.raises(ValueError, match="unresolved successor"):
        transition.move_brief("old-none", "done", queue, superseded_by=[ref])
    assert src.exists()


def test_superseded_by_refuses_an_unknown_queue_even_with_no_open_criteria(
    queue, tmp_path, monkeypatch
):
    _other_queue(tmp_path, monkeypatch, "far-one", "- [ ] landed on main")
    src = put(queue, "ready", "old-ticked", TICKED)
    with pytest.raises(ValueError, match="no single known queue 'lite'"):
        transition.move_brief("old-ticked", "done", queue, superseded_by=["lite:some-id"])
    assert src.exists() and not (queue / "done" / "old-ticked.md").exists()


def test_superseded_by_refuses_a_missing_brief_even_with_no_open_criteria(queue):
    src = put(queue, "ready", "old-bare", TICKED)
    with pytest.raises(ValueError, match="must be an existing brief outside done/"):
        transition.move_brief("old-bare", "done", queue, superseded_by=["no-such-brief"])
    assert src.exists()


def test_superseded_by_accepts_a_qualified_successor_with_no_open_criteria(
    queue, tmp_path, monkeypatch
):
    _other_queue(tmp_path, monkeypatch, "far-one", "- [ ] landed on main")
    put(queue, "ready", "old-clean", TICKED)
    transition.move_brief("old-clean", "done", queue, superseded_by=["elsewhere:far-one"])
    text = (queue / "done" / "old-clean.md").read_text()
    assert "superseded_by: [elsewhere:far-one]" in text


def test_the_unknown_queue_error_lists_the_known_queue_names(queue, tmp_path, monkeypatch):
    _other_queue(tmp_path, monkeypatch, "far-one", "- [ ] landed on main")
    put(queue, "ready", "old-names", TICKED)
    with pytest.raises(ValueError) as err:
        transition.move_brief("old-names", "done", queue, superseded_by=["lite:some-id"])
    known = sorted({queue.name, "elsewhere"})
    assert f"known queues: {', '.join(known)}" in str(err.value)


def test_superseded_by_accepts_a_qualified_successor_in_another_queues_inbox(
    queue, tmp_path, monkeypatch
):
    other = _other_queue(tmp_path, monkeypatch, "unused", TICKED)
    (other / "inbox" / "far-inbox.md").write_text(brief("far-inbox", OPEN, "inbox"))
    put(queue, "ready", "old-inbox", TICKED)
    transition.move_brief("old-inbox", "done", queue, superseded_by=["elsewhere:far-inbox"])
    assert "superseded_by: [elsewhere:far-inbox]" in (queue / "done" / "old-inbox.md").read_text()


def test_superseded_by_refuses_a_qualified_reference_to_the_brief_itself(queue):
    src = put(queue, "ready", "old-self", TICKED)
    with pytest.raises(ValueError, match="not 'old-self' itself"):
        transition.move_brief("old-self", "done", queue, superseded_by=[f"{queue.name}:old-self"])
    assert src.exists() and not (queue / "done" / "old-self.md").exists()


def test_superseded_by_accepts_a_plain_successor_in_the_own_queues_inbox(queue):
    put(queue, "ready", "old-own", TICKED)
    put(queue, "inbox", "near-inbox", OPEN)
    transition.move_brief("old-own", "done", queue, superseded_by=["near-inbox"])
    assert "superseded_by: [near-inbox]" in (queue / "done" / "old-own.md").read_text()


def test_cli_exposes_settle_with(queue):
    put(queue, "ready", "cli-one", OPEN)
    transition.main(
        [
            "move",
            "cli-one",
            "done",
            "--root",
            str(queue),
            "--no-sync",
            "--settle-with",
            "PR 3 merged",
        ]
    )
    assert "(PR 3 merged)" in (queue / "done" / "cli-one.md").read_text()


# --- a closing basis: done says why, so closing a brief cannot drain the queue unexplained ----


def put_without_criteria(queue: pathlib.Path, bid: str) -> pathlib.Path:
    """A brief with no Success criteria section at all."""
    path = queue / "ready" / f"{bid}.md"
    text = brief(bid, "- [ ] x", "ready")
    path.write_text(text.replace("## Success criteria\n\n- [ ] x\n\n", ""))
    assert "Success criteria" not in path.read_text()
    return path


def fields_of(queue: pathlib.Path, bid: str) -> dict[str, str]:
    return transition.fm((queue / "done" / f"{bid}.md").read_text())


def test_done_with_no_criteria_section_and_no_basis_is_refused_naming_the_flags(queue):
    src = put_without_criteria(queue, "vague")
    with pytest.raises(NoClosingBasisError) as err:
        transition.move_brief("vague", "done", queue)
    assert all(flag in str(err.value) for flag in ("--settle-with", "--superseded-by", "--wont-do"))
    assert src.exists() and not (queue / "done" / "vague.md").exists()


def test_done_with_an_empty_criteria_section_and_no_basis_is_refused(queue):
    put(queue, "ready", "empty", "")
    with pytest.raises(NoClosingBasisError):
        transition.move_brief("empty", "done", queue)


def test_done_on_already_ticked_criteria_needs_no_flag_and_records_criteria(queue):
    put(queue, "ready", "ticked", TICKED)
    transition.move_brief("ticked", "done", queue)
    assert fields_of(queue, "ticked")["closed_reason"] == "criteria"


@pytest.mark.parametrize("flag", [{"settle_with": "PR 9 merged"}, {"wont_do": "obsolete"}])
def test_a_basis_closes_a_brief_that_has_no_criteria_section(queue, flag):
    put_without_criteria(queue, "bare")
    transition.move_brief("bare", "done", queue, **flag)
    assert (queue / "done" / "bare.md").exists()


def test_settle_with_records_closed_reason_evidence_and_the_text(queue):
    put(queue, "ready", "merged-two", OPEN)
    transition.move_brief("merged-two", "done", queue, settle_with="PR 12 merged")
    got = fields_of(queue, "merged-two")
    assert (got["closed_reason"], got["closed_evidence"]) == ("evidence", "PR 12 merged")


def test_superseded_by_records_closed_reason_superseded(queue):
    put(queue, "ready", "old-three", OPEN)
    put(queue, "ready", "new-three", "- [ ] work landed on main through the merge queue")
    transition.move_brief("old-three", "done", queue, superseded_by=["new-three"])
    assert fields_of(queue, "old-three")["closed_reason"] == "superseded"


def test_superseded_by_records_each_successor_once_in_the_order_given(queue):
    put(queue, "ready", "old-five", OPEN)
    for successor in ("new-b", "new-a"):
        put(queue, "ready", successor, "- [ ] work landed on main through the merge queue")
    transition.move_brief("old-five", "done", queue, superseded_by=["new-b", "new-a", "new-b"])
    got = fields_of(queue, "old-five")
    assert got["superseded_by"] == "[new-b, new-a]"
    assert parse_list(got["superseded_by"]) == ["new-b", "new-a"]


def test_reopening_a_superseded_brief_drops_its_successors(queue):
    put(queue, "ready", "old-six", OPEN)
    put(queue, "ready", "new-six", "- [ ] work landed on main through the merge queue")
    transition.move_brief("old-six", "done", queue, superseded_by=["new-six"])
    assert "superseded_by" in fields_of(queue, "old-six")
    transition.move_brief("old-six", "ready", queue)
    got = transition.fm((queue / "ready" / "old-six.md").read_text())
    assert "superseded_by" not in got


def test_wont_do_closes_with_its_reason_and_ticks_criteria_as_not_done(queue):
    put(queue, "ready", "too-vague", OPEN)
    transition.move_brief("too-vague", "done", queue, wont_do="no longer wanted")
    path = queue / "done" / "too-vague.md"
    got = transition.fm(path.read_text())
    assert (got["closed_reason"], got["closed_evidence"]) == ("wont-do", "no longer wanted")
    assert "- [x] landed on main (not done: won't do: no longer wanted)" in path.read_text()
    assert not unticked(path)


def unticked(path: pathlib.Path) -> list[str]:
    from done_guard import unticked_criteria

    return unticked_criteria(path.read_text())


@pytest.mark.parametrize("other", [{"settle_with": "PR 1 merged"}, {"superseded_by": ["new-four"]}])
def test_wont_do_is_refused_alongside_another_basis(queue, other):
    put(queue, "ready", "both", OPEN)
    put(queue, "ready", "new-four", "- [ ] landed on main")
    with pytest.raises(ValueError, match="cannot be combined"):
        transition.move_brief("both", "done", queue, wont_do="obsolete", **other)
    assert (queue / "ready" / "both.md").exists()


def test_wont_do_needs_a_reason_and_only_applies_to_done(queue):
    put(queue, "ready", "blank", OPEN)
    with pytest.raises(ValueError, match="needs the reason"):
        transition.move_brief("blank", "done", queue, wont_do="  ")
    with pytest.raises(ValueError, match="only applies when moving a brief to done"):
        transition.move_brief("blank", "in-progress", queue, wont_do="nope")


def test_reopening_a_closed_brief_drops_its_closing_record(queue):
    put(queue, "ready", "again", OPEN)
    transition.move_brief("again", "done", queue, wont_do="obsolete")
    transition.move_brief("again", "ready", queue)
    got = transition.fm((queue / "ready" / "again.md").read_text())
    assert "closed_reason" not in got and "closed_evidence" not in got


def test_cli_wont_do_closes_and_names_the_basis(queue):
    put(queue, "ready", "cli-two", OPEN)
    transition.main(
        ["move", "cli-two", "done", "--root", str(queue), "--no-sync", "--wont-do", "obsolete"]
    )
    assert fields_of(queue, "cli-two")["closed_reason"] == "wont-do"


def test_cli_refuses_a_bare_done_without_a_basis(queue, capsys):
    put_without_criteria(queue, "cli-bare")
    with pytest.raises(SystemExit):
        transition.main(["move", "cli-bare", "done", "--root", str(queue), "--no-sync"])
    assert "--wont-do" in capsys.readouterr().err


# --- the backstop: a writer that skipped move_brief ----------------------------------


def seed(repo: pathlib.Path, folder: str, bid: str, criteria: str) -> None:
    (repo / folder / f"{bid}.md").write_text(brief(bid, criteria, folder))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", f"seed {bid}")


def hand_move(repo: pathlib.Path, folder: str, bid: str, criteria: str) -> None:
    """What a script writing done/ directly does: new file in done/, old one gone."""
    (repo / "done" / f"{bid}.md").write_text(brief(bid, criteria, "done"))
    (repo / folder / f"{bid}.md").unlink()


def test_sweep_returns_an_unsettled_done_brief_to_where_it_came_from(tmp_path, capsys):
    repo = make_repo(tmp_path)
    seed(repo, "in-progress", "sneaky", OPEN)
    hand_move(repo, "in-progress", "sneaky", OPEN)

    git_sync.sweep(repo)

    tracked = set(git(repo, "ls-tree", "-r", "--name-only", "HEAD").stdout.splitlines())
    assert "in-progress/sneaky.md" in tracked and "done/sneaky.md" not in tracked
    text = (repo / "in-progress" / "sneaky.md").read_text()
    assert "status: in-progress" in text
    assert "done-guard: not done, 1 success criteria still open (landed on main)" in text
    assert "was in done/ with 1 open success criteria" in capsys.readouterr().out


def test_sweep_still_commits_settled_and_unrelated_briefs(tmp_path):
    repo = make_repo(tmp_path)
    seed(repo, "ready", "sneaky", OPEN)
    seed(repo, "ready", "clean", TICKED)
    hand_move(repo, "ready", "sneaky", OPEN)
    hand_move(repo, "ready", "clean", TICKED)
    (repo / "inbox" / "fresh.md").write_text(brief("fresh", "- [ ] later", "inbox"))

    git_sync.sweep(repo)

    tracked = set(git(repo, "ls-tree", "-r", "--name-only", "HEAD").stdout.splitlines())
    assert {"done/clean.md", "inbox/fresh.md", "ready/sneaky.md"} <= tracked
    assert "done/sneaky.md" not in tracked


def test_backstop_falls_back_to_ready_when_the_origin_is_unknown(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "done" / "orphan.md").write_text(brief("orphan", OPEN, "done"))

    [reverted] = DoneBackstop(repo, today="2026-11-24").run()

    assert reverted.folder == "ready" and (repo / "ready" / "orphan.md").exists()
    assert not (repo / "done" / "orphan.md").exists()


def test_backstop_starts_an_execution_log_for_a_brief_that_has_none(tmp_path):
    repo = make_repo(tmp_path)
    no_log = brief("nolog", OPEN, "done").split("\n## Execution log")[0] + "\n"
    (repo / "done" / "nolog.md").write_text(no_log)

    DoneBackstop(repo, today="2026-12-03").run()

    text = (repo / "ready" / "nolog.md").read_text()
    assert "## Execution log\n\n2026-12-03: done-guard: not done" in text


def test_backstop_leaves_a_brief_already_filed_in_done_alone(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "done" / "old.md").write_text(brief("old", OPEN, "done"))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "legacy")
    (repo / "done" / "old.md").write_text(brief("old", OPEN, "done") + "edit\n")

    assert DoneBackstop(repo).run() == []


def test_superseded_by_is_refused_for_a_move_that_is_not_to_done(queue):
    put(queue, "ready", "moving", OPEN)
    with pytest.raises(
        ValueError, match="^superseded_by only applies when moving a brief to done$"
    ):
        transition.move_brief("moving", "parked", queue, superseded_by="successor")
    assert (queue / "ready" / "moving.md").exists()


def test_a_brief_with_no_success_criteria_section_settles_to_itself():
    assert (
        settle_criteria("# Notes\n\nNo criteria here.\n", "PR 1")
        == "# Notes\n\nNo criteria here.\n"
    )


def test_backstop_warns_and_goes_on_when_a_done_brief_cannot_be_read(tmp_path, capsys):
    repo = make_repo(tmp_path)
    (repo / "done" / "binary.md").write_bytes(b"\xff\xfe")
    (repo / "done" / "open.md").write_text(brief("open", OPEN, "done"))

    [reverted] = DoneBackstop(repo, today="2026-11-24").run()

    assert reverted.brief == "open"
    assert capsys.readouterr().out.startswith(
        "  (warning: done-guard could not check done/binary.md: 'utf-8' codec can't decode byte 0xff"
    )


# --- the backstop's second rule: done needs a basis, parked needs a reason -----------

NO_CRITERIA = "_none recorded_"
REASONED = "blocked_by: []\nparked_reason: waiting on legal\nrevisit: 2026-12-15\n"


def hand_file(repo: pathlib.Path, src: str | None, dst: str, bid: str, text: str) -> None:
    """A writer that skipped move_brief: the brief appears in `dst`, and leaves `src` when it had one."""
    (repo / dst / f"{bid}.md").write_text(text)
    if src:
        (repo / src / f"{bid}.md").unlink()


def with_frontmatter(text: str, extra: str) -> str:
    return text.replace("blocked_by: []\n", f"blocked_by: []\n{extra}\n", 1)


@pytest.mark.parametrize(
    "basis",
    ["closed_reason: evidence", "closed_reason: superseded", "closed_reason: wont-do"],
)
def test_backstop_keeps_a_done_brief_with_no_criteria_when_closed_reason_gives_a_basis(
    tmp_path, basis
):
    repo = make_repo(tmp_path)
    seed(repo, "ready", "bare", NO_CRITERIA)
    hand_file(repo, "ready", "done", "bare", with_frontmatter(brief("bare", ""), basis))

    assert DoneBackstop(repo).run() == []
    assert (repo / "done" / "bare.md").exists()


def test_backstop_returns_a_done_brief_with_no_criteria_and_no_basis_to_where_it_came_from(
    tmp_path, capsys
):
    repo = make_repo(tmp_path)
    seed(repo, "in-progress", "bare", NO_CRITERIA)
    hand_file(repo, "in-progress", "done", "bare", brief("bare", "", "done"))

    [reverted] = DoneBackstop(repo, today="2026-12-03").run()

    assert reverted.folder == "in-progress" and not (repo / "done" / "bare.md").exists()
    text = (repo / "in-progress" / "bare.md").read_text()
    assert "done-guard: not done, no success criteria and no closing basis" in text
    assert "no success criteria and no closing basis" in capsys.readouterr().out


def test_backstop_does_not_take_the_criteria_basis_for_a_brief_with_no_criteria(tmp_path):
    repo = make_repo(tmp_path)
    hand_file(
        repo,
        None,
        "done",
        "claimed",
        with_frontmatter(brief("claimed", "", "done"), "closed_reason: criteria"),
    )

    assert [r.brief for r in DoneBackstop(repo).run()] == ["claimed"]


def test_backstop_keeps_a_wont_do_close_whose_criteria_were_never_ticked(tmp_path):
    repo = make_repo(tmp_path)
    seed(repo, "ready", "dropped", OPEN)
    text = with_frontmatter(brief("dropped", OPEN, "done"), "closed_reason: wont-do")
    hand_file(repo, "ready", "done", "dropped", text)

    assert DoneBackstop(repo).run() == []


def test_backstop_returns_an_unticked_done_brief_that_claims_its_criteria_as_the_basis(tmp_path):
    repo = make_repo(tmp_path)
    seed(repo, "ready", "claimed", OPEN)
    text = with_frontmatter(brief("claimed", OPEN, "done"), "closed_reason: criteria")
    hand_file(repo, "ready", "done", "claimed", text)

    [reverted] = DoneBackstop(repo).run()

    assert reverted.folder == "ready" and "1 success criteria still open" in reverted.log_line


def test_backstop_returns_a_parked_brief_with_no_parked_reason_to_where_it_came_from(
    tmp_path, capsys
):
    repo = make_repo(tmp_path)
    seed(repo, "ready", "shelved", TICKED)
    hand_file(repo, "ready", "parked", "shelved", brief("shelved", TICKED, "parked"))

    git_sync.sweep(repo)

    tracked = committed_files(repo)
    assert "ready/shelved.md" in tracked and "parked/shelved.md" not in tracked
    text = (repo / "ready" / "shelved.md").read_text()
    assert "status: ready" in text
    assert "done-guard: not parked, no parked_reason; returned to ready/" in text
    assert "was in parked/ with no parked_reason" in capsys.readouterr().out


def test_backstop_returns_a_parked_brief_of_unknown_origin_to_inbox(tmp_path):
    repo = make_repo(tmp_path)
    hand_file(repo, None, "parked", "orphan", brief("orphan", TICKED, "parked"))

    [reverted] = DoneBackstop(repo, today="2026-12-03").run()

    assert reverted.folder == "inbox" and (repo / "inbox" / "orphan.md").exists()
    assert not (repo / "parked" / "orphan.md").exists()


def test_backstop_keeps_a_parked_brief_that_records_its_reason(tmp_path):
    repo = make_repo(tmp_path)
    seed(repo, "ready", "shelved", TICKED)
    text = with_frontmatter(brief("shelved", TICKED, "parked"), REASONED)
    hand_file(repo, "ready", "parked", "shelved", text)

    assert DoneBackstop(repo).run() == []
    assert (repo / "parked" / "shelved.md").exists()


def test_backstop_leaves_a_brief_already_filed_in_parked_alone(tmp_path):
    repo = make_repo(tmp_path)
    seed(repo, "parked", "old", TICKED)
    (repo / "parked" / "old.md").write_text(brief("old", TICKED, "parked") + "edit\n")

    assert DoneBackstop(repo).run() == []


def test_a_brief_parked_through_move_brief_passes_the_backstop(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    monkeypatch.setattr(transition, "sync_commit", lambda *a, **k: None)
    seed(repo, "ready", "shelved", TICKED)

    transition.move_brief(
        "shelved", "parked", repo, reason="waiting on legal", revisit="2026-12-15"
    )

    assert DoneBackstop(repo).run() == []
    assert (repo / "parked" / "shelved.md").exists()


def test_settle_criteria_only_ticks_the_lines_the_predicate_accepts():
    text = "## Success criteria\n\n- [ ] merged\n- [ ] deployed\n"
    ticked = settle_criteria(text, "ev", only=lambda line: "merged" in line)
    assert "- [x] merged (ev)" in ticked and "- [ ] deployed" in ticked


def question(outcome: str, answered_at: str) -> str:
    """A brief as questions_store.to_brief writes it: no Success criteria, the outcome is the record."""
    return (
        "---\nid: q-abc\ntitle: q\ncreated: 2026-12-03\nupdated: 2026-12-03\nstatus: done\n"
        f"type: question\nblocked_by: []\noutcome: {outcome}\nanswered_at: {answered_at}\n---\n\n"
        "## Question\n\nx\n\n## Answer\n\nDECIDED: (a)\n"
    )


@pytest.mark.parametrize("outcome", ["answered", "expired", "superseded", "decided"])
def test_backstop_keeps_a_question_the_store_closed(tmp_path, outcome):
    repo = make_repo(tmp_path)
    (repo / "done" / "q-abc.md").write_text(question(outcome, "2026-12-03T22:11:19Z"))

    assert DoneBackstop(repo).run() == []
    assert (repo / "done" / "q-abc.md").exists()


@pytest.mark.parametrize(("outcome", "answered_at"), [("open", ""), ("answered", "")])
def test_backstop_returns_a_question_the_store_did_not_close(tmp_path, outcome, answered_at):
    repo = make_repo(tmp_path)
    (repo / "done" / "q-abc.md").write_text(question(outcome, answered_at))

    [reverted] = DoneBackstop(repo, today="2026-12-03").run()

    assert reverted.refusal.log == "no success criteria and no closing basis"


def test_move_brief_files_a_question_the_store_closed_into_done(queue):
    (queue / "blocked" / "q-abc.md").write_text(question("answered", "2026-12-03T22:11:19Z"))

    transition.move_brief("q-abc", "done", queue)

    assert (queue / "done" / "q-abc.md").exists() and not (queue / "blocked" / "q-abc.md").exists()


def test_move_brief_refuses_a_question_the_store_left_open(queue):
    (queue / "blocked" / "q-abc.md").write_text(question("open", ""))

    with pytest.raises(NoClosingBasisError):
        transition.move_brief("q-abc", "done", queue)


# --- vendor evidence: a vendor-data brief closes on real-tenant counts ------------------------

VENDOR = "- [x] vendor records each map to a device"
REAL_ZERO = "- [x] Real tenant: per-vendor linked/total from a query on real data: acme 0/828137"
REAL_LINKED = (
    "- [x] Real tenant: per-vendor linked/total from a query on real data: acme 812004/828137"
)


def test_move_to_done_refuses_a_vendor_with_zero_linked_and_moves_nothing(queue):
    src = put(queue, "ready", "zero", f"{VENDOR}\n{REAL_ZERO}")
    with pytest.raises(VendorEvidenceError, match="acme linked 0 of 828137"):
        transition.move_brief("zero", "done", queue)
    assert src.exists() and not (queue / "done" / "zero.md").exists()


def test_move_to_done_allows_every_vendor_linked(queue):
    put(queue, "ready", "linked", f"{VENDOR}\n{REAL_LINKED}")
    transition.move_brief("linked", "done", queue)
    assert (queue / "done" / "linked.md").exists()


def test_move_to_done_refuses_a_vendor_brief_with_no_real_tenant_criterion(queue):
    put(queue, "ready", "bare", VENDOR)
    with pytest.raises(VendorEvidenceError, match="none is a `Real tenant:` line"):
        transition.move_brief("bare", "done", queue)


def test_move_to_done_refuses_a_real_tenant_criterion_ticked_without_counts(queue):
    put(queue, "ready", "countless", f"{VENDOR}\n- [x] Real tenant: per-vendor linked/total")
    with pytest.raises(VendorEvidenceError, match="no `<vendor> <linked>/<total>` count"):
        transition.move_brief("countless", "done", queue)


def test_an_unticked_real_tenant_criterion_is_an_open_criterion(queue):
    put(queue, "ready", "open-rt", f"{VENDOR}\n- [ ] Real tenant: acme 5/5")
    with pytest.raises(UntickedCriteriaError):
        transition.move_brief("open-rt", "done", queue)


def test_settle_with_does_not_supply_the_real_tenant_counts(queue):
    put(queue, "ready", "settled", f"{VENDOR}\n- [ ] Real tenant: per-vendor linked/total")
    with pytest.raises(VendorEvidenceError, match="no `<vendor> <linked>/<total>` count"):
        transition.move_brief("settled", "done", queue, settle_with="PR 12 merged")


def test_wont_do_closes_a_vendor_brief_without_real_tenant_evidence(queue):
    put(queue, "ready", "dropped-v", VENDOR)
    transition.move_brief("dropped-v", "done", queue, wont_do="vendor dropped")
    assert (queue / "done" / "dropped-v.md").exists()


def test_superseded_by_closes_a_vendor_brief_without_real_tenant_evidence(queue):
    put(queue, "ready", "old-v", f"{VENDOR}\n- [ ] landed on main")
    put(queue, "ready", "new-v", "- [ ] landed on main through the queue")
    transition.move_brief("old-v", "done", queue, superseded_by=["new-v"])
    assert (queue / "done" / "old-v.md").exists()


def warn_repo(tmp_path: pathlib.Path, severity: str, root: pathlib.Path) -> None:
    """A dbt repo `dbtrepo` with one singular test, found through the queue's `repo_roots`."""
    repo = tmp_path / "repos" / "dbtrepo"
    (repo / "dbt-tests").mkdir(parents=True)
    (repo / "dbt_project.yml").write_text("name: p\ntest-paths: ['dbt-tests']\n")
    (repo / "dbt-tests" / "every_record_has_a_device.sql").write_text(
        f"{{{{ config(severity='{severity}') }}}}\nselect 1"
    )
    (root / "tasks.toml").write_text(f'[vendor_evidence]\nrepo_roots = ["{tmp_path / "repos"}"]\n')


def error_test_text(
    tmp_path: pathlib.Path, severity: str, root: pathlib.Path, folder: str = "ready"
) -> str:
    criteria = "- [x] error test `every_record_has_a_device` fails the build"
    warn_repo(tmp_path, severity, root)
    return with_frontmatter(brief("warned", criteria, folder), "requires-repo: acme/dbtrepo")


def test_move_to_done_refuses_an_error_test_that_only_warns(queue, tmp_path):
    (queue / "ready" / "warned.md").write_text(error_test_text(tmp_path, "warn", queue))
    with pytest.raises(VendorEvidenceError, match="`every_record_has_a_device` is severity warn"):
        transition.move_brief("warned", "done", queue)


def test_move_to_done_allows_an_error_test_at_error_severity(queue, tmp_path):
    (queue / "ready" / "warned.md").write_text(error_test_text(tmp_path, "error", queue))
    transition.move_brief("warned", "done", queue)
    assert (queue / "done" / "warned.md").exists()


def test_backstop_returns_a_vendor_brief_with_zero_linked_to_where_it_came_from(tmp_path, capsys):
    repo = make_repo(tmp_path)
    seed(repo, "in-progress", "zero", f"{VENDOR}\n{REAL_ZERO}")
    hand_move(repo, "in-progress", "zero", f"{VENDOR}\n{REAL_ZERO}")

    [reverted] = DoneBackstop(repo, today="2026-12-08").run()

    assert reverted.folder == "in-progress" and not (repo / "done" / "zero.md").exists()
    assert (
        "done-guard: not done, 1 vendor-evidence problems (zero: acme linked 0"
        in (repo / "in-progress" / "zero.md").read_text()
    )
    assert "was in done/ with 1 vendor-evidence problems" in capsys.readouterr().out


def test_backstop_returns_an_evidence_close_that_has_no_real_tenant_counts(tmp_path):
    repo = make_repo(tmp_path)
    seed(repo, "ready", "evid", VENDOR)
    text = with_frontmatter(brief("evid", VENDOR, "done"), "closed_reason: evidence")
    hand_file(repo, "ready", "done", "evid", text)

    assert [r.brief for r in DoneBackstop(repo).run()] == ["evid"]


def test_backstop_keeps_a_vendor_brief_with_counts_and_a_wont_do_close(tmp_path):
    repo = make_repo(tmp_path)
    seed(repo, "ready", "good", f"{VENDOR}\n{REAL_LINKED}")
    seed(repo, "ready", "dropped", VENDOR)
    hand_move(repo, "ready", "good", f"{VENDOR}\n{REAL_LINKED}")
    hand_file(
        repo,
        "ready",
        "done",
        "dropped",
        with_frontmatter(brief("dropped", VENDOR, "done"), "closed_reason: wont-do"),
    )

    assert DoneBackstop(repo).run() == []


def test_backstop_returns_an_error_test_brief_whose_test_only_warns(tmp_path):
    repo = make_repo(tmp_path)
    seed(repo, "ready", "warned", "- [x] error test `every_record_has_a_device` fails")
    hand_file(repo, "ready", "done", "warned", error_test_text(tmp_path, "warn", repo, "done"))

    [reverted] = DoneBackstop(repo).run()

    assert reverted.brief == "warned" and reverted.folder == "ready"


def test_a_duplicate_close_passes_move_brief_and_the_backstop(queue, tmp_path):
    put(queue, "ready", "dupe", VENDOR)
    transition.move_brief(
        "dupe",
        "done",
        queue,
        settle_with="survivor finished",
        fields={"closed_reason": "duplicate"},
    )
    assert (queue / "done" / "dupe.md").exists()

    repo = make_repo(tmp_path)
    seed(repo, "ready", "dupe2", VENDOR)
    text = with_frontmatter(brief("dupe2", VENDOR, "done"), "closed_reason: duplicate")
    hand_file(repo, "ready", "done", "dupe2", text)
    assert DoneBackstop(repo).run() == []


def test_move_brief_allows_a_duplicate_closed_reason_field(queue):
    put(queue, "ready", "dupe3", VENDOR)
    transition.move_brief("dupe3", "done", queue, fields={"closed_reason": "duplicate"})
    assert (queue / "done" / "dupe3.md").exists()


def test_a_thousands_separator_count_with_a_zero_vendor_is_refused(queue):
    line = "- [x] Real tenant: per-vendor linked/total from a query: acme 812,004/828,137, globex 0/500"
    put(queue, "ready", "thou", f"{VENDOR}\n{line}")
    with pytest.raises(VendorEvidenceError, match="globex linked 0 of 500"):
        transition.move_brief("thou", "done", queue)


@pytest.mark.parametrize("rule", RULES, ids=lambda rule: type(rule).__name__)
def test_an_exit_rule_needs_the_queue_and_the_file_to_judge_a_brief(rule):
    with pytest.raises(TypeError):
        rule.refusal("---\nid: b\n---\n")
