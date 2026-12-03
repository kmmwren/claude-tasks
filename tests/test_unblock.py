"""unblock.py — blocked briefs return to ready/ when every blocker is done."""

import json

import pytest
import unblock
from deps import fm
from triage_sources import PrState

from tests.queue_helpers import make_queue

TODAY = "2026-06-02"


def _read(root, folder, bid):
    return (root / folder / f"{bid}.md").read_text()


def test_brief_auto_unblocks_when_its_blocker_is_done(tmp_path):
    root = make_queue(
        tmp_path,
        {
            "dep": {"status": "done"},
            "waiter": {"status": "blocked", "blocked_by": "[dep]"},
        },
    )
    assert unblock.release_unblocked(root, today=TODAY) == ["waiter"]
    text = _read(root, "ready", "waiter")
    assert fm(text)["status"] == "ready"
    assert fm(text)["blocked_by"] == "[]"
    assert "unblocked: dep done" in text
    assert not (root / "blocked" / "waiter.md").exists()


def test_brief_stays_blocked_while_any_blocker_is_open(tmp_path):
    root = make_queue(
        tmp_path,
        {
            "a": {"status": "done"},
            "b": {"status": "in-progress"},
            "waiter": {"status": "blocked", "blocked_by": "[a, b]"},
        },
    )
    assert unblock.release_unblocked(root, today=TODAY) == []
    assert (root / "blocked" / "waiter.md").exists()


def test_external_blocker_never_auto_resolves(tmp_path):
    root = make_queue(
        tmp_path,
        {
            "a": {"status": "done"},
            "waiter": {"status": "blocked", "blocked_by": "[a, external:vendor reply]"},
        },
    )
    assert unblock.release_unblocked(root, today=TODAY) == []


def test_blocked_brief_with_no_reason_is_left_alone(tmp_path):
    root = make_queue(tmp_path, {"orphan": {"status": "blocked"}})
    assert unblock.release_unblocked(root, today=TODAY) == []


def test_unmet_depends_tag_keeps_a_brief_blocked_even_if_blocked_by_is_done(tmp_path):
    root = make_queue(
        tmp_path,
        {
            "a": {"status": "done"},
            "c": {"status": "ready"},
            "waiter": {"status": "blocked", "blocked_by": "[a]", "tags": "[depends:c]"},
        },
    )
    assert unblock.release_unblocked(root, today=TODAY) == []


def test_release_order_is_priority_order(tmp_path):
    root = make_queue(
        tmp_path,
        {
            "dep": {"status": "done"},
            "low": {"status": "blocked", "blocked_by": "[dep]", "importance": "4"},
            "high": {"status": "blocked", "blocked_by": "[dep]", "importance": "1"},
            "mid": {"status": "blocked", "blocked_by": "[dep]", "importance": "3"},
        },
    )
    assert unblock.release_unblocked(root, today=TODAY) == ["high", "mid", "low"]


def test_dry_run_reports_without_moving(tmp_path):
    root = make_queue(
        tmp_path, {"dep": {"status": "done"}, "w": {"status": "blocked", "blocked_by": "[dep]"}}
    )
    assert unblock.release_unblocked(root, today=TODAY, dry_run=True) == ["w"]
    assert (root / "blocked" / "w.md").exists()


def test_a_brief_moved_by_another_actor_is_skipped(tmp_path, monkeypatch):
    root = make_queue(
        tmp_path, {"dep": {"status": "done"}, "w": {"status": "blocked", "blocked_by": "[dep]"}}
    )

    def lost_race(*a, **k):
        raise ValueError("claimed by another actor")

    monkeypatch.setattr(unblock, "move_brief", lost_race)
    assert unblock.release_unblocked(root, today=TODAY) == []


def test_resolve_external_clears_only_that_blocker(tmp_path):
    root = make_queue(
        tmp_path, {"w": {"status": "blocked", "blocked_by": "[external:login, external:budget]"}}
    )
    assert unblock.resolve_external(root, "w", "login", today=TODAY) is False
    text = _read(root, "blocked", "w")
    assert fm(text)["blocked_by"] == "[external:budget]"
    assert "cleared external:login" in text


def test_resolve_external_accepts_the_prefixed_form(tmp_path):
    root = make_queue(tmp_path, {"w": {"status": "blocked", "blocked_by": "[external:login]"}})
    assert unblock.resolve_external(root, "w", "external:login", today=TODAY) is True
    text = _read(root, "ready", "w")
    assert fm(text)["blocked_by"] == "[]"
    assert "unblocked: external:login cleared" in text


def test_resolve_last_external_keeps_brief_blocked_if_a_depends_tag_is_open(tmp_path):
    root = make_queue(
        tmp_path,
        {
            "open": {},
            "w": {"status": "blocked", "blocked_by": "[external:login]", "tags": "[depends:open]"},
        },
    )
    assert unblock.resolve_external(root, "w", "login", today=TODAY) is False
    assert (root / "blocked" / "w.md").exists()


