"""Tests for transition.py — resolve a brief by fuzzy query and move it between states.

These run against a temp queue root (never a real queue) and monkeypatch the git sync so
no test ever touches git. Fixture briefs are neutral, illustrative examples.
"""

import contextlib

import pytest
import transition


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
def _brief(
    status,
    bid,
    title,
    *,
    tags="[]",
    domain="",
    autonomy="full",
    blockers="[]",
    body_extra="",
    enrichment="",
    declared="",
):
    return f"""---
id: {bid}
title: {title}
created: 2026-06-01
updated: 2026-06-01
status: {status}
type: todo
importance: 2
autonomy: {autonomy}
estimated-effort: m
due:
domain: {domain}
tags: {tags}
parent:
source: claude
blockers: {blockers}
{declared}related: []
---

## Goal

Some goal mentioning {title}.
{enrichment}
## Execution log

2026-06-01: captured.
{body_extra}"""


DECLARED_NONE = "blocked_by: []\n"
# What a move to parked or done must say; the cases that are not about that pass these.
PARK = {"reason": "waiting on legal", "revisit": "2026-12-15"}
CLOSE = {"settle_with": "PR #12 merged"}
CLI_PARK = ["--reason", "waiting on legal", "--revisit", "2026-12-15"]
CLI_CLOSE = ["--settle-with", "PR #12 merged"]

ENRICHMENT = """
## Context

Seen while staging the release.

## Success criteria

- [ ] The staging server answers on 443.
"""


@pytest.fixture
def root(tmp_path):
    """A throwaway queue tree with a handful of briefs across folders."""
    for d in transition.VALID_STATUSES:
        (tmp_path / d).mkdir()
    (tmp_path / "ready" / "provision-and-harden-the-staging-server.md").write_text(
        _brief(
            "ready",
            "provision-and-harden-the-staging-server",
            "Provision and harden the staging server",
            tags="[infra, staging, vm]",
            domain="infra",
        )
    )
    (tmp_path / "ready" / "rotate-the-api-key.md").write_text(
        _brief("ready", "rotate-the-api-key", "Rotate the leaked API key", domain="billing")
    )
    (tmp_path / "in-progress" / "build-the-billing-checkout-app.md").write_text(
        _brief(
            "in-progress",
            "build-the-billing-checkout-app",
            "Build the billing checkout app",
            domain="billing",
        )
    )
    (tmp_path / "parked" / "decide-deploy-strategy.md").write_text(
        _brief(
            "parked",
            "decide-deploy-strategy",
            "Decide the deployment strategy",
            autonomy="needs-input",
        )
    )
    # inbox items are NOT briefs and must never be resolved
    (tmp_path / "inbox" / "raw-staging-thought.md").write_text(
        _brief("inbox", "raw-staging-thought", "Random staging thought")
    )
    (tmp_path / "inbox" / "enriched-staging-thought.md").write_text(
        _brief(
            "inbox",
            "enriched-staging-thought",
            "Enriched staging thought",
            enrichment=ENRICHMENT,
            declared=DECLARED_NONE,
        )
    )
    return tmp_path


# --------------------------------------------------------------------------- #
# fm() frontmatter parsing
# --------------------------------------------------------------------------- #
def test_fm_parses_frontmatter():
    d = transition.fm(_brief("ready", "x", "Title here"))
    assert d["id"] == "x"
    assert d["status"] == "ready"
    assert d["title"] == "Title here"


def test_fm_empty_on_no_frontmatter():
    assert transition.fm("no frontmatter here") == {}


# --------------------------------------------------------------------------- #
# find_brief()
# --------------------------------------------------------------------------- #
def test_update_probes_leaves_text_without_frontmatter_unchanged():
    assert (
        transition._update_probes("no frontmatter", "ready", ["1: human"], [], [], [])
        == "no frontmatter"
    )


def test_without_keys_leaves_text_without_frontmatter_unchanged():
    assert transition._without_keys("no frontmatter", ("closed_reason",)) == "no frontmatter"


def test_find_brief_locates_across_folders(root):
    p = transition.find_brief("build-the-billing-checkout-app", root)
    assert p == root / "in-progress" / "build-the-billing-checkout-app.md"


def test_find_brief_locates_a_brief_by_its_frontmatter_id(root):
    path = root / "ready" / "2026-11-04-product-ingest-3809-refresh-table.md"
    path.write_text(_brief("ready", "refresh-table", "Refresh"))
    assert transition.find_brief("refresh-table", root) == path


def test_find_brief_prefers_brief_folder_over_inbox_for_a_frontmatter_id(root):
    (root / "inbox" / "2026-11-04-early.md").write_text(_brief("inbox", "shared-id", "early"))
    ready = root / "ready" / "2026-11-05-later.md"
    ready.write_text(_brief("ready", "shared-id", "later"))
    assert transition.find_brief("shared-id", root) == ready


def test_find_brief_skips_a_brief_that_vanishes_after_the_listing(root):
    # A dangling symlink is listed by glob but cannot be read, as when another process moves a brief mid-scan.
    (root / "ready" / "0000-moved-away.md").symlink_to(root / "ready" / "gone.md")
    path = root / "ready" / "2026-11-04-dated-stem.md"
    path.write_text(_brief("ready", "fm-id", "T"))
    assert transition.find_brief("fm-id", root) == path


def test_move_by_frontmatter_id_keeps_the_filename(root):
    (root / "ready" / "2026-11-04-dated-stem.md").write_text(_brief("ready", "fm-id", "T"))
    new_path = transition.move_brief("fm-id", "in-progress", root, today="2026-11-23")
    assert new_path == root / "in-progress" / "2026-11-04-dated-stem.md"
    assert not (root / "ready" / "2026-11-04-dated-stem.md").exists()


def test_find_brief_returns_none_when_absent(root):
    assert transition.find_brief("does-not-exist", root) is None


def test_find_brief_locates_inbox_brief_by_exact_id(root):
    assert (
        transition.find_brief("raw-staging-thought", root)
        == root / "inbox" / "raw-staging-thought.md"
    )


def test_find_brief_prefers_brief_folder_over_inbox(root):
    (root / "inbox" / "rotate-the-api-key.md").write_text(
        _brief("inbox", "rotate-the-api-key", "dup")
    )
    assert (
        transition.find_brief("rotate-the-api-key", root)
        == root / "ready" / "rotate-the-api-key.md"
    )


PLACEHOLDER_BRIEF = """---
id: filed-by-add-task
title: Filed by add task
status: inbox
---

## Goal

Filed by add task

## Context

_none recorded_

## Success criteria

- [ ] Filed by add task is done.
"""


@pytest.mark.parametrize("target", ["ready", "in-progress"])
def test_move_promotes_enriched_inbox_brief(root, target):
    newp = transition.move_brief("enriched-staging-thought", target, root, today="2026-06-02")
    assert newp == root / target / "enriched-staging-thought.md"
    assert not (root / "inbox" / "enriched-staging-thought.md").exists()
    assert transition.fm(newp.read_text())["status"] == target


@pytest.mark.parametrize("target", ["ready", "in-progress"])
def test_move_refuses_to_promote_inbox_brief_naming_missing_fields(root, target):
    with pytest.raises(ValueError, match="cannot move to .* without criteria, context"):
        transition.move_brief("raw-staging-thought", target, root)
    assert (root / "inbox" / "raw-staging-thought.md").exists()
    assert not (root / target / "raw-staging-thought.md").exists()


