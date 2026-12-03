"""Tests for triage_promote.py: the gate from inbox/ to ready/ and the write that crosses it."""

import pytest
from transition import BRIEF_DIRS
from triage_brief import InboxBrief, load_inbox
from triage_enrich import DECISION_LABEL, Basis, Fill
from triage_promote import (
    SEARCHED,
    Gate,
    Unsettled,
    answered,
    depends_on_nothing,
    promote,
    record,
    rewrite,
)

from tests.queue_helpers import inbox_text, make_inbox

READY = dict(goal="Ship it.", criteria=("It ships.",), blocked_by="[]")
GATE = Gate({"o/r#1", "o/r#2"}.__contains__)
TODAY = "2026-12-03"


def _brief(tmp_path, **kw):
    return InboxBrief(tmp_path / "b.md", inbox_text("b", **kw))


def test_a_complete_brief_citing_a_live_source_promotes_as_filed(tmp_path):
    assert GATE.as_filed(_brief(tmp_path, context="Per o/r#2.", **READY)).reason == "ready as filed"


def test_a_complete_brief_promotes_as_filed_whether_or_not_its_sources_are_live(tmp_path):
    for context in ("Per o/r#9.", "Edit add_task.py, see ABC-1.", "Because."):
        assert GATE.as_filed(_brief(tmp_path, context=context, **READY)) is not None, context


def test_a_context_without_a_source_gains_the_brief_s_live_sources(tmp_path):
    b = _brief(tmp_path, title="Fix o/r#1 and ABC-1", context="Because.", **READY)
    assert "Sources cited in this brief: o/r#1" in GATE.with_cited_context(b).context
    assert GATE.as_filed(b) is not None


def test_cited_context_is_unchanged_when_nothing_live_to_add(tmp_path):
    for b in (
        _brief(tmp_path, context="Per o/r#2."),
        _brief(tmp_path, title="Fix o/r#1"),
        _brief(tmp_path, title="Fix ABC-1", context="Because."),
    ):
        assert GATE.with_cited_context(b) is b


def test_the_execution_log_s_tool_name_is_not_a_source(tmp_path):
    b = _brief(tmp_path, context="Because.", **READY)
    assert (
        "add_task.py"
        not in InboxBrief(b.path, b.text + "\n## Execution log\n\nfiled by add_task.py\n").sources
    )


def test_a_grounded_fill_promotes_and_a_fabricated_one_does_not(tmp_path):
    b = _brief(tmp_path, title="Fix o/r#1")
    assert GATE.enriched(b, Fill("Ship.", ("Done.",), "Start at o/r#1.", ())) is not None
    assert GATE.enriched(b, Fill("Ship.", ("Done.",), "Start at o/r#9.", ())) is None


def test_only_briefs_missing_fields_with_a_live_source_need_a_fill(tmp_path):
    assert GATE.needs_fill(_brief(tmp_path, title="Fix o/r#1"))
    assert not GATE.needs_fill(_brief(tmp_path, title="Fix ABC-1"))
    assert not GATE.needs_fill(_brief(tmp_path, context="Per o/r#2.", **READY))


def test_enrich_all_batches_and_keeps_passing_fills(tmp_path):
    briefs = [InboxBrief(tmp_path / f"{i}.md", inbox_text(i, title="Fix o/r#1")) for i in "abc"]
    calls = []

    def predict(batch):
        calls.append(len(batch))
        return {
            b.id: Fill("Ship.", ("Done.",), f"Start at o/r#{1 if b.id == 'a' else 9}.", ())
            for b in batch
        }

    assert [p.original.id for p in GATE.enrich_all(briefs, predict, size=2, jobs=2)] == ["a"]
    assert sorted(calls) == [1, 2]


def test_promote_writes_the_candidate_and_moves_it_to_ready(tmp_path):
    root = make_inbox(
        tmp_path, {"b": inbox_text("b", title="Fix o/r#1", context="Because.", **READY)}
    )
    [b] = load_inbox(root)
    assert promote(GATE.as_filed(b), root, "2026-11-11")
    text = (root / "ready" / "b.md").read_text()
    assert "status: ready" in text and "promoted by inbox-triage: ready as filed" in text


