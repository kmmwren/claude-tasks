import dataclasses
import json

import pytest
from route_state import (
    ALERTED,
    GENERIC,
    Decisions,
    Desk,
    Ledger,
    LedgerBusy,
    RouteRow,
    pending_of,
)
from triage_brief import InboxBrief

from tests.route_helpers import make_queue, write_brief


def row(
    brief_id: str = "b1", to: str = "ready/b1.md", event: str = "copied", date: str = "2026-12-01"
) -> RouteRow:
    return RouteRow(brief_id, f"ready/{brief_id}.md", "checkout", to, date, event)


def read(root, brief_id="b1") -> InboxBrief:
    found = InboxBrief.read(root / "ready" / f"{brief_id}.md")
    assert found is not None
    return found


def test_a_row_survives_the_jsonl_round_trip():
    original = row(event="settled")

    assert RouteRow.of(json.loads(json.dumps(original.row()))) == original


def test_a_stored_row_without_an_event_reads_as_copied():
    stored = {"id": "b1", "from": "ready/b1.md", "project": "p", "to": "t", "date": "d"}

    assert RouteRow.of(stored).event == "copied"


def test_a_copy_is_pending_until_an_ending_row_follows():
    assert pending_of([row()]) == [row()]
    for ending in ("settled", "closed", "recalled"):
        assert pending_of([row(), row(event=ending)]) == []


def test_an_ending_closes_only_its_own_brief_and_target():
    rows = [row("a"), row("b"), row("a", to="other", event="copied"), row("a", event="settled")]

    assert [(r.id, r.to) for r in pending_of(rows)] == [("b", "ready/b1.md"), ("a", "other")]


def test_a_brief_routed_again_after_a_recall_is_pending():
    rows = [row(), row(event="recalled"), row(date="2026-12-05")]

    assert pending_of(rows) == [row(date="2026-12-05")]


def test_the_ledger_appends_and_reads_rows_back(tmp_path):
    root = make_queue(tmp_path, "src")
    ledger = Ledger(root)

    assert ledger.rows() == [] and ledger.pending() == []
    ledger.append([row("a"), row("b")])
    ledger.append([row("a", event="settled")])

    assert [(r.id, r.event) for r in ledger.rows()] == [
        ("a", "copied"),
        ("b", "copied"),
        ("a", "settled"),
    ]
    assert [r.id for r in ledger.pending()] == ["b"]


def test_retract_removes_exactly_the_rows_given_and_keeps_later_writers_rows(tmp_path):
    ledger = Ledger(make_queue(tmp_path, "src"))
    ledger.append([row("a"), row("b")])
    ledger.append([row("c")])

    ledger.retract([row("b")])

    assert [r.id for r in ledger.rows()] == ["a", "c"]


def test_retract_removes_one_of_two_identical_rows(tmp_path):
    ledger = Ledger(make_queue(tmp_path, "src"))
    ledger.append([row("a"), row("a")])

    ledger.retract([row("a")])

    assert len(ledger.rows()) == 1


def test_the_ledger_lock_is_busy_while_another_run_holds_it(tmp_path):
    ledger = Ledger(make_queue(tmp_path, "src"))

    with ledger.locked():
        with pytest.raises(LedgerBusy, match="routed"):
            with ledger.locked(wait=0.1):
                pass
        with ledger.locked("other", wait=0.1):
            pass
    with ledger.locked(wait=0.1):
        pass


def test_a_brief_found_in_another_folder_is_followed(tmp_path):
    root = make_queue(tmp_path, "src")
    moved = write_brief(root, "b1", folder="blocked")

    assert row().current(root) == moved
    assert not row().finished(root)


def test_a_brief_in_done_is_finished(tmp_path):
    root = make_queue(tmp_path, "src")
    write_brief(root, "b1", folder="done")

    assert row().finished(root)


def test_a_brief_found_nowhere_keeps_its_recorded_path_and_is_not_finished(tmp_path):
    root = make_queue(tmp_path, "src")

    assert row().current(root) == root / "ready" / "b1.md"
    assert not row().finished(root)


def test_ended_stamps_the_event_and_date_without_touching_the_original():
    original = row()

    ended = original.ended("closed", "2026-12-08")

    assert (ended.event, ended.date, ended.id) == ("closed", "2026-12-08", "b1")
    assert original.event == "copied"


def test_a_brief_is_judged_only_at_the_content_that_was_decided(tmp_path):
    root = make_queue(tmp_path, "src")
    write_brief(root, "b1", body="one")
    decisions = Decisions(root)

    assert decisions.verdicts([read(root)]) == {}
    decisions.record([(read(root), GENERIC)])
    assert decisions.verdicts([read(root)]) == {"b1": GENERIC}

    write_brief(root, "b1", body="edited")
    assert decisions.verdicts([read(root)]) == {}


def test_verdicts_name_only_the_briefs_decided_at_their_current_content(tmp_path):
    root = make_queue(tmp_path, "src")
    for brief_id in ("b1", "b2", "b3"):
        write_brief(root, brief_id, body=brief_id)
    decisions = Decisions(root)
    decisions.record([(read(root, "b2"), "checkout"), (read(root, "b3"), ALERTED)])
    write_brief(root, "b3", body="edited")

    found = decisions.verdicts([read(root, "b1"), read(root, "b2"), read(root, "b3")])

    assert found == {"b2": "checkout"}


def test_a_stored_decision_without_a_verdict_reads_as_generic(tmp_path):
    root = make_queue(tmp_path, "src")
    write_brief(root, "b1")
    decisions = Decisions(root)
    decisions.path.parent.mkdir()
    decisions.path.write_text(json.dumps({"b1": {"digest": read(root).digest}}))

    assert decisions.verdicts([read(root)]) == {"b1": GENERIC}


