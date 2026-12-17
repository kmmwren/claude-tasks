import json

import pytest
import requirements_check
import route_apply
from route_apply import (
    ApplyConflict,
    apply,
    apply_each,
    commit_source,
    land_routes,
    pointer_text,
    settle,
    settle_quietly,
)
from route_landing import Landing
from route_state import POINTERS, Refused, RouteNotCommitted, RouteRow

from tests.route_helpers import (
    SEARCH,
    desk_routing_to,
    desk_with,
    make_queue,
    publish,
    published_root_queue,
    route_block,
    routing_block,
    write_brief,
)
from tests.test_git_sync import committed_files, git

CART = route_block("cart", "{cart}", terms=["cart-api"])


def cart_desk(tmp_path, **fields):
    """A source queue with one non-git target, so a copy is written but never lands."""
    block = route_block("cart", "{cart}", terms=["cart-api"], **fields)
    desk, queues = desk_with(tmp_path, block, targets=["cart"])
    return desk, queues["cart"]


def events(desk) -> list[tuple[str, str]]:
    return [(r.id, r.event) for r in desk.ledger.rows()]


def test_apply_copies_the_brief_and_records_the_route_but_keeps_the_source(tmp_path):
    desk, cart = cart_desk(tmp_path)
    source = write_brief(desk.root, "b1", body="touches the cart-api")

    written = apply(desk, "cart", ["b1"])

    assert written == [cart / "ready" / "b1.md"]
    assert "routed from ready/b1.md into project cart" in written[0].read_text()
    assert source.exists() and not (desk.root / POINTERS / "b1.md").exists()
    row = desk.ledger.rows()[0]
    assert (row.id, row.source, row.project, row.to, row.event) == (
        "b1",
        "ready/b1.md",
        "cart",
        str(written[0]),
        "copied",
    )


def test_apply_moves_only_the_briefs_it_is_given(tmp_path):
    desk, cart = cart_desk(tmp_path)
    write_brief(desk.root, "b1")
    write_brief(desk.root, "b2")

    apply(desk, "cart", ["b2"])

    assert not (cart / "ready" / "b1.md").exists()
    assert [r.id for r in desk.ledger.rows()] == ["b2"]


def test_apply_refuses_a_project_the_queue_does_not_declare(tmp_path):
    desk, _ = cart_desk(tmp_path)
    write_brief(desk.root, "b1")

    with pytest.raises(Refused, match="no route for project 'nope'"):
        apply(desk, "nope", ["b1"])

    assert desk.ledger.rows() == []


def test_apply_refuses_a_route_that_takes_no_briefs(tmp_path):
    desk, cart = cart_desk(tmp_path, hold="freeze until the migration")
    write_brief(desk.root, "b1")

    with pytest.raises(Refused, match="cart takes no briefs: freeze until the migration"):
        apply(desk, "cart", ["b1"])

    assert not (cart / "ready" / "b1.md").exists()


def test_apply_refuses_an_in_progress_brief_and_leaves_it_where_it_is(tmp_path):
    desk, cart = cart_desk(tmp_path)
    write_brief(desk.root, "live", folder="in-progress")

    with pytest.raises(Refused, match="'live' .*in-progress and done never move"):
        apply(desk, "cart", ["live"])

    assert desk.ledger.rows() == []
    assert not (cart / "in-progress" / "live.md").exists()


def test_a_brief_already_in_flight_is_refused_not_copied_twice(tmp_path):
    desk, _ = cart_desk(tmp_path)
    write_brief(desk.root, "b1")
    apply(desk, "cart", ["b1"])

    with pytest.raises(Refused, match="'b1' \\(its copy is already in flight\\)"):
        apply(desk, "cart", ["b1"])

    assert len(desk.ledger.rows()) == 1


def test_apply_refuses_an_unknown_id_by_name_and_copies_nothing(tmp_path):
    desk, cart = cart_desk(tmp_path)
    write_brief(desk.root, "b1")

    with pytest.raises(Refused, match="'ghost' \\(no such brief"):
        apply(desk, "cart", ["ghost"])

    assert desk.ledger.rows() == []
    assert not (cart / "ready" / "ghost.md").exists()