def test_move_refuses_to_promote_an_add_task_placeholder_brief(root):
    (root / "inbox" / "filed-by-add-task.md").write_text(PLACEHOLDER_BRIEF)
    with pytest.raises(ValueError, match="without goal, criteria, context"):
        transition.move_brief("filed-by-add-task", "ready", root)


@pytest.mark.parametrize("target", ["done", "parked"])
def test_move_closes_an_unenriched_inbox_brief(root, target):
    basis = PARK if target == "parked" else CLOSE
    newp = transition.move_brief("raw-staging-thought", target, root, today="2026-06-02", **basis)
    assert newp == root / target / "raw-staging-thought.md"
    assert not (root / "inbox" / "raw-staging-thought.md").exists()
    assert transition.fm(newp.read_text())["status"] == target


BLOCK_ARGS = {
    "blocked_by": ["external:vendor"],
    "probes": ["1: human"],
    "confirmed": ["1: 2026-06-02 me"],
}


def test_move_refuses_to_block_an_unenriched_inbox_brief(root):
    with pytest.raises(ValueError, match="cannot move to blocked without criteria, context"):
        transition.move_brief("raw-staging-thought", "blocked", root, **BLOCK_ARGS)
    assert (root / "inbox" / "raw-staging-thought.md").exists()


def test_move_blocks_an_enriched_inbox_brief(root):
    newp = transition.move_brief("enriched-staging-thought", "blocked", root, **BLOCK_ARGS)
    assert newp == root / "blocked" / "enriched-staging-thought.md"


@pytest.fixture
def parked(root):
    """An un-enriched and an enriched brief, both already sitting in parked/."""
    for bid, extra in (("parked-raw", ""), ("parked-enriched", ENRICHMENT)):
        (root / "parked" / f"{bid}.md").write_text(
            _brief("parked", bid, bid, enrichment=extra, declared=DECLARED_NONE)
        )
    return root


@pytest.mark.parametrize("target", ["ready", "in-progress"])
def test_move_refuses_to_promote_unenriched_parked_brief_naming_missing_fields(parked, target):
    with pytest.raises(
        ValueError, match="still in parked/ and cannot move to .* without criteria, context"
    ):
        transition.move_brief("parked-raw", target, parked)
    assert (parked / "parked" / "parked-raw.md").exists()
    assert not (parked / target / "parked-raw.md").exists()


def test_move_refuses_to_block_an_unenriched_parked_brief(parked):
    with pytest.raises(ValueError, match="cannot move to blocked without criteria, context"):
        transition.move_brief("parked-raw", "blocked", parked, **BLOCK_ARGS)


def test_move_refuses_the_inbox_to_parked_to_ready_detour(parked):
    transition.move_brief("raw-staging-thought", "parked", parked, **PARK)
    with pytest.raises(ValueError, match="without criteria, context"):
        transition.move_brief("raw-staging-thought", "ready", parked)


@pytest.mark.parametrize("target", ["ready", "in-progress"])
def test_move_promotes_enriched_parked_brief(parked, target):
    newp = transition.move_brief("parked-enriched", target, parked, today="2026-06-02")
    assert newp == parked / target / "parked-enriched.md"
    assert not (parked / "parked" / "parked-enriched.md").exists()


@pytest.mark.parametrize("source", ["inbox", "ready", "in-progress"])
def test_move_keeps_parked_open_to_an_unenriched_brief(parked, source):
    (parked / source / "landing.md").write_text(_brief(source, "landing", "Landing"))
    newp = transition.move_brief("landing", "parked", parked, today="2026-06-02", **PARK)
    assert newp == parked / "parked" / "landing.md"


def test_move_closes_an_unenriched_parked_brief(parked):
    newp = transition.move_brief("parked-raw", "done", parked, today="2026-06-02", **CLOSE)
    assert newp == parked / "done" / "parked-raw.md"


def test_move_prefers_brief_folder_over_inbox_duplicate(root):
    (root / "inbox" / "rotate-the-api-key.md").write_text(
        _brief("inbox", "rotate-the-api-key", "dup")
    )
    newp = transition.move_brief("rotate-the-api-key", "in-progress", root, today="2026-06-02")
    assert newp == root / "in-progress" / "rotate-the-api-key.md"
    assert (root / "inbox" / "rotate-the-api-key.md").exists()


# --------------------------------------------------------------------------- #
# resolve_brief() — fuzzy matching
# --------------------------------------------------------------------------- #
def test_resolve_exact_id_wins(root):
    hits = transition.resolve_brief("rotate-the-api-key", root)
    assert hits[0]["id"] == "rotate-the-api-key"
    assert hits[0]["score"] >= 1000


def test_resolve_keyword_ranks_best_first(root):
    hits = transition.resolve_brief("staging", root)
    assert hits[0]["id"] == "provision-and-harden-the-staging-server"


def test_resolve_matches_on_title_words(root):
    hits = transition.resolve_brief("api key", root)
    assert hits[0]["id"] == "rotate-the-api-key"


def test_resolve_tighter_id_wins_tie(root):
    # Two briefs both contain "billing" + "checkout"; the short, specific id (the query
    # nearly IS its id) should outrank the long one that merely contains the words.
    (root / "ready" / "billing-checkout.md").write_text(
        _brief("ready", "billing-checkout", "Billing checkout")
    )
    hits = transition.resolve_brief("billing checkout", root)
    assert hits[0]["id"] == "billing-checkout"
    tight = next(h["score"] for h in hits if h["id"] == "billing-checkout")
    loose = next(h["score"] for h in hits if h["id"] == "build-the-billing-checkout-app")
    assert tight > loose


def test_resolve_matches_on_domain(root):
    ids = [h["id"] for h in transition.resolve_brief("billing", root)]
    assert "build-the-billing-checkout-app" in ids
    assert "rotate-the-api-key" in ids


def test_resolve_no_match_returns_empty(root):
    assert transition.resolve_brief("zzzznevermatches", root) == []


def test_resolve_excludes_inbox(root):
    ids = [h["id"] for h in transition.resolve_brief("staging", root)]
    assert "raw-staging-thought" not in ids


def test_resolve_includes_status_and_path(root):
    hit = transition.resolve_brief("staging", root)[0]
    assert hit["status"] == "ready"
    assert hit["path"].name == "provision-and-harden-the-staging-server.md"


def test_resolve_drops_one_char_tokens(root):
    # a lone "a" should not match everything via a longer id that contains it
    assert transition.resolve_brief("a", root) == []


# --------------------------------------------------------------------------- #
# _update_frontmatter()
# --------------------------------------------------------------------------- #
def test_update_frontmatter_sets_status_and_updated():
    out = transition._update_frontmatter(_brief("ready", "x", "T"), "in-progress", "2026-06-02")
    fm = transition.fm(out)
    assert fm["status"] == "in-progress"
    assert fm["updated"] == "2026-06-02"


def test_update_frontmatter_refuses_text_without_frontmatter():
    with pytest.raises(ValueError, match="no frontmatter"):
        transition._update_frontmatter("no fm here", "done", "2026-06-02")


def test_update_frontmatter_leaves_body_untouched():
    text = _brief("ready", "x", "status: ready in the body should survive")
    out = transition._update_frontmatter(text, "done", "2026-06-02")
    # only ONE frontmatter status line changed; body text intact
    assert "status: ready in the body should survive" in out
    assert transition.fm(out)["status"] == "done"