def test_recording_keeps_earlier_decisions_and_replaces_a_briefs_own(tmp_path):
    root = make_queue(tmp_path, "src")
    write_brief(root, "a")
    write_brief(root, "b")
    decisions = Decisions(root)

    decisions.record([(read(root, "a"), GENERIC)])
    decisions.record([(read(root, "b"), ALERTED), (read(root, "a"), "checkout")])

    stored = decisions.load()
    assert stored["a"]["verdict"] == "checkout" and stored["b"]["verdict"] == ALERTED
    assert decisions.alerted() == {"b"}


def test_recording_nothing_writes_nothing(tmp_path):
    root = make_queue(tmp_path, "src")

    Decisions(root).record([])

    assert not Decisions(root).path.exists()


def test_an_unreadable_decisions_file_reads_as_none_decided(tmp_path):
    root = make_queue(tmp_path, "src")
    write_brief(root, "b1")
    decisions = Decisions(root)
    decisions.path.parent.mkdir()
    decisions.path.write_text("{not json")

    assert decisions.load() == {}
    assert decisions.verdicts([read(root)]) == {}


def test_a_desk_gathers_the_queues_routing_state(tmp_path):
    target = make_queue(tmp_path, "checkout")
    source = make_queue(tmp_path, "src", f'[[route]]\nproject = "checkout"\nqueue = "{target}"\n')

    desk = Desk.of(source)

    assert [r.project for r in desk.table.routes] == ["checkout"]
    assert desk.pointer(row()) == source / "routed" / "b1.md"
    assert desk.ledger.root == source


@pytest.mark.parametrize("stored", ["[1, 2]", '"text"', '{"b1": "oops"}'])
def test_a_decisions_file_of_the_wrong_shape_reads_as_none_decided(tmp_path, stored):
    root = make_queue(tmp_path, "src")
    write_brief(root, "b1")
    decisions = Decisions(root)
    decisions.path.parent.mkdir()
    decisions.path.write_text(stored)

    assert decisions.verdicts([read(root, "b1")]) == {}
    assert decisions.alerted() == set()
    decisions.record([(read(root, "b1"), GENERIC)])
    assert decisions.verdicts([read(root, "b1")]) == {"b1": GENERIC}


@pytest.mark.parametrize("bad", ["not json", '{"id": "x"}', "[1]"])
def test_a_ledger_line_that_cannot_be_read_is_skipped_with_a_warning(tmp_path, capsys, bad):
    ledger = Ledger(make_queue(tmp_path, "src"))
    ledger.append([row("a")])
    with ledger.log.open("a") as fh:
        fh.write(bad + "\n\n")
    ledger.append([row("b")])

    assert [r.id for r in ledger.rows()] == ["a", "b"]
    assert "skipping routed.jsonl line 2" in capsys.readouterr().err


def test_a_row_is_edited_when_the_source_no_longer_has_the_text_it_copied(tmp_path):
    root = make_queue(tmp_path, "src")
    write_brief(root, "b1", body="first")
    copied = dataclasses.replace(row(), digest=read(root).digest)

    assert not copied.edited(read(root))

    write_brief(root, "b1", body="second")
    assert copied.edited(read(root))


def test_a_row_from_before_digests_were_recorded_is_never_edited(tmp_path):
    root = make_queue(tmp_path, "src")
    write_brief(root, "b1")

    assert not row().edited(read(root))


def test_a_row_is_stale_while_its_source_differs_from_what_was_copied(tmp_path):
    root = make_queue(tmp_path, "src")
    write_brief(root, "b1", body="first")
    copied = dataclasses.replace(row(), digest=read(root).digest)
    assert not copied.stale(root)

    write_brief(root, "b1", body="second")

    assert copied.stale(root)


def test_a_row_whose_source_is_gone_is_not_stale(tmp_path):
    root = make_queue(tmp_path, "src")

    assert not dataclasses.replace(row(), digest="abc").stale(root)


def test_a_recopied_row_records_the_new_copy_but_publishes_nothing_yet(tmp_path):
    root = make_queue(tmp_path, "src")
    write_brief(root, "b1")
    closed = dataclasses.replace(row(), event="closed", digest="old")

    again = closed.recopied(read(root), "2026-12-09")

    assert (again.event, again.date, again.digest) == ("copied", "2026-12-09", "old")
    assert again.materialised == read(root).digest and again.unpublished
    assert (again.id, again.source, again.to) == (closed.id, closed.source, closed.to)


def test_a_published_row_holds_the_digest_of_the_copy_on_disk(tmp_path):
    root = make_queue(tmp_path, "src")
    write_brief(root, "b1")
    recopied = dataclasses.replace(row(), digest="old").recopied(read(root), "2026-12-09")

    held = recopied.published("2026-12-10")

    assert held.digest == read(root).digest == held.copy_digest and not held.unpublished
    assert RouteRow.of(held.row()) == held


@pytest.mark.parametrize(
    "text, expected",
    [
        ("body\n\n2026-12-01: routed from ready/b1.md into project checkout.\n", True),
        ("body\n\n2026-12-01: routed from ready/b2.md into project checkout.\n", False),
        ("body\n\n2026-12-01: routed from ready/b1.md into project search.\n", False),
        ("2026-12-01: routed from ready/b1.md into project checkout. and more\n", False),
        ("body only\n", False),
    ],
)
def test_a_text_is_the_routed_copy_only_when_its_log_line_names_this_route(text, expected):
    assert row().routed_copy(text) is expected
