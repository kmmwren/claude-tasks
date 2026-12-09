import json

import pytest
import route
import route_home
import route_judge
from route import main

from tests.route_helpers import (
    FakeNotifier,
    Judging,
    desk_routing_to,
    desk_with,
    fake_judge,
    published_root_queue,
    route_block,
    routing_block,
    write_brief,
)
from tests.test_git_sync import git

CART = route_block("cart", "{cart}", terms=["cart-api"])


def cart_desk(tmp_path, **routing):
    desk, queues = desk_with(
        tmp_path, CART, routing=routing_block(**routing) if routing else "", targets=["cart"]
    )
    return desk, queues["cart"]


def cli(desk, *argv) -> int:
    return main(list(argv), root=desk.root)


def test_the_home_of_a_session_names_the_sync_repo_by_the_shared_toplevel(
    tmp_path, monkeypatch, capsys
):
    desk, cart = cart_desk(tmp_path)
    monkeypatch.setattr(route_home, "toplevel", lambda _queue: tmp_path / "top")

    assert cli(desk, "which", "cart-api work", "--session", "s1") == 0

    assert out_json(capsys)["sync_repo"] == str(tmp_path / "top")


def out_json(capsys) -> dict:
    return json.loads(capsys.readouterr().out)


@pytest.fixture(autouse=True)
def _no_real_alerts(monkeypatch):
    """A judged tick raises alerts through the session notifier, which must never post from a test."""
    monkeypatch.setattr(route_judge, "session_alert_notifier", lambda: FakeNotifier())


def test_plan_prints_the_moves_the_ambiguous_and_the_generic_count(tmp_path, capsys):
    desk, _ = cart_desk(tmp_path)
    write_brief(desk.root, "strong", title="Fix the cart-api")
    write_brief(desk.root, "weak", body="touches the cart-api once")
    write_brief(desk.root, "misc", title="Tidy the docs")

    assert cli(desk, "plan") == 0

    shown = out_json(capsys)
    assert [m["id"] for m in shown["moves"]] == ["strong"]
    assert shown["moves"][0]["project"] == "cart" and shown["moves"][0]["queue_mode"] == "direct"
    assert [a["id"] for a in shown["ambiguous"]] == ["weak"]
    assert shown["generic"] == 1


def test_plan_can_be_narrowed_to_one_project(tmp_path, capsys):
    desk, _ = desk_with(
        tmp_path,
        CART,
        route_block("search", "{search}", terms=["indexer"]),
        targets=["cart", "search"],
    )
    write_brief(desk.root, "a", title="Fix the cart-api")
    write_brief(desk.root, "b", title="Fix the indexer")

    cli(desk, "plan", "--project", "search")

    assert [m["id"] for m in out_json(capsys)["moves"]] == ["b"]


def test_apply_copies_the_named_briefs_and_prints_where(tmp_path, capsys):
    desk, cart = cart_desk(tmp_path)
    write_brief(desk.root, "b1")

    assert cli(desk, "apply", "cart", "b1") == 0

    assert capsys.readouterr().out.strip() == str(cart / "ready" / "b1.md")


def test_apply_with_no_commit_leaves_publishing_to_land(tmp_path, capsys):
    target = published_root_queue(tmp_path)
    desk = desk_routing_to(tmp_path, target)
    write_brief(desk.root, "b1")

    assert cli(desk, "apply", "shop", "b1", "--no-commit") == 0

    assert (desk.root / "ready" / "b1.md").exists()
    assert desk.ledger.pending()[0].id == "b1"


def test_apply_to_an_unknown_project_exits_one_and_says_why(tmp_path, capsys):
    desk, _ = cart_desk(tmp_path)
    write_brief(desk.root, "b1")

    assert cli(desk, "apply", "nope", "b1") == 1

    assert "route: Refused: no route for project 'nope'" in capsys.readouterr().err


def test_apply_with_a_conflicting_copy_exits_one(tmp_path, capsys):
    desk, cart = cart_desk(tmp_path)
    write_brief(desk.root, "b1")
    write_brief(cart, "b1", body="theirs")

    assert cli(desk, "apply", "cart", "b1") == 1

    assert "route: ApplyConflict" in capsys.readouterr().err


def test_decide_records_generic_so_the_brief_stays(tmp_path):
    desk, _ = cart_desk(tmp_path)
    write_brief(desk.root, "b1", title="Fix the cart-api")

    assert cli(desk, "decide", "b1", "generic") == 0

    assert desk.decisions.load()["b1"]["verdict"] == "generic"
    assert cli(desk, "plan") == 0