def test_update_frontmatter_leaves_assignee_alone_by_default():
    text = _brief("ready", "x", "T").replace("parent:", "assignee: alice\nparent:")
    out = transition._update_frontmatter(text, "done", "2026-06-02")
    assert transition.fm(out)["assignee"] == "alice"


def test_update_frontmatter_sets_existing_assignee():
    text = _brief("ready", "x", "T").replace("parent:", "assignee: alice\nparent:")
    out = transition._update_frontmatter(text, "in-progress", "2026-06-02", assignee="bob")
    assert transition.fm(out)["assignee"] == "bob"


def test_update_frontmatter_inserts_assignee_when_absent():
    # briefs written before the field existed have no assignee: line at all
    text = _brief("ready", "x", "T")
    assert "assignee:" not in text
    out = transition._update_frontmatter(text, "in-progress", "2026-06-02", assignee="bob")
    assert transition.fm(out)["assignee"] == "bob"
    assert transition.fm(out)["status"] == "in-progress"


def test_update_frontmatter_can_release_a_claim():
    text = _brief("ready", "x", "T").replace("parent:", "assignee: alice\nparent:")
    out = transition._update_frontmatter(text, "ready", "2026-06-02", assignee="")
    assert transition.fm(out)["assignee"] == ""
    # released as a bare key, with no trailing whitespace left behind
    assert [ln for ln in out.splitlines() if ln.startswith("assignee")] == ["assignee:"]


def test_update_frontmatter_writes_exactly_one_assignee_line():
    text = _brief("ready", "x", "T").replace("parent:", "assignee: alice\nparent:")
    out = transition._update_frontmatter(text, "done", "2026-06-02", assignee="bob")
    assert [ln for ln in out.splitlines() if ln.startswith("assignee")] == ["assignee: bob"]


def test_update_frontmatter_rewrites_only_the_first_assignee_line():
    # a hand-edited brief can end up with a duplicate key; rewrite the first, leave the rest
    text = _brief("ready", "x", "T").replace("parent:", "assignee: alice\nassignee: stray\nparent:")
    out = transition._update_frontmatter(text, "done", "2026-06-02", assignee="bob")
    assert [ln for ln in out.splitlines() if ln.startswith("assignee")] == [
        "assignee: bob",
        "assignee: stray",
    ]


def test_update_frontmatter_assignee_does_not_touch_body():
    text = _brief("ready", "x", "assignee: someone in the body should survive")
    out = transition._update_frontmatter(text, "done", "2026-06-02", assignee="bob")
    assert "assignee: someone in the body should survive" in out
    assert transition.fm(out)["assignee"] == "bob"


# --------------------------------------------------------------------------- #
# _append_log()
# --------------------------------------------------------------------------- #
def test_append_log_adds_dated_line():
    out = transition._append_log(_brief("ready", "x", "T"), "2026-06-02", "started")
    assert out.rstrip().endswith("2026-06-02: started")


def test_append_log_adds_header_when_missing():
    out = transition._append_log("---\nid: x\n---\n\nbody only\n", "2026-06-02", "started")
    assert "## Execution log" in out
    assert out.rstrip().endswith("2026-06-02: started")


# --------------------------------------------------------------------------- #
# move_brief()
# --------------------------------------------------------------------------- #
def test_move_ready_to_in_progress(root):
    newp = transition.move_brief("rotate-the-api-key", "in-progress", root, today="2026-06-02")
    assert newp == root / "in-progress" / "rotate-the-api-key.md"
    assert not (root / "ready" / "rotate-the-api-key.md").exists()
    fm = transition.fm(newp.read_text())
    assert fm["status"] == "in-progress"
    assert fm["updated"] == "2026-06-02"
    assert newp.read_text().rstrip().endswith("2026-06-02: started")


def test_move_default_log_per_status(root):
    p = transition.move_brief("rotate-the-api-key", "done", root, today="2026-06-02", **CLOSE)
    assert p.read_text().rstrip().endswith("2026-06-02: completed")


def test_move_custom_log_message(root):
    p = transition.move_brief(
        "rotate-the-api-key",
        "parked",
        root,
        log="ESCALATED — need the API provider login",
        today="2026-06-02",
        **PARK,
    )
    assert "ESCALATED — need the API provider login" in p.read_text()


def test_move_claims_the_brief(root):
    p = transition.move_brief(
        "rotate-the-api-key", "in-progress", root, assignee="alice", today="2026-06-02"
    )
    fm = transition.fm(p.read_text())
    assert fm["assignee"] == "alice"
    assert fm["status"] == "in-progress"


def test_move_without_assignee_leaves_the_claim_unchanged(root):
    claimed = transition.move_brief(
        "rotate-the-api-key", "in-progress", root, assignee="alice", today="2026-06-02"
    )
    assert transition.fm(claimed.read_text())["assignee"] == "alice"
    moved = transition.move_brief("rotate-the-api-key", "done", root, today="2026-06-03", **CLOSE)
    assert transition.fm(moved.read_text())["assignee"] == "alice"


def test_move_invalid_status_raises(root):
    with pytest.raises(ValueError, match="invalid status"):
        transition.move_brief("rotate-the-api-key", "bogus", root)


def test_move_missing_brief_raises(root):
    with pytest.raises(ValueError, match="no brief"):
        transition.move_brief("nope", "done", root)


def test_move_same_status_updates_in_place(root):
    p = transition.move_brief("rotate-the-api-key", "ready", root, today="2026-06-02")
    assert p == root / "ready" / "rotate-the-api-key.md"
    assert transition.fm(p.read_text())["updated"] == "2026-06-02"


def test_move_uses_today_by_default(root):
    import datetime

    p = transition.move_brief("rotate-the-api-key", "in-progress", root)
    assert transition.fm(p.read_text())["updated"] == datetime.date.today().isoformat()


def test_move_default_log_parked(root):
    p = transition.move_brief("rotate-the-api-key", "parked", root, today="2026-06-02", **PARK)
    assert (
        p.read_text().rstrip().endswith("2026-06-02: parked: waiting on legal (revisit 2026-12-15)")
    )


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"revisit": "2026-12-15"},
        {"reason": "waiting on legal"},
        {"reason": "parked", "revisit": "2026-12-15"},
        {"reason": "  ", "revisit": "2026-12-15"},
        {"reason": "waiting on legal", "revisit": "next week"},
        {"reason": "waiting on legal", "revisit": "2026-13-40"},
    ],
)
def test_move_to_parked_is_refused_without_a_real_reason_and_revisit_date(root, args):
    with pytest.raises(ValueError, match="moving to parked needs|not a real date"):
        transition.move_brief("rotate-the-api-key", "parked", root, **args)
    assert (root / "ready" / "rotate-the-api-key.md").exists()


def test_move_to_parked_records_reason_and_revisit_in_frontmatter_and_log(root):
    p = transition.move_brief(
        "rotate-the-api-key", "parked", root, today="2026-06-02", log="user asked", **PARK
    )
    got = transition.fm(p.read_text())
    assert (got["parked_reason"], got["revisit"]) == ("waiting on legal", "2026-12-15")
    assert (
        p.read_text()
        .rstrip()
        .endswith("2026-06-02: user asked: waiting on legal (revisit 2026-12-15)")
    )


def test_leaving_parked_drops_the_parked_record(root):
    transition.move_brief("rotate-the-api-key", "parked", root, **PARK)
    p = transition.move_brief("rotate-the-api-key", "inbox", root)
    assert "parked_reason" not in transition.fm(p.read_text())
    assert "revisit" not in transition.fm(p.read_text())


