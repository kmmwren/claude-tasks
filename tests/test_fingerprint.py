"""Tests for fingerprint.py: the normalised identity two captures of one task share."""

import pytest
from fingerprint import (
    Fingerprint,
    canonical_source,
    find_duplicate,
    find_thread,
    index,
    thread_keys,
)

from tests.queue_helpers import inbox_text, make_inbox


def _fp(title, body=""):
    return Fingerprint.of_text(inbox_text("x", title=title, context=body or "_none recorded_"))


@pytest.mark.parametrize(
    "a, b",
    [
        ("Rotate the API key", "rotate  the api-key!"),
        ("Review o/r#4", "REVIEW o/r#4"),
    ],
)
def test_titles_match_regardless_of_case_punctuation_and_spacing(a, b):
    assert _fp(a) == _fp(b)


def test_different_titles_differ():
    assert _fp("Rotate the key") != _fp("Rotate the keys")


def test_a_github_url_and_a_short_ref_are_one_source():
    long = _fp("Fix", "See https://github.com/o/r/pull/4.")
    assert long == _fp("Fix", "See o/r#4.") and long.sources == frozenset({"o/r#4"})


def test_trailing_slashes_on_other_urls_are_ignored():
    assert _fp("Fix", "See https://x.test/a/") == _fp("Fix", "See https://x.test/a")


def test_the_same_title_citing_different_sources_is_a_different_task():
    assert _fp("Review it", "o/r#1") != _fp("Review it", "o/r#2")


def test_the_execution_log_is_not_a_source():
    text = inbox_text("x", title="Fix") + "\nfiled by add_task.py\n"
    assert Fingerprint.of_text(text).sources == frozenset()


def test_frontmatter_other_than_the_title_is_not_a_source():
    text = inbox_text("x", title="Fix", parent="batch.md")
    assert Fingerprint.of_text(text).sources == frozenset()


def _queue(tmp_path):
    root = make_inbox(tmp_path, {"b-late": inbox_text("b-late", title="Same")})
    (root / "inbox" / "a-early.md").write_text(inbox_text("a-early", title="Same"))
    (root / "ready" / "r.md").write_text(inbox_text("r", title="Same"))
    (root / "done" / "d.md").write_text(inbox_text("d", title="Same"))
    return root


def test_the_index_groups_active_briefs_canonical_first_and_skips_done(tmp_path):
    root = _queue(tmp_path)
    group = index(root)[_fp("Same")]
    assert [(m.folder, m.id) for m in group] == [
        ("ready", "r"),
        ("inbox", "a-early"),
        ("inbox", "b-late"),
    ]


def test_find_duplicate_returns_the_canonical_member_or_none(tmp_path):
    root = _queue(tmp_path)
    assert find_duplicate(root, _fp("Same")).id == "r"
    assert find_duplicate(root, _fp("Other")) is None


def test_created_date_orders_members_of_one_folder(tmp_path):
    root = make_inbox(tmp_path, {})
    for bid, created in (("z", "2026-01-01"), ("a", "2026-02-01")):
        text = inbox_text(bid, title="Same").replace(
            "status: inbox", f"created: {created}\nstatus: inbox"
        )
        (root / "inbox" / f"{bid}.md").write_text(text)
    assert [m.id for m in index(root)[_fp("Same")]] == ["z", "a"]


@pytest.mark.parametrize(
    "link",
    [
        "https://example.slack.com/archives/C0123ABCD/p1773265865773179",
        "https://example.slack.com/archives/C0123ABCD/p1773265865773179?thread_ts=1773265865.773179",
        "https://other.slack.com/archives/C0123ABCD/p1773265865773179/",
    ],
)
def test_a_slack_permalink_is_its_thread_key(link):
    assert canonical_source(link) == "slack:C0123ABCD/1773265865.773179"


def test_one_slack_thread_cited_two_ways_is_one_source():
    base = "https://example.slack.com/archives/C0123ABCD/p1773265865773179"
    plain = _fp("Fix", f"From Slack {base}")
    threaded = _fp("Fix", f"See {base}?thread_ts=1773265865.773179")
    assert plain == threaded and plain.sources == frozenset({"slack:C0123ABCD/1773265865.773179"})


KEY = "slack:C0123ABCD/1773265865.773179"


def _threaded(root, folder, bid, tags=f"[{KEY}]"):
    (root / folder / f"{bid}.md").write_text(inbox_text(bid, tags=tags))


def test_thread_keys_keeps_only_the_slack_tags():
    assert thread_keys(["depends:x", KEY, "domain"]) == frozenset({KEY})


def test_find_thread_returns_the_canonical_brief_carrying_the_key_among_other_tags(tmp_path):
    root = make_inbox(tmp_path, {})
    _threaded(root, "inbox", "a", tags=f"[domain, {KEY}]")
    _threaded(root, "ready", "r")
    _threaded(root, "inbox", "other", tags="[slack:C0123ABCD/1.1]")
    assert find_thread([root], frozenset({KEY})).id == "r"


def test_find_thread_takes_the_first_root_that_holds_the_key(tmp_path):
    first = make_inbox(tmp_path / "one", {})
    second = make_inbox(tmp_path / "two", {})
    _threaded(second, "inbox", "later")
    assert find_thread([first, second], frozenset({KEY})).root == second
    _threaded(first, "inbox", "sooner")
    assert find_thread([first, second], frozenset({KEY})).root == first


def test_find_thread_without_a_key_or_a_holder_finds_nothing(tmp_path):
    root = make_inbox(tmp_path, {})
    _threaded(root, "inbox", "a")
    assert find_thread([root], frozenset()) is None
    assert find_thread([root], frozenset({"slack:C0123ABCD/9.9"})) is None