def test_apply_refuses_ids_zsh_passed_as_one_word(tmp_path):
    desk, cart = cart_desk(tmp_path)
    write_brief(desk.root, "b1")
    write_brief(desk.root, "b2")

    with pytest.raises(Refused, match="'b1 b2' \\(no such brief"):
        apply(desk, "cart", ["b1 b2"])

    assert desk.ledger.rows() == [] and not (cart / "ready" / "b1.md").exists()


def test_apply_with_one_valid_and_one_unknown_id_copies_neither(tmp_path):
    desk, cart = cart_desk(tmp_path)
    write_brief(desk.root, "b1")

    with pytest.raises(Refused) as raised:
        apply(desk, "cart", ["b1", "ghost"])

    assert "'ghost'" in str(raised.value) and "'b1'" not in str(raised.value)
    assert desk.ledger.rows() == []
    assert not (cart / "ready" / "b1.md").exists()


def test_apply_names_every_id_it_will_not_route_and_why(tmp_path):
    desk, _ = desk_with(
        tmp_path, CART, routing=routing_block(unrouted_titles=["^PR "]), targets=["cart"]
    )
    write_brief(desk.root, "flying")
    write_brief(desk.root, "pr", title="PR x#1: y")
    apply(desk, "cart", ["flying"])

    with pytest.raises(Refused) as raised:
        apply(desk, "cart", ["flying", "pr", "ghost", "ghost"])

    message = str(raised.value)
    assert message.startswith("will not route 3 of 3 requested id(s): ")
    assert "'flying' (its copy is already in flight)" in message
    assert "'pr' (its title is left unrouted by [routing] unrouted_titles)" in message
    assert "'ghost' (no such brief" in message


def test_a_conflicting_copy_fails_that_brief_and_still_copies_the_rest(tmp_path):
    desk, cart = cart_desk(tmp_path)
    write_brief(desk.root, "b1")
    write_brief(desk.root, "b2")
    theirs = write_brief(cart, "b1", body="the project's own b1")

    with pytest.raises(ApplyConflict) as raised:
        apply(desk, "cart", ["b1", "b2"])

    assert list(raised.value.failed) == ["b1"]
    assert (cart / "ready" / "b2.md").exists()
    assert "the project's own b1" in theirs.read_text()
    assert [r.id for r in desk.ledger.rows()] == ["b2"]


def test_a_copy_an_earlier_run_wrote_without_recording_is_recorded_now(tmp_path):
    desk, cart = cart_desk(tmp_path)
    write_brief(desk.root, "b1")
    apply(desk, "cart", ["b1"])
    desk.ledger.log.write_text("")

    assert apply(desk, "cart", ["b1"]) == []

    assert [r.id for r in desk.ledger.rows()] == ["b1"]
    assert (cart / "ready" / "b1.md").exists()


def test_apply_each_reports_every_brief_that_did_not_move_and_goes_on(tmp_path, capsys):
    desk, _ = cart_desk(tmp_path)
    write_brief(desk.root, "b1")
    write_brief(desk.root, "b2")

    failed = apply_each(desk, {"nope": ["b1"], "cart": ["b2"]})

    assert list(failed) == ["b1"] and failed["b1"].startswith("nope: Refused:")
    assert [r.id for r in desk.ledger.rows()] == ["b2"]
    assert "route: could not apply b1" in capsys.readouterr().err


def test_apply_each_names_a_conflict_with_its_project(tmp_path):
    desk, cart = cart_desk(tmp_path)
    write_brief(desk.root, "b1")
    write_brief(cart, "b1", body="theirs")

    failed = apply_each(desk, {"cart": ["b1"]})

    assert failed["b1"].startswith("cart: FileExistsError:")