def test_reason_and_revisit_only_apply_to_a_move_to_parked(root):
    with pytest.raises(ValueError, match="only apply when moving a brief to parked"):
        transition.move_brief("rotate-the-api-key", "in-progress", root, **PARK)


def test_cli_parks_with_reason_and_revisit_and_refuses_without(root, capsys):
    argv = ["move", "rotate-the-api-key", "parked", "--root", str(root), "--no-sync"]
    with pytest.raises(SystemExit):
        transition.main(argv)
    assert "--reason" in capsys.readouterr().err
    transition.main([*argv, *CLI_PARK])
    got = transition.fm((root / "parked" / "rotate-the-api-key.md").read_text())
    assert got["parked_reason"] == "waiting on legal"


def test_move_default_log_back_to_ready(root):
    p = transition.move_brief("build-the-billing-checkout-app", "ready", root, today="2026-06-02")
    assert p.read_text().rstrip().endswith("2026-06-02: moved back to ready")


def test_move_default_log_to_inbox(root):
    p = transition.move_brief("rotate-the-api-key", "inbox", root, today="2026-06-02")
    assert p.read_text().rstrip().endswith("2026-06-02: returned to inbox")


# --------------------------------------------------------------------------- #
# find_brief / resolve cover every brief folder (not just ready/in-progress)
# --------------------------------------------------------------------------- #
def test_find_brief_locates_in_done(root):
    (root / "done" / "shipped-thing.md").write_text(
        _brief("done", "shipped-thing", "Shipped thing")
    )
    assert transition.find_brief("shipped-thing", root) == root / "done" / "shipped-thing.md"


def test_find_brief_locates_in_parked(root):
    p = transition.find_brief("decide-deploy-strategy", root)
    assert p == root / "parked" / "decide-deploy-strategy.md"


def test_resolve_finds_parked_brief(root):
    ids = [h["id"] for h in transition.resolve_brief("deploy strategy", root)]
    assert "decide-deploy-strategy" in ids


def test_resolve_matches_title_only(root):
    # The id contains none of the query words; only the title does. A title hit must
    # count POSITIVELY (a sign-flip would push the brief below zero and hide it).
    (root / "ready" / "rotate-creds.md").write_text(
        _brief("ready", "rotate-creds", "Rotate the database credential")
    )
    ids = [h["id"] for h in transition.resolve_brief("database credential", root)]
    assert "rotate-creds" in ids


def test_resolve_matches_tags_only(root):
    (root / "ready" / "tagged-thing.md").write_text(
        _brief("ready", "tagged-thing", "A thing", tags="[urgentwidget]")
    )
    ids = [h["id"] for h in transition.resolve_brief("urgentwidget", root)]
    assert "tagged-thing" in ids


# --------------------------------------------------------------------------- #
# main() CLI
# --------------------------------------------------------------------------- #
def test_main_move_error_exit_code_is_1(root):
    with pytest.raises(SystemExit) as exc:
        transition.main(["move", "nope", "done", "--root", str(root), "--no-sync"])
    assert exc.value.code == 1


def test_main_resolve_prints_candidates(root, capsys):
    transition.main(["resolve", "staging", "--root", str(root)])
    out = capsys.readouterr().out
    assert "provision-and-harden-the-staging-server" in out


def test_main_resolve_json(root, capsys):
    transition.main(["resolve", "staging", "--root", str(root), "--json"])
    import json

    data = json.loads(capsys.readouterr().out)
    assert data[0]["id"] == "provision-and-harden-the-staging-server"


def test_main_resolve_no_match_message(root, capsys):
    transition.main(["resolve", "zzzznever", "--root", str(root)])
    assert "No matching brief" in capsys.readouterr().out


def test_main_move_commits(root, monkeypatch, capsys):
    calls = {}

    def fake_sync(msg, rootpath=None, ids=()):
        calls.update(msg=msg, ids=list(ids))
        return True

    monkeypatch.setattr(transition, "sync_commit", fake_sync)
    transition.main(
        ["move", "rotate-the-api-key", "in-progress", "--root", str(root), "--today", "2026-06-02"]
    )
    assert (root / "in-progress" / "rotate-the-api-key.md").exists()
    assert "brief(rotate-the-api-key)" in calls["msg"]
    assert calls["ids"] == ["rotate-the-api-key"]


def test_main_move_accepts_assignee_flag(root, monkeypatch):
    monkeypatch.setattr(transition, "sync_commit", lambda *a, **k: True)
    transition.main(
        [
            "move",
            "rotate-the-api-key",
            "in-progress",
            "--assignee",
            "alice",
            "--root",
            str(root),
            "--today",
            "2026-06-02",
        ]
    )
    text = (root / "in-progress" / "rotate-the-api-key.md").read_text()
    assert transition.fm(text)["assignee"] == "alice"


def test_main_move_without_assignee_preserves_the_claim(root, monkeypatch):
    # guards the CLI default: a plain move must never silently release an existing claim
    monkeypatch.setattr(transition, "sync_commit", lambda *a, **k: True)
    transition.main(
        [
            "move",
            "rotate-the-api-key",
            "in-progress",
            "--assignee",
            "alice",
            "--root",
            str(root),
            "--today",
            "2026-06-02",
        ]
    )
    transition.main(
        [
            "move",
            "rotate-the-api-key",
            "done",
            *CLI_CLOSE,
            "--root",
            str(root),
            "--today",
            "2026-06-03",
        ]
    )
    text = (root / "done" / "rotate-the-api-key.md").read_text()
    assert transition.fm(text)["assignee"] == "alice"


def test_main_move_no_sync_skips_git(root, monkeypatch):
    called = {"n": 0}
    monkeypatch.setattr(
        transition, "sync_commit", lambda *a, **k: called.__setitem__("n", called["n"] + 1)
    )
    transition.main(
        ["move", "rotate-the-api-key", "done", *CLI_CLOSE, "--root", str(root), "--no-sync"]
    )
    assert called["n"] == 0


def test_main_move_missing_brief_exits(root):
    with pytest.raises(SystemExit):
        transition.main(["move", "nope", "done", "--root", str(root)])


def test_main_root_defaults_to_resolver(tmp_path, monkeypatch):
    # exercise the default-root branch hermetically: with --root omitted, main() must
    # fall back to resolve_root(). Point that at an empty temp queue via the env var so
    # the test never reads the machine's real ~/tasks.
    monkeypatch.setenv("CLAUDE_TASKS_DIR", str(tmp_path))
    transition.main(["resolve", "zzzznevermatches-xyz"])  # empty → no match, must not raise


# --------------------------------------------------------------------------- #
# Concurrency: move_brief is an atomic claim under repo_lock
# --------------------------------------------------------------------------- #
def test_move_brief_concurrent_only_one_wins(root, monkeypatch):
    """Two threads both find the same source path, then race to the lock.
    Whichever wins moves the file; the loser's path.exists() check returns False → ValueError.
    The winner's file has no doubled frontmatter."""
    import threading

    results: list = []
    errors: list = []
    barrier = threading.Barrier(2)

    orig_repo_lock = transition.repo_lock

    @contextlib.contextmanager
    def slow_lock(r, **kw):
        barrier.wait()  # both threads reach here before either acquires the lock
        with orig_repo_lock(r, **kw) as acquired:
            yield acquired

    monkeypatch.setattr(transition, "repo_lock", slow_lock)

    def claim():
        try:
            p = transition.move_brief(
                "provision-and-harden-the-staging-server",
                "in-progress",
                root,
                today="2026-06-02",
            )
            results.append(p)
        except ValueError:
            errors.append("claimed")

    t1 = threading.Thread(target=claim)
    t2 = threading.Thread(target=claim)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert len(results) == 1, f"expected 1 winner, got {len(results)}"
    assert len(errors) == 1, f"expected 1 loser, got {len(errors)}"
    content = results[0].read_text()
    assert content.count("status: in-progress") == 1, "frontmatter status line doubled"
    assert content.count("---") == 2, "frontmatter block doubled"


