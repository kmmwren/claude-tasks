"""triage_runs: each applied triage run leaves one line that drain.py can sum, and a dry run leaves none."""

import datetime as dt
import json

import triage
import triage_runs
from git_sync import SyncResult

from tests.queue_helpers import make_inbox
from tests.test_triage import QUEUE, _opts


def _lines(root):
    return [json.loads(line) for line in (root / triage_runs.RUNS_FILE).read_text().splitlines()]


def test_an_applied_run_appends_one_line_with_the_counts_and_a_second_run_appends_another(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(triage, "sync_commit", lambda *a, **k: SyncResult.COMMITTED)
    root = make_inbox(tmp_path, QUEUE)

    first = triage.run(_opts(root, apply=True))
    triage.run(_opts(root, apply=True))

    rows = _lines(root)
    assert len(rows) == 2
    assert set(rows[0]) == {"at", "host", *triage_runs.COUNTS}
    assert rows[0]["promoted_as_filed"] == first.promoted_as_filed > 0
    assert rows[0]["promoted_enriched"] == first.promoted_enriched > 0


def test_a_dry_run_records_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(triage, "sync_commit", lambda *a, **k: SyncResult.COMMITTED)
    root = make_inbox(tmp_path, QUEUE)

    triage.run(_opts(root, apply=False))

    assert not (root / triage_runs.RUNS_FILE).exists()


def test_a_queue_that_cannot_take_the_line_loses_the_line_not_the_run(tmp_path, capsys):
    (tmp_path / "maintain").write_text("a file where the folder should be")

    triage_runs.record_run(tmp_path, triage.Report())

    assert "cannot record this run" in capsys.readouterr().err


def test_a_runs_file_that_cannot_be_read_counts_no_runs_and_warns(tmp_path, capsys):
    (tmp_path / triage_runs.RUNS_FILE).mkdir(parents=True)

    totals = triage_runs.totals(tmp_path, {dt.date(2026, 12, 3)})

    assert totals == triage_runs.RunTotals()
    assert "no runs counted" in capsys.readouterr().err


def test_the_search_counts_of_a_report_reach_the_line(tmp_path):
    report = triage.Report(promoted_searched=3, questions_asked=2, search_unsettled=5)

    triage_runs.record_run(tmp_path, report)

    [row] = _lines(tmp_path)
    assert (row["promoted_searched"], row["questions_asked"], row["search_unsettled"]) == (3, 2, 5)