def test_apply_without_commit_writes_the_copy_and_publishes_nothing(tmp_path):
    target = published_root_queue(tmp_path)
    desk = desk_routing_to(tmp_path, target)
    write_brief(desk.root, "b1", body="shop work")

    apply(desk, "shop", ["b1"], commit=False)

    assert (target / "ready" / "b1.md").exists()
    assert "ready/b1.md" not in committed_files(target, "origin/main")
    assert events(desk) == [("b1", "copied")]


def test_apply_to_a_published_queue_settles_the_brief_at_once(tmp_path):
    target = published_root_queue(tmp_path)
    desk = desk_routing_to(tmp_path, target)
    write_brief(desk.root, "b1", body="shop work", tags=[])

    apply(desk, "shop", ["b1"])

    assert "ready/b1.md" in committed_files(target, "origin/main")
    assert not (desk.root / "ready" / "b1.md").exists()
    assert events(desk) == [("b1", "copied"), ("b1", "settled")]
    pointer = (desk.root / POINTERS / "b1.md").read_text()
    assert "routed-to: shop" in pointer
    assert pointer.rstrip().endswith("/blob/main/ready/b1.md")


def test_apply_to_an_unpublished_queue_says_so_and_waits_for_land(tmp_path, capsys):
    desk, cart = cart_desk(tmp_path)
    write_brief(desk.root, "b1")

    apply(desk, "cart", ["b1"])

    assert "route: cart did not publish b1; the next land retries" in capsys.readouterr().err
    assert desk.ledger.pending()[0].id == "b1"


def test_a_source_in_no_repository_has_nothing_to_commit(tmp_path):
    root = make_queue(tmp_path, "plain")

    assert commit_source("m", [root / "ready" / "b1.md"], root) is True


def test_a_source_commit_names_paths_relative_to_the_source(tmp_path, monkeypatch):
    source = published_root_queue(tmp_path, "src")
    seen = []
    monkeypatch.setattr(
        route_apply.git_sync,
        "sync_commit_and_push",
        lambda message, root, ids=(), paths=(): seen.append(list(paths)) or True,
    )

    commit_source("m", [source / "ready" / "gone.md", source / ".routing" / "routed.jsonl"], source)

    assert seen == [["ready/gone.md", ".routing/routed.jsonl"]]


def test_settling_a_git_source_commits_the_deleted_brief_and_the_pointer(tmp_path):
    target = published_root_queue(tmp_path, "shop")
    source = published_root_queue(tmp_path, "src")
    config = source / "tasks.toml"
    config.write_text(config.read_text() + "\n" + route_block("shop", target, terms=["shop"]))
    brief = write_brief(source, "b1", body="shop work", folder="parked")
    brief.write_text(
        brief.read_text().replace(
            "status: parked", "parked_reason: waiting\nstatus: parked\nrevisit: 2027-01-01"
        )
    )
    git(source, "add", "-A")
    git(source, "commit", "-qm", "park b1")
    desk = route_apply.Desk.of(source)

    apply(desk, "shop", ["b1"])

    assert not brief.exists()
    shipped = committed_files(source)
    assert "parked/b1.md" not in shipped
    assert f"{POINTERS}/b1.md" in shipped and ".routing/routed.jsonl" in shipped
    assert git(source, "status", "--porcelain", "--", "parked", POINTERS).stdout == ""


def test_a_pointer_carries_the_requirements_of_the_brief_it_replaces(tmp_path):
    target = published_root_queue(tmp_path)
    row = RouteRow("b1", "ready/b1.md", "shop", str(target / "ready" / "b1.md"), "2026-12-01")
    landing = Landing(target, "origin/main", "https://example.com/shop")

    text = pointer_text(row, landing, ["A-R001", "A-R002"])

    assert "requirements: [A-R001, A-R002]\n" in text
    assert "routed-on: 2026-12-01" in text
    assert "requirements" not in pointer_text(row, landing, [])


def test_a_brief_finished_in_its_source_closes_its_route_without_a_pointer(tmp_path):
    desk, _ = cart_desk(tmp_path)
    brief = write_brief(desk.root, "b1")
    apply(desk, "cart", ["b1"])
    brief.rename(desk.root / "done" / "b1.md")

    assert settle(desk) == []

    assert events(desk) == [("b1", "copied"), ("b1", "closed")]
    assert desk.ledger.pending() == [] and not (desk.root / POINTERS).exists()