def test_move_brief_lock_timeout_raises(root, monkeypatch):
    """If the lock cannot be acquired within the timeout, RuntimeError is raised."""
    import contextlib

    @contextlib.contextmanager
    def fake_lock(_root, **_kw):
        yield False  # simulate timeout: acquired=False

    monkeypatch.setattr(transition, "repo_lock", fake_lock)
    with pytest.raises(RuntimeError, match="timed out"):
        transition.move_brief("rotate-the-api-key", "in-progress", root)


# --------------------------------------------------------------------------- #
# Frontmatter comment stripping (the shipped _template.md is fully commented)
# --------------------------------------------------------------------------- #
def test_fm_strips_an_inline_comment_from_a_populated_value():
    parsed = transition.fm("---\nstatus: ready # ready | done\n---\n")
    assert parsed["status"] == "ready"


def test_fm_reads_a_comment_only_value_as_empty():
    parsed = transition.fm("---\nassignee: # OPTIONAL who has claimed this\n---\n")
    assert parsed["assignee"] == ""


def test_fm_keeps_a_hash_that_is_part_of_the_value():
    parsed = transition.fm("---\ntitle: fix issue#42\n---\n")
    assert parsed["title"] == "fix issue#42"


def test_fm_parses_the_shipped_template_without_comment_pollution():
    """A brief copied from _template.md must not read as claimed-by-a-comment."""
    import init_queue

    parsed = transition.fm(init_queue.QUEUE_TEMPLATE)
    assert parsed["assignee"] == ""
    assert parsed["status"] == "ready"
    assert parsed["importance"] == ""
    assert parsed["autonomy"] == ""
    assert parsed["due"] == ""
    assert parsed["domain"] == ""
    assert parsed["parent"] == ""
    assert parsed["requires-repo"] == ""
    assert parsed["tags"] == "[]"


# --------------------------------------------------------------------------- #
# Claim conflicts — serialising claims within a checkout
# --------------------------------------------------------------------------- #
def test_move_rejects_claiming_a_brief_someone_else_holds(root):
    transition.move_brief(
        "rotate-the-api-key", "in-progress", root, assignee="alice", today="2026-06-02"
    )
    with pytest.raises(ValueError, match="already claimed by 'alice'"):
        transition.move_brief(
            "rotate-the-api-key", "in-progress", root, assignee="bob", today="2026-06-03"
        )


def test_move_rejected_claim_leaves_the_brief_untouched(root):
    claimed = transition.move_brief(
        "rotate-the-api-key", "in-progress", root, assignee="alice", today="2026-06-02"
    )
    before = claimed.read_text()
    with contextlib.suppress(ValueError):
        transition.move_brief(
            "rotate-the-api-key", "done", root, assignee="bob", today="2026-06-03", **CLOSE
        )
    assert claimed.read_text() == before
    assert not (root / "done" / "rotate-the-api-key.md").exists()


def test_move_allows_the_same_assignee_to_reclaim(root):
    transition.move_brief(
        "rotate-the-api-key", "in-progress", root, assignee="alice", today="2026-06-02"
    )
    p = transition.move_brief(
        "rotate-the-api-key", "done", root, assignee="alice", today="2026-06-03", **CLOSE
    )
    assert transition.fm(p.read_text())["assignee"] == "alice"
    assert transition.fm(p.read_text())["status"] == "done"


def test_move_allows_claiming_an_unclaimed_brief(root):
    p = transition.move_brief(
        "rotate-the-api-key", "in-progress", root, assignee="bob", today="2026-06-02"
    )
    assert transition.fm(p.read_text())["assignee"] == "bob"


def test_move_allows_releasing_someone_elses_claim(root):
    """Releasing is the documented way to free a brief stuck under a dead claim."""
    transition.move_brief(
        "rotate-the-api-key", "in-progress", root, assignee="alice", today="2026-06-02"
    )
    p = transition.move_brief("rotate-the-api-key", "ready", root, assignee="", today="2026-06-03")
    assert transition.fm(p.read_text())["assignee"] == ""


def test_move_can_claim_after_a_release(root):
    transition.move_brief(
        "rotate-the-api-key", "in-progress", root, assignee="alice", today="2026-06-02"
    )
    transition.move_brief("rotate-the-api-key", "ready", root, assignee="", today="2026-06-03")
    p = transition.move_brief(
        "rotate-the-api-key", "in-progress", root, assignee="bob", today="2026-06-04"
    )
    assert transition.fm(p.read_text())["assignee"] == "bob"


def test_move_conflict_names_both_claimants(root):
    transition.move_brief(
        "rotate-the-api-key", "in-progress", root, assignee="alice", today="2026-06-02"
    )
    with pytest.raises(ValueError) as exc:
        transition.move_brief(
            "rotate-the-api-key", "done", root, assignee="bob", today="2026-06-03", **CLOSE
        )
    msg = str(exc.value)
    assert "rotate-the-api-key" in msg  # which brief
    assert "'alice'" in msg  # who holds it
    assert "'bob'" in msg  # who was refused
    assert '--assignee ""' in msg  # how to force it free


def test_move_ignores_a_claim_conflict_when_no_assignee_is_passed(root):
    """A plain move must keep preserving the claim silently, not raise."""
    transition.move_brief(
        "rotate-the-api-key", "in-progress", root, assignee="alice", today="2026-06-02"
    )
    p = transition.move_brief("rotate-the-api-key", "done", root, today="2026-06-03", **CLOSE)
    assert transition.fm(p.read_text())["assignee"] == "alice"


def test_move_treats_a_whitespace_only_claim_as_a_release(root):
    transition.move_brief(
        "rotate-the-api-key", "in-progress", root, assignee="alice", today="2026-06-02"
    )
    p = transition.move_brief(
        "rotate-the-api-key", "ready", root, assignee="   ", today="2026-06-03"
    )
    assert transition.fm(p.read_text())["assignee"] == ""


def test_move_claim_conflict_is_checked_under_the_lock(root, monkeypatch):
    """The check must read the assignee inside the lock, not from a pre-lock snapshot.

    Simulates the race: a first actor's claim lands after our find_brief but before we
    take the lock. Rewriting the file from inside the lock acquisition proves the
    conflict is detected against the current on-disk state.
    """
    real_lock = transition.repo_lock

    @contextlib.contextmanager
    def racing_lock(root_, **kw):
        path = root_ / "ready" / "rotate-the-api-key.md"
        path.write_text(path.read_text().replace("parent:", "assignee: alice\nparent:"))
        with real_lock(root_, **kw) as acquired:
            yield acquired

    monkeypatch.setattr(transition, "repo_lock", racing_lock)
    with pytest.raises(ValueError, match="already claimed by 'alice'"):
        transition.move_brief(
            "rotate-the-api-key", "in-progress", root, assignee="bob", today="2026-06-03"
        )


