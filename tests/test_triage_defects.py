import datetime
import pathlib

import pytest
import triage
import triage_defects
from git_sync import SyncResult
from prioritise import DEFECT_TAG
from triage_alerts import AlertReason
from triage_brief import InboxBrief
from triage_close import CloseRules
from triage_defects import aged_defects
from triage_promote import Gate

from tests.queue_helpers import inbox_text, make_inbox

TODAY = datetime.date(2026, 12, 3)
RULES = CloseRules(defect_days=2)
FILED = "created: 2026-11-27\n"
GATE = Gate({"o/r#1"}.__contains__)
READY = dict(goal="Fix it.", criteria=("It is fixed.",), context="Per o/r#1.")
TAGGED = f"[{DEFECT_TAG}]"


def _brief(bid="d", tags=TAGGED, extra=FILED, importance="3"):
    return InboxBrief(
        pathlib.Path(f"{bid}.md"), inbox_text(bid, tags=tags, extra=extra, importance=importance)
    )


def test_a_tooling_defect_older_than_the_threshold_is_aged():
    [defect] = aged_defects([_brief()], RULES, TODAY)
    assert defect.days == 6 and defect.needs_raise
    alert = defect.alert(GATE)
    assert alert.reason is AlertReason.TOOLING_DEFECT
    assert alert.detail.startswith("in the inbox 6 days; not ready: missing ")


@pytest.mark.parametrize(
    "brief",
    [
        _brief(tags="[feature]"),
        _brief(extra="created: 2026-12-01\n"),
        _brief(extra="created: 2026-12-02\n"),
        _brief(extra=""),
        _brief(extra=FILED + "assignee: someone\n"),
    ],
    ids=["untagged", "exactly-at-threshold", "recent", "undated", "claimed"],
)
def test_other_briefs_are_not_aged(brief):
    assert aged_defects([brief], RULES, TODAY) == []


def test_a_later_edit_does_not_restart_the_clock():
    brief = _brief(extra=FILED + "updated: 2026-12-03\n")
    assert [d.days for d in aged_defects([brief], RULES, TODAY)] == [6]


def test_the_threshold_is_the_configured_one():
    assert aged_defects([_brief()], CloseRules(defect_days=6), TODAY) == []


def test_a_defect_already_at_importance_one_is_flagged_but_not_rewritten():
    [defect] = aged_defects([_brief(importance="1")], RULES, TODAY)
    assert not defect.needs_raise


def _opts(root, apply):
    return triage.Options(
        root,
        apply,
        GATE,
        None,
        batch_size=5,
        jobs=1,
        limit=None,
        today=TODAY.isoformat(),
        notify=lambda text: True,
    )


@pytest.fixture
def commits(monkeypatch):
    calls = []
    monkeypatch.setattr(
        triage,
        "sync_commit",
        lambda msg, root, ids, paths=(): calls.append((msg, sorted(ids), list(paths)))
        or SyncResult.COMMITTED,
    )
    return calls


def _queue(tmp_path, **kw):
    text = inbox_text("d", tags=TAGGED, extra=FILED, blocked_by="[]", **kw)
    return make_inbox(tmp_path, {"d": text})


def test_a_ready_aged_defect_is_raised_and_promoted_through_the_gate(tmp_path, commits):
    root = _queue(tmp_path, **READY)
    report = triage.run(_opts(root, apply=True))
    promoted = root / "ready" / "d.md"
    assert report.escalated == ["d"] and not (root / "inbox" / "d.md").exists()
    assert "importance: 1" in promoted.read_text()
    assert report.alerts == []


def test_an_aged_defect_failing_readiness_stays_in_the_inbox_and_the_alert_says_why(
    tmp_path, commits
):
    root = _queue(tmp_path)
    report = triage.run(_opts(root, apply=True))
    assert (root / "inbox" / "d.md").exists() and not (root / "ready" / "d.md").exists()
    assert "importance: 1" in (root / "inbox" / "d.md").read_text()
    assert [a.reason for a in report.alerts] == [AlertReason.TOOLING_DEFECT]
    assert "not ready: missing" in report.alerts[0].detail and report.alerts_delivered
    assert commits[0][1] == ["d"] and commits[0][0].endswith("alert 1")


def test_a_dry_run_reports_the_defect_but_writes_nothing(tmp_path, commits):
    root = _queue(tmp_path)
    before = (root / "inbox" / "d.md").read_text()
    report = triage.run(_opts(root, apply=False))
    assert report.escalated == [] and len(report.alerts) == 1
    assert (root / "inbox" / "d.md").read_text() == before and commits == []


def test_a_brief_changed_since_it_was_read_is_not_overwritten(tmp_path):
    root = _queue(tmp_path)
    [defect] = aged_defects([InboxBrief(root / "inbox" / "d.md", _brief().text)], RULES, TODAY)
    assert not triage_defects.raise_importance(defect, root)
