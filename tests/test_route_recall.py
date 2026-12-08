import pytest
import route_recall
from route_apply import apply
from route_recall import recall, unlogged, untagged
from route_state import GENERIC, POINTERS, Refused, RouteNotCommitted

from tests.route_helpers import desk_routing_to, published_root_queue, write_brief
from tests.test_git_sync import committed_files, git


def routed_desk(tmp_path, brief_id="b1", **fields):
    """A desk whose brief has been routed into a published queue and settled; returns it with the original text."""
    target = published_root_queue(tmp_path)
    desk = desk_routing_to(tmp_path, target, **fields)
    original = write_brief(desk.root, brief_id, body="shop work").read_text()
    apply(desk, "shop", [brief_id])
    assert not (desk.root / "ready" / f"{brief_id}.md").exists()
    return desk, target, original


def events(desk) -> list[tuple[str, str]]:
    return [(r.id, r.event) for r in desk.ledger.rows()]


def test_the_routed_from_line_is_taken_off_the_copy():
    text = "---\nid: a\n---\n\nbody\n\n2026-12-01: routed from ready/a.md into project shop.\n"

    assert unlogged(text) == "---\nid: a\n---\n\nbody\n"


def test_a_line_the_project_added_after_the_routing_note_is_kept():
    text = "body\n\n2026-12-01: routed from ready/a.md into project shop.\n\nlater work\n"

    assert unlogged(text) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("---\nid: a\nmilestone: m1\n---\nbody\n", "---\nid: a\n---\nbody\n"),
        ("---\nmilestone: m1\n---\nbody\n", "body\n"),
        ("---\nmilestone: m2\nid: a\n---\nbody\n", "---\nmilestone: m2\nid: a\n---\nbody\n"),
        ("no frontmatter\n", "no frontmatter\n"),
    ],
)
def test_only_the_milestone_the_route_added_is_removed(text, expected):
    assert untagged(text, "m1") == expected


def test_no_milestone_on_the_route_removes_nothing():
    assert untagged("---\nmilestone: m1\n---\nx\n", "") == "---\nmilestone: m1\n---\nx\n"


def test_recall_returns_the_brief_as_it_was_and_removes_the_copy(tmp_path):
    desk, target, original = routed_desk(tmp_path)

    row = recall(desk, "b1")

    assert row.project == "shop"
    assert (desk.root / "ready" / "b1.md").read_text() == original
    assert not (desk.root / POINTERS / "b1.md").exists()
    assert not (target / "ready" / "b1.md").exists()
    assert "ready/b1.md" not in committed_files(target, "origin/main")
    assert events(desk)[-1] == ("b1", "recalled")


def test_recall_undoes_a_milestone_the_route_added(tmp_path):
    desk, target, original = routed_desk(tmp_path, milestone="m1")
    assert "milestone: m1" in (target / "ready" / "b1.md").read_text()

    recall(desk, "b1")

    assert (desk.root / "ready" / "b1.md").read_text() == original


def test_a_recalled_brief_is_decided_generic_so_it_is_not_routed_again(tmp_path):
    desk, _, _ = routed_desk(tmp_path)

    recall(desk, "b1")

    assert desk.decisions.load()["b1"]["verdict"] == GENERIC
    brief = route_recall.InboxBrief.read(desk.root / "ready" / "b1.md")
    assert brief is not None
    assert desk.decisions.verdicts([brief]) == {"b1": GENERIC}


def test_recall_refuses_a_brief_that_was_never_routed(tmp_path):
    desk, _, _ = routed_desk(tmp_path)

    with pytest.raises(Refused, match="nope was never routed"):
        recall(desk, "nope")


def test_recall_refuses_a_brief_whose_route_is_gone(tmp_path):
    desk, _, _ = routed_desk(tmp_path)
    config = desk.root / "tasks.toml"
    config.write_text(config.read_text().split("[[route]]")[0])

    with pytest.raises(Refused, match="shop is no longer a route"):
        recall(route_recall.Desk.of(desk.root), "b1")


def test_recall_refuses_when_the_project_queue_cannot_be_fetched(tmp_path):
    desk, target, _ = routed_desk(tmp_path)
    git(target, "remote", "remove", "origin")

    with pytest.raises(Refused, match="cannot fetch shop's queue"):
        recall(desk, "b1")