# --------------------------------------------------------------------------- #
# --assignee is a single-line value (no frontmatter injection)
# --------------------------------------------------------------------------- #
def test_main_move_rejects_a_newline_in_assignee(root, monkeypatch, capsys):
    monkeypatch.setattr(transition, "sync_commit", lambda *a, **k: True)
    with pytest.raises(SystemExit) as exc:
        transition.main(
            [
                "move",
                "rotate-the-api-key",
                "in-progress",
                "--assignee",
                "alice\nstatus: done",
                "--root",
                str(root),
            ]
        )
    assert exc.value.code == 1
    assert "must be a single line" in capsys.readouterr().err
    # the injection never reached the file
    assert (root / "ready" / "rotate-the-api-key.md").exists()
    assert not (root / "in-progress" / "rotate-the-api-key.md").exists()


def test_main_move_rejects_a_carriage_return_in_assignee(root, monkeypatch, capsys):
    monkeypatch.setattr(transition, "sync_commit", lambda *a, **k: True)
    with pytest.raises(SystemExit) as exc:
        transition.main(
            [
                "move",
                "rotate-the-api-key",
                "in-progress",
                "--assignee",
                "alice\rbob",
                "--root",
                str(root),
            ]
        )
    assert exc.value.code == 1
    assert "must be a single line" in capsys.readouterr().err


def test_main_move_reports_a_claim_conflict_and_exits_nonzero(root, monkeypatch, capsys):
    monkeypatch.setattr(transition, "sync_commit", lambda *a, **k: True)
    transition.main(
        [
            "move",
            "rotate-the-api-key",
            "in-progress",
            "--assignee",
            "alice",
            "--root",
            str(root),
            "--today",
            "2026-06-02",
        ]
    )
    with pytest.raises(SystemExit) as exc:
        transition.main(
            [
                "move",
                "rotate-the-api-key",
                "done",
                *CLI_CLOSE,
                "--assignee",
                "bob",
                "--root",
                str(root),
                "--today",
                "2026-06-03",
            ]
        )
    assert exc.value.code == 1
    assert "already claimed by 'alice'" in capsys.readouterr().err
    assert (root / "in-progress" / "rotate-the-api-key.md").exists()


def test_main_move_release_frees_a_claim_through_the_cli(root, monkeypatch):
    monkeypatch.setattr(transition, "sync_commit", lambda *a, **k: True)
    transition.main(
        [
            "move",
            "rotate-the-api-key",
            "in-progress",
            "--assignee",
            "alice",
            "--root",
            str(root),
            "--today",
            "2026-06-02",
        ]
    )
    transition.main(
        [
            "move",
            "rotate-the-api-key",
            "ready",
            "--assignee",
            "",
            "--root",
            str(root),
            "--today",
            "2026-06-03",
        ]
    )
    text = (root / "ready" / "rotate-the-api-key.md").read_text()
    assert transition.fm(text)["assignee"] == ""


# --------------------------------------------------------------------------- #
# blocked state
# --------------------------------------------------------------------------- #
def test_move_to_blocked_records_blockers_and_moves_the_file(root):
    new = transition.move_brief(
        "rotate-the-api-key",
        "blocked",
        root,
        blocked_by=["build-the-billing-checkout-app", "external:key vault access"],
        probes=["2: exit 10"],
        today="2026-06-02",
    )
    assert new == root / "blocked" / "rotate-the-api-key.md"
    text = new.read_text()
    assert (
        transition.fm(text)["blocked_by"]
        == "[build-the-billing-checkout-app, external:key vault access]"
    )
    assert transition.fm(text)["status"] == "blocked"
    assert "2026-06-02: blocked" in text


def test_move_to_blocked_needs_a_reason(root):
    with pytest.raises(ValueError, match="needs --blocked-by"):
        transition.move_brief("rotate-the-api-key", "blocked", root)
    assert (root / "ready" / "rotate-the-api-key.md").exists()


def test_move_to_blocked_rejects_self_and_unknown_ids(root):
    with pytest.raises(ValueError, match="by itself"):
        transition.move_brief(
            "rotate-the-api-key", "blocked", root, blocked_by=["rotate-the-api-key"]
        )
    with pytest.raises(ValueError, match="unknown blocker"):
        transition.move_brief("rotate-the-api-key", "blocked", root, blocked_by=["nope"])


def test_leaving_blocked_clears_blocked_by(root):
    transition.move_brief(
        "rotate-the-api-key", "blocked", root, blocked_by=["external:x"], probes=["1: exit 10"]
    )
    new = transition.move_brief("rotate-the-api-key", "ready", root)
    assert transition.fm(new.read_text())["blocked_by"] == "[]"
    assert "blocked_probe" not in new.read_text()


def test_move_to_blocked_without_a_probe_is_refused(root):
    with pytest.raises(ValueError, match="no probe"):
        transition.move_brief("rotate-the-api-key", "blocked", root, blocked_by=["external:x"])
    assert (root / "ready" / "rotate-the-api-key.md").exists()
    assert not (root / "blocked" / "rotate-the-api-key.md").exists()


def test_a_second_external_blocker_needs_its_own_probe(root):
    with pytest.raises(ValueError, match=r"\[2\]"):
        transition.move_brief(
            "rotate-the-api-key",
            "blocked",
            root,
            blocked_by=["external:a", "external:b"],
            probes=["1: exit 10"],
        )


def test_probes_survive_the_move_and_dropping_a_blocker_renumbers_them(root):
    import unblock

    new = transition.move_brief(
        "rotate-the-api-key",
        "blocked",
        root,
        blocked_by=["external:a", "external:b"],
        probes=["1: exit 0", "2: exit 10"],
    )
    assert transition.fm_repeated(new.read_text())["blocked_probe"] == ["1: exit 0", "2: exit 10"]
    assert unblock.resolve_external(root, "rotate-the-api-key", "a") is False
    assert transition.fm_repeated(new.read_text())["blocked_probe"] == ["1: exit 10"]


def test_blocked_briefs_are_resolvable(root):
    transition.move_brief(
        "rotate-the-api-key", "blocked", root, blocked_by=["external:x"], probes=["1: exit 10"]
    )
    assert [h["status"] for h in transition.resolve_brief("rotate api key", root)] == ["blocked"]


def test_cli_blocked_by_flag_then_done_auto_unblocks(root, monkeypatch, capsys):
    msgs, named = [], []
    monkeypatch.setattr(
        transition,
        "sync_commit",
        lambda msg, r=None, ids=(): (msgs.append(msg), named.append(list(ids))),
    )
    dep = "build-the-billing-checkout-app"
    transition.main(
        [
            "move",
            "rotate-the-api-key",
            "blocked",
            "--blocked-by",
            dep,
            "--root",
            str(root),
            "--today",
            "2026-06-02",
        ]
    )
    assert (root / "blocked" / "rotate-the-api-key.md").exists()
    transition.main(["move", dep, "done", *CLI_CLOSE, "--root", str(root), "--today", "2026-06-03"])
    assert "unblocked rotate-the-api-key" in capsys.readouterr().out
    assert (root / "ready" / "rotate-the-api-key.md").exists()
    assert (root / "done" / f"{dep}.md").exists()
    assert len(msgs) == 2
    assert named[-1] == [dep, "rotate-the-api-key"]


def test_cli_move_to_blocked_without_reason_exits_nonzero(root, capsys):
    with pytest.raises(SystemExit):
        transition.main(["move", "rotate-the-api-key", "blocked", "--root", str(root), "--no-sync"])
    assert "needs --blocked-by" in capsys.readouterr().err


