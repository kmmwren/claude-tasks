import json

from route_plan import candidates, plan, routable
from route_state import ALERTED, GENERIC, RouteRow
from triage_brief import InboxBrief

from tests.route_helpers import desk_with, make_queue, route_block, routing_block, write_brief

CHECKOUT = route_block("checkout", "{checkout}", terms=["cart-api"])
SEARCH = route_block("search", "{search}", terms=["indexer"])


def desk(tmp_path, *routes, routing="", targets=("checkout", "search")):
    return desk_with(tmp_path, *routes, routing=routing, targets=targets)[0]


def ids(verdicts) -> list[str]:
    return [v.brief.id for v in verdicts]


def copied(brief_id: str) -> RouteRow:
    return RouteRow(brief_id, f"ready/{brief_id}.md", "checkout", "t", "2026-12-01")


def test_a_brief_naming_one_project_is_a_move(tmp_path):
    d = desk(tmp_path, CHECKOUT, SEARCH)
    write_brief(d.root, "fix-cart", title="Fix the cart-api")

    result = plan(d)

    assert ids(result.moves) == ["fix-cart"]
    assert result.moves[0].move_to == "checkout"
    assert result.ambiguous == () and result.generic == 0


def test_a_weak_or_split_brief_is_ambiguous(tmp_path):
    d = desk(tmp_path, CHECKOUT, SEARCH)
    write_brief(d.root, "weak", body="touches the cart-api once")
    write_brief(d.root, "split", title="cart-api and indexer")

    result = plan(d)

    assert sorted(ids(result.ambiguous)) == ["split", "weak"]
    assert result.moves == ()


def test_a_brief_no_route_claims_is_counted_as_generic(tmp_path):
    d = desk(tmp_path, CHECKOUT)
    write_brief(d.root, "misc", title="Tidy the docs")

    result = plan(d)

    assert (result.generic, result.moves, result.ambiguous, result.shared) == (1, (), (), ())


def test_a_brief_about_the_shared_terms_stays_and_is_listed(tmp_path):
    d = desk(tmp_path, CHECKOUT, routing=routing_block(shared_terms=["router"]))
    write_brief(d.root, "wide", title="Rework the router")

    result = plan(d)

    assert ids(result.shared) == ["wide"]
    assert result.moves == () and result.ambiguous == ()


def test_a_brief_whose_title_the_routing_config_leaves_is_never_planned_or_applied(tmp_path):
    d = desk(
        tmp_path,
        CHECKOUT,
        routing=routing_block(unrouted_titles=[r"^PR [\\w.-]+#\\d+: "]),
    )
    write_brief(d.root, "pr-cart", title="PR shop#12: Fix the cart-api")
    write_brief(d.root, "fix-cart", title="Fix the cart-api")

    assert ids(plan(d).moves) == ["fix-cart"]
    assert [c.id for c in routable(d)] == ["fix-cart"]


def test_a_brief_judged_at_its_current_content_is_left_out(tmp_path):
    d = desk(tmp_path, CHECKOUT)
    path = write_brief(d.root, "fix-cart", title="Fix the cart-api")
    first = plan(d).moves[0].brief
    d.decisions.record([(first, GENERIC)])

    assert plan(d).moves == ()

    write_brief(d.root, "fix-cart", title="Fix the cart-api", body="new detail")
    assert path.exists() and ids(plan(d).moves) == ["fix-cart"]


def test_a_brief_in_flight_is_left_out_until_its_copy_ends(tmp_path):
    d = desk(tmp_path, CHECKOUT)
    write_brief(d.root, "fix-cart", title="Fix the cart-api")
    d.ledger.append([copied("fix-cart")])

    assert plan(d).moves == ()
    assert routable(d) == []

    d.ledger.append([copied("fix-cart").ended("settled", "2026-12-02")])
    assert ids(plan(d).moves) == ["fix-cart"]


def test_work_under_way_or_finished_is_never_planned(tmp_path):
    d = desk(tmp_path, CHECKOUT)
    for folder in ("in-progress", "done"):
        write_brief(d.root, f"b-{folder}", title="Fix the cart-api", folder=folder)
    for folder in ("inbox", "ready", "blocked", "parked"):
        write_brief(d.root, f"b-{folder}", title="Fix the cart-api", folder=folder)

    assert sorted(c.id for c in candidates(d.root)) == [
        "b-blocked",
        "b-inbox",
        "b-parked",
        "b-ready",
    ]
    assert sorted(ids(plan(d).moves)) == ["b-blocked", "b-inbox", "b-parked", "b-ready"]


def test_a_held_or_parked_route_takes_nothing(tmp_path):
    parked = route_block("checkout", "{checkout}", terms=["cart-api"], status="parked")
    held = route_block("search", "{search}", terms=["indexer"], hold="freeze")
    d = desk(tmp_path, parked, held)
    write_brief(d.root, "fix-cart", title="Fix the cart-api")
    write_brief(d.root, "fix-index", title="Fix the indexer")

    result = plan(d)

    assert result.moves == () and result.ambiguous == ()
    assert result.generic == 2


def test_only_keeps_one_projects_briefs(tmp_path):
    d = desk(tmp_path, CHECKOUT, SEARCH, routing=routing_block(shared_terms=["router"]))
    write_brief(d.root, "cart", title="Fix the cart-api")
    write_brief(d.root, "index", title="Fix the indexer")
    write_brief(d.root, "both", title="cart-api and indexer")
    write_brief(d.root, "wide", title="Rework the router")

    result = plan(d, only="checkout")

    assert ids(result.moves) == ["cart"]
    assert ids(result.ambiguous) == ["both"]
    assert result.shared == ()


