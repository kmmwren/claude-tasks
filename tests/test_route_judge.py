import datetime

import pytest
import route_judge
from route_judge import (
    BATCH,
    EXCERPT_CHARS,
    JudgedBatch,
    JudgeOutcome,
    Reply,
    brief_json,
    chunks,
    judge,
)
from route_plan import plan
from route_state import ALERTED, GENERIC
from triage_alerts import AlertReason

from tests.route_helpers import (
    CART,
    DAY,
    FakeNotifier,
    Judging,
    desk_with,
    routing_block,
    write_brief,
)


@pytest.fixture
def judging(tmp_path):
    return Judging(tmp_path)


def test_a_project_verdict_copies_the_brief_into_that_project(judging):
    judging.weak("b1")
    judging.says(answers={"b1": "cart"})

    outcome = judging.run(FakeNotifier())

    assert outcome.applied == ("b1",)
    assert (judging.queues["cart"] / "ready" / "b1.md").exists()
    assert [r.project for r in judging.desk.ledger.rows()] == ["cart"]


def test_a_generic_verdict_keeps_the_brief_and_is_not_asked_again(judging):
    judging.weak("b1")
    judging.says(answers={"b1": "generic"})

    outcome = judging.run(FakeNotifier())

    assert outcome.generic == ("b1",) and outcome.applied == ()
    assert judging.desk.ledger.rows() == []
    assert judging.desk.decisions.load()["b1"]["verdict"] == GENERIC
    assert plan(judging.desk).ambiguous == ()


def test_an_unsure_verdict_is_recorded_and_raised_as_unplaced(judging):
    judging.weak("b1")
    judging.says(answers={"b1": "unsure"})
    notifier = FakeNotifier()

    outcome = judging.run(notifier)

    assert outcome.alerted == ("b1",)
    assert judging.desk.decisions.load()["b1"]["verdict"] == ALERTED
    assert len(notifier.messages) == 1
    assert f"{AlertReason.UNPLACED}" in notifier.messages[0]
    assert "b1" in notifier.messages[0] and "the judge was unsure" in notifier.messages[0]
    assert set(judging.raised()) == {"b1"}


@pytest.mark.parametrize("said", ["ghost", "search"])
def test_a_project_that_is_not_a_candidate_is_alerted_not_moved(judging, said):
    judging.weak("b1")
    judging.says(answers={"b1": said})
    notifier = FakeNotifier()

    outcome = judging.run(notifier)

    assert outcome.alerted == ("b1",) and outcome.applied == ()
    assert judging.desk.ledger.rows() == []
    assert not (judging.queues["search"] / "ready" / "b1.md").exists()
    assert f"the judge named {said!r}, which is none of its candidates" in notifier.messages[0]


def test_the_verdicts_of_one_call_are_each_applied_to_their_own_brief(judging):
    judging.weak("b1", "b2", "b3")
    judging.says(answers={"b1": "cart", "b2": "generic", "b3": "Unsure"})

    outcome = judging.run(FakeNotifier())

    assert (outcome.applied, outcome.generic, outcome.alerted) == (("b1",), ("b2",), ("b3",))


def test_the_judge_is_given_each_brief_with_its_candidate_projects(judging):
    write_brief(judging.desk.root, "split", title="cart-api and indexer")
    judging.weak("weak")

    judging.run(FakeNotifier())

    (call,) = judging.calls()
    by_id = {b["id"]: b for b in call}
    assert {c["project"] for c in by_id["split"]["candidates"]} == {"cart", "search"}
    assert by_id["weak"]["candidates"] == [{"project": "cart", "names": ["Checkout"]}]
    assert by_id["weak"]["status"] == "ready" and "cart-api" in by_id["weak"]["text"]


def test_a_long_brief_is_sent_as_an_excerpt(judging):
    write_brief(judging.desk.root, "long", body="cart-api " + "x" * 5000)
    verdict = plan(judging.desk).ambiguous[0]

    assert len(brief_json(verdict, judging.desk)["text"]) == EXCERPT_CHARS


