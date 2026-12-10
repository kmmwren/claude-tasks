"""The budget gates a claim must pass, and the `[maintain]` keys that configure them."""

import datetime as dt
import pathlib
import time

import pytest
from maintain_budget import (
    Budget,
    CapacityGate,
    DailyCap,
    Pressure,
    Spacing,
    StopFiles,
    local_day,
)
from maintain_config import BudgetSettings, MaintainSettings
from maintain_state import RunLedger
from wake import RunKey

NOW = dt.datetime(2026, 11, 26, 9, 0, tzinfo=dt.timezone.utc)
MINUTE = dt.timedelta(minutes=1)
HOME = pathlib.Path("/switch-home")


@pytest.fixture(autouse=True)
def _utc_day(monkeypatch):
    """`local day` is the machine's; pin it so a run ten minutes ago is never yesterday."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def seed(root: pathlib.Path, *ages: dt.timedelta) -> RunLedger:
    ledger = RunLedger(root)
    for n, age in enumerate(ages):
        ledger.record(RunKey(f"b{n}", "ready", 0), "laptop@h:1", NOW - age)
    return ledger


def pressure_file(tmp_path: pathlib.Path, body: str) -> pathlib.Path:
    path = tmp_path / "pressure.json"
    path.write_text(body)
    return path


def test_local_day_is_the_machine_day_of_the_instant():
    assert local_day(NOW) == dt.date(2026, 11, 26)


def test_a_stop_file_that_exists_refuses_and_names_itself(tmp_path):
    engaged = tmp_path / "STOP"
    gate = StopFiles((tmp_path / "other", engaged))
    assert gate.refusal(NOW) is None
    engaged.write_text("")
    assert gate.refusal(NOW) == "kill switch engaged (STOP)"


def test_pressure_in_the_allowed_set_passes(tmp_path):
    gate = Pressure(pressure_file(tmp_path, '{"pressure": "normal"}'), ("normal",))
    assert gate.refusal(NOW) is None


def test_pressure_outside_the_allowed_set_refuses(tmp_path):
    gate = Pressure(pressure_file(tmp_path, '{"pressure": "high"}'), ("normal",))
    assert gate.refusal(NOW) == "pressure is 'high', not allowed"
    assert Pressure(gate.path, ("normal", "high")).refusal(NOW) is None


@pytest.mark.parametrize(
    ("body", "error"),
    [
        (None, "FileNotFoundError"),
        ("not json", "JSONDecodeError"),
        ('{"load": 1}', "KeyError"),
        ("[1, 2]", "TypeError"),
    ],
)
def test_a_missing_or_unreadable_pressure_file_refuses(tmp_path, body, error):
    path = tmp_path / "pressure.json" if body is None else pressure_file(tmp_path, body)
    assert Pressure(path, ("normal",)).refusal(NOW) == f"pressure file unreadable ({error})"


def test_capacity_is_asked_at_the_time_of_the_claim():
    asked = []

    def check(home: pathlib.Path, at: dt.datetime) -> bool:
        asked.append((home, at))
        return len(asked) > 1

    gate = CapacityGate(HOME, check)
    assert gate.refusal(NOW) == "no Claude account has capacity"
    assert gate.refusal(NOW) is None
    assert asked == [(HOME, NOW)] * 2


def test_the_daily_cap_counts_runs_started_today_and_not_before(tmp_path):
    ledger = seed(tmp_path, dt.timedelta(days=3), 10 * MINUTE)
    assert DailyCap(ledger, 2).refusal(NOW) is None
    seed(tmp_path, dt.timedelta(days=3), 10 * MINUTE, 20 * MINUTE)
    assert DailyCap(ledger, 2).refusal(NOW) == "2 runs started today, cap 2"


def test_spacing_needs_the_gap_since_the_last_claim(tmp_path):
    assert Spacing(RunLedger(tmp_path), 30 * MINUTE).refusal(NOW) is None
    ledger = seed(tmp_path, 40 * MINUTE, 10 * MINUTE)
    assert Spacing(ledger, 30 * MINUTE).refusal(NOW) == "last claim 10m ago, spacing is 0:30:00"
    assert Spacing(ledger, 5 * MINUTE).refusal(NOW) is None


def build(tmp_path, capacity=lambda home, at: True, **settings) -> Budget:
    return Budget.build(tmp_path, BudgetSettings(**settings), HOME, capacity)


def test_an_unconfigured_budget_has_only_the_capacity_gate(tmp_path):
    budget = build(tmp_path)
    assert [type(g) for g in budget.gates] == [CapacityGate]
    assert budget.refusal(NOW) is None


def test_every_configured_key_adds_its_gate_in_cheapest_first_order(tmp_path):
    budget = build(
        tmp_path,
        stop_files=(tmp_path / "STOP",),
        pressure_file=tmp_path / "p.json",
        max_runs_per_day=5,
        claim_spacing=MINUTE,
    )
    assert [type(g) for g in budget.gates] == [
        StopFiles,
        Pressure,
        CapacityGate,
        DailyCap,
        Spacing,
    ]


def test_the_first_refusing_gate_gives_the_reason(tmp_path):
    seed(tmp_path, MINUTE)
    budget = build(
        tmp_path,
        capacity=lambda home, at: False,
        max_runs_per_day=1,
        claim_spacing=30 * MINUTE,
    )
    assert budget.refusal(NOW) == "no Claude account has capacity"


def settings_from(tmp_path, toml: str) -> MaintainSettings:
    (tmp_path / "tasks.toml").write_text(toml)
    return MaintainSettings.load(tmp_path)


def test_the_defaults_keep_todays_behaviour(tmp_path):
    settings = settings_from(tmp_path, "")
    assert settings.claim_ready is False
    assert settings.budget == BudgetSettings()
    assert settings.budget.max_runs_per_day is None
    assert not settings.budget.claim_spacing
    assert settings.budget.pressure_file is None and settings.budget.stop_files == ()
    assert settings.budget.pressure_allowed == ("normal",)


def test_every_budget_key_is_read_from_the_maintain_table(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    settings = settings_from(
        tmp_path,
        "[maintain]\nclaim_ready = true\nmax_runs_per_day = 48\nclaim_spacing_minutes = 30\n"
        'pressure_file = "~/p.json"\npressure_allowed = ["normal", "low"]\n'
        'stop_files = ["~/STOP", "/etc/stop"]\n',
    )
    assert settings.claim_ready is True
    assert settings.budget == BudgetSettings(
        48,
        30 * MINUTE,
        tmp_path / "p.json",
        ("normal", "low"),
        (tmp_path / "STOP", pathlib.Path("/etc/stop")),
    )


def test_a_single_stop_file_may_be_a_string(tmp_path):
    settings = settings_from(tmp_path, '[maintain]\nstop_files = "/etc/stop"\n')
    assert settings.budget.stop_files == (pathlib.Path("/etc/stop"),)


def test_run_args_for_cost_recording_pass_through_unchanged(tmp_path):
    settings = settings_from(
        tmp_path,
        '[maintain]\nrun_args = ["--dangerously-skip-permissions", "--output-format", "json", '
        '"--max-turns", "40", "--model", "sonnet"]\n',
    )
    assert settings.run_args == (
        "--dangerously-skip-permissions",
        "--output-format",
        "json",
        "--max-turns",
        "40",
        "--model",
        "sonnet",
    )


@pytest.mark.parametrize(
    "toml",
    [
        '[maintain]\nclaim_ready = "yes"\n',
        "[maintain]\nmax_runs_per_day = 0\n",
        '[maintain]\nmax_runs_per_day = "lots"\n',
        "[maintain]\nclaim_spacing_minutes = -5\n",
        "[maintain]\npressure_file = 7\n",
        '[maintain]\nstop_files = ["a", 1]\n',
        '[maintain]\nstop_files = [""]\n',
        "[maintain]\npressure_allowed = [1]\n",
    ],
)
def test_an_invalid_budget_value_warns_and_takes_the_default(tmp_path, capsys, toml):
    settings = settings_from(tmp_path, toml)
    assert settings.claim_ready is False and settings.budget == BudgetSettings()
    assert "using the default" in capsys.readouterr().err