def test_a_closing_the_source_will_not_commit_is_rolled_back(tmp_path, monkeypatch):
    desk, _ = cart_desk(tmp_path)
    brief = write_brief(desk.root, "b1")
    apply(desk, "cart", ["b1"])
    brief.rename(desk.root / "done" / "b1.md")
    monkeypatch.setattr(route_apply, "commit_source", lambda *a, **k: False)

    with pytest.raises(RouteNotCommitted, match="did not commit the closing"):
        settle(desk)

    assert events(desk) == [("b1", "copied")]


def test_a_settle_the_source_will_not_commit_restores_the_brief_and_the_ledger(
    tmp_path, monkeypatch
):
    target = published_root_queue(tmp_path)
    desk = desk_routing_to(tmp_path, target)
    brief = write_brief(desk.root, "b1", body="shop work")
    apply(desk, "shop", ["b1"], commit=False)
    desk.ledger.append([])
    git(target, "add", "-A")
    git(target, "commit", "-qm", "copy")
    git(target, "push", "-q", "origin", "main")
    before = brief.read_text()
    monkeypatch.setattr(route_apply, "commit_source", lambda *a, **k: False)

    with pytest.raises(RouteNotCommitted, match="sources restored"):
        settle(desk)

    assert brief.read_text() == before
    assert not (desk.root / POINTERS / "b1.md").exists()
    assert events(desk) == [("b1", "copied")]
    assert settle_quietly(desk) == []


def test_settle_does_nothing_while_the_copy_has_not_landed(tmp_path):
    desk, _ = cart_desk(tmp_path)
    brief = write_brief(desk.root, "b1")
    apply(desk, "cart", ["b1"])

    assert settle(desk) == []

    assert brief.exists()


def test_land_publishes_a_copy_that_was_never_pushed_and_settles_it(tmp_path):
    target = published_root_queue(tmp_path)
    desk = desk_routing_to(tmp_path, target)
    write_brief(desk.root, "b1", body="shop work")
    apply(desk, "shop", ["b1"], commit=False)

    assert land_routes(desk) == ["shop"]

    assert "ready/b1.md" in committed_files(target, "origin/main")
    assert events(desk)[-1] == ("b1", "settled")
    assert not (desk.root / "ready" / "b1.md").exists()


def test_land_remakes_a_copy_that_went_missing_from_its_source(tmp_path):
    target = published_root_queue(tmp_path)
    desk = desk_routing_to(tmp_path, target)
    write_brief(desk.root, "b1", body="shop work")
    apply(desk, "shop", ["b1"], commit=False)
    (target / "ready" / "b1.md").unlink()

    assert land_routes(desk) == ["shop"]

    assert "ready/b1.md" in committed_files(target, "origin/main")


def test_land_skips_a_route_the_queue_no_longer_declares(tmp_path):
    desk, _ = cart_desk(tmp_path)
    write_brief(desk.root, "b1")
    apply(desk, "cart", ["b1"])
    config = desk.root / "tasks.toml"
    config.write_text(config.read_text().split("[[route]]")[0])
    fresh = route_apply.Desk.of(desk.root)

    assert land_routes(fresh) == []


def test_the_ledger_is_one_json_object_per_line(tmp_path):
    desk, _ = cart_desk(tmp_path)
    write_brief(desk.root, "b1")
    apply(desk, "cart", ["b1"])

    rows = [json.loads(line) for line in desk.ledger.log.read_text().splitlines()]

    assert [r["id"] for r in rows] == ["b1"] and rows[0]["event"] == "copied"