def test_a_human_probe_needs_a_dated_confirmation(root):
    with pytest.raises(ValueError, match=r"\[1\]"):
        transition.move_brief(
            "rotate-the-api-key", "blocked", root, blocked_by=["external:x"], probes=["1: human"]
        )
    new = transition.move_brief(
        "rotate-the-api-key",
        "blocked",
        root,
        blocked_by=["external:x"],
        probes=["1: human"],
        confirmed=["1: 2026-06-02 alice"],
    )
    assert transition.fm_repeated(new.read_text())["blocked_confirmed"] == ["1: 2026-06-02 alice"]


def test_dropping_a_middle_blocker_renumbers_later_probes_and_confirmations():
    block = "id: a\nblocked_probe: 1: exit 10\nblocked_probe: 2: exit 10\nblocked_probe: 3: human\nblocked_confirmed: 3: 2026-06-02 k"
    assert transition.drop_blocker_lines(block, 2).splitlines()[1:] == [
        "blocked_probe: 1: exit 10",
        "blocked_probe: 2: human",
        "blocked_confirmed: 2: 2026-06-02 k",
    ]


def test_replacing_a_blocker_drops_the_old_blockers_probe_and_confirmation(root):
    transition.move_brief(
        "rotate-the-api-key",
        "blocked",
        root,
        blocked_by=["external:old"],
        probes=["1: human"],
        confirmed=["1: 2026-06-02 alice"],
    )
    with pytest.raises(ValueError, match=r"\[1\]"):
        transition.move_brief("rotate-the-api-key", "blocked", root, blocked_by=["external:new"])


def test_reordering_blockers_carries_each_probe_with_its_blocker(root):
    transition.move_brief(
        "rotate-the-api-key",
        "blocked",
        root,
        blocked_by=["external:a", "external:b"],
        probes=["1: exit 10", "2: human"],
        confirmed=["2: 2026-06-02 alice"],
    )
    new = transition.move_brief(
        "rotate-the-api-key", "blocked", root, blocked_by=["external:b", "external:a"]
    )
    repeated = transition.fm_repeated(new.read_text())
    assert repeated["blocked_probe"] == ["1: human", "2: exit 10"]
    assert repeated["blocked_confirmed"] == ["1: 2026-06-02 alice"]


def _reblock(root, blocked_by, **kw):
    return transition.fm_repeated(
        transition.move_brief(
            "rotate-the-api-key", "blocked", root, blocked_by=blocked_by, **kw
        ).read_text()
    )


def test_an_unchanged_list_keeps_probes_and_a_new_probe_wins_for_its_number(root):
    _reblock(root, ["external:a", "external:b"], probes=["1: exit 10", "2: exit 10"])
    assert _reblock(root, ["external:a", "external:b"])["blocked_probe"] == [
        "1: exit 10",
        "2: exit 10",
    ]
    assert _reblock(root, ["external:a", "external:b"], probes=["2: exit 0"])["blocked_probe"] == [
        "1: exit 10",
        "2: exit 0",
    ]


# --------------------------------------------------------------------------- #
# Evidence warning on done
# --------------------------------------------------------------------------- #
EVIDENCE_ROW = """brief = "rotate-the-api-key"

[[evidence]]
kind = "screenshot"
link = "https://example.test/key.png"
caption = "The new key in use"
access = "org"
recorded_on = 2026-06-02
"""


def _require_evidence(root, bid="rotate-the-api-key"):
    path = root / "ready" / f"{bid}.md"
    path.write_text(path.read_text().replace("---\n", "---\nevidence: required\n", 1))


def _record_facts(root, text):
    (root / "facts").mkdir(exist_ok=True)
    (root / "facts" / "rotate-the-api-key.toml").write_text(text)


def test_done_without_evidence_warns_once_and_still_moves(root, capsys):
    _require_evidence(root)
    new_path = transition.move_brief("rotate-the-api-key", "done", root, **CLOSE)
    assert new_path == root / "done" / "rotate-the-api-key.md"
    err = capsys.readouterr().err
    assert err.count("rotate-the-api-key requires evidence") == 1


def test_done_with_evidence_recorded_is_silent(root, capsys):
    _require_evidence(root)
    _record_facts(root, EVIDENCE_ROW)
    transition.move_brief("rotate-the-api-key", "done", root, **CLOSE)
    assert capsys.readouterr().err == ""


def test_done_without_the_requirement_is_silent(root, capsys):
    transition.move_brief("rotate-the-api-key", "done", root, **CLOSE)
    assert capsys.readouterr().err == ""


def test_a_move_that_is_not_done_does_not_check_evidence(root, capsys):
    _require_evidence(root)
    transition.move_brief("rotate-the-api-key", "in-progress", root)
    assert capsys.readouterr().err == ""


def test_cli_done_without_evidence_warns_and_exits_zero(root, monkeypatch, capsys):
    _require_evidence(root)
    monkeypatch.setattr(transition, "sync_commit", lambda *a, **k: None)
    transition.main(
        ["move", "rotate-the-api-key", "done", *CLI_CLOSE, "--root", str(root), "--no-sync"]
    )
    captured = capsys.readouterr()
    assert "rotate-the-api-key requires evidence" in captured.err
    assert "rotate-the-api-key → done" in captured.out


def test_a_move_whose_only_if_turns_false_under_the_lock_is_refused(root):
    with pytest.raises(ValueError, match="changed while waiting for the lock"):
        transition.move_brief("rotate-the-api-key", "done", root, only_if=lambda: False)
    assert (root / "ready" / "rotate-the-api-key.md").exists()


def _blocked_by_line(path):
    lines = [ln for ln in path.read_text().splitlines() if ln.startswith("blocked_by:")]
    assert len(lines) <= 1
    return lines[0] if lines else None


def test_a_move_that_is_not_a_judgement_leaves_an_absent_blocked_by_absent(root):
    newp = transition.move_brief("rotate-the-api-key", "in-progress", root, today="2026-06-02")
    assert _blocked_by_line(newp) is None


def test_a_move_that_is_not_a_judgement_leaves_a_declared_blocked_by_untouched(root):
    path = root / "ready" / "rotate-the-api-key.md"
    path.write_text(
        path.read_text().replace("related: []", "blocked_by: [other-brief]\nrelated: []")
    )
    newp = transition.move_brief("rotate-the-api-key", "in-progress", root, today="2026-06-02")
    assert _blocked_by_line(newp) == "blocked_by: [other-brief]"


def test_leaving_blocked_writes_an_empty_blocked_by(root):
    transition.move_brief("rotate-the-api-key", "blocked", root, **BLOCK_ARGS)
    newp = transition.move_brief("rotate-the-api-key", "ready", root, today="2026-06-02")
    assert _blocked_by_line(newp) == "blocked_by: []"


def test_no_deps_writes_an_empty_blocked_by(root):
    newp = transition.move_brief(
        "rotate-the-api-key", "in-progress", root, today="2026-06-02", no_deps=True
    )
    assert _blocked_by_line(newp) == "blocked_by: []"


def test_moving_to_blocked_writes_the_given_blockers(root):
    newp = transition.move_brief("rotate-the-api-key", "blocked", root, **BLOCK_ARGS)
    assert _blocked_by_line(newp) == "blocked_by: [external:vendor]"


