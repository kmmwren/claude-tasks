"""Tests for triage_sources.py: what counts as a citable source, whether it exists, and grounding."""

import pathlib
import subprocess

import pytest
import triage_sources
from triage_sources import (
    LiveSources,
    PrState,
    checkable,
    cited_sources,
    cites_brief,
    gh_resolves,
    grounded,
    holds,
    is_auth_failure,
    pr_state,
    self_grounded,
    specific_path,
)


@pytest.mark.parametrize(
    "text, source",
    [
        ("see https://github.com/o/r/pull/7.", "https://github.com/o/r/pull/7"),
        ("lives at ~/.claude/hooks/gate.py", "~/.claude/hooks/gate.py"),
        ("landed as owner/repo#24", "owner/repo#24"),
        ("tracked in ABC-42", "ABC-42"),
        ("edit build_anatomy.py first", "build_anatomy.py"),
    ],
)
def test_each_kind_of_source_is_found(text, source):
    assert source in cited_sources(text)


def test_encodings_shaped_like_ticket_keys_are_not_sources():
    assert cited_sources("UTF-8 and SHA-256 and ISO-8601") == set()


def test_generated_text_citing_a_live_source_from_the_original_is_grounded():
    assert grounded("Start from o/r#3.", "Filed against ABC-42 and o/r#3.", {"o/r#3"}.__contains__)


def test_generated_text_citing_only_dead_sources_is_not_grounded():
    assert not grounded("Start from ABC-42.", "Filed against ABC-42.", {"o/r#3"}.__contains__)


def test_generated_text_citing_nothing_is_not_grounded():
    assert not grounded("Make it better.", "Filed against ABC-42.", lambda _: True)


def test_an_invented_reference_fails_even_beside_a_real_one():
    assert not grounded("See ABC-42 and ABC-43.", "Filed against ABC-42.", lambda _: True)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(pathlib.Path, "home", lambda: tmp_path)
    (tmp_path / ".claude/skills/enrich").mkdir(parents=True)
    (tmp_path / ".claude/CLAUDE.md").write_text("x")
    return tmp_path


@pytest.mark.parametrize(
    "rel, ok",
    [
        (".claude", False),
        (".claude/skills", False),
        (".claude/skills/enrich", True),
        (".claude/CLAUDE.md", True),
        (".claude/missing.md", False),
    ],
)
def test_a_path_counts_when_it_is_a_file_or_a_directory_below_a_generic_root(home, rel, ok):
    assert specific_path(home / rel) is ok


def test_a_path_outside_home_is_judged_by_its_depth_from_the_filesystem_root(home):
    assert not specific_path(pathlib.Path("/tmp"))


class FakeGh:
    def __init__(self, live: set[str]) -> None:
        self.live, self.calls = live, list[str]()

    def __call__(self, api_path: str) -> bool:
        self.calls.append(api_path)
        return api_path in self.live


class FakePrs:
    """`gh pr view` answers by (repo, number); anything unlisted is unverified."""

    def __init__(self, states: dict[tuple[str, int], PrState] | None = None) -> None:
        self.states, self.calls = states or {}, list[tuple[str, int]]()

    def __call__(self, repo: str, number: int) -> PrState | None:
        self.calls.append((repo, number))
        return self.states.get((repo, number))


@pytest.fixture
def queue(tmp_path):
    (tmp_path / "ready").mkdir()
    (tmp_path / "ready/known.md").write_text("x")
    return tmp_path


@pytest.mark.parametrize(
    "source, ok",
    [
        ("https://github.com/o/r/pull/7", True),
        ("o/r#8", False),
        ("https://github.com/o/r/tree/feat/x/docs/a.md", True),
        ("https://github.com/o/r/blob/gone/a.md", False),
        ("https://github.com/o/r", False),
        ("ready/known.md", True),
        ("inbox/unknown.md", False),
        ("ABC-42", False),
        ("build_anatomy.py", False),
    ],
)
def test_live_sources_checks_each_kind_against_its_own_authority(queue, home, source, ok):
    gh = FakeGh({"repos/o/r/issues/7", "repos/o/r/branches/feat/x"})
    assert LiveSources(queue, gh, FakePrs({("o/r", 7): PrState.OPEN}))(source) is ok


def test_a_local_path_is_checked_on_disk(queue, home):
    assert LiveSources(queue, FakeGh(set()))("~/.claude/CLAUDE.md")