def test_sixteen_ambiguous_briefs_take_two_calls_of_fifteen_and_one(judging):
    judging.weak(*(f"b{n:02}" for n in range(16)))

    outcome = judging.run(FakeNotifier())

    assert [len(call) for call in judging.calls()] == [BATCH, 1] == [15, 1]
    assert len(outcome.generic) == 16


def test_chunks_split_a_list_into_bounded_batches():
    assert [list(c) for c in chunks(list(range(7)), 3)] == [[0, 1, 2], [3, 4, 5], [6]]
    assert list(chunks([])) == []


@pytest.mark.parametrize(
    ("spec", "why"),
    [
        ({"exit": 3, "stderr": "boom"}, "exit 3: boom"),
        ({"stdout": "not json at all"}, "its answer was not JSON"),
        ({"stdout": "[]"}, "its answer was not an object of id to project"),
        ({"stdout": '{"b1": 5}'}, "its answer was not an object of id to project"),
        ({"stdout": "{}"}, "it answered nothing"),
        ({"omit": ["b1"], "answers": {"b2": "generic"}}, "the judge left it out of its answer"),
    ],
)
def test_a_judge_that_gives_no_usable_answer_decides_nothing_and_is_alerted(judging, spec, why):
    judging.weak("b1", "b2")
    judging.says(**spec)
    notifier = FakeNotifier()

    outcome = judging.run(notifier)

    left_out = ("b1",) if "omit" in spec else ("b1", "b2")
    assert outcome.deferred == left_out
    assert outcome.applied == outcome.alerted == ()
    assert outcome.generic == (("b2",) if "omit" in spec else ())
    assert judging.desk.ledger.rows() == []
    assert "b1" not in judging.desk.decisions.load()
    assert len(notifier.messages) == 1
    assert f"{AlertReason.UNPLACED}" in notifier.messages[0]
    assert why in notifier.messages[0] and "asked again next run" in notifier.messages[0]
    assert "b1" in judging.raised()


def test_a_judge_that_times_out_decides_nothing_and_is_alerted(judging, monkeypatch):
    monkeypatch.setattr(route_judge, "TIMEOUT_S", 0.3)
    judging.weak("b1")
    judging.says(sleep=5)
    notifier = FakeNotifier()

    outcome = judging.run(notifier)

    assert outcome.deferred == ("b1",) and outcome.error.startswith("TimeoutExpired")
    assert judging.desk.decisions.load() == {}
    assert "TimeoutExpired" in notifier.messages[0]


def test_a_judge_command_that_does_not_exist_decides_nothing_and_is_alerted(tmp_path):
    desk, _ = desk_with(
        tmp_path, CART, routing=routing_block(judge="/no/such/judge"), targets=["cart"]
    )
    write_brief(desk.root, "b1", body="touches the cart-api once")
    notifier = FakeNotifier()

    outcome = judge(desk, plan(desk), notifier, DAY)

    assert outcome.deferred == ("b1",) and outcome.error.startswith("FileNotFoundError")
    assert desk.decisions.load() == {}
    assert len(notifier.messages) == 1


def test_a_brief_a_failing_judge_left_undecided_is_asked_again_next_run(judging):
    judging.weak("b1")
    judging.says(exit=1)
    judging.run(FakeNotifier())
    judging.says(answers={"b1": "cart"})

    outcome = judging.run(FakeNotifier(), DAY + datetime.timedelta(days=1))

    assert outcome.applied == ("b1",) and len(judging.calls()) == 2


def test_a_standing_failure_is_held_back_for_the_quiet_days(judging):
    judging.weak("b1")
    judging.says(exit=1)
    notifier = FakeNotifier()
    quiet = route_judge.CloseRules.load(judging.desk.root).stale_days

    judging.run(notifier)
    judging.run(notifier, DAY + datetime.timedelta(days=quiet))
    assert len(notifier.messages) == 1

    judging.run(notifier, DAY + datetime.timedelta(days=quiet + 1))
    assert len(notifier.messages) == 2


