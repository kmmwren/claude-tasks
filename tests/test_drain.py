"""drain.py: flow through the queue is counted from git history on known commit dates, and a bad reading is never green."""

import datetime as dt
import json
import os
import subprocess

import drain
import drain_evidence
import pytest
import transition

from tests.queue_helpers import brief_text
from tests.test_git_sync import git

NOW = dt.datetime(2026, 12, 3, 12, 0, tzinfo=dt.timezone.utc)
UTC = dt.timezone.utc
HOURS = dt.timedelta(hours=1)
DAYS = dt.timedelta(days=1)
FOLDERS = ("inbox", "ready", "in-progress", "blocked", "done", "parked")


def _repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.email", "drain@example.test")
    git(tmp_path, "config", "user.name", "drain")
    git(tmp_path, "config", "commit.gpgsign", "false")
    for folder in FOLDERS:
        (tmp_path / folder).mkdir()
        (tmp_path / folder / ".gitkeep").write_text("")
    _commit(tmp_path, NOW - 60 * DAYS, "seed")
    return tmp_path


def _commit(repo, when, message="tick"):
    stamp = when.isoformat()
    env = {"GIT_COMMITTER_DATE": stamp, "GIT_AUTHOR_DATE": stamp}
    git(repo, "add", "-A")
    done = subprocess.run(
        ["git", "-C", str(repo), "commit", "-qm", message],
        capture_output=True,
        text=True,
        env={**os.environ, **env},
    )
    assert done.returncode == 0, done.stderr


def _write(repo, bid, folder, front="", body="## Goal\n\ng\n", created=""):
    text = brief_text(bid, status=folder, body=body)
    text = text.replace("milestone: \n", f"milestone: \ncreated: {created}\n")
    (repo / folder / f"{bid}.md").write_text(text.replace("---\n\n", f"{front}---\n\n", 1))


def _file(repo, bid, when, folder="inbox", created="", front="", body="## Goal\n\ng\n"):
    _write(repo, bid, folder, front, body, created)
    _commit(repo, when, f"file {bid}")


def _move(repo, bid, when, src="inbox", dst="ready", front="", body="## Goal\n\ng\n"):
    """One commit that deletes src/<bid> and adds dst/<bid> with a different status line."""
    (repo / src / f"{bid}.md").unlink()
    _write(repo, bid, dst, front, body)
    _commit(repo, when, f"move {bid}")


def _delete(repo, bid, when, folder="ready"):
    (repo / folder / f"{bid}.md").unlink()
    _commit(repo, when, f"delete {bid}")


def _ago(days, hours=0):
    return NOW - days * DAYS + hours * HOURS


def _measure(repo):
    return drain.measure(repo, NOW, UTC)


def _day(result, days_ago):
    date = (NOW - days_ago * DAYS).date().isoformat()
    return next(d for d in result.days if d.date == date)


def _flagged(result, attribute):
    return [i for d in result.days for i in getattr(d, attribute)]


def _has(result, text):
    return any(text in p for p in result.problems)


# --- the 24 hour counts, as before -------------------------------------------------------------


def test_arrivals_and_departures_in_the_last_24_hours_are_counted_and_older_ones_are_not(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "ancient", NOW - 5 * DAYS)
    _file(repo, "left-long-ago", NOW - 4 * DAYS)
    _move(repo, "left-long-ago", NOW - 3 * DAYS)
    _file(repo, "new-1", NOW - 2 * HOURS)
    _file(repo, "new-2", NOW - 1 * HOURS)
    _file(repo, "gone", NOW - 20 * HOURS)
    _move(repo, "gone", NOW - 10 * HOURS)

    result = _measure(repo)

    assert (result.inbox, result.arrived_24h, result.left_24h) == (3, 3, 1)


def test_a_brief_that_arrives_and_leaves_in_the_window_counts_in_both(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "quick", NOW - 3 * HOURS)
    _move(repo, "quick", NOW - 2 * HOURS)

    result = _measure(repo)

    assert (result.inbox, result.arrived_24h, result.left_24h) == (0, 1, 1)


def test_the_oldest_brief_is_aged_from_its_first_commit_into_inbox_not_its_created_field(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "old", NOW - 10 * DAYS, created="2026-12-02")
    _file(repo, "young", NOW - 2 * DAYS, created="2026-10-01")

    assert _measure(repo).oldest_days == 10.0


def test_an_uncommitted_brief_is_aged_from_its_created_field(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "tracked", NOW - 1 * DAYS)
    (repo / "inbox" / "fresh.md").write_text(
        brief_text("fresh").replace("milestone: \n", "created: 2026-11-23\n")
    )

    assert _measure(repo).oldest_days == 10.0 + 0.5


def test_an_uncommitted_brief_with_no_created_field_is_warned_about_not_aged(tmp_path, capsys):
    repo = _repo(tmp_path)
    (repo / "inbox" / "bare.md").write_text(brief_text("bare"))

    assert _measure(repo).oldest_days == 0.0
    assert "bare.md has no commit into inbox/" in capsys.readouterr().err


# --- moves are paired within one commit -------------------------------------------------------


