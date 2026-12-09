import io
import json
import subprocess
import tomllib

import pytest
from route import main
from route_config import Lifecycle, Route, RouteTable
from route_home import destination, milestone_ids
from route_session import fold
from route_state import Desk
from route_write import set_route

from tests.route_helpers import desk_with, make_queue, route_block, write_brief
from tests.test_git_sync import git

CART = route_block("cart", "{cart}", names=["Checkout"], terms=["cart-api"])
SESSION = "sess-1"


@pytest.fixture(autouse=True)
def _session_homes(tmp_path, monkeypatch):
    """Bindings and session queues land under tmp_path, never in the real ~/.claude-tasks."""
    monkeypatch.setenv("CLAUDE_TASKS_SESSIONS", str(tmp_path / "bindings"))
    monkeypatch.setenv("CLAUDE_TASKS_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def cli(root, *argv) -> int:
    return main(list(argv), root=root)


def out_json(capsys) -> dict:
    return json.loads(capsys.readouterr().out)


def routes_of(root) -> RouteTable:
    return RouteTable.from_queue(root)


def linked(tmp_path, capsys, slug="spike"):
    """A desk routing to cart, and a session project `slug` linked to it for SESSION."""
    desk, queues = desk_with(tmp_path, CART, targets=["cart"])
    assert cli(desk.root, "link-session", slug, "--session", SESSION) == 0
    capsys.readouterr()
    return desk, queues["cart"]


def test_set_route_appends_a_route_and_keeps_the_rest_of_the_file(tmp_path):
    root = make_queue(tmp_path, "source", "# keep me\n")

    set_route(root, "spike", {"queue": "/q", "lifecycle": "session"})

    text = (root / "tasks.toml").read_text()
    assert "# keep me" in text
    assert tomllib.loads(text)["route"] == [
        {"project": "spike", "queue": "/q", "lifecycle": "session"}
    ]


def test_set_route_updates_one_routes_keys_and_leaves_its_neighbours(tmp_path):
    cart, other = make_queue(tmp_path, "cart"), make_queue(tmp_path, "other")
    root = make_queue(
        tmp_path,
        "source",
        route_block("cart", cart, names=["Checkout"]) + "# about other\n",
        route_block("other", other),
    )

    set_route(root, "cart", {"lifecycle": "session", "session": SESSION, "queue": str(other)})

    rows = {r["project"]: r for r in tomllib.loads((root / "tasks.toml").read_text())["route"]}
    assert rows["cart"]["session"] == SESSION and rows["cart"]["names"] == ["Checkout"]
    assert rows["other"] == {"project": "other", "queue": str(other)}
    assert "# about other" in (root / "tasks.toml").read_text()


def test_a_table_the_text_scan_cuts_short_is_not_taken_for_the_route_asked_for(tmp_path):
    """A header-shaped line inside a multi-line string ends the scanned table early, mid-string."""
    root = make_queue(tmp_path, "source")
    config = root / "tasks.toml"
    config.write_text(
        config.read_text()
        + '\n[[route]]\nproject = "b"\nqueue = "/b"\nnote = """\n[x]\n"""\n\n'
        + '[[route]]\nproject = "a"\nqueue = "/old"\n'
    )

    set_route(root, "a", {"queue": "/new"})

    rows = {r["project"]: r for r in tomllib.loads(config.read_text())["route"]}
    assert rows["a"]["queue"] == "/new"
    assert rows["b"] == {"project": "b", "queue": "/b", "note": "[x]\n"}
    assert len(tomllib.loads(config.read_text())["route"]) == 2


def test_set_route_refuses_and_writes_nothing_when_the_edit_does_not_round_trip(tmp_path):
    """The key's text sits inside a multi-line string, so rewriting that line never sets the key."""
    root = make_queue(tmp_path, "source")
    config = root / "tasks.toml"
    config.write_text(
        config.read_text() + '\n[[route]]\nproject = "a"\nnote = """\nqueue = old\n"""\n'
    )
    before = config.read_text()

    with pytest.raises(ValueError, match=r"route: writing \['queue'\] for a did not round-trip"):
        set_route(root, "a", {"queue": "/new"})

    assert config.read_text() == before


def test_a_milestones_file_that_cannot_be_read_lists_no_milestones(tmp_path):
    queue = make_queue(tmp_path, "cart")
    (queue.parent / "milestones.toml").write_text("# no milestone tables\n")
    (queue / "tasks.toml").write_text(
        (queue / "tasks.toml").read_text() + '\nmilestones = "milestones.toml"\n'
    )

    assert milestone_ids(queue) == []


def test_which_still_names_the_queue_when_its_milestones_file_is_unreadable(tmp_path, capsys):
    desk, queues = desk_with(tmp_path, CART, targets=["cart"])
    cart = queues["cart"]
    (cart / "tasks.toml").write_text(
        (cart / "tasks.toml").read_text() + '\nmilestones = "missing.toml"\n'
    )

    assert cli(desk.root, "which", "Fix cart-api", "--text", "the cart-api again") == 0

    shown = out_json(capsys)
    assert shown["queue"] == str(cart) and shown["milestones"] == []


def test_the_destination_of_a_queue_in_a_repository_is_its_place_in_the_given_worktree(tmp_path):
    repo, worktree = tmp_path / "repo", tmp_path / "worktree"
    queue = make_queue(repo, "shop")
    git(repo, "init", "-q")

    assert destination(Route("shop", queue), worktree) == worktree / "shop" / ".tasks"
    assert destination(Route("shop", queue), None) == queue


@pytest.mark.parametrize(
    "failure",
    [OSError("no interpreter"), subprocess.TimeoutExpired("fold", 1)],
    ids=["oserror", "timeout"],
)
def test_a_fold_that_cannot_run_is_reported_and_keeps_the_session_project(
    tmp_path, capsys, monkeypatch, failure
):
    desk, _ = linked(tmp_path, capsys)
    route = routes_of(desk.root).find("spike")
    capsys.readouterr()

    def run(*args, **kwargs):
        raise failure

    monkeypatch.setattr(subprocess, "run", run)

    assert fold(route) is False
    assert cli(desk.root, "end-session", "--session", SESSION) == 0

    seen = capsys.readouterr()
    assert seen.out == ""
    assert seen.err.count(f"route: folding spike ({route.queue}) failed: {failure}") == 2
    assert routes_of(desk.root).find("spike").lifecycle is Lifecycle.SESSION


def test_a_session_route_reads_its_lifecycle_and_takes_no_briefs(tmp_path):
    spike = make_queue(tmp_path, "spike")
    desk, _ = desk_with(tmp_path, route_block("spike", spike, lifecycle="session", session=SESSION))

    route = desk.table.find("spike")

    assert route.lifecycle is Lifecycle.SESSION and route.session == SESSION
    assert not route.takes_briefs and not route.files_handoffs
    assert desk.table.owned_by(SESSION) == (route,) and desk.table.owned_by("other") == ()


def test_a_session_route_without_its_session_is_skipped(tmp_path, capsys):
    spike = make_queue(tmp_path, "spike")

    desk, _ = desk_with(tmp_path, route_block("spike", spike, lifecycle="session"))

    assert desk.table.routes == ()
    assert "needs the session that owns it" in capsys.readouterr().err


def test_a_held_route_still_files_handoffs(tmp_path):
    cart = make_queue(tmp_path, "cart")

    desk, _ = desk_with(tmp_path, route_block("cart", cart, hold="misfiled"))

    route = desk.table.find("cart")
    assert route.files_handoffs and not route.takes_briefs


def test_plan_never_routes_a_brief_into_a_session_project(tmp_path, capsys):
    desk, _ = linked(tmp_path, capsys)
    write_brief(desk.root, "b1", title="Fix the spike")
    capsys.readouterr()

    assert cli(desk.root, "plan") == 0

    shown = out_json(capsys)
    assert shown["moves"] == [] and shown["ambiguous"] == [] and shown["generic"] == 1


def test_which_names_the_queue_a_sessions_work_files_into(tmp_path, capsys):
    desk, queues = desk_with(tmp_path, CART, targets=["cart"])
    cart = queues["cart"]
    milestones = cart.parent / "milestones.toml"
    milestones.write_text('[milestone.m1]\ntitle = "One"\n')
    (cart / "tasks.toml").write_text(
        (cart / "tasks.toml").read_text() + '\nmilestones = "milestones.toml"\n'
    )

    assert cli(desk.root, "which", "Fix cart-api", "--text", "the cart-api again") == 0

    shown = out_json(capsys)
    assert shown["project"] == "cart" and shown["queue"] == str(cart)
    assert shown["queue_mode"] == "direct" and shown["milestones"] == ["m1"]
    assert shown["scores"]["cart"]["terms"] == ["cart", "cart-api"]


def test_which_names_nothing_when_no_route_scores(tmp_path, capsys):
    desk, _ = desk_with(tmp_path, CART, targets=["cart"])

    assert cli(desk.root, "which", "Tidy the docs") == 0

    shown = out_json(capsys)
    assert shown["project"] == "" and shown["queue"] == "" and shown["scores"] == {}


def test_which_reads_the_items_text_from_stdin(tmp_path, capsys, monkeypatch):
    desk, _ = desk_with(tmp_path, CART, targets=["cart"])
    monkeypatch.setattr("sys.stdin", io.StringIO("the Checkout page calls cart-api"))

    assert cli(desk.root, "which", "Session", "--text", "-") == 0

    assert out_json(capsys)["project"] == "cart"


def test_which_files_a_session_into_its_own_project_whatever_it_scores(tmp_path, capsys):
    desk, _ = linked(tmp_path, capsys)

    assert cli(desk.root, "which", "Fix cart-api", "--session", SESSION) == 0
    mine = out_json(capsys)
    assert cli(desk.root, "which", "Fix cart-api", "--session", "someone-else") == 0
    theirs = out_json(capsys)

    assert mine["project"] == "spike" and theirs["project"] == "cart"


def test_which_works_from_the_session_queue_it_resolves_to(tmp_path, capsys):
    desk, _ = linked(tmp_path, capsys)
    session_queue = routes_of(desk.root).find("spike").queue

    assert cli(session_queue, "which", "Anything", "--session", SESSION) == 0

    assert out_json(capsys)["project"] == "spike"


def test_which_gives_a_parked_session_project_no_claim_on_the_session(tmp_path, capsys):
    desk, _ = linked(tmp_path, capsys)
    set_route(desk.root, "spike", {"status": "parked"})

    assert cli(desk.root, "which", "Anything", "--session", SESSION) == 0

    assert out_json(capsys)["project"] == ""


def test_link_session_makes_the_queue_the_route_and_the_binding(tmp_path, capsys):
    desk, _ = desk_with(tmp_path, CART, targets=["cart"])
    assert cli(desk.root, "link-session", "spike", "--session", SESSION) == 0

    route = routes_of(desk.root).find("spike")
    assert route.queue == tmp_path / "home" / "queues" / "spike"
    assert route.lifecycle is Lifecycle.SESSION and route.session == SESSION
    session = tomllib.loads((route.queue / "tasks.toml").read_text())["session"]
    assert session == {"id": SESSION, "lifecycle": "session", "fold_to": str(desk.root.resolve())}
    binding = tomllib.loads((tmp_path / "bindings" / f"{SESSION}.toml").read_text())
    assert binding["root"] == str(route.queue.resolve())
    assert capsys.readouterr().out.strip() == str(tmp_path / "bindings" / f"{SESSION}.toml")


def test_link_session_again_for_the_same_session_changes_nothing(tmp_path, capsys):
    desk, _ = linked(tmp_path, capsys)
    before = (desk.root / "tasks.toml").read_text()

    assert cli(desk.root, "link-session", "spike", "--session", SESSION) == 0

    assert (desk.root / "tasks.toml").read_text() == before


def test_link_session_refuses_a_slug_that_is_a_standing_route_and_leaves_it_alone(tmp_path, capsys):
    desk, queues = desk_with(tmp_path, CART, targets=["cart"])
    before = (desk.root / "tasks.toml").read_text()

    assert cli(desk.root, "link-session", "cart", "--session", SESSION) == 1

    assert "already a standing route" in capsys.readouterr().err
    assert (desk.root / "tasks.toml").read_text() == before
    assert routes_of(desk.root).find("cart").queue == queues["cart"]
    assert not (tmp_path / "home" / "queues" / "cart").exists()


def test_link_session_refuses_a_slug_another_session_holds_before_making_a_queue(tmp_path, capsys):
    desk, _ = linked(tmp_path, capsys)
    capsys.readouterr()

    assert (
        cli(
            desk.root,
            "link-session",
            "spike",
            "--session",
            "other",
            "--queue",
            str(tmp_path / "new"),
        )
        == 1
    )

    assert "already a session route" in capsys.readouterr().err
    assert not (tmp_path / "new").exists()


def test_link_session_refuses_a_queue_another_session_owns(tmp_path, capsys):
    desk, _ = linked(tmp_path, capsys)
    owned = routes_of(desk.root).find("spike").queue

    assert cli(desk.root, "link-session", "rival", "--session", "other", "--queue", str(owned)) == 1

    assert "is bound to session" in capsys.readouterr().err
    assert routes_of(desk.root).find("rival") is None
    assert routes_of(desk.root).find("spike").session == SESSION


def test_link_session_adopts_a_queue_with_no_session_table(tmp_path, capsys):
    desk, _ = desk_with(tmp_path)
    adopted = make_queue(tmp_path, "adopted")

    assert (
        cli(desk.root, "link-session", "spike", "--session", SESSION, "--queue", str(adopted)) == 0
    )

    assert "had no [session] table" in capsys.readouterr().err
    assert tomllib.loads((adopted / "tasks.toml").read_text())["session"]["id"] == SESSION
    assert routes_of(desk.root).find("spike").queue == adopted


def test_link_session_needs_a_session(tmp_path, capsys):
    desk, _ = desk_with(tmp_path)

    assert cli(desk.root, "link-session", "spike") == 1

    assert "needs --session" in capsys.readouterr().err


def test_end_session_folds_the_sessions_briefs_and_marks_the_route_folded(tmp_path, capsys):
    desk, _ = linked(tmp_path, capsys)
    session_queue = routes_of(desk.root).find("spike").queue
    write_brief(session_queue, "kept", title="Spike work")
    capsys.readouterr()

    assert cli(desk.root, "end-session", "--session", SESSION) == 0

    assert capsys.readouterr().out.strip() == "folded spike"
    assert (desk.root / "ready" / "kept.md").exists()
    assert routes_of(desk.root).find("spike").lifecycle is Lifecycle.FOLDED
    assert not (tmp_path / "bindings" / f"{SESSION}.toml").exists()


def test_end_session_leaves_another_sessions_project_alone(tmp_path, capsys):
    desk, _ = linked(tmp_path, capsys)
    capsys.readouterr()

    assert cli(desk.root, "end-session", "--session", "other") == 0

    assert capsys.readouterr().out == ""
    assert routes_of(desk.root).find("spike").lifecycle is Lifecycle.SESSION


def test_end_session_reports_a_failed_fold_and_keeps_the_project(tmp_path, capsys):
    desk, _ = linked(tmp_path, capsys)
    session_queue = routes_of(desk.root).find("spike").queue
    (session_queue / "tasks.toml").write_text('name = "spike"\n')
    capsys.readouterr()

    assert cli(desk.root, "end-session", "--session", SESSION) == 0

    seen = capsys.readouterr()
    assert seen.out == "" and "fold_session.py" in seen.err
    assert routes_of(desk.root).find("spike").lifecycle is Lifecycle.SESSION


def test_end_session_runs_from_the_session_queue_too(tmp_path, capsys):
    desk, _ = linked(tmp_path, capsys)
    session_queue = routes_of(desk.root).find("spike").queue
    capsys.readouterr()

    assert cli(session_queue, "end-session", "--session", SESSION) == 0

    assert capsys.readouterr().out.strip() == "folded spike"
    assert Desk.of(desk.root).table.find("spike").lifecycle is Lifecycle.FOLDED