@pytest.mark.parametrize("folder", BRIEF_DIRS)
def test_promote_drops_the_inbox_copy_of_a_brief_already_triaged(tmp_path, folder):
    root = make_inbox(tmp_path, {"b": inbox_text("b", context="Per o/r#2.", **READY)})
    [b] = load_inbox(root)
    twin = root / folder / "b.md"
    twin.parent.mkdir(exist_ok=True)
    twin.write_text(b.text.replace("status: inbox", f"status: {folder}"))
    kept = twin.read_text()
    assert promote(GATE.as_filed(b), root, "2026-11-11")
    assert not b.path.exists()
    assert twin.read_text() == kept
    assert promote(GATE.as_filed(b), root, "2026-11-11") is False


def test_promote_skips_a_brief_changed_or_gone_since_it_was_read(tmp_path):
    root = make_inbox(tmp_path, {"b": inbox_text("b", context="Per o/r#2.", **READY)})
    [b] = load_inbox(root)
    p = GATE.as_filed(b)
    b.path.write_text(b.text + "\nedited\n")
    assert not promote(p, root, "2026-11-11")
    b.path.unlink()
    assert not promote(p, root, "2026-11-11")


def test_a_fill_naming_a_blocker_is_not_promoted(tmp_path):
    b = _brief(tmp_path, title="Fix o/r#1")
    assert GATE.enriched(b, Fill("Ship.", ("Done.",), "Start at o/r#1.", ("external:PR",))) is None


def test_a_complete_brief_declaring_a_blocker_stays_in_the_inbox(tmp_path):
    kw = READY | {"blocked_by": "[a-1]"}
    assert GATE.as_filed(_brief(tmp_path, context="Per o/r#2.", **kw)) is None


def test_a_complete_brief_with_no_declaration_stays_and_needs_a_fill(tmp_path):
    undeclared = _brief(tmp_path, context="Per o/r#2.", goal="Ship it.", criteria=("It ships.",))
    assert GATE.as_filed(undeclared) is None
    assert GATE.needs_fill(undeclared)


def test_a_declared_complete_brief_needs_no_fill(tmp_path):
    assert not GATE.needs_fill(_brief(tmp_path, context="Per o/r#2.", **READY))


def test_depends_on_nothing_needs_a_declaration_and_no_blockers(tmp_path):
    assert depends_on_nothing(_brief(tmp_path, blocked_by="[]"))
    assert not depends_on_nothing(_brief(tmp_path))
    assert not depends_on_nothing(_brief(tmp_path, blocked_by="[a-1]"))


def _capture(tmp_path):
    """A raw capture as filed: a context line, no goal, no criteria, no source, no declaration."""
    text = inbox_text("clear-down-open-prs", title="Clear down open PRs", context="Too many open.")
    return InboxBrief(tmp_path / "clear-down-open-prs.md", text)


def _searched(basis, context, question=""):
    return Fill("No open PRs left.", ("Zero open PRs.",), context, (), basis, question)


def test_a_raw_capture_citing_nothing_needs_a_search_not_a_fill(tmp_path):
    capture = _capture(tmp_path)
    assert GATE.needs_search(capture, TODAY) and not GATE.needs_fill(capture)
    assert not GATE.needs_search(_brief(tmp_path, title="Fix o/r#1"), TODAY)


def test_a_raw_capture_promotes_on_work_the_search_found(tmp_path):
    found = GATE.searched(_capture(tmp_path), _searched(Basis.FOUND, "Tracked in o/r#1."))
    assert found is not None and "Tracked in o/r#1." in found.candidate.context
    assert "blocked_by: []" in found.candidate.text


def test_a_found_fill_citing_an_invented_source_stays(tmp_path):
    assert GATE.searched(_capture(tmp_path), _searched(Basis.FOUND, "Tracked in o/r#9.")) is None
    assert GATE.searched(_capture(tmp_path), _searched(Basis.FOUND, "Discussed in Slack.")) is None


