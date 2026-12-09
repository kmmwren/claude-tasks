import pathlib

from route_config import Route
from route_score import STRONG, TITLE_WEIGHT, Score, verdict_of, weigh
from triage_brief import InboxBrief

from tests.route_helpers import make_queue, write_brief


def inbox_brief(tmp_path: pathlib.Path, brief_id: str = "b1", **fields) -> InboxBrief:
    root = tmp_path / "src" / ".tasks"
    root = root if root.exists() else make_queue(tmp_path, "src")
    found = InboxBrief.read(write_brief(root, brief_id, **fields))
    assert found is not None
    return found


def route(project: str, *terms: str, names: tuple[str, ...] = ()) -> Route:
    return Route(project, pathlib.Path("/unused"), names, terms)


def test_a_title_hit_outweighs_a_body_hit(tmp_path):
    in_title = inbox_brief(tmp_path, title="Fix the cart-api", body="nothing relevant")
    in_body = inbox_brief(tmp_path, "b2", title="Fix a thing", body="touches the cart-api")

    assert weigh(in_title, "p", ["cart-api"]).points == TITLE_WEIGHT
    assert weigh(in_body, "p", ["cart-api"]).points == 1
    assert TITLE_WEIGHT >= STRONG > 1


def test_a_tag_or_the_id_counts_as_the_title(tmp_path):
    tagged = inbox_brief(tmp_path, title="Plain", tags=["checkout"])
    named = inbox_brief(tmp_path, "checkout-rewrite", title="Plain")

    assert weigh(tagged, "p", ["checkout"]).points == TITLE_WEIGHT
    assert weigh(named, "p", ["checkout-rewrite"]).points == TITLE_WEIGHT


def test_a_term_scores_once_however_often_it_appears(tmp_path):
    brief = inbox_brief(tmp_path, title="x", body="cart cart cart cart")

    assert weigh(brief, "p", ["cart"]) == Score("p", 1, ("cart",))


def test_matching_ignores_case_and_respects_word_edges(tmp_path):
    brief = inbox_brief(tmp_path, title="x", body="The Cart is cartoon-like; carts too")

    assert weigh(brief, "p", ["cart"]).terms == ("cart",)
    assert weigh(brief, "p", ["art"]).points == 0
    assert weigh(brief, "p", ["carts"]).points == 1


def test_a_term_with_regex_characters_is_matched_literally(tmp_path):
    brief = inbox_brief(tmp_path, title="x", body="see PAY-1042 (c++) and a.b")

    assert weigh(brief, "p", ["PAY-1042"]).points == 1
    assert weigh(brief, "p", ["c++"]).points == 1
    assert weigh(brief, "p", ["a.b"]).points == 1
    assert weigh(brief, "p", ["a.*b"]).points == 0


def test_one_strong_route_takes_the_brief(tmp_path):
    brief = inbox_brief(tmp_path, title="Fix the cart-api", body="y")

    verdict = verdict_of(brief, [route("checkout", "cart-api"), route("search", "index")], [])

    assert verdict.move_to == "checkout"
    assert not verdict.ambiguous


def test_a_single_weak_hit_is_ambiguous_not_a_move(tmp_path):
    brief = inbox_brief(tmp_path, title="Something", body="mentions the cart-api once")

    verdict = verdict_of(brief, [route("checkout", "cart-api")], [])

    assert verdict.move_to == ""
    assert verdict.ambiguous


def test_two_scoring_routes_are_ambiguous_even_when_one_is_strong(tmp_path):
    brief = inbox_brief(tmp_path, title="Fix the cart-api", body="and the search index")

    verdict = verdict_of(brief, [route("checkout", "cart-api"), route("search", "index")], [])

    assert verdict.move_to == ""
    assert verdict.ambiguous
    assert [s.slug for s in verdict.strong] == ["checkout"]