def test_a_delete_and_an_add_of_one_id_in_one_commit_is_a_move_even_though_the_status_line_changed(
    tmp_path,
):
    repo = _repo(tmp_path)
    _file(repo, "a", _ago(2))
    _move(repo, "a", _ago(2, 1))

    row = _day(_measure(repo), 2)

    assert (row.inbox_in, row.inbox_out, row.ready_in) == (1, {"ready": 1}, 1)


def test_an_add_with_no_delete_is_a_filing_and_a_delete_with_no_add_is_a_delete(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "straight-to-ready", _ago(2), folder="ready")
    _file(repo, "filed-and-binned", _ago(2, 1))
    _delete(repo, "filed-and-binned", _ago(2, 2), folder="inbox")
    _file(repo, "straight-to-done", _ago(1), folder="done")

    result = _measure(repo)

    assert (_day(result, 2).ready_in, _day(result, 2).inbox_in) == (1, 1)
    assert _day(result, 2).inbox_out == {"deleted": 1}
    assert _day(result, 1).done_in == {"new": 1}


def test_today_is_marked_partial_and_the_window_is_the_seven_days_before_it(tmp_path):
    result = _measure(_repo(tmp_path))

    assert [d.partial for d in result.days] == [False] * 7 + [True]
    assert (result.days[0].date, result.days[-1].date) == ("2026-11-26", "2026-12-03")
    assert result.window_days == 7


def test_end_of_day_depth_is_rebuilt_backwards_from_the_files_now(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "a", _ago(3))
    _file(repo, "b", _ago(3, 1))
    _move(repo, "a", _ago(2))
    _file(repo, "c", _ago(1))
    _delete(repo, "b", _ago(0, -2), folder="inbox")
    (repo / "routed.jsonl").write_text('{"id": "b"}\n')

    result = _measure(repo)

    assert [_day(result, n).inbox_end for n in (4, 3, 2, 1, 0)] == [0, 2, 1, 2, 1]
    assert [_day(result, n).ready_end for n in (4, 3, 2, 1, 0)] == [0, 0, 1, 1, 1]


# --- (a) the inbox ends the day at zero on most days -------------------------------------------


@pytest.mark.parametrize(
    ("filed_days_ago", "fires"),
    [(3, False), (4, True), (6, True)],
    ids=["above zero on 3", "above zero on 4", "above zero on 6"],
)
def test_the_inbox_ending_above_zero_on_more_than_half_the_days_is_a_problem(
    tmp_path, filed_days_ago, fires
):
    repo = _repo(tmp_path)
    _file(repo, "stuck", _ago(filed_days_ago))

    result = _measure(repo)

    assert result.inbox_zero_days == 7 - filed_days_ago
    assert _has(result, f"inbox ended above zero on {filed_days_ago} of 7 days") is fires


def test_todays_unfinished_inbox_does_not_count_towards_the_zero_days(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "today", _ago(0, -1))

    result = _measure(repo)

    assert result.inbox_zero_days == 7
    assert not result.problems


# --- (b) ready briefs reach done at least as fast as they arrive -------------------------------


def _ready_then_done(repo, bid, front="", body="## Goal\n\ng\n", src="ready"):
    _file(repo, bid, _ago(4), folder=src, front="")
    _move(repo, bid, _ago(2), src=src, dst="done", front=front, body=body)


def test_more_arriving_in_ready_than_reaching_done_is_a_problem(tmp_path):
    repo = _repo(tmp_path)
    for bid in ("a", "b"):
        _file(repo, bid, _ago(4))
        _move(repo, bid, _ago(3))
    _move(repo, "a", _ago(2), src="ready", dst="done", front="closed_evidence: o/r#1 merged\n")

    result = _measure(repo)

    assert (result.ready_in_window, result.ready_done_window) == (2, 1)
    assert _has(result, "ready grew: 2 arrived, 1 reached done in 7 days")


def test_as_many_reaching_done_as_arriving_is_not_a_problem(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "a", _ago(4))
    _move(repo, "a", _ago(3))
    _move(repo, "a", _ago(2), src="ready", dst="done", front="closed_evidence: o/r#1 merged\n")

    result = _measure(repo)

    assert (result.ready_in_window, result.ready_done_window) == (1, 1)
    assert not result.problems


@pytest.mark.parametrize("src", ["ready", "in-progress", "blocked"])
def test_a_finished_brief_from_any_working_folder_counts_as_done_throughput(tmp_path, src):
    repo = _repo(tmp_path)
    _ready_then_done(repo, "a", front="closed_evidence: o/r#1 merged\n", src=src)

    result = _measure(repo)

    assert (result.ready_done_window, result.ready_closed_other_window) == (1, 0)
    assert _day(result, 2).done_in == {src: 1}


@pytest.mark.parametrize(
    "front",
    [
        "closed_reason: wont-do\n",
        "closed_reason: superseded\n",
        "closed_reason: duplicate\n",
        "superseded_by: another\n",
    ],
)
def test_wont_do_superseded_and_duplicate_closes_are_never_throughput(tmp_path, front):
    repo = _repo(tmp_path)
    _file(repo, "a", _ago(4))
    _move(repo, "a", _ago(3))
    _move(repo, "a", _ago(2), src="ready", dst="done", front=front)

    result = _measure(repo)

    assert (result.ready_done_window, result.ready_closed_other_window) == (0, 1)
    assert _has(result, "ready grew: 1 arrived, 0 reached done in 7 days")
    assert sum(_day(result, 2).done_basis.values()) == 1


