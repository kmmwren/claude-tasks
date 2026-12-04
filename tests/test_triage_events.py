"""Tests for triage_events.py and pr_wait.py: typed wait events, never commands."""

import datetime

import pytest
from pr_wait import PrWait
from triage_events import (
    BriefDone,
    DateArrives,
    Outlook,
    PrMerged,
    World,
    parse_event,
)
from triage_sources import PrState

from tests.queue_helpers import make_queue

TODAY = datetime.date(2026, 12, 3)


def _world(tmp_path, states=None, queue=None):
    root = make_queue(tmp_path, queue or {})
    return World(root, TODAY, lambda repo, number: (states or {}).get((repo, number)))


@pytest.mark.parametrize(
    ("raw", "event"),
    [
        ({"kind": "pr", "repo": "o/r", "number": 7}, PrMerged(PrWait("o/r", 7))),
        ({"kind": "date", "on": "2026-12-20"}, DateArrives(datetime.date(2026, 12, 20))),
        ({"kind": "brief", "id": "dep-1"}, BriefDone("dep-1")),
    ],
)
def test_each_kind_parses_from_its_typed_fields(raw, event):
    assert parse_event(raw) == event


@pytest.mark.parametrize(
    "raw",
    [
        {"kind": "pr", "repo": "x; rm -rf ~", "number": 7},
        {"kind": "pr", "repo": "o/r$(id)", "number": 7},
        {"kind": "pr", "repo": "o/r", "number": "7"},
        {"kind": "pr", "repo": "o/r", "number": True},
        {"kind": "pr", "repo": "o/r", "number": -7},
        {"kind": "pr", "repo": "o/r"},
        {"kind": "date", "on": "2026-12-20; ls"},
        {"kind": "date", "on": "20261220"},
        {"kind": "date", "on": "2026-13-40"},
        {"kind": "brief", "id": "a; b"},
        {"kind": "brief", "id": ""},
        {"kind": "shell", "cmd": "rm -rf ~"},
        {"kind": "none"},
        {"kind": ["pr"]},
        "pr:o/r#7",
        None,
    ],
)
def test_a_malformed_or_injected_event_is_rejected(raw):
    assert parse_event(raw) is None


def test_the_blocker_is_built_from_validated_fields_only():
    assert PrMerged(PrWait("o/r", 7)).blocker() == "pr:o/r#7"
    assert DateArrives(datetime.date(2026, 12, 20)).blocker() == "date:2026-12-20"
    assert BriefDone("dep-1").blocker() == "dep-1"


@pytest.mark.parametrize(
    ("state", "outlook"),
    [
        (PrState.OPEN, Outlook.PENDING),
        (PrState.MERGED, Outlook.HAPPENED),
        (PrState.CLOSED, Outlook.UNRESOLVED),
        (PrState.NOT_A_PR, Outlook.UNRESOLVED),
        (None, Outlook.UNRESOLVED),
    ],
)
def test_a_pr_event_is_pending_while_open_and_over_once_merged(tmp_path, state, outlook):
    world = _world(tmp_path, {("o/r", 7): state})
    assert PrMerged(PrWait("o/r", 7)).outlook(world) is outlook


def test_a_date_event_is_over_on_the_day(tmp_path):
    world = _world(tmp_path)
    assert DateArrives(datetime.date(2026, 12, 4)).outlook(world) is Outlook.PENDING
    assert DateArrives(TODAY).outlook(world) is Outlook.HAPPENED


def test_a_brief_event_needs_a_brief_in_the_queue_and_is_over_when_it_is_done(tmp_path):
    world = _world(tmp_path, queue={"fin": {"status": "done"}, "wip": {"status": "ready"}})
    assert BriefDone("fin").outlook(world) is Outlook.HAPPENED
    assert BriefDone("wip").outlook(world) is Outlook.PENDING
    assert BriefDone("ghost").outlook(world) is Outlook.UNRESOLVED


def test_an_event_is_named_by_its_own_reference_only():
    pr = PrMerged(PrWait("o/r", 7))
    assert pr.mentioned_in("Once o/r#7 merges.") and pr.mentioned_in(
        "https://github.com/o/r/pull/7"
    )
    assert not pr.mentioned_in("Once #7 merges.") and not pr.mentioned_in("o/r#77")
    assert pr.names("o/r#7") and not pr.names("o/r#8")
    assert BriefDone("dep-1").mentioned_in("after dep-1 is done")
    assert not BriefDone("dep").mentioned_in("after dep-1 is done")


def test_a_brief_event_is_named_by_a_path_to_its_own_brief_only():
    dep = BriefDone("dep-1")
    assert dep.names("done/dep-1.md") and dep.names("see ready/dep-1.md")
    assert not dep.names("done/dep-2.md") and not dep.names("dep-1")


def test_a_date_event_is_named_by_no_source():
    assert not DateArrives(datetime.date(2026, 12, 20)).names("2026-12-20")


def test_a_date_must_come_from_the_filed_brief_not_the_fill():
    day = DateArrives(datetime.date(2026, 12, 20))
    assert day.cited("wait until 2026-12-20", "") and not day.cited("", "wait until 2026-12-20")
    pr = PrMerged(PrWait("o/r", 7))
    assert pr.cited("", "blocked on o/r#7") and pr.cited("o/r#7", "")


@pytest.mark.parametrize("item", ["pr:o/r#7", "pr:my-org/my.repo#12"])
def test_a_pr_wait_round_trips(item):
    assert str(PrWait.parse(item)) == item


@pytest.mark.parametrize(
    "item", ["pr:o/r", "pr:o/r#x", "pr:o/r#7 ", "pr: o/r#7", "o/r#7", "pr:o/r#7;ls"]
)
def test_only_the_exact_pr_spelling_parses(item):
    assert PrWait.parse(item) is None