def test_a_labelled_decision_promotes_and_an_unlabelled_or_invented_one_does_not(tmp_path):
    decided = f"{DECISION_LABEL} close each stale PR."
    assert GATE.searched(_capture(tmp_path), _searched(Basis.DECIDED, decided)) is not None
    assert GATE.searched(_capture(tmp_path), _searched(Basis.DECIDED, "Close them.")) is None
    invented = f"{DECISION_LABEL} as in o/r#9."
    assert GATE.searched(_capture(tmp_path), _searched(Basis.DECIDED, invented)) is None


def test_a_question_never_promotes_is_written_flat_and_waits_out_the_cooldown(tmp_path):
    capture = _capture(tmp_path)
    capture.path.write_text(capture.text)
    fill = _searched(Basis.ASK, "", "Close or merge?\n\n## Goal\nRecommend close.")
    outcome = GATE.search_all([capture], lambda batch: {capture.id: fill}, size=5, jobs=1)
    flat = "Close or merge? ## Goal Recommend close."
    assert outcome.promotions == [] and [u.question for u in outcome.unsettled] == [flat]
    assert record(outcome.unsettled[0], tmp_path, TODAY)
    asked = InboxBrief(capture.path, capture.path.read_text())
    assert f"- Asked {TODAY}: {flat}" in asked.text and asked.fields[SEARCHED] == TODAY
    assert not GATE.needs_search(asked, "2026-12-09")
    assert GATE.needs_search(asked, "2026-12-10")


def test_a_failed_search_is_stamped_without_a_question(tmp_path):
    fill = _searched(Basis.FOUND, "Tracked in o/r#9.")
    outcome = GATE.search_all([_capture(tmp_path)], lambda b: {"clear-down-open-prs": fill}, 5, 1)
    written = outcome.unsettled[0].written(TODAY)
    assert outcome.unsettled[0].question == "" and "- Asked" not in written.text
    assert written.fields[SEARCHED] == TODAY


def test_a_repeated_question_is_not_written_twice_and_earlier_notes_are_kept(tmp_path):
    once = Unsettled(_capture(tmp_path), "Which?").written(TODAY)
    noted = once.with_section("Notes / open questions", f"Keep this.\n- Asked {TODAY}: Which?")
    twice = Unsettled(noted, "Which?").written("2026-12-10")
    assert twice.text.count("Which?") == 1 and "Keep this." in twice.text


def test_an_invented_source_in_the_goal_or_criteria_keeps_a_found_fill_back(tmp_path):
    goal = Fill("Close o/r#9.", ("Zero open PRs.",), "Tracked in o/r#1.", (), Basis.FOUND)
    criteria = Fill("Close them.", ("o/r#9 is merged.",), "Tracked in o/r#1.", (), Basis.FOUND)
    assert GATE.searched(_capture(tmp_path), goal) is None
    assert GATE.searched(_capture(tmp_path), criteria) is None


def test_a_brief_citing_itself_has_found_nothing(tmp_path):
    gate = Gate({"inbox/clear-down-open-prs.md", "o/r#1"}.__contains__)
    own = _searched(Basis.FOUND, "See inbox/clear-down-open-prs.md.")
    assert gate.searched(_capture(tmp_path), own) is None


def test_a_search_stamp_is_not_written_over_a_brief_changed_since_it_was_read(tmp_path):
    capture = _capture(tmp_path)
    capture.path.write_text(capture.text + "edited\n")
    assert not record(Unsettled(capture, "Which?"), tmp_path, TODAY)


def _blocked_capture(tmp_path, blockers="[q-x]", searched=TODAY):
    text = inbox_text(
        "waiting",
        title="Clear down open PRs",
        context="Too many open.",
        extra=f"blockers: {blockers}\nsearched: {searched}\n",
    )
    return InboxBrief(tmp_path / "inbox" / "waiting.md", text)