def test_done_is_split_by_closed_reason_and_a_missing_reason_is_unrecorded_and_still_throughput(
    tmp_path,
):
    repo = _repo(tmp_path)
    _ready_then_done(repo, "evidenced", front="closed_reason: evidence\n")
    _ready_then_done(repo, "old", front="")
    _ready_then_done(repo, "dropped", front="closed_reason: wont-do\n")

    result = _measure(repo)

    assert _day(result, 2).done_basis == {"evidence": 1, "unrecorded": 1, "wont-do": 1}
    assert (result.ready_done_window, result.ready_closed_other_window) == (2, 1)


def test_inbox_to_done_and_new_to_done_are_records_not_throughput(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "from-inbox", _ago(4))
    _move(repo, "from-inbox", _ago(2), src="inbox", dst="done", front="closed_evidence: x\n")
    _file(repo, "filed-done", _ago(2), folder="done")

    result = _measure(repo)

    assert (result.ready_done_window, result.ready_closed_other_window) == (0, 0)
    assert _day(result, 2).done_in == {"inbox": 1, "new": 1}
    assert not _has(result, "ready grew")


def test_a_bounce_back_to_ready_from_in_progress_is_not_a_new_arrival(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "a", _ago(4), folder="in-progress")
    _move(repo, "a", _ago(2), src="in-progress", dst="ready")

    result = _measure(repo)

    assert result.ready_in_window == 0
    assert _day(result, 2).ready_end == 1


# --- (c) done is not gamed ---------------------------------------------------------------------

PR = "https://github.com/o/r/pull/7"


@pytest.mark.parametrize(
    ("front", "body"),
    [
        ("closed_evidence: o/r#7 merged\n", "## Goal\n\ng\n"),
        ("", f"## Success criteria\n\n- [x] shipped in {PR}\n"),
        ("", "## Success criteria\n\n- [x] shipped in https://github.com/o/r/commit/abc123\n"),
        ("", "## Success criteria\n\n- [x] fixed https://github.com/o/r/issues/9\n"),
        ("", "## Success criteria\n\n- [x] merged as o/r#12\n"),
        ("", "## Execution log\n\n2026-12-01: shipped as o/r#12.\n"),
        ("closed_reason: stale\n", "## Goal\n\ng\n"),
        ("outcome: answered\n", "## Answer\n\nYes, go ahead.\n"),
        ("outcome: expired\n", "## Answer\n\nMerge it; that was the default.\n"),
        ("", "## Log\n\n2026-12-01: done in o/r#12.\n"),
        ("", "## Resolution\n\nShipped as o/r#12.\n"),
        ("", "## Outcome\n\nShipped as o/r#12.\n"),
        ("", "## Done\n\n- shipped as o/r#12.\n"),
        ("", "## Log\n\nshipped as ppa#5554\n"),
        ("", "## Log\n\nfixed in c99138c.\n"),
        ("", "## Log\n\nfixed in claude-tasks@c99138cf1a2b\n"),
        ("", "## Log\n\nchanged scripts/drain.py to read it.\n"),
        ("", "## Log\n\nchanged ~/work-tasks/ready/x.md to read it.\n"),
    ],
    ids=[
        "closed_evidence",
        "pr url",
        "commit url",
        "issue url",
        "owner/repo#N",
        "execution log",
        "closed_reason",
        "question answered",
        "question expired on a real default",
        "log section",
        "resolution section",
        "outcome section",
        "done section",
        "repo#N",
        "bare sha",
        "repo@sha",
        "file path",
        "home path",
    ],
)
def test_a_brief_closed_into_done_with_a_reference_is_not_flagged(tmp_path, front, body):
    repo = _repo(tmp_path)
    _ready_then_done(repo, "a", front=front, body=body)

    result = _measure(repo)

    assert _flagged(result, "done_without_reference") == []
    assert not _has(result, "no reference")


@pytest.mark.parametrize(
    "body",
    [
        "## Goal\n\ng\n",
        f"## Context\n\nMotivated by {PR} and o/r#7.\n",
        f"## Goal\n\nSee {PR}\n",
        "## Success criteria\n\n- [x] it works\n- [x] tests pass\n",
        "## Evidence\n\nscripts/drain.py flagged 457 moves in o/r#12 at c99138c.\n",
        "## Log\n\nnoted that effaced 20261201 ids and v1.2 need a look.\n",
        "## Log\n\nsuperseded by nobody-filed-this\n",
        "## Log\n\nsee zabc1234 in the notes\n",
        "## Log\n\nsee abc1234x in the notes\n",
        "## Log\n\nsee abc1234.md in the notes\n",
        "## Log\n\nsee https://example.test/docs/page.html\n",
    ],
    ids=[
        "nothing",
        "context section",
        "goal section",
        "ticked criteria with no cite",
        "evidence section",
        "words and numbers that are not shas",
        "fold naming a brief that does not exist",
        "hex run inside a longer word",
        "hex run followed by a word character",
        "hex run that is a file name stem",
        "url that is not a github pull, commit or issue",
    ],
)
def test_a_brief_closed_into_done_with_no_reference_in_the_right_sections_is_flagged(
    tmp_path, body
):
    repo = _repo(tmp_path)
    _ready_then_done(repo, "bare", body=body)

    result = _measure(repo)

    assert _flagged(result, "done_without_reference") == ["bare"]
    assert _has(result, "1 moved to done with no reference to the work: bare")
    assert _day(result, 2).done_without_reference == ["bare"]