def test_promoting_an_undeclared_brief_from_inbox_is_refused(root):
    path = root / "inbox" / "enriched-staging-thought.md"
    path.write_text(path.read_text().replace(DECLARED_NONE, ""))
    with pytest.raises(ValueError, match="declares no dependencies"):
        transition.move_brief("enriched-staging-thought", "ready", root, today="2026-06-02")
    assert path.exists()


def test_promoting_an_undeclared_brief_is_allowed_with_no_deps_and_declares_it(root):
    path = root / "inbox" / "enriched-staging-thought.md"
    path.write_text(path.read_text().replace(DECLARED_NONE, ""))
    newp = transition.move_brief(
        "enriched-staging-thought", "ready", root, today="2026-06-02", no_deps=True
    )
    assert _blocked_by_line(newp) == "blocked_by: []"


def test_move_to_blocked_accepts_a_date_dependency_without_a_probe(root):
    new = transition.move_brief(
        "rotate-the-api-key", "blocked", root, blocked_by=["date:2026-12-01"], today="2026-06-02"
    )
    assert transition.fm(new.read_text())["blocked_by"] == "[date:2026-12-01]"


def test_move_to_blocked_rejects_a_malformed_date(root):
    with pytest.raises(ValueError, match="date:YYYY-MM-DD"):
        transition.move_brief("rotate-the-api-key", "blocked", root, blocked_by=["date:next week"])
    assert (root / "ready" / "rotate-the-api-key.md").exists()


def test_move_to_blocked_accepts_a_pr_dependency_without_a_probe(root):
    new = transition.move_brief(
        "rotate-the-api-key", "blocked", root, blocked_by=["pr:o/r#7"], today="2026-06-02"
    )
    assert transition.fm(new.read_text())["blocked_by"] == "[pr:o/r#7]"


@pytest.mark.parametrize("item", ["pr:o/r", "pr:x; rm -rf ~#7", "pr:o/r#seven"])
def test_move_to_blocked_rejects_a_malformed_pr_dependency(root, item):
    with pytest.raises(ValueError, match="pr:owner/repo#N"):
        transition.move_brief("rotate-the-api-key", "blocked", root, blocked_by=[item])
    assert (root / "ready" / "rotate-the-api-key.md").exists()


def test_set_frontmatter_fields_sets_new_and_existing_keys_and_keeps_the_body():
    text = "---\nid: b1\nstatus: ready\n---\n\nBody line\n"
    out = transition.set_frontmatter_fields(text, {"status": "ready", "lease_holder": "laptop@h:1"})
    assert out == "---\nid: b1\nstatus: ready\nlease_holder: laptop@h:1\n---\n\nBody line\n"


def test_set_frontmatter_fields_refuses_a_brief_with_no_block():
    with pytest.raises(ValueError, match="no frontmatter block"):
        transition.set_frontmatter_fields("just prose\n", {"a": "b"})


def test_move_sets_extra_frontmatter_fields_flattened_to_one_line(root):
    newp = transition.move_brief(
        "raw-staging-thought",
        "done",
        root,
        today="2026-06-02",
        settle_with="PR #12 merged",
        fields={"closed_reason": "evidence", "closed_evidence": "obsolete,\n  superseded"},
    )
    fields = transition.fm(newp.read_text())
    assert (fields["closed_reason"], fields["closed_evidence"]) == (
        "evidence",
        "obsolete, superseded",
    )
    assert fields["status"] == "done"


def test_set_fields_refuses_text_without_frontmatter_so_a_record_is_never_dropped():
    with pytest.raises(ValueError, match="no frontmatter"):
        transition._set_fields("no frontmatter\n", {"closed_reason": "evidence"})


def test_set_fields_with_nothing_to_set_leaves_any_text_alone():
    assert transition._set_fields("no frontmatter\n", {}) == "no frontmatter\n"


def test_a_done_move_survives_an_unrelated_brief_moved_away_mid_scan(
    root, monkeypatch, capsys, vanish_on_first_read
):
    ghost = root / "ready" / "moved-by-another-session.md"
    ghost.write_text(
        _brief(
            "ready", "moved-by-another-session", "Moved by another session", declared=DECLARED_NONE
        )
    )
    vanish_on_first_read(ghost)
    commits = []
    monkeypatch.setattr(transition, "sync_commit", lambda msg, *a, **k: commits.append(msg))

    transition.main(
        [
            "move",
            "rotate-the-api-key",
            "done",
            *CLI_CLOSE,
            "--root",
            str(root),
            "--today",
            "2026-06-03",
        ]
    )

    assert (root / "done" / "rotate-the-api-key.md").exists()
    assert commits == ["brief(rotate-the-api-key): → done"]
    assert "next:" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# A brief written without a frontmatter block can still be moved
# --------------------------------------------------------------------------- #
BARE_ENRICHED = """# Land the config change

## Goal

Land the config change.

## Context

Written by hand, never given a frontmatter block.

## Success criteria

- [ ] The change is merged.
"""

BARE_CLOSING = {
    "settle-with": ({"settle_with": "PR #12 merged"}, "evidence"),
    "wont-do": ({"wont_do": "obsolete since the rewrite"}, "wont-do"),
    "superseded-by": ({"superseded_by": ["carries-the-change"]}, "superseded"),
}
BARE_TARGETS = {
    "ready": {"no_deps": True},
    "in-progress": {"no_deps": True},
    "blocked": BLOCK_ARGS,
    "parked": PARK,
}


@pytest.fixture
def bare(root):
    (root / "inbox" / "hand-written.md").write_text(BARE_ENRICHED)
    (root / "ready" / "carries-the-change.md").write_text(
        _brief("ready", "carries-the-change", "Carries the change", enrichment=ENRICHMENT)
        + "\n- [ ] The change is merged.\n"
    )
    return root


def _moved(bare, target, **kwargs):
    newp = transition.move_brief("hand-written", target, bare, today="2026-06-02", **kwargs)
    assert not (bare / "inbox" / "hand-written.md").exists()
    return newp, transition.fm(newp.read_text())


@pytest.mark.parametrize("target", list(BARE_TARGETS))
def test_move_gives_a_bare_brief_a_frontmatter_block_for_every_open_target(bare, target):
    newp, front = _moved(bare, target, **BARE_TARGETS[target])
    assert newp == bare / target / "hand-written.md"
    assert (front["id"], front["status"], front["created"], front["updated"]) == (
        "hand-written",
        target,
        "2026-06-02",
        "2026-06-02",
    )
    assert newp.read_text().count("## Goal") == 1


@pytest.mark.parametrize("basis", list(BARE_CLOSING))
def test_move_closes_a_bare_brief_on_each_closing_basis(bare, basis):
    kwargs, reason = BARE_CLOSING[basis]
    newp, front = _moved(bare, "done", **kwargs)
    assert (front["status"], front["closed_reason"]) == ("done", reason)
    assert "- [ ]" not in newp.read_text()


def test_move_parks_a_bare_brief_recording_why_and_when(bare):
    _, front = _moved(bare, "parked", **PARK)
    assert (front["parked_reason"], front["revisit"]) == ("waiting on legal", "2026-12-15")


def test_move_still_refuses_a_bare_brief_that_lacks_context(root):
    (root / "inbox" / "hand-written.md").write_text("# Notes\n\n## Goal\n\nDo it.\n")
    with pytest.raises(ValueError, match="cannot move to ready without criteria, context"):
        transition.move_brief("hand-written", "ready", root, no_deps=True)
    assert (root / "inbox" / "hand-written.md").read_text().startswith("# Notes")