def test_each_source_is_checked_once_per_run(queue):
    prs = FakePrs({("o/r", 7): PrState.OPEN})
    live = LiveSources(queue, FakeGh({"repos/o/r/issues/7"}), prs)
    live("o/r#7"), live("o/r#7")
    assert prs.calls == [("o/r", 7)]


@pytest.mark.parametrize("source", ["https://github.com/o/r/pull/7", "o/r#7"])
@pytest.mark.parametrize(
    "state, ok",
    [(PrState.OPEN, True), (PrState.MERGED, False), (PrState.CLOSED, False), (None, False)],
)
def test_a_pr_counts_only_while_open_and_an_unverified_one_never_counts(queue, source, state, ok):
    prs = FakePrs({("o/r", 7): state} if state else {})
    assert LiveSources(queue, FakeGh({"repos/o/r/issues/7"}), prs)(source) is ok


def test_a_number_that_is_not_a_pr_falls_back_to_the_issue_check(queue):
    prs = FakePrs({("o/r", 7): PrState.NOT_A_PR})
    assert LiveSources(queue, FakeGh({"repos/o/r/issues/7"}), prs)("o/r#7")
    assert not LiveSources(queue, FakeGh(set()), prs)("o/r#7")
    assert not LiveSources(queue, FakeGh({"repos/o/r/issues/7"}), prs)(
        "https://github.com/o/r/pull/7"
    )


def _gh_answers(monkeypatch, returncode, out="", err=""):
    monkeypatch.setattr(
        triage_sources.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, returncode, out, err),
    )


@pytest.mark.parametrize(
    "out, state",
    [("OPEN\n", PrState.OPEN), ("MERGED\n", PrState.MERGED), ("CLOSED\n", PrState.CLOSED)],
)
def test_pr_state_reads_the_state_gh_prints(monkeypatch, out, state):
    _gh_answers(monkeypatch, 0, out)
    assert pr_state("o/r", 7) is state


def test_pr_state_tells_a_plain_issue_from_a_failure(monkeypatch):
    _gh_answers(
        monkeypatch, 1, err="GraphQL: Could not resolve to a PullRequest with the number of 7."
    )
    assert pr_state("o/r", 7) is PrState.NOT_A_PR
    _gh_answers(monkeypatch, 1, err="error connecting to api.github.com")
    assert pr_state("o/r", 7) is None
    _gh_answers(monkeypatch, 0, "WEIRD\n")
    assert pr_state("o/r", 7) is None


def test_pr_state_treats_a_missing_gh_as_unverified(monkeypatch):
    def boom(*_a, **_k):
        raise OSError("no gh")

    monkeypatch.setattr(triage_sources.subprocess, "run", boom)
    assert pr_state("o/r", 7) is None


def test_gh_resolves_reads_the_exit_code(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0))
    assert gh_resolves("repos/o/r")


def test_gh_resolves_treats_a_missing_gh_as_not_found(monkeypatch):
    def boom(*_a, **_k):
        raise OSError("no gh")

    monkeypatch.setattr(triage_sources.subprocess, "run", boom)
    assert not gh_resolves("repos/o/r")


@pytest.mark.parametrize(
    "source, ok",
    [
        ("o/r#1", True),
        ("https://github.com/o/r/pull/3", True),
        ("https://github.com/o/r/tree/main/scripts", True),
        ("done/some-brief.md", True),
        ("~/work-tasks/done/x.md", True),
        ("/Users/k/.claude/projects/p/s.jsonl", True),
        ("https://acme.slack.com/archives/C1/p1", False),
        ("https://acme.atlassian.net/wiki/spaces/X/pages/1", False),
        ("ABC-1", False),
        ("add_task.py", False),
        ("https://docs.python.org/3/library/re.html", False),
        ("https://github.com/o/r/pull/3/files", True),
        ("http://github.com/o/r/pull/3", True),
        ("opt/fake/run.py", True),
        ("../made/up.py", True),
    ],
)
def test_only_sources_live_sources_can_confirm_are_checkable(source, ok):
    assert checkable(source) is ok


def test_a_search_fill_is_self_grounded_by_a_live_source_it_cites_itself():
    assert self_grounded("Found in o/r#1.", {"o/r#1"}.__contains__)


def test_a_search_fill_citing_only_uncheckable_sources_is_not_self_grounded():
    slack = "Asked in https://acme.slack.com/archives/C1/p1 about ABC-1."
    assert not self_grounded(slack, lambda _: True)