@pytest.mark.parametrize("label", ["evidence", "criteria", "superseded", "wont-do"])
def test_a_closed_reason_label_with_nothing_behind_it_is_flagged(tmp_path, label):
    repo = _repo(tmp_path)
    _ready_then_done(repo, "bare", front=f"closed_reason: {label}\n", body="## Goal\n\ng\n")

    assert _flagged(_measure(repo), "done_without_reference") == ["bare"]


def test_a_supersession_counts_only_when_the_named_brief_exists(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "carrier", _ago(5), folder="parked")
    _ready_then_done(repo, "real", front="superseded_by: carrier\n")
    _ready_then_done(repo, "dangling", front="superseded_by: nobody-filed-this\n")

    assert _flagged(_measure(repo), "done_without_reference") == ["dangling"]


def test_a_supersession_counts_when_the_named_brief_was_routed_away(tmp_path):
    repo = _repo(tmp_path)
    (repo / "routed").mkdir()
    (repo / "routed" / "carrier.md").write_text("pointer\n")
    _ready_then_done(repo, "old", front="superseded_by: [carrier]\n")

    assert _flagged(_measure(repo), "done_without_reference") == []


def _closed_the_way_transition_records_it(successors):
    """The closing frontmatter `transition.py move ... done --superseded-by` writes, as the drain must read it."""
    return "".join(
        f"{k}: {v}\n" for k, v in transition._closing_fields(None, successors, None).items()
    )


def test_a_superseded_close_transition_wrote_counts_when_its_successor_exists(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "carrier", _ago(5), folder="parked")
    _ready_then_done(repo, "old", front=_closed_the_way_transition_records_it(["carrier"]))

    assert _flagged(_measure(repo), "done_without_reference") == []


def test_a_superseded_close_transition_wrote_is_flagged_when_its_successor_is_missing(tmp_path):
    repo = _repo(tmp_path)
    _ready_then_done(
        repo, "old", front=_closed_the_way_transition_records_it(["nobody-filed-this"])
    )

    assert _flagged(_measure(repo), "done_without_reference") == ["old"]


def test_a_brief_superseded_by_itself_is_flagged(tmp_path):
    repo = _repo(tmp_path)
    _ready_then_done(repo, "selfsup", front="superseded_by: selfsup\n")

    assert _flagged(_measure(repo), "done_without_reference") == ["selfsup"]


def test_recorded_facts_evidence_counts_as_a_reference(tmp_path):
    repo = _repo(tmp_path)
    _ready_then_done(repo, "shown")
    (repo / "facts").mkdir()
    (repo / "facts" / "shown.toml").write_text(
        'brief = "shown"\n[[evidence]]\nkind = "video"\nlink = "https://example.test/v"\n'
        'caption = "it works"\naccess = "org"\nrecorded_on = 2026-12-01\n'
    )

    assert _flagged(_measure(repo), "done_without_reference") == []


@pytest.mark.parametrize("log", ["closed.jsonl", "routed.jsonl"])
def test_a_done_brief_named_in_the_closing_or_routing_log_is_not_flagged(tmp_path, log):
    repo = _repo(tmp_path)
    _ready_then_done(repo, "logged")
    _ready_then_done(repo, "unlogged")
    (repo / log).write_text('{"id": "other"}\nnot json\n{"id": "logged"}\n')

    assert _flagged(_measure(repo), "done_without_reference") == ["unlogged"]


@pytest.mark.parametrize(
    ("phrase", "target_folder"),
    [
        ("collapsed into carrier", "parked"),
        ("Superseded by `carrier`", "inbox"),
        ("duplicate of carrier.", "done"),
        ("folded into carrier", "ready"),
        ("carried to carrier", "blocked"),
        ("collapsed into other-queue:carrier", None),
        ("collapsed into carrier", "routed"),
    ],
)
def test_a_fold_phrase_naming_a_brief_that_exists_is_not_flagged(tmp_path, phrase, target_folder):
    repo = _repo(tmp_path)
    if target_folder == "routed":
        (repo / "routed").mkdir()
        (repo / "routed" / "carrier.md").write_text("pointer\n")
    elif target_folder:
        _file(repo, "carrier", _ago(5), folder=target_folder)
    _ready_then_done(repo, "folded", body=f"## Log\n\n2026-12-01: {phrase}\n")

    assert _flagged(_measure(repo), "done_without_reference") == []


@pytest.mark.parametrize(
    "body",
    [
        "## Success criteria\n\n- [x] one\n- [ ] two\n",
        "## Success criteria\n\n",
        "## Success criteria\n\nprose and no checklist\n",
        "## Goal\n\n- [x] ticked outside the criteria section\n",
    ],
    ids=["one unticked", "empty section", "no checklist", "no section"],
)
def test_criteria_that_are_not_all_ticked_or_are_absent_still_flag_the_brief(tmp_path, body):
    repo = _repo(tmp_path)
    _ready_then_done(repo, "unproven", body=body)

    assert _flagged(_measure(repo), "done_without_reference") == ["unproven"]


