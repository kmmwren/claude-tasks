"""Tests for the quality rules a brief passes before it leaves inbox/ for ready/."""

import pathlib
from collections.abc import Sequence

import triage
import triage_close
from triage_brief import load_inbox
from triage_quality import Defect, Goal, Quality, Sibling, Siblings, Vetted, recheck
from triage_route import Placement, RouterPlan

from tests.queue_helpers import inbox_text, make_inbox

GATE = triage.Gate({"o/r#2"}.__contains__)
KEYS = ("Rotate the signing keys every quarter.",)
OTHER = ("Publish a rollout dashboard for every region.",)
TODAY = "2026-12-04"


class _Router:
    def __init__(self, plan: RouterPlan) -> None:
        self._plan = plan

    def plan(self) -> RouterPlan:
        return self._plan

    def apply(self, project: str, ids: Sequence[str]) -> bool:
        return True

    def land(self) -> None:
        return None


def _brief(bid: str, *, title: str = "", criteria: tuple[str, ...] = KEYS, domain: bool = True):
    text = inbox_text(
        bid, title=title, goal="Do it.", context="Per o/r#2.", criteria=criteria, blocked_by="[]"
    )
    return text if domain else text.replace("domain: work\n", "")


def _file(root: pathlib.Path, folder: str, bid: str, text: str) -> None:
    (root / folder / f"{bid}.md").write_text(text.replace("status: inbox", f"status: {folder}"))


def _vet(root: pathlib.Path, plan: RouterPlan | None = None) -> Vetted:
    promotions = [p for b in load_inbox(root) if (p := GATE.as_filed(b))]
    return Quality(Siblings.load(root), plan).vet(promotions)


def _held(vetted: Vetted) -> dict[str, Defect]:
    return {f.brief.id: f.defect for f in vetted.held}


def test_a_brief_sharing_an_id_stem_with_a_ready_brief_is_held_as_a_duplicate(tmp_path):
    root = make_inbox(tmp_path, {"rotate-keys-2": _brief("rotate-keys-2")})
    _file(root, "ready", "rotate-keys", _brief("rotate-keys", title="Rotate keys"))
    vetted = _vet(root)
    assert _held(vetted) == {"rotate-keys-2": Defect.DUPLICATE} and vetted.passed == []


def test_a_brief_titled_like_a_ready_brief_is_held_as_a_duplicate(tmp_path):
    root = make_inbox(tmp_path, {"b": _brief("b", title="Rotate the keys!")})
    _file(root, "ready", "a", _brief("a", title="rotate the keys"))
    assert _held(_vet(root)) == {"b": Defect.DUPLICATE}


def test_a_brief_whose_every_criterion_is_generic_is_held(tmp_path):
    generic = ("The request in the message is done or answered.",)
    root = make_inbox(tmp_path, {"vague": _brief("vague", criteria=generic)})
    assert _held(_vet(root)) == {"vague": Defect.GENERIC}


def test_a_brief_the_router_cannot_place_is_held_and_one_it_places_gains_its_domain(tmp_path):
    root = make_inbox(
        tmp_path,
        {"placed": _brief("placed", domain=False), "lost": _brief("lost", domain=False)},
    )
    plan = RouterPlan({"placed": Placement("alpha", "direct")}, {"lost": ("alpha", "beta")})
    vetted = _vet(root, plan)
    assert _held(vetted) == {"lost": Defect.UNROUTED}
    assert [p.candidate.fields["domain"] for p in vetted.passed] == ["alpha"]


def test_a_brief_the_router_has_no_view_of_stays_in_the_general_queue(tmp_path):
    root = make_inbox(tmp_path, {"loose": _brief("loose", domain=False)})
    assert _held(_vet(root, RouterPlan({}, {}))) == {}


def test_a_recheck_where_the_router_has_no_view_flags_no_brief_as_unrouted(tmp_path):
    root = make_inbox(tmp_path, {})
    for bid in ("one", "two"):
        _file(root, "ready", bid, _brief(bid, title=f"Distinct {bid} topic", domain=False))
    for router in (None, _Router(RouterPlan({}, {}))):
        assert recheck(root, router).counts[Defect.UNROUTED] == 0


def test_a_recheck_flags_a_ready_brief_the_router_is_unsure_between(tmp_path):
    root = make_inbox(tmp_path, {})
    _file(root, "ready", "lost", _brief("lost", domain=False))
    router = _Router(RouterPlan({}, {"lost": ("alpha", "beta")}))
    assert [f.brief.id for f in recheck(root, router).findings] == ["lost"]


