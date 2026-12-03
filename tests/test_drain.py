"""drain.py: the inbox drain is counted from git history on known commit dates, and a bad reading is never green."""

import datetime as dt
import json
import os
import subprocess

import drain
import pytest

from tests.queue_helpers import brief_text
from tests.test_git_sync import git

NOW = dt.datetime(2026, 12, 3, 12, 0, tzinfo=dt.timezone.utc)
HOURS = dt.timedelta(hours=1)
DAYS = dt.timedelta(days=1)


def _repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.email", "drain@example.test")
    git(tmp_path, "config", "user.name", "drain")
    git(tmp_path, "config", "commit.gpgsign", "false")
    for folder in ("inbox", "ready"):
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


def _file(repo, bid, when, folder="inbox", created=""):
    text = brief_text(bid).replace("milestone: \n", f"milestone: \ncreated: {created}\n")
    (repo / folder / f"{bid}.md").write_text(text)
    _commit(repo, when, f"file {bid}")


def _move(repo, bid, when):
    git(repo, "mv", f"inbox/{bid}.md", f"ready/{bid}.md")
    _commit(repo, when, f"move {bid}")


def test_arrivals_and_departures_in_the_last_24_hours_are_counted_and_older_ones_are_not(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "ancient", NOW - 5 * DAYS)
    _file(repo, "left-long-ago", NOW - 4 * DAYS)
    _move(repo, "left-long-ago", NOW - 3 * DAYS)
    _file(repo, "new-1", NOW - 2 * HOURS)
    _file(repo, "new-2", NOW - 1 * HOURS)
    _file(repo, "gone", NOW - 20 * HOURS)
    _move(repo, "gone", NOW - 10 * HOURS)

    result = drain.measure(repo, NOW)

    assert (result.inbox, result.arrived_24h, result.left_24h) == (3, 3, 1)


def test_a_brief_that_arrives_and_leaves_in_the_window_counts_in_both(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "quick", NOW - 3 * HOURS)
    _move(repo, "quick", NOW - 2 * HOURS)

    result = drain.measure(repo, NOW)

    assert (result.inbox, result.arrived_24h, result.left_24h) == (0, 1, 1)
    assert result.green


def test_the_oldest_brief_is_aged_from_its_first_commit_into_inbox_not_its_created_field(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "old", NOW - 10 * DAYS, created="2026-12-02")
    _file(repo, "young", NOW - 2 * DAYS, created="2026-10-01")

    assert drain.measure(repo, NOW).oldest_days == 10.0


def test_an_uncommitted_brief_is_aged_from_its_created_field(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "tracked", NOW - 1 * DAYS)
    (repo / "inbox" / "fresh.md").write_text(
        brief_text("fresh").replace("milestone: \n", "created: 2026-11-23\n")
    )

    assert drain.measure(repo, NOW).oldest_days == 10.0 + 0.5


def test_an_uncommitted_brief_with_no_created_field_is_warned_about_not_aged(tmp_path, capsys):
    repo = _repo(tmp_path)
    (repo / "inbox" / "bare.md").write_text(brief_text("bare"))

    assert drain.measure(repo, NOW).oldest_days == 0.0
    assert "bare.md has no commit into inbox/" in capsys.readouterr().err


def test_more_arriving_than_leaving_is_a_problem(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "a", NOW - 2 * HOURS)
    _file(repo, "b", NOW - 1 * HOURS)
    _move(repo, "a", NOW - HOURS / 2)

    result = drain.measure(repo, NOW)

    assert result.problem == "1 left inbox in 24h but 2 arrived"


def test_an_oldest_brief_past_the_limit_is_a_problem_even_when_the_flow_balances(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "stuck", NOW - (drain.MAX_OLDEST_DAYS + 1) * DAYS)

    result = drain.measure(repo, NOW)

    assert (
        result.problem
        == f"oldest inbox brief is {drain.MAX_OLDEST_DAYS + 1}.0 days old (limit {drain.MAX_OLDEST_DAYS})"
    )


def test_an_oldest_brief_at_the_limit_is_not_a_problem(tmp_path):
    repo = _repo(tmp_path)
    _file(repo, "edge", NOW - drain.MAX_OLDEST_DAYS * DAYS)

    assert drain.measure(repo, NOW).problem is None


def _run(root, capsys, *flags):
    with pytest.raises(SystemExit) as stop:
        drain.main(["--root", str(root), *flags])
    return stop.value.code, capsys.readouterr()


def test_the_command_exits_0_when_draining_and_prints_the_numbers_as_json(tmp_path, capsys):
    repo = _repo(tmp_path)
    _file(repo, "calm", dt.datetime.now(dt.timezone.utc) - 3 * DAYS)

    code, out = _run(repo, capsys, "--json")

    assert code == 0
    assert json.loads(out.out) == {
        "inbox": 1,
        "oldest_days": pytest.approx(3.0, abs=0.1),
        "arrived_24h": 0,
        "left_24h": 0,
        "problem": None,
    }


def test_the_command_exits_1_with_the_problem_when_the_inbox_is_not_draining(tmp_path, capsys):
    repo = _repo(tmp_path)
    _file(repo, "stuck", dt.datetime.now(dt.timezone.utc) - 20 * DAYS)

    code, out = _run(repo, capsys)

    assert code == 1
    assert "oldest inbox brief is 20.0 days old" in out.out


def test_a_directory_git_cannot_read_exits_2_with_a_message_never_green(tmp_path, capsys):
    (tmp_path / "inbox").mkdir()

    code, out = _run(tmp_path, capsys, "--json")

    assert code == 2
    assert out.out == ""
    assert out.err.startswith("drain: git log failed")