def test_a_question_still_open_in_done_is_flagged(tmp_path):
    repo = _repo(tmp_path)
    _ready_then_done(repo, "q-open", front="type: question\noutcome: open\n")

    assert _flagged(_measure(repo), "done_without_reference") == ["q-open"]


def test_a_fold_phrase_naming_the_brief_itself_is_flagged(tmp_path):
    repo = _repo(tmp_path)
    _ready_then_done(repo, "selfish", body="## Log\n\nduplicate of selfish\n")

    assert _flagged(_measure(repo), "done_without_reference") == ["selfish"]


def test_a_fold_phrase_outside_the_sections_that_can_say_done_is_flagged(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "carrier", _ago(5), folder="parked")
    _ready_then_done(repo, "context-only", body="## Context\n\nfolded into carrier\n")

    assert _flagged(_measure(repo), "done_without_reference") == ["context-only"]


def _expired_question(repo, bid, answer, outcome="expired"):
    _ready_then_done(
        repo, bid, front=f"type: question\noutcome: {outcome}\n", body=f"## Answer\n\n{answer}\n"
    )


def test_a_question_that_expired_on_the_sentinel_default_is_counted_apart_and_not_flagged(tmp_path):
    repo = _repo(tmp_path)
    _expired_question(repo, "q-0123456789ab", drain_evidence.NO_DEFAULT)
    _ready_then_done(repo, "bare")

    result = _measure(repo)

    assert result.questions_expired_unanswered == 1
    assert _flagged(result, "questions_expired_unanswered") == ["q-0123456789ab"]
    assert _flagged(result, "done_without_reference") == ["bare"]
    assert not _has(result, "q-0123456789ab")


def test_a_question_that_expired_with_no_answer_text_at_all_is_counted_unanswered(tmp_path):
    repo = _repo(tmp_path)
    _ready_then_done(repo, "q-0123456789ab", front="type: question\noutcome: expired\n")

    result = _measure(repo)

    assert result.questions_expired_unanswered == 1
    assert _flagged(result, "done_without_reference") == []


def test_a_question_that_expired_on_a_real_default_is_answered_not_unanswered(tmp_path):
    repo = _repo(tmp_path)
    _expired_question(repo, "q-0123456789ab", "Merge it.")

    result = _measure(repo)

    assert result.questions_expired_unanswered == 0
    assert _flagged(result, "done_without_reference") == []


@pytest.mark.parametrize(
    ("answer", "unanswered"), [("Merge it.", 0), (drain_evidence.NO_DEFAULT, 1)]
)
def test_a_question_decided_on_its_default_is_judged_as_an_expired_one(
    tmp_path, answer, unanswered
):
    repo = _repo(tmp_path)
    _expired_question(repo, "q-0123456789ab", answer, outcome="decided")

    result = _measure(repo)

    assert result.questions_expired_unanswered == unanswered
    assert _flagged(result, "done_without_reference") == []


def test_the_reference_is_read_from_where_the_brief_is_now(tmp_path):
    repo = _repo(tmp_path)
    _ready_then_done(repo, "moved-on")
    _move(repo, "moved-on", _ago(1), src="done", dst="parked", front="closed_evidence: o/r#3\n")

    assert _flagged(_measure(repo), "done_without_reference") == []


def test_a_brief_that_left_done_again_is_a_reopen_not_a_close_and_is_not_flagged(tmp_path):
    repo = _repo(tmp_path)
    _ready_then_done(repo, "reopened")
    _move(repo, "reopened", _ago(1), src="done", dst="blocked")
    _ready_then_done(repo, "still-done")

    assert _flagged(_measure(repo), "done_without_reference") == ["still-done"]


def test_a_brief_that_vanished_after_moving_to_done_has_no_reference_to_read(tmp_path):
    repo = _repo(tmp_path)
    _ready_then_done(repo, "vanished")
    _delete(repo, "vanished", _ago(1), folder="done")

    assert _flagged(_measure(repo), "done_without_reference") == ["vanished"]


def test_every_unreferenced_brief_is_listed_in_the_text_and_in_days(tmp_path):
    repo = _repo(tmp_path)
    ids = [f"b{n}" for n in range(7)]
    for bid in ids:
        _ready_then_done(repo, bid)

    result = _measure(repo)

    assert _has(result, "7 moved to done with no reference to the work: " + ", ".join(ids))
    assert sorted(_day(result, 2).done_without_reference) == ids


def test_a_brief_closed_more_than_once_is_listed_once_in_its_day_and_in_the_text(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "x", _ago(5), folder="ready")
    _move(repo, "x", _ago(3), src="ready", dst="done")
    _move(repo, "x", _ago(3, 1), src="done", dst="ready")
    _move(repo, "x", _ago(3, 2), src="ready", dst="done")
    _move(repo, "x", _ago(3, 3), src="done", dst="ready")
    _move(repo, "x", _ago(2), src="ready", dst="done")

    result = _measure(repo)

    assert _day(result, 3).done_without_reference == ["x"]
    assert _has(result, "1 moved to done with no reference to the work: x")


def test_a_brief_filed_straight_into_done_is_a_record_not_a_close_and_is_not_flagged(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "recorded", _ago(2), folder="done")

    assert _flagged(_measure(repo), "done_without_reference") == []


def _deleted(repo, bid="gone", folder="ready"):
    _file(repo, bid, _ago(4), folder=folder)
    _delete(repo, bid, _ago(2), folder=folder)


