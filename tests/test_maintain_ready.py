"""Claiming ready briefs under the run budget: the ready source, then each gate through a real tick."""

import datetime as dt
import time

import maintain as maintain_mod
import pytest
from maintain import ReadySource
from maintain_config import BudgetSettings
from maintain_state import LastRun, RunLedger
from wake import RunKey

from tests.maintain_helpers import (
    NOW,
    PAST,
    add_brief,
    add_ready,
    maintainer,
    origin_files,
    push_all,
    queue_repo,
    second_clone,
    settings_for,
)
from tests.test_git_sync import git

MINUTE = dt.timedelta(minutes=1)
RUN_ARGS = (
    "--dangerously-skip-permissions",
    "--output-format",
    "json",
    "--max-turns",
    "40",
    "--model",
    "sonnet",
)


@pytest.fixture(autouse=True)
def _utc_day(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def ready_tick(clone, spawned, budget: BudgetSettings | None = None, **kw):
    settings = settings_for(clone, claim_ready=True, budget=budget or BudgetSettings())
    return maintainer(clone, spawned, settings=settings, **kw).tick()


def refusal_lines(clone) -> tuple[str, ...]:
    record = LastRun.read(clone, "laptop")
    assert record is not None
    return tuple(r for r in record.reports if r.startswith("budget-refused"))


def seed_run(clone, age: dt.timedelta, name: str = "seed") -> None:
    RunLedger(clone).record(RunKey(name, "ready", 0), "laptop@h:1", NOW - age)


def test_a_ready_brief_is_not_claimed_unless_claim_ready_is_set(tmp_path):
    clone = queue_repo(tmp_path)
    add_ready(clone, "b1")
    spawned = []
    assert maintainer(clone, spawned).tick().claimed == ()
    assert spawned == [] and "ready/b1.md" in origin_files(clone)


def test_a_full_autonomy_ready_brief_is_claimed_and_its_run_started(tmp_path):
    clone = queue_repo(tmp_path)
    add_ready(clone, "b1")
    spawned = []
    assert ready_tick(clone, spawned).claimed == ("b1",)
    files = origin_files(clone)
    assert "in-progress/b1.md" in files and "ready/b1.md" not in files
    ((args, env),) = spawned
    assert args[-1].startswith(f"{maintain_mod.ACTION_SKILL} b1\n\n")
    assert "brief b1 is ready and marked `autonomy: full`" in args[-1]
    assert env["CLAUDE_ANY_CALLER"] == "claude-tasks-maintain"
    assert any(p.name.endswith(".json") for p in (clone / "maintain/runs").iterdir())


@pytest.mark.parametrize("autonomy", [None, "", "supervised", "full-ish", "Full"])
def test_a_brief_whose_autonomy_is_missing_or_not_exactly_full_is_never_claimed(tmp_path, autonomy):
    clone = queue_repo(tmp_path)
    add_ready(clone, "b1", autonomy=autonomy)
    spawned = []
    assert ready_tick(clone, spawned).claimed == () and spawned == []


def test_a_brief_that_fails_the_readiness_gate_is_not_claimed(tmp_path):
    clone = queue_repo(tmp_path)
    add_ready(clone, "b1", body="## Goal\n\nDo it.\n")
    assert ready_tick(clone, []).claimed == ()


def test_a_brief_with_unmet_dependencies_is_not_claimed(tmp_path):
    clone = queue_repo(tmp_path)
    add_ready(clone, "b1", blocked_by="[other]")
    assert ready_tick(clone, []).claimed == ()


def test_the_top_ranked_brief_is_claimed_first(tmp_path):
    clone = queue_repo(tmp_path)
    for name, importance in (("a-last", "5"), ("b-top", "1"), ("c-mid", "3")):
        add_ready(clone, name, importance=importance)
    spawned = []
    settings = settings_for(clone, claim_ready=True, max_claims=2)
    result = maintainer(clone, spawned, settings=settings).tick()
    assert result.claimed == ("b-top", "c-mid")


def test_a_brief_with_a_wake_is_left_to_the_wake_path(tmp_path):
    clone = queue_repo(tmp_path)
    add_ready(clone, "waiting", not_before="2999-01-01")
    add_ready(clone, "due", not_before=PAST)
    assert list(ReadySource(clone).candidates(NOW)) == []
    assert ready_tick(clone, []).claimed == ("due",)
    assert len(RunLedger(clone).started()) == 1


def test_a_brief_already_run_for_its_generation_waits_for_a_new_one(tmp_path):
    clone = queue_repo(tmp_path)
    add_ready(clone, "b1")
    assert ready_tick(clone, []).claimed == ("b1",)
    # The run handed the brief back to ready/ with work left; the ledger remembers the run.
    other = second_clone(tmp_path)
    (other / "ready").mkdir(exist_ok=True)
    git(other, "mv", "in-progress/b1.md", "ready/b1.md")
    push_all(other, "hand back")
    again = NOW + dt.timedelta(hours=1)
    assert ready_tick(clone, [], now=again).claimed == ()
    path = other / "ready" / "b1.md"
    path.write_text(path.read_text().replace("\n---\n\n", "\nwake_generation: 1\n---\n\n", 1))
    push_all(other, "new generation")
    assert ready_tick(clone, [], now=again + dt.timedelta(hours=1)).claimed == ("b1",)


def test_a_malformed_generation_is_skipped_with_a_warning(tmp_path, capsys):
    clone = queue_repo(tmp_path)
    add_ready(clone, "b1", wake_generation="x")
    assert ready_tick(clone, []).claimed == ()
    assert "skipping b1.md" in capsys.readouterr().err


def test_a_brief_that_vanishes_before_it_is_read_is_skipped(tmp_path, monkeypatch, capsys):
    clone = queue_repo(tmp_path)
    ghost = [{"id": "ghost", "_file": "ghost.md", "_actionable": True}]
    monkeypatch.setattr(maintain_mod, "rank", lambda *args, **kwargs: ghost)
    assert list(ReadySource(clone).candidates(NOW)) == []
    assert "skipping ghost.md" in capsys.readouterr().err


def test_a_ranking_failure_is_a_warning_and_wakes_still_run(tmp_path, monkeypatch, capsys):
    clone = queue_repo(tmp_path)
    add_brief(clone, "b1", not_before=PAST)

    def boom(*args, **kwargs):
        raise OSError("disk")

    monkeypatch.setattr(maintain_mod, "rank", boom)
    assert ready_tick(clone, []).claimed == ("b1",)
    assert "cannot rank ready/" in capsys.readouterr().err


def test_ready_briefs_queue_behind_due_wakes(tmp_path):
    clone = queue_repo(tmp_path)
    add_ready(clone, "a-ready", importance="5")
    add_brief(clone, "b-wake", not_before=PAST)
    assert ready_tick(clone, []).claimed == ("b-wake", "a-ready")


def test_run_args_reach_the_launcher_unchanged(tmp_path):
    clone = queue_repo(tmp_path)
    add_ready(clone, "b1")
    spawned = []
    settings = settings_for(clone, claim_ready=True, run_args=RUN_ARGS)
    maintainer(clone, spawned, settings=settings).tick()
    ((args, _),) = spawned
    assert tuple(args[:-1]) == RUN_ARGS


def test_a_default_budget_refuses_nothing_and_reports_nothing(tmp_path):
    clone = queue_repo(tmp_path)
    add_ready(clone, "b1")
    assert ready_tick(clone, []).claimed == ("b1",) and refusal_lines(clone) == ()


def test_the_daily_cap_counts_wake_and_ready_runs_together(tmp_path):
    clone = queue_repo(tmp_path)
    add_ready(clone, "b1")
    seed_run(clone, 5 * MINUTE, "wake-run")
    seed_run(clone, dt.timedelta(days=2), "old-run")
    spawned = []
    assert ready_tick(clone, spawned, BudgetSettings(max_runs_per_day=1)).claimed == ()
    assert spawned == []
    assert refusal_lines(clone) == ("budget-refused claims: 1 runs started today, cap 1",)


def test_the_cap_below_the_count_lets_the_claim_through(tmp_path):
    clone = queue_repo(tmp_path)
    add_ready(clone, "b1")
    seed_run(clone, 5 * MINUTE)
    assert ready_tick(clone, [], BudgetSettings(max_runs_per_day=2)).claimed == ("b1",)


def test_a_claim_younger_than_the_spacing_is_refused_and_an_older_one_is_not(tmp_path):
    clone = queue_repo(tmp_path)
    add_ready(clone, "b1")
    seed_run(clone, 10 * MINUTE)
    budget = BudgetSettings(claim_spacing=30 * MINUTE)
    assert ready_tick(clone, [], budget).claimed == ()
    assert "spacing" in refusal_lines(clone)[0]
    later = NOW + 25 * MINUTE
    assert ready_tick(clone, [], budget, now=later).claimed == ("b1",)


def test_one_claim_per_spacing_even_with_several_due_briefs(tmp_path):
    clone = queue_repo(tmp_path)
    add_brief(clone, "b1", not_before=PAST)
    add_brief(clone, "b2", not_before=PAST)
    result = ready_tick(clone, [], BudgetSettings(claim_spacing=30 * MINUTE))
    assert result.claimed == ("b1",)
    assert "spacing" in refusal_lines(clone)[0]


def test_the_budget_gates_wake_claims_too(tmp_path):
    clone = queue_repo(tmp_path)
    add_brief(clone, "b1", not_before=PAST)
    seed_run(clone, MINUTE)
    spawned = []
    settings = settings_for(clone, budget=BudgetSettings(max_runs_per_day=1))
    assert maintainer(clone, spawned, settings=settings).tick().claimed == ()
    assert spawned == [] and len(refusal_lines(clone)) == 1


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ('{"pressure": "high"}', "pressure is 'high', not allowed"),
        (None, "pressure file unreadable (FileNotFoundError)"),
        ("garbage", "pressure file unreadable (JSONDecodeError)"),
    ],
)
def test_pressure_outside_normal_or_unreadable_refuses_and_is_reported(tmp_path, body, reason):
    clone = queue_repo(tmp_path)
    add_ready(clone, "b1")
    path = tmp_path / "pressure.json"
    if body is not None:
        path.write_text(body)
    result = ready_tick(clone, [], BudgetSettings(pressure_file=path))
    assert result.claimed == ()
    assert refusal_lines(clone) == (f"budget-refused claims: {reason}",)


