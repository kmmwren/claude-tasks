"""Tests for triage_route.py: the in-process router, its plan, and the decision it gives per brief."""

import pathlib
import sys

import triage_route
from triage_brief import InboxBrief
from triage_route import (
    Decision,
    InProcessRouter,
    Outcome,
    RouteLaunch,
    RouterPlan,
    routes_by_project,
    routes_plan,
)

from tests.queue_helpers import inbox_text
from tests.route_helpers import desk_with, route_block, write_brief

PLAN = RouterPlan(
    {"direct": "alpha", "by-pr": "beta"},
    {"torn": ("alpha", "beta")},
)
ROUTE = route_block("alpha", "{alpha}", terms=["cart-api"])


def _brief(bid):
    return InboxBrief(pathlib.Path(f"{bid}.md"), inbox_text(bid))


def _router(tmp_path, *routes):
    desk, queues = desk_with(tmp_path, *routes, targets=["alpha"])
    return InProcessRouter(desk.root), queues["alpha"]


def test_a_move_is_a_route():
    assert PLAN.decide(_brief("direct")) == Decision(
        "direct", "Title of direct", Outcome.ROUTE, ("alpha",)
    )


def test_an_ambiguous_brief_is_unsure_between_the_projects_it_scored_in():
    decision = PLAN.decide(_brief("torn"))
    assert decision == Decision("torn", "Title of torn", Outcome.UNSURE, ("alpha", "beta"))
    assert decision.named == "alpha, beta"


def test_a_brief_the_router_has_no_view_on_gets_no_decision():
    assert PLAN.decide(_brief("elsewhere")) is None
    found = PLAN.decide_all([_brief("elsewhere"), _brief("direct")])
    assert [d.brief_id for d in found] == ["direct"]


def test_routes_are_grouped_for_apply():
    decisions = PLAN.decide_all([_brief(b) for b in ("direct", "by-pr", "torn")])
    assert routes_by_project(decisions) == {"alpha": ["direct"], "beta": ["by-pr"]}
    assert routes_plan(decisions).splitlines() == [
        "3 promoted briefs the router has a view on",
        "  direct: route alpha",
        "  by-pr: route beta",
        "  torn: unsure alpha, beta",
    ]


def test_the_plan_places_a_brief_strong_on_one_route_and_doubts_one_weak_on_it(tmp_path):
    router, _ = _router(tmp_path, ROUTE)
    write_brief(router.root, "strong", title="cart-api rewrite")
    write_brief(router.root, "weak", body="mentions cart-api once")
    write_brief(router.root, "other", title="unrelated")
    plan = router.plan()
    assert plan == RouterPlan({"strong": "alpha"}, {"weak": ("alpha",)})


def test_apply_copies_the_brief_into_the_configured_project_queue(tmp_path):
    router, target = _router(tmp_path, ROUTE)
    write_brief(router.root, "strong", title="cart-api rewrite")
    assert router.apply("alpha", ["strong"])
    assert list(target.glob("*/strong.md"))


def test_apply_to_an_unknown_project_warns_and_leaves_the_brief(tmp_path, capsys):
    router, target = _router(tmp_path, ROUTE)
    write_brief(router.root, "strong", title="cart-api rewrite")
    assert not router.apply("nowhere", ["strong"])
    assert "promoted briefs stay in the general queue" in capsys.readouterr().err
    assert (router.root / "ready" / "strong.md").exists() and not list(target.glob("*/strong.md"))


def test_a_queue_without_routes_routes_nothing_and_warns_nothing(tmp_path, capsys):
    router, _ = _router(tmp_path)
    write_brief(router.root, "strong", title="cart-api rewrite")
    assert router.plan() == RouterPlan({}, {})
    assert capsys.readouterr().err == ""


def test_a_parked_route_takes_nothing(tmp_path):
    router, _ = _router(
        tmp_path, route_block("alpha", "{alpha}", terms=["cart-api"], status="parked")
    )
    write_brief(router.root, "strong", title="cart-api rewrite")
    assert router.plan() == RouterPlan({}, {})


def test_land_starts_route_py_detached_inside_the_queue(tmp_path, monkeypatch):
    started = []

    def fake_spawn(launch, args, reason, log_path, cwd, env=None):
        started.append((launch.argv(args), cwd, env))
        return 1

    monkeypatch.setattr(triage_route, "spawn_detached", fake_spawn)
    InProcessRouter(tmp_path).land()
    argv = [sys.executable, str(triage_route.ROUTE_SCRIPT), "land"]
    assert started == [(argv, tmp_path, {"CLAUDE_TASKS_DIR": str(tmp_path)})]


def test_a_land_that_cannot_start_warns_and_never_raises(tmp_path, monkeypatch, capsys):
    def cannot_start(*args, **kwargs):
        raise OSError("no such interpreter")

    monkeypatch.setattr(triage_route, "spawn_detached", cannot_start)
    InProcessRouter(tmp_path).land()
    err = capsys.readouterr().err
    assert "route land did not start: no such interpreter" in err


def test_the_launch_puts_the_interpreters_bin_first_on_the_path(monkeypatch):
    monkeypatch.setenv("PATH", "/opt/tools/bin:/usr/bin")
    bin_dir = str(pathlib.Path(sys.executable).parent)
    assert RouteLaunch().env("route land")["PATH"] == f"{bin_dir}:/opt/tools/bin:/usr/bin"


def test_the_launched_script_is_the_plugins_own_route_cli():
    assert triage_route.ROUTE_SCRIPT.name == "route.py" and triage_route.ROUTE_SCRIPT.exists()


def test_a_corrupt_ledger_line_is_skipped_and_the_plan_still_routes(tmp_path, capsys):
    router, _ = _router(tmp_path, ROUTE)
    (router.root / ".routing").mkdir()
    (router.root / ".routing" / "routed.jsonl").write_text("{not json\n")
    write_brief(router.root, "strong", title="cart-api rewrite")

    assert router.plan() == RouterPlan({"strong": "alpha"}, {})
    assert "skipping routed.jsonl line 1" in capsys.readouterr().err


def test_a_queue_that_cannot_be_read_for_planning_warns_and_returns_no_plan(
    tmp_path, monkeypatch, capsys
):
    def unreadable(root):
        raise OSError("disk gone")

    monkeypatch.setattr(triage_route.Desk, "of", unreadable)

    assert InProcessRouter(tmp_path).plan() is None
    assert "routing plan failed: disk gone" in capsys.readouterr().err