@pytest.mark.parametrize("folder", ["inbox", "ready", "in-progress", "blocked", "parked"])
def test_a_delete_from_an_open_folder_with_no_record_is_flagged(tmp_path, folder):
    repo = _repo(tmp_path)
    _deleted(repo, folder=folder)

    result = _measure(repo)

    assert _day(result, 2).deleted_unexplained == ["gone"]
    assert _has(result, "1 deleted with no routing or closing record: gone")


def test_a_delete_from_done_is_not_flagged(tmp_path):
    repo = _repo(tmp_path)
    _deleted(repo, folder="done")

    assert _flagged(_measure(repo), "deleted_unexplained") == []


@pytest.mark.parametrize("log", ["routed.jsonl", "closed.jsonl"])
def test_a_delete_named_in_the_routing_or_closing_log_is_explained(tmp_path, log):
    repo = _repo(tmp_path)
    _deleted(repo)
    (repo / log).write_text('{"id": "other"}\nnot json\n{"id": "gone"}\n')

    assert _flagged(_measure(repo), "deleted_unexplained") == []


def test_a_delete_of_a_brief_that_exists_in_another_folder_now_is_explained(tmp_path):
    repo = _repo(tmp_path)
    _deleted(repo)
    _file(repo, "gone", _ago(1), folder="done")

    assert _flagged(_measure(repo), "deleted_unexplained") == []


def test_a_delete_of_a_brief_that_has_stood_in_another_folder_since_before_the_window_is_explained(
    tmp_path,
):
    repo = _repo(tmp_path)
    _file(repo, "gone", NOW - 30 * DAYS, folder="done")
    _file(repo, "gone", NOW - 30 * DAYS, folder="ready")
    _delete(repo, "gone", _ago(2), folder="ready")

    assert _flagged(_measure(repo), "deleted_unexplained") == []


def test_a_delete_followed_by_a_later_re_add_is_explained_but_a_second_delete_is_not(tmp_path):
    repo = _repo(tmp_path)
    _deleted(repo)
    _file(repo, "gone", _ago(1, -2), folder="inbox")
    _delete(repo, "gone", _ago(0, -6), folder="inbox")

    result = _measure(repo)

    assert _day(result, 2).deleted_unexplained == []
    assert _day(result, 0).deleted_unexplained == ["gone"]


def _delete_with(repo, bid, when, message, other, other_text="## Goal\n\nthe survivor\n"):
    """One commit that deletes ready/<bid> and modifies ready/<other>, as a duplicate merge does."""
    (repo / "ready" / f"{bid}.md").unlink()
    if other_text is not None:
        _write(repo, other, "ready", body=other_text)
    _commit(repo, when, message)


def _merge_setup(repo):
    _file(repo, "dup", _ago(4), folder="ready")
    _file(repo, "survivor", _ago(4), folder="ready")


def test_a_delete_is_explained_when_the_same_commit_edits_a_brief_that_names_it(tmp_path):
    repo = _repo(tmp_path)
    _merge_setup(repo)
    _delete_with(repo, "dup", _ago(2), "tidy", "survivor", "## Goal\n\nalso covers dup\n")

    assert _flagged(_measure(repo), "deleted_unexplained") == []


def test_a_delete_is_explained_when_the_same_commit_adds_a_brief_that_names_it(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "dup", _ago(4), folder="ready")
    (repo / "ready" / "dup.md").unlink()
    _write(repo, "merged", "ready", body="## Goal\n\nreplaces dup\n")
    _commit(repo, _ago(2), "tidy")

    assert _flagged(_measure(repo), "deleted_unexplained") == []


def test_a_delete_is_explained_when_the_message_says_merge_and_another_brief_changed(tmp_path):
    repo = _repo(tmp_path)
    _merge_setup(repo)
    _delete_with(repo, "dup", _ago(2), "queue: merge a duplicate", "survivor")

    assert _flagged(_measure(repo), "deleted_unexplained") == []


def test_a_delete_is_still_flagged_when_the_other_brief_edited_does_not_name_it(tmp_path):
    repo = _repo(tmp_path)
    _merge_setup(repo)
    _delete_with(repo, "dup", _ago(2), "tidy", "survivor", "## Goal\n\nunrelated edit\n")

    assert _flagged(_measure(repo), "deleted_unexplained") == ["dup"]


def test_a_delete_is_still_flagged_when_the_message_says_duplicate_but_no_brief_changed(tmp_path):
    repo = _repo(tmp_path)
    _merge_setup(repo)
    _delete_with(repo, "dup", _ago(2), "remove a duplicate", "survivor", other_text=None)

    assert _flagged(_measure(repo), "deleted_unexplained") == ["dup"]


@pytest.mark.parametrize("word", ["duplicate", "merge", "fold"])
def test_a_delete_is_explained_by_each_merge_word_in_the_message(tmp_path, word):
    repo = _repo(tmp_path)
    _merge_setup(repo)
    _delete_with(repo, "dup", _ago(2), f"tidy: {word}", "survivor", "## Goal\n\nunrelated edit\n")

    assert _flagged(_measure(repo), "deleted_unexplained") == []