def test_a_repeat_of_a_done_brief_that_lacks_its_open_criterion_stays_in_the_inbox(tmp_path):
    root = make_inbox(tmp_path, {"rotate-keys-2": _brief("rotate-keys-2", criteria=OTHER)})
    _file(root, "done", "rotate-keys", _brief("rotate-keys").replace("[ ]", "[x]"))
    finding = _vet(root).held[0]
    assert finding.defect is Defect.DUPLICATE and finding.fold is None
    assert (root / "inbox" / "rotate-keys-2.md").exists()


def test_a_repeat_of_a_done_brief_that_holds_its_criterion_is_closed_on_that_evidence(tmp_path):
    root = make_inbox(tmp_path, {"rotate-keys-2": _brief("rotate-keys-2")})
    _file(root, "done", "rotate-keys", _brief("rotate-keys").replace("[ ]", "[x]"))
    move = _vet(root).held[0].fold
    assert move is not None and triage_close.settle_moves([move], root, TODAY).landed == [move]
    closed = (root / "done" / "rotate-keys-2.md").read_text()
    assert "work finished in done/rotate-keys" in closed and "- [ ]" not in closed


def _with_goal(text: str, goal: str) -> str:
    return text.replace("Do it.", goal)


def _duplicate_pair(tmp_path: pathlib.Path, new_goal: str, ready_goal: str) -> dict[str, Defect]:
    root = make_inbox(tmp_path, {"rotate-keys-2": _with_goal(_brief("rotate-keys-2"), new_goal)})
    _file(root, "ready", "rotate-keys", _with_goal(_brief("rotate-keys"), ready_goal))
    return _held(_vet(root))


def test_a_same_stem_brief_with_a_substituted_goal_word_is_distinct_work(tmp_path):
    held = _duplicate_pair(
        tmp_path, "Stop it: fork, or record why.", "Stop it: general-purpose, or record why."
    )
    assert held == {}


def test_a_same_stem_brief_whose_goal_drops_a_word_is_a_duplicate(tmp_path):
    held = _duplicate_pair(tmp_path, "Cut hook cost against baseline.", "Cut Hook cost.")
    assert held == {"rotate-keys-2": Defect.DUPLICATE}


def test_a_same_stem_brief_with_an_identical_goal_is_a_duplicate(tmp_path):
    held = _duplicate_pair(tmp_path, "Stop the copy hook.", "Stop the copy hook.")
    assert held == {"rotate-keys-2": Defect.DUPLICATE}


def test_a_ready_brief_with_an_empty_goal_is_still_a_duplicate_of_its_stem_sibling(tmp_path):
    root = make_inbox(tmp_path, {})
    _file(root, "ready", "rotate-keys", _with_goal(_brief("rotate-keys"), "Stop the copy hook."))
    _file(root, "ready", "rotate-keys-2", _with_goal(_brief("rotate-keys-2"), "# TODO"))
    assert [f.brief.id for f in recheck(root, None).findings] == ["rotate-keys-2"]


def test_a_sibling_that_vanished_after_the_folder_was_listed_has_an_empty_goal(tmp_path):
    assert Sibling("gone", "ready", tmp_path / "gone.md").goal == Goal(frozenset())


def _ready_pair(tmp_path: pathlib.Path) -> pathlib.Path:
    root = make_inbox(tmp_path, {})
    _file(root, "ready", "rotate-keys", _brief("rotate-keys"))
    _file(root, "ready", "rotate-keys-2", _brief("rotate-keys-2", criteria=OTHER))
    return root


def test_a_recheck_folds_a_repeat_of_an_open_ready_brief_whatever_its_criteria(tmp_path):
    rechecked = recheck(_ready_pair(tmp_path), None)

    assert [(m.brief_id, m.survivor) for m in rechecked.folds] == [("rotate-keys-2", "rotate-keys")]


def test_a_recheck_reports_its_counts_and_each_defective_brief(tmp_path):
    rechecked = recheck(_ready_pair(tmp_path), None)

    assert rechecked.text().splitlines() == [
        "recheck of 2 ready briefs: duplicate 1, generic-criteria 0, unrouted 0",
        f"  rotate-keys-2: duplicate: {rechecked.findings[0].detail}",
    ]