def test_decide_records_a_project_of_the_queue(tmp_path):
    desk, _ = cart_desk(tmp_path)
    write_brief(desk.root, "b1")

    assert cli(desk, "decide", "b1", "cart") == 0

    assert desk.decisions.load()["b1"]["verdict"] == "cart"


def test_decide_with_a_bad_verdict_exits_one_and_records_nothing(tmp_path, capsys):
    desk, _ = cart_desk(tmp_path)
    write_brief(desk.root, "b1")

    assert cli(desk, "decide", "b1", "ghost") == 1

    assert "'ghost' is neither 'generic' nor a project of this queue" in capsys.readouterr().err
    assert desk.decisions.load() == {}


def test_decide_on_a_brief_the_queue_lacks_exits_one(tmp_path, capsys):
    desk, _ = cart_desk(tmp_path)

    assert cli(desk, "decide", "absent", "generic") == 1

    assert "no brief absent" in capsys.readouterr().err


def test_settle_prints_each_brief_that_landed(tmp_path, capsys):
    target = published_root_queue(tmp_path)
    desk = desk_routing_to(tmp_path, target)
    write_brief(desk.root, "b1")
    cli(desk, "apply", "shop", "b1", "--no-commit")
    cli(desk, "land")
    capsys.readouterr()

    assert cli(desk, "settle") == 0

    assert capsys.readouterr().out == ""
    assert (desk.root / "routed" / "b1.md").exists()


def test_settle_with_nothing_landed_prints_nothing(tmp_path, capsys):
    desk, _ = cart_desk(tmp_path)
    write_brief(desk.root, "b1")
    cli(desk, "apply", "cart", "b1")
    capsys.readouterr()

    assert cli(desk, "settle") == 0

    assert capsys.readouterr().out == ""
    assert (desk.root / "ready" / "b1.md").exists()


def test_land_publishes_the_unpublished_copy_and_names_the_project(tmp_path, capsys):
    target = published_root_queue(tmp_path)
    desk = desk_routing_to(tmp_path, target)
    write_brief(desk.root, "b1")
    cli(desk, "apply", "shop", "b1", "--no-commit")
    capsys.readouterr()

    assert cli(desk, "land") == 0

    assert "published shop" in capsys.readouterr().out
    assert not (desk.root / "ready" / "b1.md").exists()


def test_land_with_nothing_waiting_says_nothing_was_published(tmp_path, capsys):
    desk, _ = cart_desk(tmp_path)

    assert cli(desk, "land") == 0

    assert "published nothing" in capsys.readouterr().out


def test_recall_restores_a_landed_brief(tmp_path, capsys):
    target = published_root_queue(tmp_path)
    desk = desk_routing_to(tmp_path, target)
    original = write_brief(desk.root, "b1", body="shop work").read_text()
    cli(desk, "apply", "shop", "b1")
    capsys.readouterr()

    assert cli(desk, "recall", "b1") == 0

    assert capsys.readouterr().out.strip() == "b1 recalled from shop"
    assert (desk.root / "ready" / "b1.md").read_text() == original


def test_recall_of_a_brief_never_routed_exits_one(tmp_path, capsys):
    desk, _ = cart_desk(tmp_path)

    assert cli(desk, "recall", "b1") == 1

    assert "b1 was never routed" in capsys.readouterr().err


def test_tick_without_the_judge_applies_strong_briefs_and_never_asks_it(tmp_path, capsys):
    judging = Judging(tmp_path)
    write_brief(judging.desk.root, "strong", title="Fix the cart-api")
    judging.weak("weak")
    judging.says(answers={"weak": "cart"})

    assert cli(judging.desk, "tick", "--no-judge") == 0

    report = out_json(capsys)
    assert report["applied"] == ["strong"] and report["apply_failed"] == {}
    assert "judged" not in report and judging.calls() == []
    assert (judging.queues["cart"] / "ready" / "strong.md").exists()
    assert not (judging.queues["cart"] / "ready" / "weak.md").exists()


def test_tick_with_the_judge_places_the_ambiguous_briefs(tmp_path, capsys):
    judging = Judging(tmp_path)
    judging.weak("weak")
    judging.says(answers={"weak": "cart"})

    assert cli(judging.desk, "tick") == 0

    report = out_json(capsys)
    assert report["judged"]["applied"] == ["weak"]
    assert (judging.queues["cart"] / "ready" / "weak.md").exists()


def test_tick_leaves_a_brief_about_the_shared_terms_where_it_is(tmp_path, capsys):
    desk, _ = desk_with(
        tmp_path, CART, routing=routing_block(shared_terms=["router"]), targets=["cart"]
    )
    write_brief(desk.root, "wide", title="Rework the router")

    cli(desk, "tick", "--no-judge")

    assert out_json(capsys)["shared"] == 1
    assert desk.decisions.load()["wide"]["verdict"] == "generic"