def test_a_brief_whose_id_only_ends_with_the_deleted_id_does_not_explain_it(tmp_path):
    repo = _repo(tmp_path)
    _merge_setup(repo)
    _delete_with(repo, "dup", _ago(2), "tidy", "survivor", "## Goal\n\nsee pre-dup\n")

    assert _flagged(_measure(repo), "deleted_unexplained") == ["dup"]


@pytest.mark.parametrize(
    "other",
    ["ready/nested/survivor.md", "notes/survivor.md", "ready/survivor.txt"],
    ids=["nested deeper than a state folder", "not a state folder", "not markdown"],
)
def test_a_change_that_is_not_a_brief_does_not_explain_a_delete(tmp_path, other):
    repo = _repo(tmp_path)
    _merge_setup(repo)
    (repo / "ready" / "dup.md").unlink()
    (repo / other).parent.mkdir(parents=True, exist_ok=True)
    (repo / other).write_text("## Goal\n\nsee dup\n")
    _commit(repo, _ago(2), "remove a duplicate")

    assert _flagged(_measure(repo), "deleted_unexplained") == ["dup"]


def test_the_deleted_id_in_another_folder_does_not_count_as_another_brief_changed(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "dup", _ago(4), folder="ready")
    _file(repo, "dup", _ago(4), folder="done")
    (repo / "ready" / "dup.md").unlink()
    _write(repo, "dup", "done", body="## Goal\n\nchanged\n")
    _commit(repo, _ago(2), "remove a duplicate")
    _delete(repo, "dup", _ago(1), folder="done")

    assert _day(_measure(repo), 2).deleted_unexplained == ["dup"]


def test_a_brief_whose_id_only_contains_the_deleted_id_does_not_explain_it(tmp_path):
    repo = _repo(tmp_path)
    _merge_setup(repo)
    _delete_with(repo, "dup", _ago(2), "tidy", "survivor", "## Goal\n\nsee dup-two\n")

    assert _flagged(_measure(repo), "deleted_unexplained") == ["dup"]


# --- the oldest brief --------------------------------------------------------------------------


def test_an_oldest_brief_past_the_limit_is_a_problem(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "stuck", NOW - (drain.MAX_OLDEST_DAYS + 1) * DAYS)

    result = _measure(repo)

    limit = drain.MAX_OLDEST_DAYS
    assert f"oldest inbox brief is {limit + 1}.0 days old (limit {limit})" in result.problems


def test_an_oldest_brief_at_the_limit_is_not_a_problem(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "edge", NOW - drain.MAX_OLDEST_DAYS * DAYS)

    assert not _has(_measure(repo), "oldest inbox brief")


QUESTION = "q-0123456789ab"


def _ask(repo, question=QUESTION):
    (repo / "blocked" / f"{question}.md").write_text(brief_text(question, status="blocked"))


def test_a_brief_waiting_on_an_open_question_is_counted_but_not_aged(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "asked", NOW - 30 * DAYS, front=f"blockers: [{QUESTION}]\n")
    _file(repo, "stuck", NOW - 5 * DAYS)
    _ask(repo)

    result = _measure(repo)

    assert (result.inbox, result.awaiting_answer, result.oldest_days) == (2, 1, 5.0)
    assert not _has(result, "oldest inbox brief")


def test_a_brief_whose_question_was_answered_ages_again(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "asked", NOW - 30 * DAYS, front=f"blockers: [{QUESTION}]\n")
    (repo / "done" / f"{QUESTION}.md").write_text(brief_text(QUESTION, status="done"))

    result = _measure(repo)

    assert (result.awaiting_answer, result.oldest_days) == (0, 30.0)
    assert _has(result, "oldest inbox brief is 30.0 days old")


def test_a_brief_with_a_blocker_that_is_not_a_question_still_ages(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "held", NOW - 20 * DAYS, front="blockers: [external:vendor, not-a-question]\n")
    _ask(repo, "not-a-question")

    result = _measure(repo)

    assert (result.awaiting_answer, result.oldest_days) == (0, 20.0)


# --- what triage did ---------------------------------------------------------------------------


def _run_row(at, **counts):
    return json.dumps({"at": at.isoformat(), "host": "h", **counts})


def test_triage_runs_are_summed_over_the_complete_days_of_the_window(tmp_path):
    repo = _repo(tmp_path)
    (repo / "maintain").mkdir()
    rows = [
        _run_row(_ago(2), promoted_as_filed=3, promoted_enriched=2, questions_asked=1),
        _run_row(
            _ago(5), promoted_as_filed=1, promoted_searched=4, search_unsettled=2, moved_waiting=3
        ),
        _run_row(_ago(0, -1), promoted_as_filed=100),  # today has not ended
        _run_row(_ago(9), promoted_as_filed=100),  # before the window
        "not json",
        json.dumps({"host": "h", "promoted_as_filed": 100}),  # no time
    ]
    (repo / "maintain" / "triage-runs.jsonl").write_text("\n".join(rows) + "\n")

    runs = _measure(repo).triage_runs

    assert (runs.runs, runs.promoted_as_filed, runs.promoted_enriched) == (2, 4, 2)
    assert (runs.promoted_searched, runs.questions_asked, runs.search_unsettled) == (4, 1, 2)
    assert runs.moved_waiting == 3


def _recorded_totals(tmp_path, **counts):
    repo = _repo(tmp_path)
    (repo / "maintain").mkdir()
    (repo / "maintain" / "triage-runs.jsonl").write_text(_run_row(_ago(2), **counts) + "\n")
    return _measure(repo).triage_runs


