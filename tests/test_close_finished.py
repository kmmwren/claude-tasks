"""close_finished closes a brief only when every PR it names MERGED, through transition.move_brief."""

import pathlib
import subprocess

import close_finished as cf
import pytest
import transition
from close_finished import Outcome, PrState, PullRef
from deps import fm

TODAY = "2026-12-03"
MERGED = Outcome(PrState.MERGED, "2026-12-02")
CLOSED = Outcome(PrState.CLOSED, "2026-12-01")
OPEN = Outcome(PrState.OPEN, None)
CRITERIA = "- [ ] PR landed\n- [x] tests green"


@pytest.fixture()
def root(tmp_path, monkeypatch):
    for folder in ("inbox", "ready", "in-progress", "parked", "blocked", "done"):
        (tmp_path / folder).mkdir()
    (tmp_path / "tasks.toml").write_text('[close_finished]\nowner = "acme"\n')
    monkeypatch.setattr(transition, "sync_commit", lambda *a, **k: None)
    return tmp_path


def brief(root: pathlib.Path, folder: str, bid: str, tags: str, criteria: str = CRITERIA):
    path = root / folder / f"{bid}.md"
    path.write_text(
        f"---\nid: {bid}\ntitle: {bid}\nstatus: {folder}\nupdated: 2026-11-01\ntags: [{tags}]\n---\n\n"
        f"## Goal\n\nx\n\n## Success criteria\n\n{criteria}\n\n## Execution log\n\n2026-11-01: captured.\n"
    )
    return path


def fake_lookup(states: dict[str, Outcome]):
    return lambda ref: states.get(f"{ref.repo}#{ref.number}")


def sweep(root, states, **kw):
    return cf.close_finished(root, lookup=fake_lookup(states), today=TODAY, sync=False, **kw)


def test_all_merged_brief_closes_with_evidence_naming_the_prs(root):
    brief(root, "ready", "one", "pr:foo#1, pr:bar#2")
    result = sweep(root, {"foo#1": MERGED, "bar#2": MERGED})
    done = (root / "done" / "one.md").read_text()
    fields = fm(done)
    assert [c.brief_id for c in result.closed] == ["one"] and not (
        root / "ready" / "one.md"
    ).exists()
    assert fields["closed_reason"] == "evidence"
    assert "acme/foo#1 merged 2026-12-02" in fields["closed_evidence"]
    assert "acme/bar#2 merged 2026-12-02" in fields["closed_evidence"]
    assert "- [ ]" not in done and "- [x] PR landed (" in done


def test_a_criterion_naming_a_later_step_keeps_the_brief_with_one_log_line(root):
    path = brief(
        root,
        "ready",
        "later",
        "pr:foo#1",
        "- [ ] PR merged\n- [ ] deployed to prod after the merge",
    )
    first = sweep(root, {"foo#1": MERGED})
    second = sweep(root, {"foo#1": MERGED})
    text = path.read_text()
    assert path.exists() and not (root / "done" / "later.md").exists()
    assert [h.brief_id for h in first.held] == ["later"] and second.held == []
    assert text.count(cf.HELD_MARKER) == 1 and "- [ ] deployed to prod" in text
    assert "- [x] PR merged (" in text


def test_a_blanket_settle_would_close_it_so_the_selection_is_load_bearing(root):
    brief(root, "ready", "later", "pr:foo#1", "- [ ] PR merged\n- [ ] released to customers")
    sweep(root, {"foo#1": MERGED})
    assert (root / "ready" / "later.md").exists()


def test_closed_unmerged_never_closes_and_is_noted_once(root):
    path = brief(root, "in-progress", "parked", "pr:foo#5")
    first = sweep(root, {"foo#5": CLOSED})
    after = path.read_text()
    second = sweep(root, {"foo#5": CLOSED})
    assert first.closed == [] and len(first.annotated) == 1 and second.annotated == []
    assert path.exists() and after.count("closed unmerged") == 1 and path.read_text() == after


def test_a_closed_pr_beside_a_merged_one_does_not_close(root):
    path = brief(root, "ready", "mixed", "pr:foo#1, pr:foo#2")
    result = sweep(root, {"foo#1": MERGED, "foo#2": CLOSED})
    assert result.closed == [] and path.exists()