def test_a_brief_no_route_scores_is_loose(tmp_path):
    brief = inbox_brief(tmp_path, title="Unrelated", body="nothing")

    verdict = verdict_of(brief, [route("checkout", "cart-api")], ["router"])

    assert not verdict.move_to and not verdict.ambiguous and not verdict.about_shared


def test_strong_on_shared_terms_and_no_route_stays_put(tmp_path):
    brief = inbox_brief(tmp_path, title="Rework the router", body="y")

    verdict = verdict_of(brief, [route("checkout", "cart-api")], ["router"])

    assert verdict.about_shared
    assert verdict.move_to == ""
    assert not verdict.ambiguous


def test_weak_shared_term_does_not_hold_a_brief_back(tmp_path):
    brief = inbox_brief(tmp_path, title="Fix the cart-api", body="the router is mentioned once")

    verdict = verdict_of(brief, [route("checkout", "cart-api")], ["router"])

    assert verdict.shared.points == 1
    assert verdict.move_to == "checkout"


def test_a_brief_strong_on_a_route_and_on_shared_terms_needs_judgement(tmp_path):
    brief = inbox_brief(tmp_path, title="Fix the cart-api router", body="y")

    verdict = verdict_of(brief, [route("checkout", "cart-api")], ["router"])

    assert verdict.move_to == ""
    assert not verdict.about_shared
    assert verdict.ambiguous


def test_a_route_is_scored_on_its_project_name_and_names(tmp_path):
    brief = inbox_brief(tmp_path, title="Checkout rewrite plan", body="y")

    by_name = verdict_of(brief, [route("shop", names=("Checkout rewrite",))], [])
    by_project = verdict_of(inbox_brief(tmp_path, "b2", title="shop outage"), [route("shop")], [])

    assert by_name.move_to == "shop"
    assert by_project.move_to == "shop"


def test_a_route_with_a_term_equal_to_its_project_scores_it_once(tmp_path):
    brief = inbox_brief(tmp_path, title="Fix checkout", body="y")

    verdict = verdict_of(brief, [route("checkout", "Checkout")], [])

    assert verdict.scores[0].points == TITLE_WEIGHT


def test_a_brief_removed_since_it_was_listed_reads_as_none(tmp_path):
    assert InboxBrief.read(tmp_path / "ready" / "gone.md") is None


def test_the_brief_reads_its_status_and_a_headline_of_id_title_and_tags(tmp_path):
    brief = inbox_brief(tmp_path, title="Plain", tags=["a", "b"], folder="parked")

    assert brief.status == "parked"
    assert [t in brief.headline for t in ("b1", "Plain", "a", "b")] == [True] * 4


def test_the_digest_changes_with_the_content(tmp_path):
    first = inbox_brief(tmp_path, body="one")
    same = inbox_brief(tmp_path, body="one")
    changed = inbox_brief(tmp_path, body="two")

    assert first.digest == same.digest != changed.digest


def test_a_term_in_the_filename_of_a_brief_with_no_id_line_counts_as_the_title(tmp_path):
    root = make_queue(tmp_path, "bare")
    path = root / "ready" / "fix-cart-api.md"
    path.write_text("---\ntitle: Plain\n---\n\nbody\n")
    brief = InboxBrief.read(path)
    assert brief is not None

    assert weigh(brief, "p", ["cart-api"]).points == TITLE_WEIGHT


def test_a_hash_in_the_title_does_not_hide_a_term_after_it(tmp_path):
    brief = inbox_brief(tmp_path, title="Review checkout PR #cart-api")

    assert weigh(brief, "p", ["cart-api"]).points == TITLE_WEIGHT


def test_a_verdict_lists_only_the_routes_that_scored(tmp_path):
    brief = inbox_brief(tmp_path, title="Fix the cart-api", body="y")

    verdict = verdict_of(brief, [route("cart", "cart-api"), route("search", "indexer")], [])

    assert [s.slug for s in verdict.scored] == ["cart"]