def test_an_invented_checkable_source_fails_a_search_fill_even_beside_a_real_one():
    assert not self_grounded("See o/r#1 and o/r#9.", {"o/r#1"}.__contains__)
    assert not holds("Decided; see o/r#9.", {"o/r#1"}.__contains__)
    assert holds("Decided, per ABC-1.", lambda _: False)


@pytest.mark.parametrize(
    "invented",
    [
        "https://github.com/o/r/pull/7/files",
        "http://github.com/o/r/pull/7",
        "https://github.com/o/r/commit/abc123",
        "opt/fake/run.py",
        "../made/up.py",
    ],
)
def test_a_citation_of_a_shape_live_sources_cannot_resolve_fails_closed(tmp_path, invented):
    live = LiveSources(tmp_path, gh=lambda _: False, prs=lambda _r, _n: None)
    assert not holds(f"See {invented}.", live)


def test_a_brief_is_named_by_its_folder_path_wherever_it_sits():
    assert cites_brief("~/work-tasks/inbox/clear-down.md", "clear-down")
    assert not cites_brief("ready/clear-down-later.md", "clear-down")


AUTH_STDERR = [
    "To use GitHub CLI in automation, set the GH_TOKEN environment variable.",
    "gh: To get started with GitHub CLI, please run:  gh auth login",
    "gh: Bad credentials (HTTP 401)",
]


@pytest.fixture(autouse=True)
def _announce_again():
    triage_sources._report_unauthenticated.cache_clear()


@pytest.mark.parametrize("stderr", AUTH_STDERR)
def test_a_gh_with_no_login_is_an_auth_failure(stderr):
    assert is_auth_failure(stderr)


@pytest.mark.parametrize(
    "stderr", ["HTTP 404: Not Found", "error connecting to api.github.com", ""]
)
def test_other_gh_failures_are_not_auth_failures(stderr):
    assert not is_auth_failure(stderr)


@pytest.mark.parametrize("stderr", AUTH_STDERR)
def test_pr_state_reports_a_missing_login_not_a_missing_pr(monkeypatch, stderr):
    _gh_answers(monkeypatch, 4, err=stderr)
    assert pr_state("o/r", 7) is PrState.UNAUTHENTICATED


@pytest.mark.parametrize("stderr", AUTH_STDERR)
def test_gh_resolves_reports_a_missing_login_not_a_missing_reference(monkeypatch, stderr):
    _gh_answers(monkeypatch, 4, err=stderr)
    assert gh_resolves("repos/o/r") is None


def test_gh_resolves_still_calls_an_unknown_reference_not_found(monkeypatch):
    _gh_answers(monkeypatch, 1, err="gh: Not Found (HTTP 404)")
    assert gh_resolves("repos/o/r") is False


def test_a_missing_login_is_announced_once_as_an_infrastructure_error(monkeypatch, capsys):
    _gh_answers(monkeypatch, 4, err=AUTH_STDERR[0])
    pr_state("o/r", 7), pr_state("o/r", 8), gh_resolves("repos/o/r")
    assert capsys.readouterr().err.count("infrastructure error") == 1


def test_an_ordinary_failure_is_not_announced_as_a_login_problem(monkeypatch, capsys):
    _gh_answers(monkeypatch, 1, err="HTTP 404: Not Found")
    gh_resolves("repos/o/r")
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    "source",
    ["https://github.com/o/r/pull/7", "o/r#7", "https://github.com/o/r/tree/feat/x/a.md"],
)
def test_a_source_looked_up_without_a_login_is_unverified_not_gone(queue, source):
    live = LiveSources(queue, lambda _path: None, FakePrs({("o/r", 7): PrState.UNAUTHENTICATED}))
    assert not live(source)
    assert live.unverified(source)


def test_a_source_that_is_gone_is_not_unverified(queue):
    live = LiveSources(queue, FakeGh(set()), FakePrs({("o/r", 8): PrState.CLOSED}))
    assert not live("o/r#8")
    assert not live.unverified("o/r#8")
    assert not live.unverified("https://github.com/o/r/tree/gone/a.md")


def test_a_login_failure_stops_the_branch_walk_at_once(queue):
    calls = list[str]()
    LiveSources(queue, lambda path: calls.append(path))("https://github.com/o/r/tree/feat/x/a.md")
    assert calls == ["repos/o/r/branches/feat"]