def test_the_quiet_days_come_from_the_queues_triage_table(judging):
    config = judging.desk.root / "tasks.toml"
    config.write_text("[triage]\nstale_days = 2\n" + config.read_text())
    judging.weak("b1")
    judging.says(exit=1)
    notifier = FakeNotifier()

    judging.run(notifier)
    judging.run(notifier, DAY + datetime.timedelta(days=2))
    assert len(notifier.messages) == 1

    judging.run(notifier, DAY + datetime.timedelta(days=3))
    assert len(notifier.messages) == 2


def test_an_alert_the_notifier_could_not_deliver_is_not_recorded_and_is_reported(judging, capsys):
    judging.weak("b1")
    judging.says(exit=1)

    judging.run(FakeNotifier(delivers=False))

    assert judging.raised() == {}
    assert "1 alerts NOT delivered" in capsys.readouterr().err
    notifier = FakeNotifier()
    judging.run(notifier)
    assert len(notifier.messages) == 1


def test_no_alert_once_the_judge_answers_again_and_the_ledger_forgets_the_brief(judging):
    judging.weak("b1")
    judging.says(exit=1)
    judging.run(FakeNotifier())
    assert "b1" in judging.raised()
    judging.says(answers={"b1": "generic"})
    notifier = FakeNotifier()

    judging.run(notifier, DAY + datetime.timedelta(days=1))

    assert notifier.messages == [] and judging.raised() == {}


def test_a_queue_with_no_judge_is_left_alone(tmp_path):
    desk, _ = desk_with(tmp_path, CART, targets=["cart"])
    write_brief(desk.root, "b1", body="touches the cart-api once")
    notifier = FakeNotifier()

    outcome = judge(desk, plan(desk), notifier, DAY)

    assert outcome == JudgeOutcome() and notifier.messages == []
    assert desk.decisions.load() == {}


def test_a_plan_with_nothing_ambiguous_never_calls_the_judge(judging):
    write_brief(judging.desk.root, "clear", title="Fix the cart-api")

    assert judging.run(FakeNotifier()) == JudgeOutcome()

    assert judging.calls() == []


def test_a_project_verdict_that_cannot_be_applied_is_reported_not_raised(judging):
    judging.weak("b1")
    write_brief(judging.queues["cart"], "b1", body="the project's own b1")
    judging.says(answers={"b1": "cart"})

    outcome = judging.run(FakeNotifier())

    assert outcome.applied == () and list(outcome.apply_failed) == ["b1"]
    assert outcome.apply_failed["b1"].startswith("cart: FileExistsError:")


def test_answers_are_trimmed_and_read_without_regard_to_case(judging):
    judging.weak("b1", "b2", "b3", "b4")
    reply = Reply({"b1": " cart ", "b2": "GENERIC", "b3": "Unsure", "b4": "  "})

    sorted_ = JudgedBatch.of(plan(judging.desk).ambiguous, reply)

    assert sorted_.moves == {"cart": ("b1",)}
    assert [v.brief.id for v in sorted_.generic] == ["b2"]
    assert [v.brief.id for v, _ in sorted_.alerted] == ["b3"]
    assert [v.brief.id for v in sorted_.unanswered] == ["b4"]


def test_a_reply_parses_an_object_of_strings_and_rejects_the_rest():
    assert Reply.parse('{"a": "cart"}').answers == {"a": "cart"}
    assert Reply.parse("nope").error == "its answer was not JSON"
    assert Reply.parse('{"a": ["cart"]}').error.startswith("its answer was not an object")
    assert Reply.parse("{}").error == "it answered nothing"


def test_outcomes_add_up_and_serialise(judging):
    one = JudgeOutcome(applied=("a",), apply_failed={"x": "why"})
    two = JudgeOutcome(generic=("b",), deferred=("c",), error="boom")

    total = one.plus(two)

    assert total.to_json() == {
        "applied": ["a"],
        "generic": ["b"],
        "alerted": [],
        "deferred": ["c"],
        "apply_failed": {"x": "why"},
        "error": "boom",
    }
    assert "error" not in one.to_json()