def test_apply_each_reports_a_project_whose_queue_cannot_be_written_and_goes_on(
    tmp_path, monkeypatch, capsys
):
    desk, _ = desk_with(tmp_path, CART, SEARCH, targets=["cart", "search"])
    write_brief(desk.root, "b1")
    write_brief(desk.root, "b2")
    copy = route_apply.copy_each

    def flaky(desk, route, chosen):
        if route.project == "cart":
            raise PermissionError("read-only queue")
        return copy(desk, route, chosen)

    monkeypatch.setattr(route_apply, "copy_each", flaky)

    failed = apply_each(desk, {"cart": ["b1"], "search": ["b2"]})

    assert failed == {"b1": "cart: PermissionError: read-only queue"}
    assert [r.id for r in desk.ledger.rows()] == ["b2"]
    assert "route: could not apply b1" in capsys.readouterr().err


def test_land_goes_on_to_the_next_project_when_one_cannot_be_published(
    tmp_path, monkeypatch, capsys
):
    desk, _ = desk_with(tmp_path, CART, SEARCH, targets=["cart", "search"])
    write_brief(desk.root, "b1")
    write_brief(desk.root, "b2", body="indexer")
    apply(desk, "cart", ["b1"], commit=False)
    apply(desk, "search", ["b2"], commit=False)
    materialise = route_apply.materialise

    def flaky(route, rows, root):
        if route.project == "cart":
            raise PermissionError("read-only queue")
        return materialise(route, rows, root)

    monkeypatch.setattr(route_apply, "materialise", flaky)
    monkeypatch.setattr(
        route_apply, "delivery_for", lambda route: type("D", (), {"publish": lambda *a: True})()
    )

    assert land_routes(desk) == ["search"]
    assert "route: cart could not be landed: PermissionError: read-only queue" in (
        capsys.readouterr().err
    )


def test_a_copy_record_the_source_will_not_commit_stops_the_apply(tmp_path, monkeypatch):
    desk, _ = cart_desk(tmp_path)
    write_brief(desk.root, "b1")
    monkeypatch.setattr(route_apply, "commit_source", lambda *a, **k: False)

    with pytest.raises(RouteNotCommitted, match="did not commit the copy record for b1"):
        apply(desk, "cart", ["b1"])


def test_a_brief_whose_id_the_project_holds_in_another_folder_is_not_copied(tmp_path):
    desk, cart = cart_desk(tmp_path)
    source = write_brief(desk.root, "b1", body="mine")
    theirs = write_brief(cart, "b1", folder="blocked", body="the project's own b1")

    with pytest.raises(ApplyConflict, match="blocked/b1.md"):
        apply(desk, "cart", ["b1"])

    assert not (cart / "ready" / "b1.md").exists()
    assert source.exists() and "the project's own b1" in theirs.read_text()
    assert desk.ledger.rows() == []


def test_an_unrelated_brief_of_the_same_id_in_another_folder_never_settles_the_source(tmp_path):
    target = published_root_queue(tmp_path)
    write_brief(target, "b1", folder="blocked", body="the project's own b1")
    publish(target, "their b1")
    desk = desk_routing_to(tmp_path, target)
    source = write_brief(desk.root, "b1", body="shop work")
    copy = target / "ready" / "b1.md"
    desk.ledger.append([RouteRow("b1", "ready/b1.md", "shop", str(copy), "2026-12-01")])

    assert settle(desk) == []

    assert source.exists() and not (desk.root / POINTERS / "b1.md").exists()
    assert events(desk) == [("b1", "copied")]


def edited_after_copy(tmp_path):
    """A source copied unpublished, then edited, whose stale copy was then pushed by someone else."""
    target = published_root_queue(tmp_path)
    desk = desk_routing_to(tmp_path, target)
    source = write_brief(desk.root, "b1", body="first draft")
    apply(desk, "shop", ["b1"], commit=False)
    source.write_text(source.read_text().replace("first draft", "second draft"))
    publish(target, "the stale copy lands")
    return desk, target, source


def test_a_source_edited_after_its_copy_is_not_deleted_when_the_stale_copy_lands(tmp_path, capsys):
    desk, target, source = edited_after_copy(tmp_path)

    assert settle(desk) == []

    assert "second draft" in source.read_text()
    assert "second draft" in (target / "ready" / "b1.md").read_text()
    assert "route: b1 was edited after it was copied; re-copied into shop" in (
        capsys.readouterr().err
    )
    assert events(desk) == [("b1", "copied"), ("b1", "copied")]
    assert desk.ledger.pending()[0].unpublished