def test_normal_pressure_lets_the_claim_through(tmp_path):
    clone = queue_repo(tmp_path)
    add_ready(clone, "b1")
    path = tmp_path / "pressure.json"
    path.write_text('{"pressure": "normal"}')
    assert ready_tick(clone, [], BudgetSettings(pressure_file=path)).claimed == ("b1",)


def test_an_engaged_stop_file_blocks_every_claim(tmp_path):
    clone = queue_repo(tmp_path)
    add_ready(clone, "b1")
    stop = tmp_path / "STOP"
    stop.write_text("")
    assert ready_tick(clone, [], BudgetSettings(stop_files=(stop,))).claimed == ()
    assert refusal_lines(clone) == ("budget-refused claims: kill switch engaged (STOP)",)


def test_no_capacity_blocks_every_claim_and_is_reported(tmp_path):
    clone = queue_repo(tmp_path)
    add_ready(clone, "b1")
    result = ready_tick(clone, [], capacity=lambda home, at: False)
    assert result.claimed == ()
    assert refusal_lines(clone) == ("budget-refused claims: no Claude account has capacity",)


def test_a_refusal_is_reported_even_when_nothing_is_waiting_to_be_claimed(tmp_path):
    clone = queue_repo(tmp_path)
    ready_tick(clone, [], capacity=lambda home, at: False)
    assert len(refusal_lines(clone)) == 1


def test_the_default_capacity_check_is_the_claude_switch_reader(tmp_path, monkeypatch):
    clone = queue_repo(tmp_path)
    monkeypatch.setenv("CLAUDE_SWITCH_HOME", str(tmp_path / "no-switch"))
    add_ready(clone, "b1")
    settings = settings_for(clone, claim_ready=True)
    spawned = []
    wiring = maintainer(clone, spawned, settings=settings, capacity=maintain_mod.has_capacity)
    assert wiring.tick().claimed == ("b1",)
