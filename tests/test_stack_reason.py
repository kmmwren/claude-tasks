"""Tests for the why-not-stacked gate: an `external:` blocker waiting on an unmerged PR needs a reason.

Covers stack_reason itself and its three writers: add_task.py, `transition.py move ... blocked`
and `transition.py declare`.
"""

import add_task
import init_queue
import pytest
import transition
from deps import fm
from stack_reason import STACK_REASON, recorded_reason, stack_problem, waits_on_merge

from tests.queue_helpers import brief_text, make_queue

PR_WAIT = "external:owner/repo#12 to merge"
REASON = "needs the schema migration from the PR"
PROBE = "1: gh pr view 12 --json merged --jq .merged | grep -q true"
BRIEF = ["--goal", "It ships.", "--context", "Because.", "--criteria", "It is live."]


@pytest.mark.parametrize(
    "item",
    [
        "external:owner/repo#12 to merge",
        "external:PR #7 merged",
        "external:https://github.com/o/r/pull/9 merges first",
        "external:waiting for Merge of #3",
    ],
)
def test_an_external_blocker_naming_a_pr_and_a_merge_waits_on_merge(item):
    assert waits_on_merge(item)


@pytest.mark.parametrize(
    "item",
    [
        "external:vendor reply",
        "external:vendor PR merged",
        "external:ticket #12 approved",
        "external:merger of the two teams #4",
        "pr:owner/repo#12",
        "some-brief-id",
        "date:2026-12-01",
    ],
)
def test_other_blockers_do_not_wait_on_merge(item):
    assert not waits_on_merge(item)


def test_recorded_reason_is_one_line_and_blank_is_empty():
    assert recorded_reason("  needs\n the   migration ") == "needs the migration"
    assert recorded_reason("   ") == "" and recorded_reason(None) == ""


def test_a_pr_wait_without_a_reason_is_refused_and_names_the_alternative():
    problem = stack_problem([PR_WAIT], None)
    assert problem and "Stack the work" in problem and "in-progress" in problem
    assert "--why-not-stacked" in problem
    assert stack_problem([PR_WAIT], "  ") == problem


def test_a_pr_wait_with_a_reason_and_other_blockers_without_one_pass():
    assert stack_problem([PR_WAIT], REASON) is None
    assert stack_problem(["external:vendor reply", "some-brief"], None) is None
    assert stack_problem([], None) is None


def test_a_reason_without_a_pr_wait_is_refused():
    problem = stack_problem(["external:vendor reply"], REASON)
    assert problem and "only applies" in problem


# --------------------------------------------------------------------------- #
# add_task.py
# --------------------------------------------------------------------------- #
@pytest.fixture
def queue(tmp_path):
    return init_queue.init_queue(tmp_path / "q", name="demo")


def _file(queue, *extra):
    add_task.main(["--title", "Ship it", "--root", str(queue), "--no-sync", *BRIEF, *extra])


def _only(queue, folder):
    (path,) = (queue / folder).glob("*.md")
    return path.read_text()


def test_add_task_refuses_a_pr_wait_without_a_reason(queue, capsys):
    with pytest.raises(SystemExit) as exit_info:
        _file(queue, "--blocked-by", PR_WAIT, "--probe", PROBE)
    assert exit_info.value.code == 2
    assert "Stack the work" in capsys.readouterr().err
    assert not list(queue.glob("*/*.md"))


def test_add_task_records_the_reason_in_frontmatter_and_log(queue):
    _file(queue, "--blocked-by", PR_WAIT, "--probe", PROBE, "--why-not-stacked", REASON)
    text = _only(queue, "blocked")
    assert fm(text)[STACK_REASON] == REASON
    assert f"not stacked on the PR branch: {REASON}" in text.split("## Execution log")[1]


def test_add_task_leaves_a_non_pr_external_blocker_alone(queue):
    _file(queue, "--blocked-by", "external:vendor reply", "--probe", "1: true")
    text = _only(queue, "blocked")
    assert STACK_REASON not in fm(text) and "not stacked" not in text


def test_add_task_refuses_a_reason_with_no_pr_wait(queue, capsys):
    with pytest.raises(SystemExit):
        _file(
            queue,
            "--blocked-by",
            "external:vendor reply",
            "--probe",
            "1: true",
            "--why-not-stacked",
            REASON,
        )
    assert "only applies" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# transition.py move ... blocked
# --------------------------------------------------------------------------- #
@pytest.fixture
def root(tmp_path):
    return make_queue(tmp_path, {"work": {"status": "ready"}, "dep": {"status": "ready"}})


def _move(root, **kwargs):
    return transition.move_brief(
        "work", "blocked", root, blocked_by=[PR_WAIT], probes=[PROBE], today="2026-12-01", **kwargs
    )


def test_move_to_blocked_refuses_a_pr_wait_without_a_reason(root):
    with pytest.raises(ValueError, match="Stack the work"):
        _move(root)
    assert (root / "ready" / "work.md").exists()


def test_move_to_blocked_records_the_reason_and_logs_it(root):
    text = _move(root, why_not_stacked=REASON).read_text()
    assert fm(text)[STACK_REASON] == REASON
    assert f"not stacked on the PR branch: {REASON}" in text


def test_leaving_blocked_drops_the_recorded_reason(root):
    _move(root, why_not_stacked=REASON)
    text = transition.move_brief("work", "ready", root, today="2026-12-02").read_text()
    assert STACK_REASON not in fm(text)


def test_move_to_blocked_on_a_non_pr_external_needs_no_reason(root):
    path = transition.move_brief(
        "work", "blocked", root, blocked_by=["external:vendor reply"], probes=["1: true"]
    )
    assert STACK_REASON not in fm(path.read_text())


def test_move_cli_passes_the_flag_through(root):
    transition.main(
        [
            "move",
            "work",
            "blocked",
            "--blocked-by",
            PR_WAIT,
            "--probe",
            PROBE,
            "--why-not-stacked",
            REASON,
            "--root",
            str(root),
            "--no-sync",
        ]
    )
    assert fm((root / "blocked" / "work.md").read_text())[STACK_REASON] == REASON


# --------------------------------------------------------------------------- #
# transition.py declare
# --------------------------------------------------------------------------- #
@pytest.fixture
def doing(tmp_path):
    root = make_queue(tmp_path, {})
    text = "".join(
        ln
        for ln in brief_text("doing", status="in-progress").splitlines(True)
        if not ln.startswith("blocked_by:")
    )
    (root / "in-progress" / "doing.md").write_text(text)
    return root


def _declare(root, *args):
    transition.main(["declare", "doing", *args, "--root", str(root), "--no-sync"])


def test_declare_refuses_a_pr_wait_without_a_reason(doing):
    with pytest.raises(SystemExit) as exit_info:
        _declare(doing, "--blocked-by", PR_WAIT)
    assert "Stack the work" in str(exit_info.value)


def test_declare_records_the_reason_and_a_later_declaration_drops_it(doing):
    path = doing / "in-progress" / "doing.md"
    _declare(doing, "--blocked-by", PR_WAIT, "--why-not-stacked", REASON)
    text = path.read_text()
    assert fm(text)[STACK_REASON] == REASON
    assert f"not stacked on the PR branch: {REASON}" in text
    _declare(doing, "--no-deps")
    assert STACK_REASON not in fm(path.read_text())


def test_declare_a_non_pr_external_needs_no_reason(doing):
    _declare(doing, "--blocked-by", "external:vendor reply")
    assert STACK_REASON not in fm((doing / "in-progress" / "doing.md").read_text())