def test_the_edit_of_a_recopied_source_is_published_before_the_source_goes(tmp_path):
    desk, target, source = edited_after_copy(tmp_path)
    settle(desk)

    assert land_routes(desk) == ["shop"]

    assert "second draft" in git(target, "show", "origin/main:ready/b1.md").stdout
    assert events(desk)[-1] == ("b1", "settled") and not source.exists()


def test_a_recopy_that_could_not_be_published_leaves_the_source_and_retries(tmp_path, monkeypatch):
    desk, target, source = edited_after_copy(tmp_path)
    settle(desk)
    monkeypatch.setattr(
        route_apply, "delivery_for", lambda route: type("D", (), {"publish": lambda *a: False})()
    )

    assert land_routes(desk) == []

    assert source.exists() and events(desk) == [("b1", "copied"), ("b1", "copied")]
    assert desk.ledger.pending()[0].unpublished


def test_an_edited_source_whose_copy_the_project_moved_stays_and_warns(tmp_path, capsys):
    desk, target, source = edited_after_copy(tmp_path)
    (target / "ready" / "b1.md").rename(target / "blocked" / "b1.md")
    publish(target, "the project blocks it")

    assert settle(desk) == []

    assert source.exists()
    assert "b1 not re-copied" in capsys.readouterr().err


def test_a_ledger_row_from_before_digests_were_recorded_still_settles(tmp_path):
    target = published_root_queue(tmp_path)
    desk = desk_routing_to(tmp_path, target)
    source = write_brief(desk.root, "b1", body="shop work")
    apply(desk, "shop", ["b1"], commit=False)
    legacy = json.loads(desk.ledger.log.read_text())
    del legacy["digest"]
    desk.ledger.log.write_text(json.dumps(legacy) + "\n")
    source.write_text(source.read_text() + "edited\n")
    publish(target, "the copy lands")

    assert [r.id for r in settle(desk)] == ["b1"]

    assert not source.exists()


def test_a_landing_with_no_copy_to_publish_publishes_nothing(tmp_path):
    target = published_root_queue(tmp_path)
    desk = desk_routing_to(tmp_path, target)
    row = RouteRow("b1", "ready/b1.md", "shop", str(target / "ready" / "b1.md"), "2026-12-01")

    assert route_apply._publish(desk, "shop", [row]) is False


def test_a_refreshed_copy_the_delivery_withheld_does_not_settle_the_source(tmp_path):
    desk, target, source = edited_after_copy(tmp_path)
    source.write_text(source.read_text() + "see https://files.example.com/spec?token=abc123\n")

    land_routes(desk)

    assert "token=abc123" in source.read_text()
    assert "token=abc123" not in git(target, "show", "origin/main:ready/b1.md").stdout
    assert events(desk)[-1] != ("b1", "settled")
    assert settle(desk) == []


def test_a_source_edited_twice_before_landing_is_still_republished(tmp_path):
    desk, target, source = edited_after_copy(tmp_path)
    settle(desk)
    source.write_text(source.read_text().replace("second draft", "third draft"))

    assert land_routes(desk) == ["shop"]

    assert "third draft" in git(target, "show", "origin/main:ready/b1.md").stdout
    assert events(desk)[-1] == ("b1", "settled") and not source.exists()


def test_a_block_list_of_requirements_survives_into_the_pointer(tmp_path):
    target = published_root_queue(tmp_path)
    desk = desk_routing_to(tmp_path, target)
    source = write_brief(desk.root, "b1", body="shop work")
    listed = "requirements:\n  - A-R001\n  - A-R002\n---\n\n"
    source.write_text(source.read_text().replace("---\n\n", listed, 1))

    apply(desk, "shop", ["b1"])

    assert requirements_check.routed_claims(desk.root) == [("routed/b1", ["A-R001", "A-R002"])]
