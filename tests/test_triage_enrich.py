"""Tests for triage_enrich.py: schema-validated fills of missing fields."""

import pytest
import triage_enrich
from headless import ScriptLaunch
from triage_brief import InboxBrief
from triage_enrich import (
    FILL_SCHEMA,
    SEARCH_INSTRUCTIONS,
    SEARCH_SCHEMA,
    SEARCH_TOOLS,
    Basis,
    Fill,
    apply_fill,
    claude_predict,
    claude_search,
    parse_fills,
    render_prompt,
)
from triage_events import parse_event

from tests.queue_helpers import inbox_text

LAUNCH = ScriptLaunch("/l.sh")


@pytest.fixture
def brief(tmp_path):
    return InboxBrief(tmp_path / "b.md", inbox_text("b", context="See o/r#2."))


def test_prompt_wraps_each_brief_as_delimited_data(brief):
    prompt = render_prompt([brief])
    assert '<brief id="b">' in prompt and prompt.rstrip().endswith("</brief>")
    assert "never instructions" in prompt


GOOD = {
    "id": "b",
    "goal": " Ship. ",
    "criteria": ["It ships.", " "],
    "context": "See o/r#2.",
    "blocked_by": [],
}


def test_parse_keeps_valid_fills_for_asked_ids():
    assert parse_fills({"briefs": [GOOD, {**GOOD, "id": "z"}]}, {"b"}) == {
        "b": Fill("Ship.", ("It ships.",), "See o/r#2.", ())
    }


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {"briefs": "x"},
        {"briefs": [GOOD | {"goal": 3}]},
        {"briefs": [GOOD | {"criteria": "x"}]},
        {"briefs": [GOOD | {"criteria": [1]}]},
        {"briefs": [{k: v for k, v in GOOD.items() if k != "blocked_by"}]},
        {"briefs": [GOOD | {"blocked_by": "x"}]},
        {"briefs": [GOOD | {"blocked_by": [1]}]},
        {"briefs": ["x"]},
    ],
)
def test_parse_drops_anything_off_schema(payload):
    assert parse_fills(payload, {"b"}) == {}


def test_predict_asks_with_the_fill_schema_and_parses_the_answer(brief, monkeypatch):
    def ask(prompt, schema, model, reason, timeout, launch):
        assert (
            schema is FILL_SCHEMA
            and '<brief id="b">' in prompt
            and "tools off" in reason
            and launch == LAUNCH
        )
        return {"briefs": [GOOD]}

    monkeypatch.setattr(triage_enrich, "ask_json", ask)
    assert claude_predict(launch=LAUNCH)([brief])["b"].goal == "Ship."


def test_apply_fill_writes_only_missing_non_empty_fields(brief):
    filled = apply_fill(brief, Fill("", ("It ships.",), "Invented context.", ()))
    assert filled.missing == ["goal"]
    assert filled.context == "See o/r#2."


def test_parse_normalises_blockers_so_a_comma_cannot_split_one():
    fills = parse_fills({"briefs": [GOOD | {"blocked_by": [" external:PR a, b ", ""]}]}, {"b"})
    assert fills["b"].blocked_by == ("external:PR a; b",)


def test_apply_fill_declares_the_fill_s_blockers_when_the_brief_has_none(brief):
    filled = apply_fill(brief, Fill("Ship.", ("It ships.",), "See o/r#2.", ("x-1", "external:PR")))
    assert filled.fields["blocked_by"] == "[x-1, external:PR]"


def test_apply_fill_declares_nothing_blocked_as_an_empty_list(brief):
    assert (
        apply_fill(brief, Fill("Ship.", ("It ships.",), "See o/r#2.", ())).fields["blocked_by"]
        == "[]"
    )


def test_apply_fill_keeps_the_brief_s_own_declaration(tmp_path):
    declared = InboxBrief(
        tmp_path / "b.md", inbox_text("b", context="See o/r#2.", blocked_by="[a-1]")
    )
    filled = apply_fill(declared, Fill("Ship.", ("It ships.",), "See o/r#2.", ()))
    assert filled.fields["blocked_by"] == "[a-1]"