def test_tick_reports_a_brief_that_could_not_be_copied_and_goes_on(tmp_path, capsys):
    desk, cart = cart_desk(tmp_path)
    write_brief(desk.root, "clash", title="Fix the cart-api")
    write_brief(desk.root, "fine", title="Fix the cart-api")
    write_brief(cart, "clash", body="theirs")

    assert cli(desk, "tick", "--no-judge") == 0

    report = out_json(capsys)
    assert report["applied"] == ["fine"] and list(report["apply_failed"]) == ["clash"]


def test_tick_lands_a_waiting_copy_and_settles_it(tmp_path, capsys):
    target = published_root_queue(tmp_path)
    desk = desk_routing_to(tmp_path, target)
    write_brief(desk.root, "b1", title="Fix the shop checkout")
    cli(desk, "apply", "shop", "b1", "--no-commit")
    capsys.readouterr()

    assert cli(desk, "tick", "--no-judge") == 0

    assert out_json(capsys)["landed"] == ["shop"]
    assert (desk.root / "routed" / "b1.md").exists()


def test_a_judge_that_crashes_costs_the_tick_its_judging_and_never_its_landing(
    tmp_path, capsys, monkeypatch
):
    target = published_root_queue(tmp_path)
    judged = tmp_path / "judge"
    desk = desk_routing_to(tmp_path, target)
    config = desk.root / "tasks.toml"
    config.write_text(routing_block(judge=fake_judge(judged)) + config.read_text())
    desk = route.Desk.of(desk.root)
    write_brief(desk.root, "b1", title="Fix the shop checkout")
    write_brief(desk.root, "amb", body="touches the shop once")
    cli(desk, "apply", "shop", "b1", "--no-commit")
    capsys.readouterr()

    def explode(*args, **kwargs):
        raise RuntimeError("the judge blew up")

    monkeypatch.setattr(route, "judge", explode)

    assert cli(desk, "tick") == 0

    out = capsys.readouterr()
    report = json.loads(out.out)
    assert report["judged"] == {"error": "RuntimeError: the judge blew up"}
    assert report["landed"] == ["shop"]
    assert "route: the judge failed, landing without it: RuntimeError" in out.err


def test_a_judge_that_exits_non_zero_is_reported_in_the_tick_and_landing_goes_on(tmp_path, capsys):
    judging = Judging(tmp_path)
    judging.weak("weak")
    judging.says(exit=2, stderr="bad key")

    assert cli(judging.desk, "tick") == 0

    report = out_json(capsys)
    assert report["judged"]["deferred"] == ["weak"]
    assert report["judged"]["error"] == "exit 2: bad key"
    assert report["landed"] == []


def test_the_queue_is_found_from_the_working_directory(tmp_path, capsys, monkeypatch):
    desk, _ = cart_desk(tmp_path)
    monkeypatch.chdir(desk.root)

    assert main(["land"]) == 0

    assert "published nothing" in capsys.readouterr().out


def test_a_directory_that_is_no_queue_stops_with_the_init_hint(tmp_path):
    with pytest.raises(SystemExit, match="No task queue"):
        main(["land"], root=tmp_path)


def test_a_subcommand_is_required(tmp_path):
    with pytest.raises(SystemExit):
        main([], root=tmp_path)


def test_settle_names_a_brief_whose_copy_was_pushed_outside_the_router(tmp_path, capsys):
    target = published_root_queue(tmp_path)
    desk = desk_routing_to(tmp_path, target)
    write_brief(desk.root, "b1")
    cli(desk, "apply", "shop", "b1", "--no-commit")
    git(target, "add", "-A")
    git(target, "commit", "-qm", "copy")
    git(target, "push", "-q", "origin", "main")
    capsys.readouterr()

    assert cli(desk, "settle") == 0

    assert capsys.readouterr().out == "b1 -> shop\n"


def test_a_project_decision_is_planned_and_applied_by_the_next_tick(tmp_path, capsys):
    desk, cart = cart_desk(tmp_path)
    write_brief(desk.root, "b1", body="nothing any route scores")
    assert cli(desk, "decide", "b1", "cart") == 0

    assert cli(desk, "plan") == 0
    assert [m["id"] for m in out_json(capsys)["moves"]] == ["b1"]
    assert cli(desk, "tick", "--no-judge") == 0

    assert out_json(capsys)["applied"] == ["b1"]
    assert (cart / "ready" / "b1.md").exists()