def test_recall_refuses_a_copy_that_has_not_landed_yet(tmp_path):
    target = published_root_queue(tmp_path)
    desk = desk_routing_to(tmp_path, target)
    write_brief(desk.root, "b1")
    apply(desk, "shop", ["b1"], commit=False)

    with pytest.raises(Refused, match="has not landed in shop yet"):
        recall(desk, "b1")

    assert (desk.root / "ready" / "b1.md").exists()


def test_recall_refuses_a_copy_the_project_edited_locally_and_changes_nothing(tmp_path):
    desk, target, _ = routed_desk(tmp_path)
    copy = target / "ready" / "b1.md"
    copy.write_text(copy.read_text() + "uncommitted local notes\n")

    with pytest.raises(Refused, match="differs from what shop published"):
        recall(desk, "b1")

    assert "uncommitted local notes" in copy.read_text()
    assert not (desk.root / "ready" / "b1.md").exists()
    assert events(desk)[-1] == ("b1", "settled")


def test_recall_refuses_a_brief_the_project_has_started(tmp_path):
    desk, target, _ = routed_desk(tmp_path)
    git(target, "mv", "ready/b1.md", "in-progress/b1.md")
    git(target, "commit", "-qm", "start b1")
    git(target, "push", "-q", "origin", "main")

    with pytest.raises(Refused, match="b1 is at in-progress/b1.md in shop"):
        recall(desk, "b1")

    assert not (desk.root / "ready" / "b1.md").exists()


def test_recall_finds_the_brief_in_the_folder_the_project_moved_it_to(tmp_path):
    desk, target, _ = routed_desk(tmp_path)
    git(target, "mv", "ready/b1.md", "parked/b1.md")
    git(target, "commit", "-qm", "park b1")
    git(target, "push", "-q", "origin", "main")

    recall(desk, "b1")

    assert (desk.root / "ready" / "b1.md").exists()
    assert "parked/b1.md" not in committed_files(target, "origin/main")


def test_recall_refuses_when_the_source_already_has_the_brief(tmp_path):
    desk, _, _ = routed_desk(tmp_path)
    write_brief(desk.root, "b1", body="a new b1")

    with pytest.raises(Refused, match="already exists; b1 not recalled"):
        recall(desk, "b1")

    assert events(desk)[-1] == ("b1", "settled")


def test_recall_refuses_a_brief_that_has_left_the_project_entirely(tmp_path):
    desk, target, _ = routed_desk(tmp_path)
    git(target, "rm", "-q", "ready/b1.md")
    git(target, "commit", "-qm", "drop b1")
    git(target, "push", "-q", "origin", "main")

    with pytest.raises(Refused, match="b1 is no longer in shop"):
        recall(desk, "b1")


def test_a_recall_the_source_will_not_commit_changes_nothing(tmp_path, monkeypatch):
    desk, target, _ = routed_desk(tmp_path)
    pointer = (desk.root / POINTERS / "b1.md").read_text()
    monkeypatch.setattr(route_recall, "commit_source", lambda *a, **k: False)

    with pytest.raises(RouteNotCommitted, match="nothing changed"):
        recall(desk, "b1")

    assert not (desk.root / "ready" / "b1.md").exists()
    assert (desk.root / POINTERS / "b1.md").read_text() == pointer
    assert events(desk)[-1] == ("b1", "settled")
    assert "ready/b1.md" in committed_files(target, "origin/main")


def test_a_removal_the_project_will_not_publish_is_finished_by_running_recall_again(
    tmp_path, monkeypatch
):
    desk, target, original = routed_desk(tmp_path)

    class Refusing:
        def publish(self, paths, message):
            return False

    monkeypatch.setattr(route_recall, "delivery_for", lambda route: Refusing())

    with pytest.raises(RouteNotCommitted, match="running the recall again removes the copy"):
        recall(desk, "b1")

    assert (desk.root / "ready" / "b1.md").read_text() == original
    assert events(desk)[-1] == ("b1", "recalled")

    monkeypatch.undo()
    recall(desk, "b1")

    assert "ready/b1.md" not in committed_files(target, "origin/main")
    assert (desk.root / "ready" / "b1.md").read_text() == original
