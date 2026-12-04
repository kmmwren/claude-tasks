"""The daily report: sections built from a fixture queue, the once-a-day hook, the config switch and the CLI."""

import datetime as dt
import json
import pathlib
import time

import daily_report as dr
import pytest
from git_sync import SyncResult
from maintain_state import LastRun
from picks import state_dir
from wake import RunKey

from tests.maintain_helpers import NOW, add_brief, maintainer, queue_repo

DAY = dt.date(2026, 12, 3)
NOON = "2026-12-03T12:00:00+00:00"
OTHER_DAY = "2026-12-02T12:00:00+00:00"
MIDNIGHT_AFTER = dt.datetime(2026, 12, 4, 0, 5, tzinfo=dt.timezone.utc)
COST_JSON = {
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "total_cost_usd": 0.5,
    "num_turns": 7,
    "duration_ms": 90000,
}


@pytest.fixture(autouse=True)
def _utc(monkeypatch):
    """Local midnight is what the report keys on; pin the zone so the fixtures mean the same everywhere."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def brief(ident: str, title: str, created: str, log: str = "") -> str:
    return f"---\nid: {ident}\ntitle: {title}\ncreated: {created}\n---\n\n## Log\n\n{log}\n"


def jsonl(path: pathlib.Path, rows: list[object]) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows) + "not json\n[1]\n")


def move(ident: str, ts: str, reason: str = "evidence", evidence: str = "o/r#1 MERGED", to="done"):
    return {
        "id": ident,
        "from": "ready",
        "to": to,
        "reason": reason,
        "evidence": evidence,
        "ts": ts,
    }


def start_run(root: pathlib.Path, ident: str, at: str, log: str | None) -> RunKey:
    key = RunKey(ident, "scheduled", 0)
    path = root / "maintain" / "runs" / f"{key.slug}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"key": str(key), "holder": "h", "at": at}))
    if log is not None:
        logs = state_dir(root) / dr.RUN_LOG_DIR
        logs.mkdir(parents=True, exist_ok=True)
        (logs / f"{key.slug}.log").write_text(log)
    return key


@pytest.fixture
def root(tmp_path) -> pathlib.Path:
    q = tmp_path / "q"
    for folder in ("inbox", "ready", "done"):
        (q / folder).mkdir(parents=True)
    (q / "tasks.toml").write_text("")
    (q / "inbox" / "new.md").write_text(brief("new", "Arrived today", "2026-12-03"))
    (q / "inbox" / "old.md").write_text(brief("old", "Older", "2026-11-01"))
    (q / "ready" / "p1.md").write_text(
        brief("p1", "Promoted", "2026-11-01", "2026-12-03: promoted by inbox-triage: ok")
    )
    (q / "ready" / "p2.md").write_text(
        brief("p2", "Promoted earlier", "2026-11-01", "2026-12-02: promoted by inbox-triage: ok")
    )
    (q / "done" / "d1.md").write_text(brief("d1", "Shipped thing", "2026-11-01"))
    (q / "done" / "untitled.md").write_text("no frontmatter at all\n")
    jsonl(
        q / "closed.jsonl",
        [
            move("d1", NOON, evidence="o/r#1 MERGED, o/r#2 MERGED"),
            move("gone", NOON, reason="wont-do", evidence=""),
            move("d1", OTHER_DAY),
            move("d1", NOON, reason="reopened", to="ready"),
            {"id": "bad", "to": "done", "ts": "nonsense"},
        ],
    )
    return q


def test_closed_briefs_list_title_reason_and_evidence_as_recorded(root):
    report = dr.build(root, DAY)
    assert "## Done (2)" in report
    assert (
        "- `d1`: Shipped thing (reason: evidence; evidence: o/r#1 MERGED, o/r#2 MERGED)" in report
    )
    assert "- `gone` (reason: wont-do)" in report
    assert "2026-12-02" not in report.split("## Done")[1].split("## Maintain")[0]


def test_flow_counts_arrivals_promotions_and_done_for_the_day(root):
    flow = dr.collect(root, DAY).flow
    assert flow == dr.Flow(arrived=1, promoted=1, done=2)
    assert "- arrived in inbox: 1\n- promoted inbox to ready: 1\n- reached done: 2" in dr.build(
        root, DAY
    )


def test_runs_show_cost_outcome_and_a_summed_total(root):
    start_run(
        root, "costed", NOON, "claude-any: ran as a (exit 0)\n" + json.dumps(COST_JSON) + "\n"
    )
    pretty = json.dumps({**COST_JSON, "total_cost_usd": 0.25, "num_turns": 1}, indent=2)
    start_run(root, "pretty", "2026-12-03T13:00:00+00:00", "launcher\n" + pretty + "\ntrailing\n")
    start_run(root, "plain", "2026-12-03T14:00:00+00:00", "x (exit 1)\nx (exit 3)\n")
    start_run(root, "silent", "2026-12-03T15:00:00+00:00", "no markers\n")
    start_run(root, "nolog", "2026-12-03T16:00:00+00:00", None)
    start_run(root, "yesterday", OTHER_DAY, None)
    report = dr.build(root, DAY)
    assert "## Maintain runs (5)" in report
    assert "- `costed` at 12:00: success; $0.5000, 7 turns, 1.5 min" in report
    assert "- `pretty` at 13:00: success; $0.2500, 1 turn, 1.5 min" in report
    assert "- `plain` at 14:00: exit 3; cost not recorded" in report
    assert "- `silent` at 15:00: outcome not recorded; cost not recorded" in report
    assert "- `nolog` at 16:00: no log found; cost not recorded" in report
    assert "Total cost: $0.7500 across 2 of 5 runs" in report
    assert "yesterday" not in report


def test_a_cost_without_turns_or_duration_shows_just_the_cost(root):
    start_run(root, "bare", NOON, json.dumps({"total_cost_usd": 1.5}) + "\n")
    assert "- `bare` at 12:00: completed; $1.5000\n" in dr.build(root, DAY)


def test_a_day_without_costs_says_cost_not_recorded(root):
    start_run(root, "plain", NOON, "(exit 0)\n")
    assert "Total cost: cost not recorded" in dr.build(root, DAY)


def test_a_day_without_runs_or_refusals_says_so(root):
    report = dr.build(root, DAY)
    assert "No maintain run started." in report
    assert "None recorded." in report


@pytest.mark.parametrize(
    "raw, expected",
    [
        ({"total_cost_usd": True}, None),
        ({"total_cost_usd": "1"}, None),
        ({}, None),
        ({"total_cost_usd": 1, "is_error": True}, dr.Result(1.0, None, None, "error")),
        ({"total_cost_usd": 2, "num_turns": True}, dr.Result(2.0, None, None, "completed")),
    ],
)
def test_result_parses_only_json_that_carries_a_cost(raw, expected):
    assert dr.Result.from_json(raw) == expected


def test_a_json_log_line_without_a_cost_is_not_a_result():
    assert dr.result_in('{"type": "system"}\n[1]\n{broken\n') is None


def test_refusals_come_from_the_days_tier_records(root):
    last = root / "maintain" / "last-run"
    last.mkdir(parents=True)
    LastRun(
        "laptop",
        dt.datetime(2026, 12, 3, 9, tzinfo=dt.timezone.utc),
        reports=("hygiene-refused judgement: over budget", "overdue b1: x"),
    ).write(root)
    (last / "cloud.json").write_text(
        json.dumps({"at": NOON, "refusals": ["refused: daily budget spent"], "reports": []})
    )
    (last / "old.json").write_text(json.dumps({"at": OTHER_DAY, "reports": ["refused"]}))
    (last / "odd.json").write_text(json.dumps({"at": NOON, "reports": 5}))
    (last / "worse.json").write_text("[]")
    (last / "broken.json").write_text("{")
    report = dr.build(root, DAY)
    assert "- laptop: hygiene-refused judgement: over budget" in report
    assert "- cloud: refused: daily budget spent" in report
    assert "overdue b1" not in report
    assert report.count("refus") == 3  # the heading, and the two lines of the day


def test_an_unreadable_run_record_warns_and_is_skipped(root, capsys):
    runs = root / "maintain" / "runs"
    runs.mkdir(parents=True)
    (runs / "bad.json").write_text("{")
    (runs / "nodate.json").write_text(json.dumps({"key": "a|b|g0"}))
    assert dr.runs(root, DAY) == ()
    assert capsys.readouterr().err.count("ignoring unreadable") == 2


def test_a_queue_without_state_reports_an_empty_day(tmp_path):
    q = tmp_path / "empty"
    q.mkdir()
    report = dr.build(q, DAY)
    assert "Nothing reached done." in report
    assert report.startswith("# Queue report for 2026-12-03\n")


def test_on_day_rejects_unparseable_stamps():
    assert dr.on_day("nope", DAY) is False
    assert dr.on_day(None, DAY) is False  # type: ignore[arg-type]


class Recorder:
    def __init__(self, result=SyncResult.COMMITTED):
        self.result, self.calls = result, []

    def __call__(self, message, root, ids=(), paths=()):
        self.calls.append((message, root, list(paths)))
        return self.result


def test_write_puts_the_report_in_both_files_and_commits_them(root):
    commit = Recorder()
    assert dr.write(root, DAY, commit) is True
    dated, latest = root / "reports/daily/2026-12-03.md", root / "reports/daily/latest.md"
    assert dated.read_text() == latest.read_text() == dr.build(root, DAY)
    assert commit.calls == [
        (
            "queue: daily report for 2026-12-03",
            root,
            ["reports/daily/2026-12-03.md", "reports/daily/latest.md"],
        )
    ]


def test_write_reports_false_when_the_commit_deferred(root):
    assert dr.write(root, DAY, Recorder(SyncResult.DEFERRED)) is False
    assert (root / "reports/daily/latest.md").exists()


def test_write_without_sync_touches_no_git(root):
    assert dr.write(root, DAY, Recorder(), sync=False) is True


def test_write_defaults_to_git_syncs_commit(root, monkeypatch):
    commit = Recorder()
    monkeypatch.setattr(dr, "sync_commit", commit)
    assert dr.write(root, DAY) is True
    assert len(commit.calls) == 1


def enable(root: pathlib.Path, value: str = "true") -> None:
    (root / "tasks.toml").write_text(f"[report]\ndaily = {value}\n")


def test_the_first_tick_after_midnight_writes_yesterday_and_the_next_writes_nothing(root):
    enable(root)
    commit = Recorder()
    assert dr.tick(root, MIDNIGHT_AFTER, commit) is True
    assert (root / "reports/daily/2026-12-03.md").exists()
    later = MIDNIGHT_AFTER + dt.timedelta(hours=9)
    assert dr.tick(root, later, commit) is False
    assert len(commit.calls) == 1


def test_a_queue_that_has_not_opted_in_writes_nothing(root):
    commit = Recorder()
    assert dr.tick(root, MIDNIGHT_AFTER, commit) is False
    assert not (root / "reports").exists() and commit.calls == []


def test_a_failing_report_warns_and_never_raises(root, monkeypatch, capsys):
    enable(root)
    monkeypatch.setattr(dr, "build", lambda *a: 1 / 0)
    assert dr.tick(root, MIDNIGHT_AFTER) is False
    assert "daily report failed: ZeroDivisionError" in capsys.readouterr().err


@pytest.mark.parametrize(
    "toml, expected",
    [("", False), ("[report]\ndaily = true\n", True), ("[report]\ndaily = false\n", False)],
)
def test_settings_default_off_and_read_the_report_table(tmp_path, toml, expected):
    (tmp_path / "tasks.toml").write_text(toml)
    assert dr.ReportSettings.load(tmp_path).daily is expected


@pytest.mark.parametrize("toml", ['[report]\ndaily = "yes"\n', "report = 3\n"])
def test_settings_warn_and_stay_off_for_a_bad_value(tmp_path, capsys, toml):
    (tmp_path / "tasks.toml").write_text(toml)
    assert dr.ReportSettings.load(tmp_path).daily is False
    assert "not true or false" in capsys.readouterr().err


def test_the_maintain_tick_writes_yesterdays_report_once_a_day(tmp_path, monkeypatch):
    clone = queue_repo(tmp_path)
    (clone / "tasks.toml").write_text("[report]\ndaily = true\n")
    add_brief(clone, "b1")
    commit = Recorder()
    monkeypatch.setattr(dr, "sync_commit", commit)
    first = maintainer(clone, [], now=NOW)
    first.tick()
    assert (clone / "reports/daily/2026-11-25.md").exists()
    maintainer(clone, [], now=NOW + dt.timedelta(hours=1)).tick()
    assert len(commit.calls) == 1


def test_the_maintain_tick_writes_no_report_when_the_queue_has_not_opted_in(tmp_path):
    clone = queue_repo(tmp_path)
    maintainer(clone, []).tick()
    assert not (clone / "reports").exists()


def test_the_cli_writes_the_named_day_without_committing(root, capsys):
    assert dr.main(["--root", str(root), "--day", "2026-12-03", "--no-commit"]) == 0
    assert capsys.readouterr().out.strip() == str(root / "reports/daily/2026-12-03.md")


def test_the_cli_defaults_to_yesterday_and_commits(root, monkeypatch):
    commit = Recorder(SyncResult.DEFERRED)
    monkeypatch.setattr(dr, "sync_commit", commit)
    clock = lambda: MIDNIGHT_AFTER  # noqa: E731
    assert dr.main(["--root", str(root)], clock) == 1
    assert (root / "reports/daily/2026-12-03.md").exists()


def test_the_cli_rejects_a_malformed_day(root):
    with pytest.raises(SystemExit):
        dr.main(["--root", str(root), "--day", "03/12/2026"])
