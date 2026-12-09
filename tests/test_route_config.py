import pathlib

import init_queue
import pytest
import route_config
from route_config import Mode, Route, RouteTable, Standing, own_terms, unique_terms

from tests.route_helpers import make_queue, route_block, routing_block


def table_of(tmp_path: pathlib.Path, *tables: str) -> RouteTable:
    return RouteTable.from_queue(make_queue(tmp_path, "source", *tables))


def test_a_queue_without_routing_has_no_routes(tmp_path):
    table = table_of(tmp_path)

    assert table.routes == ()
    assert table.routing.shared_terms == ()
    assert table.routing.judge == ()


def test_a_route_reads_every_field(tmp_path):
    target = make_queue(tmp_path, "checkout")
    table = table_of(
        tmp_path,
        routing_block(shared_terms=["router"], judge="my-judge --flag 'two words'"),
        route_block(
            "checkout",
            target,
            names=["Checkout rewrite"],
            terms=["cart-api"],
            mode="host",
            status="active",
            milestone="m1",
            land="land.sh --now",
            gate="gate.sh",
            refresh="refresh.sh",
        ),
    )

    route = table.find("checkout")

    assert route == Route(
        "checkout",
        target,
        ("Checkout rewrite",),
        ("cart-api",),
        Mode.HOST,
        Standing.ACTIVE,
        "",
        "m1",
        ("land.sh", "--now"),
        ("gate.sh",),
        ("refresh.sh",),
    )
    assert table.routing.shared_terms == ("router",)
    assert table.routing.judge == ("my-judge", "--flag", "two words")


def test_a_route_defaults_to_direct_and_active(tmp_path):
    target = make_queue(tmp_path, "checkout")

    route = table_of(tmp_path, route_block("checkout", target)).routes[0]

    assert (route.mode, route.status, route.hold) == (Mode.DIRECT, Standing.ACTIVE, "")
    assert route.takes_briefs


def test_a_relative_queue_path_is_read_from_the_source_queue(tmp_path):
    target = make_queue(tmp_path, "checkout")
    source = make_queue(tmp_path, "source", route_block("checkout", "../../checkout/.tasks"))

    route = RouteTable.from_queue(source).routes[0]

    assert route.queue.resolve() == target.resolve()


def test_a_home_relative_queue_path_expands(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    target = make_queue(tmp_path, "checkout")

    route = table_of(tmp_path, route_block("checkout", "~/checkout/.tasks")).routes[0]

    assert route.queue == target


def test_terms_fall_back_to_the_target_queues_own_routing_terms(tmp_path):
    target = make_queue(tmp_path, "checkout", routing_block(terms=["cart-api", "PAY-1042"]))

    route = table_of(tmp_path, route_block("checkout", target)).routes[0]

    assert route.terms == ("cart-api", "PAY-1042")
    assert route.words == ("checkout", "cart-api", "PAY-1042")


def test_declared_terms_win_over_the_target_queues_terms(tmp_path):
    target = make_queue(tmp_path, "checkout", routing_block(terms=["from-target"]))

    route = table_of(tmp_path, route_block("checkout", target, terms=["mine"])).routes[0]

    assert route.terms == ("mine",)


def test_an_empty_terms_list_is_declared_not_absent(tmp_path):
    target = make_queue(tmp_path, "checkout", routing_block(terms=["from-target"]))

    route = table_of(tmp_path, route_block("checkout", target, terms=[])).routes[0]

    assert route.terms == ()


def test_a_target_without_a_readable_config_declares_no_terms(tmp_path):
    assert own_terms(tmp_path / "missing") == ()
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "tasks.toml").write_text("not = [valid")

    assert own_terms(broken) == ()


def test_the_target_queues_non_string_terms_are_dropped(tmp_path):
    target = make_queue(tmp_path, "checkout")
    config = target / "tasks.toml"
    config.write_text(config.read_text() + '\n[routing]\nterms = ["ok", 3]\n')

    assert own_terms(target) == ("ok",)