def test_open_and_unknown_prs_change_nothing(root):
    path = brief(root, "ready", "waiting", "pr:foo#1, pr:foo#2")
    before = path.read_text()
    assert sweep(root, {"foo#1": MERGED, "foo#2": OPEN}).closed == []
    assert sweep(root, {"foo#1": MERGED}).closed == []
    assert path.read_text() == before


def test_a_brief_with_no_pr_tags_is_ignored(root):
    path = brief(root, "ready", "plain", "repo:foo")
    before = path.read_text()
    assert sweep(root, {}).closed == [] and path.read_text() == before


def test_dry_run_reports_and_writes_nothing(root):
    path = brief(root, "ready", "dry", "pr:foo#1")
    before = path.read_text()
    result = sweep(root, {"foo#1": MERGED}, dry_run=True)
    assert [c.brief_id for c in result.closed] == ["dry"]
    assert path.read_text() == before and not (root / "done" / "dry.md").exists()


class FakeGh:
    """A stand-in for subprocess.run: answers per PR number, or times out."""

    def __init__(self, answers: dict[int, str | None]):
        self.answers = answers

    def __call__(self, argv, **kw):
        number = int(argv[3])
        answer = self.answers[number]
        if answer is None:
            raise subprocess.TimeoutExpired(argv, kw["timeout"])
        return subprocess.CompletedProcess(argv, 0, stdout=answer, stderr="")


def merged_json(day: str = "2026-12-02") -> str:
    return f'{{"state": "MERGED", "mergedAt": "{day}T10:00:00Z", "closedAt": "{day}T10:00:00Z"}}'


def test_gh_lookup_reads_state_and_date():
    ref = PullRef("acme", "foo", 1)
    assert cf.gh_lookup(ref, run=FakeGh({1: merged_json()})) == MERGED


def test_gh_lookup_returns_none_on_timeout_and_on_failure():
    ref = PullRef("acme", "foo", 1)

    def failing(argv, **kw):
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="no")

    assert cf.gh_lookup(ref, run=FakeGh({1: None})) is None
    assert cf.gh_lookup(ref, run=failing) is None


def test_a_gh_timeout_skips_that_pr_and_the_pass_continues(root):
    stuck = brief(root, "ready", "stuck", "pr:foo#1")
    fine = brief(root, "ready", "fine", "pr:foo#2")
    gh = FakeGh({1: None, 2: merged_json()})
    result = cf.close_finished(
        root, lookup=lambda ref: cf.gh_lookup(ref, run=gh), today=TODAY, sync=False
    )
    assert stuck.exists() and not fine.exists() and (root / "done" / "fine.md").exists()
    assert [c.brief_id for c in result.closed] == ["fine"]


def test_main_dry_run_prints_what_would_close(root, capsys, monkeypatch):
    brief(root, "ready", "cli", "pr:foo#1")
    monkeypatch.setattr(cf, "gh_lookup", lambda ref: MERGED)
    cf.main(["--root", str(root), "--dry-run", "--no-sync"])
    assert "would close ready/cli" in capsys.readouterr().out
    assert (root / "ready" / "cli.md").exists()


def test_meets_ticks_only_a_merge_claim_that_names_no_later_step():
    evidence = cf.MergeEvidence((PullRef("acme", "foo", 1),))
    assert evidence.meets("- [ ] PR foo#1 merged")
    assert not evidence.meets("- [ ] PR foo#1 merged, then deployed")
    assert not evidence.meets("- [ ] foo#9 merged")
    assert not evidence.meets("- [ ] docs written")


def test_a_bare_tag_with_no_configured_owner_is_skipped_not_guessed(root):
    (root / "tasks.toml").write_text('name = "q"\n')
    path = brief(root, "ready", "ownerless", "pr:foo#1")
    asked = []
    cf.close_finished(root, lookup=lambda ref: asked.append(ref), today=TODAY, sync=False)
    assert asked == [] and path.exists()


def test_a_per_repo_owner_overrides_the_default(root):
    (root / "tasks.toml").write_text(
        '[close_finished]\nowner = "acme"\n[close_finished.owners]\nfoo = "zed"\n'
    )
    brief(root, "ready", "owned", "pr:foo#1, pr:bar#2")
    asked = []
    cf.close_finished(root, lookup=lambda ref: asked.append(str(ref)), today=TODAY, sync=False)
    assert asked == ["zed/foo#1", "acme/bar#2"]