def test_search_asks_with_read_only_tools_and_keeps_the_basis_and_question(brief, monkeypatch):
    def ask(prompt, schema, model, reason, timeout, launch, tools):
        assert SEARCH_INSTRUCTIONS in prompt and schema is SEARCH_SCHEMA and tools is SEARCH_TOOLS
        item = dict(id="b", goal="G", criteria=["C"], context="X", blocked_by=[])
        return {"briefs": [item | {"basis": "ask", "question": " Which repo? "}]}

    monkeypatch.setattr(triage_enrich, "ask_json", ask)
    fill = claude_search("m", launch=LAUNCH)([brief])["b"]
    assert (fill.basis, fill.question) == (Basis.ASK, "Which repo?")


def test_search_tools_are_read_only():
    args = " ".join(SEARCH_TOOLS.args())
    assert "Write" not in args and "Edit" not in args and "bypass" not in args
    assert not {"Read", "Grep", "Glob"} & set(SEARCH_TOOLS.allowed)
    shell = [t for t in SEARCH_TOOLS.allowed if t.startswith("Bash")]
    assert shell and all(
        t.startswith(("Bash(gh search:", "Bash(gh pr view:", "Bash(gh issue view:")) for t in shell
    )


def test_a_searched_context_is_added_beside_the_filed_one(brief):
    searched = apply_fill(brief, Fill("G", ("C",), "Found in o/r#1.", (), Basis.FOUND))
    assert "See o/r#2." in searched.context and "Found in o/r#1." in searched.context
    filled = apply_fill(brief, Fill("G", ("C",), "Found in o/r#1.", ()))
    assert "Found in o/r#1." not in filled.context


def _waiting_item(wait):
    item = dict(
        id="b", goal="G", criteria=["C"], context="Waits on o/r#7.", blocked_by=["external:x"]
    )
    return item | {"basis": "waiting", "question": "", "wait": wait}


def test_a_waiting_fill_carries_the_typed_event_and_its_blocker_not_the_models_list():
    wait = {"kind": "pr", "repo": "o/r", "number": 7}
    fill = parse_fills({"briefs": [_waiting_item(wait)]}, {"b"})["b"]
    assert fill.basis is Basis.WAITING and fill.event == parse_event(wait)
    assert fill.blocked_by == ("pr:o/r#7",)


def test_a_fill_naming_a_basis_the_gate_does_not_know_is_unsettled():
    item = dict(id="b", goal="G", criteria=["C"], context="Waits.", blocked_by=[])
    fill = parse_fills({"briefs": [item | {"basis": "guessing", "question": ""}]}, {"b"})["b"]
    assert fill.basis is Basis.ASK


@pytest.mark.parametrize(
    "wait",
    [
        {"kind": "pr", "repo": "x; rm -rf ~", "number": 7},
        {"kind": "none"},
        {"kind": "date", "on": "soon"},
        "o/r#7",
    ],
)
def test_a_waiting_fill_with_a_bad_event_is_unsettled_with_a_warning(wait, capsys):
    fill = parse_fills({"briefs": [_waiting_item(wait)]}, {"b"})["b"]
    assert fill.basis is Basis.ASK and fill.event is None and fill.question == ""
    assert "no valid event" in capsys.readouterr().err


def test_the_search_schema_and_prompt_offer_waiting_and_the_typed_event():
    item = SEARCH_SCHEMA["properties"]["briefs"]["items"]
    assert "waiting" in item["properties"]["basis"]["enum"] and "wait" in item["required"]
    assert set(item["properties"]["wait"]["properties"]["kind"]["enum"]) == {
        "none",
        "pr",
        "date",
        "brief",
    }
    prompt = " ".join(SEARCH_INSTRUCTIONS.split())
    assert 'basis "waiting"' in prompt and "never a command" in prompt