def test_clearing_last_external_then_finishing_the_depends_tag_releases_the_brief(tmp_path):
    root = make_queue(
        tmp_path,
        {
            "open": {},
            "w": {"status": "blocked", "blocked_by": "[external:login]", "tags": "[depends:open]"},
        },
    )
    assert unblock.resolve_external(root, "w", "login", today=TODAY) is False
    assert unblock.release_unblocked(root, today=TODAY) == []
    (root / "ready" / "open.md").rename(root / "done" / "open.md")
    assert unblock.release_unblocked(root, today=TODAY) == ["w"]
    assert (root / "ready" / "w.md").exists()


def test_dry_run_resolve_changes_nothing_and_reports_the_outcome(tmp_path):
    root = make_queue(tmp_path, {"w": {"status": "blocked", "blocked_by": "[external:login]"}})
    before = _read(root, "blocked", "w")
    assert unblock.resolve_external(root, "w", "login", today=TODAY, dry_run=True) is True
    assert _read(root, "blocked", "w") == before


def test_cli_dry_run_resolve_is_read_only(tmp_path, capsys):
    root = make_queue(tmp_path, {"w": {"status": "blocked", "blocked_by": "[external:login]"}})
    before = _read(root, "blocked", "w")
    unblock.main(["--root", str(root), "--dry-run", "resolve", "w", "login"])
    assert "would release: w" in capsys.readouterr().out
    assert _read(root, "blocked", "w") == before


def test_release_rechecks_state_under_the_lock(tmp_path, monkeypatch):
    root = make_queue(
        tmp_path, {"dep": {"status": "done"}, "w": {"status": "blocked", "blocked_by": "[dep]"}}
    )
    real = unblock.releasable

    def stale_then_change(r, today=None, roots=(), check=None):
        found = real(r, today, roots, check)
        text = _read(r, "blocked", "w").replace("[dep]", "[dep, external:new wait]")
        (r / "blocked" / "w.md").write_text(text)
        return found

    monkeypatch.setattr(unblock, "releasable", stale_then_change)
    assert unblock.release_unblocked(root, today=TODAY) == []
    assert (root / "blocked" / "w.md").exists()


def test_resolve_external_rejects_unknown_blocker_and_unknown_brief(tmp_path):
    root = make_queue(tmp_path, {"w": {"status": "blocked", "blocked_by": "[external:login]"}})
    with pytest.raises(ValueError, match="no blocker"):
        unblock.resolve_external(root, "w", "nope")
    with pytest.raises(ValueError, match="no brief"):
        unblock.resolve_external(root, "ghost", "login")


def test_resolve_external_reports_a_lock_timeout(tmp_path, monkeypatch):
    import contextlib

    root = make_queue(tmp_path, {"w": {"status": "blocked", "blocked_by": "[external:login]"}})

    @contextlib.contextmanager
    def never(_root):
        yield False

    monkeypatch.setattr(unblock, "repo_lock", never)
    with pytest.raises(RuntimeError, match="lock"):
        unblock.resolve_external(root, "w", "login")


def test_cli_releases_and_commits(tmp_path, monkeypatch, capsys):
    root = make_queue(
        tmp_path, {"dep": {"status": "done"}, "w": {"status": "blocked", "blocked_by": "[dep]"}}
    )
    commits = []
    monkeypatch.setattr(unblock, "sync_commit", lambda msg, r, ids=(): commits.append(msg))
    unblock.main(["--root", str(root)])
    assert "released: w" in capsys.readouterr().out
    assert commits == ["unblock: released w"]


def test_cli_with_nothing_to_do_does_not_commit(tmp_path, monkeypatch, capsys):
    root = make_queue(tmp_path, {"a": {}})
    monkeypatch.setattr(unblock, "sync_commit", lambda *a: pytest.fail("committed"))
    unblock.main(["--root", str(root)])
    assert "nothing to release" in capsys.readouterr().out


def test_cli_dry_run_json_and_no_sync(tmp_path, monkeypatch, capsys):
    root = make_queue(
        tmp_path, {"dep": {"status": "done"}, "w": {"status": "blocked", "blocked_by": "[dep]"}}
    )
    monkeypatch.setattr(unblock, "sync_commit", lambda *a: pytest.fail("committed"))
    unblock.main(["--root", str(root), "--dry-run", "--json"])
    assert json.loads(capsys.readouterr().out) == {"released": ["w"], "dry_run": True}
    unblock.main(["--root", str(root), "--no-sync"])
    assert "released: w" in capsys.readouterr().out