def _question(root, folder, qid, answer=""):
    (root / folder).mkdir(parents=True, exist_ok=True)
    (root / folder / f"{qid}.md").write_text(
        f"---\nid: {qid}\ntype: question\nstatus: {folder}\n---\n\n"
        f"## Question\n\nClose or merge?\n\n## Context\n\n\n\n"
        f"## Default answer\n\nclose\n\n## Answer\n\n{answer}\n\n"
    )


def test_a_question_goes_to_the_store_and_its_blocker_is_kept(tmp_path):
    sent = []
    posted = Unsettled(_capture(tmp_path), "Which?").posted(lambda b, q: sent.append(q) or "q-abc")
    assert sent == ["Which?"] and posted.blocker == "q-abc"


def test_no_question_means_nothing_is_posted(tmp_path):
    def refuse(_b, _q):
        raise AssertionError("posted without a question")

    assert Unsettled(_capture(tmp_path)).posted(refuse).blocker == ""


def test_a_store_that_takes_nothing_leaves_the_question_in_the_notes_only(tmp_path):
    posted = Unsettled(_capture(tmp_path), "Which?").posted(lambda b, q: None)
    written = posted.written(TODAY)
    assert posted.blocker == "" and "blockers:" not in written.text
    assert f"- Asked {TODAY}: Which?" in written.text and written.fields[SEARCHED] == TODAY


def test_a_posted_question_blocks_the_brief_alongside_its_other_questions(tmp_path):
    written = Unsettled(_blocked_capture(tmp_path, "[q-old]"), "Which?", "q-abc").written(TODAY)
    assert "blockers: [q-old, q-abc]" in written.text
    assert f"- Asked {TODAY}: Which?" in written.text and written.fields[SEARCHED] == TODAY


def test_a_brief_waiting_on_her_answer_is_not_searched_even_past_the_cooldown(tmp_path):
    waiting = _blocked_capture(tmp_path, searched="2026-11-01")
    assert not GATE.needs_search(waiting, TODAY)
    assert GATE.needs_search(waiting.without_field("blockers"), TODAY)


def test_an_answer_is_folded_into_the_notes_and_the_brief_is_searchable_again(tmp_path):
    _question(tmp_path, "done", "q-x", "Merge it.")
    folded = answered(_blocked_capture(tmp_path), tmp_path, TODAY)
    assert folded is not None and f"- Answered {TODAY} (q-x): Merge it." in folded.text
    assert "blockers:" not in folded.text and SEARCHED not in folded.fields
    assert GATE.needs_search(folded, TODAY)


def test_a_brief_waiting_on_an_open_question_has_nothing_to_fold(tmp_path):
    _question(tmp_path, "blocked", "q-x")
    assert answered(_blocked_capture(tmp_path), tmp_path, TODAY) is None


def test_a_vanished_question_is_cleared_with_a_note(tmp_path):
    folded = answered(_blocked_capture(tmp_path), tmp_path, TODAY)
    assert folded is not None and "q-x disappeared unanswered" in folded.text
    assert "blockers:" not in folded.text


def test_only_the_settled_question_is_cleared(tmp_path):
    _question(tmp_path, "done", "q-a", "Merge it.")
    _question(tmp_path, "blocked", "q-b")
    folded = answered(_blocked_capture(tmp_path, "[q-a, q-b]"), tmp_path, TODAY)
    assert folded is not None and "blockers: [q-b]" in folded.text
    assert "(q-a): Merge it." in folded.text and "(q-b)" not in folded.text


def test_a_rewrite_is_refused_over_a_brief_changed_since_it_was_read(tmp_path):
    brief = _blocked_capture(tmp_path)
    brief.path.parent.mkdir(parents=True)
    brief.path.write_text(brief.text + "edited\n")
    assert not rewrite(brief, brief.with_note("- x"), tmp_path)
    brief.path.write_text(brief.text)
    assert rewrite(brief, brief.with_note("- x"), tmp_path) and "- x" in brief.path.read_text()