def test_searched_promotions_are_counted(tmp_path):
    assert _recorded_totals(tmp_path, promoted_searched=3).promoted_searched == 3


def test_questions_asked_are_counted(tmp_path):
    assert _recorded_totals(tmp_path, questions_asked=2).questions_asked == 2


def test_unsettled_searches_are_counted(tmp_path):
    assert _recorded_totals(tmp_path, search_unsettled=5).search_unsettled == 5


def test_needs_info_to_ready_is_the_enriched_and_searched_not_those_filed_complete(tmp_path):
    runs = _recorded_totals(tmp_path, promoted_as_filed=7, promoted_enriched=2, promoted_searched=3)

    assert runs.needs_info_to_ready == 5


def test_the_json_carries_needs_info_to_ready_beside_the_recorded_counts(tmp_path):
    repo = _repo(tmp_path)
    (repo / "maintain").mkdir()
    row = _run_row(_ago(2), promoted_enriched=1, promoted_searched=4)
    (repo / "maintain" / "triage-runs.jsonl").write_text(row + "\n")

    assert _measure(repo).as_json()["triage_runs"]["needs_info_to_ready"] == 5


def test_no_triage_runs_file_means_no_runs_not_an_error(tmp_path):
    assert _measure(_repo(tmp_path)).triage_runs.runs == 0


# --- the command -------------------------------------------------------------------------------


def _run(root, capsys, *flags):
    with pytest.raises(SystemExit) as stop:
        drain.main(["--root", str(root), *flags])
    return stop.value.code, capsys.readouterr()


def test_the_command_exits_0_when_nothing_is_wrong_and_prints_every_measure_as_json(
    tmp_path, capsys
):
    repo = _repo(tmp_path)

    code, out = _run(repo, capsys, "--json")

    assert code == 0
    data = json.loads(out.out)
    assert data == {
        "inbox": 0,
        "oldest_days": 0.0,
        "awaiting_answer": 0,
        "arrived_24h": 0,
        "left_24h": 0,
        "problem": None,
        "problems": [],
        "window_days": 7,
        "days": data["days"],
        "inbox_zero_days": 7,
        "ready_in_window": 0,
        "ready_done_window": 0,
        "ready_closed_other_window": 0,
        "questions_expired_unanswered": 0,
        "triage_runs": {
            "runs": 0,
            "promoted_as_filed": 0,
            "promoted_enriched": 0,
            "promoted_searched": 0,
            "moved_waiting": 0,
            "questions_asked": 0,
            "search_unsettled": 0,
            "needs_info_to_ready": 0,
        },
    }
    assert len(data["days"]) == 8 and data["days"][-1]["partial"] is True
    assert set(data["days"][0]) == {
        "date",
        "inbox_end",
        "ready_end",
        "inbox_in",
        "inbox_out",
        "ready_in",
        "done_in",
        "done_basis",
        "ready_done",
        "ready_closed_other",
        "done_without_reference",
        "questions_expired_unanswered",
        "deleted_unexplained",
        "partial",
    }


def test_the_command_exits_1_with_the_problems_joined_when_the_queue_is_not_flowing(
    tmp_path, capsys
):
    repo = _repo(tmp_path)
    _file(repo, "stuck", dt.datetime.now(dt.timezone.utc) - 20 * DAYS)

    code, out = _run(repo, capsys, "--json")

    data = json.loads(out.out)
    assert code == 1
    assert data["problem"] == "; ".join(data["problems"])
    assert "oldest inbox brief is 20.0 days old" in data["problem"]


def test_the_command_prints_a_summary_line_without_json(tmp_path, capsys):
    code, out = _run(_repo(tmp_path), capsys)

    assert code == 0
    assert "inbox empty 7/7 days" in out.out and out.out.rstrip().endswith("ok")
    assert "inbox 0 (0 awaiting an answer)" in out.out
    assert "0 questions expired unanswered" in out.out


def test_a_directory_git_cannot_read_exits_2_with_a_message_never_green(tmp_path, capsys):
    (tmp_path / "inbox").mkdir()

    code, out = _run(tmp_path, capsys, "--json")

    assert code == 2
    assert out.out == ""
    assert out.err.startswith("drain: git log failed")


def test_an_uncommitted_brief_that_cannot_be_decoded_stops_the_measure_never_green(tmp_path):
    repo = _repo(tmp_path)
    (repo / "inbox" / "garbled.md").write_bytes(b"\xff\xfe not utf-8")

    with pytest.raises(drain.DrainError, match="cannot read .*garbled.md"):
        _measure(repo)


def test_a_routing_log_that_cannot_be_read_stops_the_evidence_never_green(tmp_path):
    (tmp_path / "routed.jsonl").mkdir()

    with pytest.raises(drain_evidence.DrainError, match="cannot read .*routed.jsonl"):
        drain_evidence.recorded_ids(tmp_path)


def test_a_done_brief_that_cannot_be_decoded_stops_the_evidence_never_green(tmp_path):
    repo = _repo(tmp_path)
    (repo / "done" / "garbled.md").write_bytes(b"\xff\xfe not utf-8")

    with pytest.raises(drain_evidence.DrainError, match="cannot read .*garbled.md"):
        drain_evidence.Briefs(repo).basis("garbled")