def test_cli_dry_run_text(tmp_path, capsys):
    root = make_queue(
        tmp_path, {"dep": {"status": "done"}, "w": {"status": "blocked", "blocked_by": "[dep]"}}
    )
    unblock.main(["--root", str(root), "--dry-run"])
    assert "would release: w" in capsys.readouterr().out


def test_cli_resolve_then_release_commits_both(tmp_path, monkeypatch, capsys):
    root = make_queue(tmp_path, {"w": {"status": "blocked", "blocked_by": "[external:login]"}})
    commits = []
    monkeypatch.setattr(unblock, "sync_commit", lambda msg, r, ids=(): commits.append(msg))
    unblock.main(["--root", str(root), "resolve", "w", "login"])
    assert commits == ["unblock: cleared an external blocker on w; released w"]
    assert (root / "ready" / "w.md").exists()


def test_cli_resolve_with_remaining_blocker_commits_the_clear_only(tmp_path, monkeypatch):
    root = make_queue(
        tmp_path, {"w": {"status": "blocked", "blocked_by": "[external:a, external:b]"}}
    )
    commits = []
    monkeypatch.setattr(unblock, "sync_commit", lambda msg, r, ids=(): commits.append(msg))
    unblock.main(["--root", str(root), "resolve", "w", "a"])
    assert commits == ["unblock: cleared an external blocker on w"]


def test_cli_resolve_error_exits_nonzero(tmp_path, capsys):
    root = make_queue(tmp_path, {"a": {}})
    with pytest.raises(SystemExit) as e:
        unblock.main(["--root", str(root), "resolve", "ghost", "x"])
    assert e.value.code == 1
    assert "no brief" in capsys.readouterr().err


def test_a_date_dependency_releases_the_brief_on_its_day(tmp_path):
    root = make_queue(
        tmp_path, {"waiter": {"status": "blocked", "blocked_by": "[date:2026-06-05]"}}
    )
    assert unblock.release_unblocked(root, today="2026-06-04") == []
    assert unblock.release_unblocked(root, today="2026-06-05") == ["waiter"]
    assert "unblocked: date:2026-06-05" in _read(root, "ready", "waiter")


def test_a_date_and_an_id_both_have_to_be_met(tmp_path):
    root = make_queue(
        tmp_path,
        {
            "dep": {"status": "ready"},
            "waiter": {"status": "blocked", "blocked_by": "[dep, date:2026-06-01]"},
        },
    )
    assert unblock.release_unblocked(root, today="2026-06-05") == []


def _states(**by_pr):
    """A PR-state check answering from `by_pr` (keys like `o_r_7`), and counting each lookup."""
    seen = []

    def check(repo, number):
        seen.append((repo, number))
        return by_pr.get(f"{repo.replace('/', '_')}_{number}")

    check.seen = seen
    return check


def test_a_brief_waiting_on_a_merged_pr_is_released_and_an_open_or_closed_one_is_not(tmp_path):
    root = make_queue(
        tmp_path,
        {
            "merged": {"status": "blocked", "blocked_by": "[pr:o/r#7]"},
            "open": {"status": "blocked", "blocked_by": "[pr:o/r#8]"},
            "closed": {"status": "blocked", "blocked_by": "[pr:o/r#9]"},
            "unreadable": {"status": "blocked", "blocked_by": "[pr:o/r#10]"},
        },
    )
    check = _states(o_r_7=PrState.MERGED, o_r_8=PrState.OPEN, o_r_9=PrState.CLOSED)
    assert unblock.release_unblocked(root, today=TODAY, check=check) == ["merged"]
    assert "unblocked: pr:o/r#7 done" in _read(root, "ready", "merged")
    for stays in ("open", "closed", "unreadable"):
        assert (root / "blocked" / f"{stays}.md").exists()


def test_a_merged_pr_alone_does_not_free_a_brief_with_another_wait_open(tmp_path):
    root = make_queue(
        tmp_path,
        {"w": {"status": "blocked", "blocked_by": "[pr:o/r#7, external:login]"}},
    )
    assert unblock.release_unblocked(root, today=TODAY, check=_states(o_r_7=PrState.MERGED)) == []


def test_each_pr_is_read_once_however_many_briefs_wait_on_it(tmp_path):
    root = make_queue(
        tmp_path,
        {b: {"status": "blocked", "blocked_by": "[pr:o/r#7]"} for b in ("a", "b", "c")},
    )
    check = _states(o_r_7=PrState.MERGED)
    assert unblock.release_unblocked(root, today=TODAY, check=check) == ["a", "b", "c"]
    assert check.seen == [("o/r", 7)]


def test_a_pr_is_not_read_when_no_blocked_brief_waits_on_one(tmp_path):
    root = make_queue(tmp_path, {"w": {"status": "blocked", "blocked_by": "[date:2099-01-01]"}})
    check = _states()
    assert unblock.release_unblocked(root, today=TODAY, check=check) == []
    assert check.seen == []