def test_words_ignore_case_and_keep_the_first_spelling(tmp_path):
    target = make_queue(tmp_path, "checkout")

    route = table_of(
        tmp_path, route_block("checkout", target, names=["Checkout"], terms=["API", "api"])
    ).routes[0]

    assert route.words == ("checkout", "API")
    assert unique_terms(["a", "A", "b"]) == ("a", "b")


MALFORMED = {
    "no project": 'queue = "{q}"',
    "no queue": 'project = "x"',
    "queue is not a string": 'project = "x"\nqueue = 4',
    "unknown mode": 'project = "x"\nqueue = "{q}"\nmode = "teleport"',
    "unknown status": 'project = "x"\nqueue = "{q}"\nstatus = "asleep"',
    "terms not a list": 'project = "x"\nqueue = "{q}"\nterms = "cart"',
    "blank term": 'project = "x"\nqueue = "{q}"\nterms = ["ok", " "]',
    "names with a number": 'project = "x"\nqueue = "{q}"\nnames = [1]',
    "unbalanced quote in land": 'project = "x"\nqueue = "{q}"\nland = "run \'oops"',
}


@pytest.mark.parametrize("row", MALFORMED.values(), ids=MALFORMED.keys())
def test_a_malformed_route_is_skipped_with_a_warning_and_the_rest_survive(tmp_path, capsys, row):
    target = make_queue(tmp_path, "checkout")
    table = table_of(
        tmp_path,
        "[[route]]\n" + row.format(q=target),
        route_block("checkout", target),
    )

    assert [r.project for r in table.routes] == ["checkout"]
    assert "skipping [[route]] number 1" in capsys.readouterr().err


def test_a_route_back_into_the_source_queue_is_skipped(tmp_path, capsys):
    source = make_queue(tmp_path, "source", route_block("self", "."))

    assert RouteTable.from_queue(source).routes == ()
    assert "queue being routed from" in capsys.readouterr().err


def test_a_project_declared_twice_keeps_the_first(tmp_path, capsys):
    first, second = make_queue(tmp_path, "a"), make_queue(tmp_path, "b")

    table = table_of(tmp_path, route_block("x", first), route_block("x", second))

    assert [r.queue for r in table.routes] == [first]
    assert "declared twice" in capsys.readouterr().err


def test_a_malformed_routing_section_is_ignored_with_a_warning(tmp_path, capsys):
    target = make_queue(tmp_path, "checkout")

    table = table_of(tmp_path, 'routing = ["x"]', route_block("checkout", target))
    assert table.routing.shared_terms == ()

    table = table_of(
        tmp_path / "again", routing_block(judge="run 'oops"), route_block("checkout", target)
    )
    assert table.routing.judge == ()
    assert "ignoring [routing]" in capsys.readouterr().err
    assert len(table.routes) == 1


def test_an_unreadable_tasks_toml_yields_no_routes_with_a_warning(tmp_path, capsys):
    source = make_queue(tmp_path, "source")
    (source / "tasks.toml").write_text("not = [valid")

    assert RouteTable.from_queue(source).routes == ()
    assert "cannot read" in capsys.readouterr().err


def milestoned_queue(tmp_path: pathlib.Path, name: str, ids: tuple[str, ...]) -> pathlib.Path:
    """A queue whose project file lists `ids` as its milestones."""
    docs = tmp_path / name / "docs"
    docs.mkdir(parents=True)
    (docs / "milestones.toml").write_text("".join(f"[milestone.{i}]\ntitle = '{i}'\n" for i in ids))
    return init_queue.init_queue(
        tmp_path / name / ".tasks", name=name, milestones="docs/milestones.toml"
    )


def test_a_milestone_the_target_queue_lists_is_kept(tmp_path, capsys):
    target = milestoned_queue(tmp_path, "checkout", ("m1", "m2"))

    route = table_of(tmp_path, route_block("checkout", target, milestone="m2")).routes[0]

    assert route.milestone == "m2"
    assert capsys.readouterr().err == ""