def test_a_terms_less_route_scores_on_the_target_queues_own_terms(tmp_path):
    target = make_queue(tmp_path, "checkout", routing_block(terms=["cart-api"]))
    d = desk_with(tmp_path, route_block("checkout", target))[0]
    write_brief(d.root, "fix-cart", title="Fix the cart-api")

    assert ids(plan(d).moves) == ["fix-cart"]


def test_the_json_plan_names_each_move_with_its_mode_and_scores(tmp_path):
    host = route_block("checkout", "{checkout}", terms=["cart-api"], mode="host")
    d = desk(tmp_path, host, routing=routing_block(shared_terms=["router"]))
    write_brief(d.root, "cart", title="Fix the cart-api")
    write_brief(d.root, "weak", body="touches the cart-api once")
    write_brief(d.root, "wide", title="Rework the router")
    write_brief(d.root, "misc", title="Tidy")

    out = json.loads(json.dumps(plan(d).to_json(d)))

    assert out["moves"] == [
        {
            "id": "cart",
            "status": "ready",
            "title": "Fix the cart-api",
            "project": "checkout",
            "queue_mode": "host",
            "scores": {"checkout": {"points": 3, "terms": ["cart-api"]}},
        }
    ]
    assert [(a["id"], a["project"], a["queue_mode"]) for a in out["ambiguous"]] == [
        ("weak", "", "")
    ]
    assert out["shared"] == ["wide"]
    assert out["generic"] == 2


def test_a_brief_removed_mid_scan_is_skipped(tmp_path):
    d = desk(tmp_path, CHECKOUT)
    write_brief(d.root, "fix-cart", title="Fix the cart-api")
    gone = d.root / "ready" / "gone.md"
    gone.symlink_to(d.root / "ready" / "nowhere.md")

    assert ids(plan(d).moves) == ["fix-cart"]


def decided(d, brief_id: str, verdict: str) -> None:
    brief = InboxBrief.read(d.root / "ready" / f"{brief_id}.md")
    assert brief is not None
    d.decisions.record([(brief, verdict)])


def test_a_brief_decided_for_a_project_is_a_move_there(tmp_path):
    d = desk(tmp_path, CHECKOUT, SEARCH)
    write_brief(d.root, "vague", body="nothing either route scores")
    decided(d, "vague", "search")

    result = plan(d)

    assert ids(result.moves) == ["vague"] and result.moves[0].move_to == "search"
    assert result.ambiguous == () and result.generic == 0


def test_a_decided_move_overrides_what_the_scores_say(tmp_path):
    d = desk(tmp_path, CHECKOUT, SEARCH)
    write_brief(d.root, "split", title="cart-api and indexer")
    decided(d, "split", "checkout")

    result = plan(d)

    assert ids(result.moves) == ["split"] and result.ambiguous == ()
    assert set(result.to_json(d)["moves"][0]["scores"]) == {"checkout", "search"}


def test_a_decided_move_follows_only(tmp_path):
    d = desk(tmp_path, CHECKOUT, SEARCH)
    write_brief(d.root, "vague")
    decided(d, "vague", "search")

    assert plan(d, only="checkout").moves == ()
    assert ids(plan(d, only="search").moves) == ["vague"]


def test_a_decided_move_is_dropped_once_the_brief_changes(tmp_path):
    d = desk(tmp_path, CHECKOUT, SEARCH)
    write_brief(d.root, "vague")
    decided(d, "vague", "search")
    write_brief(d.root, "vague", body="edited")

    result = plan(d)

    assert result.moves == () and result.generic == 1


def test_a_decided_move_waits_while_the_brief_is_in_flight(tmp_path):
    d = desk(tmp_path, CHECKOUT, SEARCH)
    write_brief(d.root, "vague")
    decided(d, "vague", "search")
    d.ledger.append([copied("vague")])

    assert plan(d).moves == ()


def test_generic_and_alerted_verdicts_stay_out_of_the_plan(tmp_path):
    d = desk(tmp_path, CHECKOUT, SEARCH)
    write_brief(d.root, "kept", title="Fix the cart-api")
    write_brief(d.root, "asked", title="cart-api and indexer")
    decided(d, "kept", GENERIC)
    decided(d, "asked", ALERTED)

    result = plan(d)

    assert result.moves == () and result.ambiguous == () and result.generic == 0


def test_a_verdict_for_a_project_no_longer_declared_warns_and_is_undecided(tmp_path, capsys):
    d = desk(tmp_path, CHECKOUT)
    write_brief(d.root, "fix-cart", title="Fix the cart-api")
    decided(d, "fix-cart", "retired")

    result = plan(d)

    assert ids(result.moves) == ["fix-cart"] and result.moves[0].move_to == "checkout"
    assert "route: fix-cart was decided for 'retired', which takes no briefs" in (
        capsys.readouterr().err
    )


def test_a_verdict_for_a_route_that_takes_no_briefs_is_undecided(tmp_path, capsys):
    held = route_block("search", "{search}", terms=["indexer"], hold="freeze")
    d = desk(tmp_path, CHECKOUT, held)
    write_brief(d.root, "vague")
    decided(d, "vague", "search")

    result = plan(d)

    assert result.moves == () and result.generic == 1
    assert "'search', which takes no briefs" in capsys.readouterr().err