def test_a_milestone_the_target_queue_does_not_list_is_dropped_with_a_warning(tmp_path, capsys):
    target = milestoned_queue(tmp_path, "checkout", ("m1",))

    route = table_of(tmp_path, route_block("checkout", target, milestone="parallel")).routes[0]

    assert route.milestone == ""
    assert "milestone 'parallel' is not in the milestones file" in capsys.readouterr().err


def test_a_milestone_is_kept_when_the_target_queue_declares_no_milestones(tmp_path):
    target = make_queue(tmp_path, "checkout")

    route = table_of(tmp_path, route_block("checkout", target, milestone="m1")).routes[0]

    assert route.milestone == "m1"


def test_a_milestone_is_kept_when_the_target_milestones_file_cannot_be_read(tmp_path):
    target = milestoned_queue(tmp_path, "checkout", ("m1",))
    (tmp_path / "checkout" / "docs" / "milestones.toml").write_text("not = [valid")

    route = table_of(tmp_path, route_block("checkout", target, milestone="m9")).routes[0]

    assert route.milestone == "m9"


@pytest.mark.parametrize("error", [OSError("unreadable"), ValueError("bad value")])
def test_a_milestone_is_kept_when_reading_the_target_milestones_raises_os_or_value_error(
    tmp_path, monkeypatch, error
):
    target = make_queue(tmp_path, "checkout")

    def unreadable(_queue):
        raise error

    monkeypatch.setattr(route_config, "milestone_titles", unreadable)

    route = table_of(tmp_path, route_block("checkout", target, milestone="m1")).routes[0]

    assert route.milestone == "m1"


def test_commands_expand_a_home_relative_word_and_run_from_land_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    target = make_queue(tmp_path, "checkout")

    route = table_of(
        tmp_path,
        route_block("checkout", target, land="~/bin/land --now", gate="~/bin/gate", land_dir=".."),
    ).routes[0]

    assert route.land == (f"{tmp_path}/bin/land", "--now")
    assert route.gate == (f"{tmp_path}/bin/gate",)
    assert route.step_dir == target / ".."


def test_commands_run_in_the_queue_unless_land_dir_says_otherwise(tmp_path):
    target = make_queue(tmp_path, "checkout")

    assert table_of(tmp_path, route_block("checkout", target)).routes[0].step_dir == target


def test_unrouted_titles_match_a_title_by_regex(tmp_path):
    target = make_queue(tmp_path, "checkout")

    table = table_of(
        tmp_path,
        routing_block(unrouted_titles=[r"^PR [\\w.-]+#\\d+: "]),
        route_block("checkout", target),
    )

    assert table.routing.leaves("PR repo#12: fix the thing")
    assert not table.routing.leaves("Fix the PR repo#12 thing")


def test_no_unrouted_titles_leaves_every_brief_routable(tmp_path):
    assert not table_of(tmp_path).routing.leaves("PR repo#12: fix the thing")


def test_an_unrouted_title_that_is_not_a_regex_ignores_routing_with_a_warning(tmp_path, capsys):
    table = table_of(tmp_path, routing_block(unrouted_titles=["(oops"]))

    assert table.routing.unrouted_titles == ()
    assert "ignoring [routing]" in capsys.readouterr().err


def test_parked_and_held_routes_take_no_briefs(tmp_path):
    a, b, c = (make_queue(tmp_path, n) for n in "abc")
    table = table_of(
        tmp_path,
        route_block("live", a),
        route_block("asleep", b, status="parked"),
        route_block("frozen", c, hold="migration in flight"),
    )

    assert [r.project for r in table.takers] == ["live"]
    assert table.find("asleep").refusal() == "asleep takes no briefs: it is parked"
    assert table.find("frozen").refusal() == "frozen takes no briefs: migration in flight"
    assert table.find("nobody") is None


def test_a_route_to_a_directory_that_is_not_a_queue_is_skipped(tmp_path, capsys):
    (tmp_path / "plain").mkdir()

    assert table_of(tmp_path, route_block("x", tmp_path / "plain")).routes == ()
    assert "queue is not a queue" in capsys.readouterr().err
