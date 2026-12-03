"""close_finished closes a brief only when every PR it names MERGED, through transition.move_brief."""

import contextlib
import pathlib
import subprocess

import close_finished as cf
import pytest
import transition
from close_finished import Outcome, PrState, PullRef
from deps import fm
from git_sync import SyncResult

from tests.test_git_sync import git, make_repo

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


@pytest.mark.parametrize(
    "line",
    [
        "- [ ] PR merged and the nightly job reports zero errors",
        "- [ ] migration PR merged and applied in prod",
        "- [ ] PR #1 merged; dashboard shows the new tile",
        "- [ ] PR merged with no new Aikido findings",
    ],
)
def test_meets_refuses_a_line_that_says_more_than_the_merge(line):
    assert not cf.MergeEvidence((PullRef("acme", "foo", 1),)).meets(line)


@pytest.mark.parametrize(
    "line",
    [
        "- [ ] PR landed",
        "- [ ] PR #1 has been merged",
        "- [ ] All PRs are merged.",
        "- [ ] The pull request was merged",
        "- [ ] its PR acme/foo#1 merged",
        "- [ ] foo#1 merged",
    ],
)
def test_meets_ticks_a_line_that_is_only_the_merge(line):
    assert cf.MergeEvidence((PullRef("acme", "foo", 1),)).meets(line)


def test_a_line_saying_more_than_the_merge_holds_the_brief_open(root):
    path = brief(
        root, "ready", "more", "pr:foo#1", "- [ ] PR merged and the nightly job reports zero errors"
    )
    result = sweep(root, {"foo#1": MERGED})
    assert path.exists() and [h.brief_id for h in result.held] == ["more"]


def test_a_brief_with_an_unresolvable_pr_tag_is_skipped_with_one_warning(root, capsys):
    (root / "tasks.toml").write_text('name = "q"\n')
    path = brief(root, "ready", "partial", "pr:foo#1, pr:acme/bar#2")
    asked = []
    result = cf.close_finished(
        root, lookup=lambda ref: asked.append(ref) or MERGED, today=TODAY, sync=False
    )
    err = capsys.readouterr().err
    assert asked == [] and path.exists() and result.closed == []
    assert err.count("warning:") == 1 and "pr:foo#1" in err and "pr:acme/bar#2" not in err
    assert result.unresolved == 1


def test_pull_tags_separates_resolved_from_unresolved_tags():
    text = "---\nid: x\ntags: [pr:a#1, pr:zed/b#2, repo:c]\n---\n"
    tags = cf.pull_tags(text, cf.Owners())
    assert tags.refs == (PullRef("zed", "b", 2),) and tags.unresolved == ("pr:a#1",)


def edits_then(path: pathlib.Path, outcome: Outcome):
    """A lookup that stands in for another writer touching the brief after the scan read it."""

    def lookup(ref):
        path.write_text(path.read_text() + "\nsomeone typed this\n")
        return outcome

    return lookup


def test_an_edit_after_the_scan_is_not_overwritten_when_noting(root, capsys):
    path = brief(root, "ready", "edited", "pr:foo#5")
    result = cf.close_finished(root, lookup=edits_then(path, CLOSED), today=TODAY, sync=False)
    assert "someone typed this" in path.read_text() and "closed unmerged" not in path.read_text()
    assert result.annotated == [] and "changed since the scan" in capsys.readouterr().err


def test_an_edit_after_the_scan_is_not_overwritten_when_holding(root, capsys):
    path = brief(root, "ready", "edited", "pr:foo#1", "- [ ] PR merged\n- [ ] docs written")
    result = cf.close_finished(root, lookup=edits_then(path, MERGED), today=TODAY, sync=False)
    assert cf.HELD_MARKER not in path.read_text() and result.held == []
    assert "changed since the scan" in capsys.readouterr().err


def test_an_edit_after_the_scan_stops_the_close(root, capsys):
    path = brief(root, "ready", "edited", "pr:foo#1")
    result = cf.close_finished(root, lookup=edits_then(path, MERGED), today=TODAY, sync=False)
    assert path.exists() and result.closed == []
    assert "changed since the scan" in capsys.readouterr().err


def test_an_edit_between_the_write_and_the_move_stops_the_move(root, monkeypatch, capsys):
    path = brief(root, "ready", "racy", "pr:foo#1")
    real_move = cf.move_brief

    def edit_then_move(*args, **kw):
        path.write_text(path.read_text() + "\nsomeone typed this\n")
        return real_move(*args, **kw)

    monkeypatch.setattr(cf, "move_brief", edit_then_move)
    result = sweep(root, {"foo#1": MERGED})
    assert path.exists() and result.closed == []
    assert "changed while waiting" in capsys.readouterr().err


def test_a_second_note_on_one_brief_expects_the_text_the_first_note_wrote(root):
    path = brief(root, "ready", "two", "pr:foo#1, pr:foo#2")
    result = sweep(root, {"foo#1": CLOSED, "foo#2": CLOSED})
    assert len(result.annotated) == 2 and path.read_text().count("closed unmerged") == 2


def _gh_result(returncode=0, stdout="", stderr=""):
    return lambda argv, **kw: subprocess.CompletedProcess(argv, returncode, stdout, stderr)


@pytest.mark.parametrize(
    ("run", "reason"),
    [
        (
            _gh_result(1, stderr="GraphQL: Could not resolve\nsecond line"),
            "exited 1: GraphQL: Could not resolve",
        ),
        (_gh_result(2), "exited 2: no error output"),
        (_gh_result(0, stdout="not json"), "unreadable gh output"),
        (_gh_result(0, stdout="[]"), "unreadable gh output"),
        (_gh_result(0, stdout='{"state": "WEIRD"}'), "unreadable gh output"),
        (FakeGh({1: None}), "timed out after 60s"),
    ],
)
def test_gh_lookup_warns_with_the_ref_and_the_reason(run, reason, capsys):
    assert cf.gh_lookup(PullRef("acme", "foo", 1), run=run) is None
    err = capsys.readouterr().err
    assert "acme/foo#1" in err and reason in err and err.count("\n") == 1


def test_gh_lookup_warns_when_gh_is_missing(capsys):
    def missing(argv, **kw):
        raise FileNotFoundError("gh")

    assert cf.gh_lookup(PullRef("acme", "foo", 1), run=missing) is None
    assert "acme/foo#1" in capsys.readouterr().err


def test_skipped_lookups_are_counted_once_per_pr(root):
    brief(root, "ready", "a", "pr:foo#1")
    brief(root, "ready", "b", "pr:foo#1, pr:foo#2")
    result = sweep(root, {"foo#2": OPEN})
    assert result.skipped == 1


def test_a_merge_with_no_date_is_described_without_none():
    ref = PullRef("acme", "foo", 1)
    found = [(ref, Outcome(PrState.MERGED, None)), (PullRef("acme", "foo", 2), MERGED)]
    assert cf.describe_merges(found) == "acme/foo#1 merged; acme/foo#2 merged 2026-12-02"


def test_the_pass_counts_each_kind_of_brief(root):
    brief(root, "ready", "closes", "pr:foo#1")
    brief(root, "ready", "holds", "pr:foo#2", "- [ ] PR merged\n- [ ] docs written")
    brief(root, "ready", "notes", "pr:foo#3")
    brief(root, "ready", "waits", "pr:foo#4")
    brief(root, "ready", "plain", "repo:foo")
    states = {"foo#1": MERGED, "foo#2": MERGED, "foo#3": CLOSED, "foo#4": OPEN}
    first = sweep(root, states)
    second = sweep(root, states)
    assert (first.checked, len(first.closed), len(first.held), len(first.annotated)) == (4, 1, 1, 1)
    assert (first.recorded, first.waiting) == (0, 1)
    assert (second.checked, second.recorded, second.waiting) == (3, 2, 1)


def test_report_prints_one_summary_line_even_when_nothing_happened(capsys):
    cf.report(cf.Sweep(checked=24, recorded=4, waiting=1), dry_run=False)
    assert capsys.readouterr().out.strip() == (
        "close-finished: 24 briefs with PRs checked; 0 closed, 0 annotated, 0 held, "
        "4 already recorded, 1 waiting on an open PR, 0 gh lookups skipped, "
        "0 with an unresolved pr: owner"
    )


def test_report_summary_uses_would_verbs_on_a_dry_run(capsys):
    cf.report(cf.Sweep(checked=1), dry_run=True)
    assert "0 would close, 0 would annotate" in capsys.readouterr().out


def test_main_on_an_idle_queue_still_prints_the_summary(root, capsys):
    cf.main(["--root", str(root), "--no-sync"])
    assert capsys.readouterr().out.startswith("close-finished: 0 briefs with PRs checked;")


def test_a_deferred_commit_warns_that_nothing_was_committed(root, monkeypatch, capsys):
    brief(root, "ready", "one", "pr:foo#1")
    monkeypatch.setattr(cf, "sync_commit", lambda *a, **k: SyncResult.DEFERRED)
    cf.close_finished(root, lookup=fake_lookup({"foo#1": MERGED}), today=TODAY)
    assert "nothing was committed" in capsys.readouterr().err


def test_closing_a_brief_that_was_never_tracked_still_commits(tmp_path, monkeypatch):
    clone = make_repo(tmp_path)
    (clone / "tasks.toml").write_text('[close_finished]\nowner = "acme"\n')
    brief(clone, "ready", "fresh", "pr:foo#1")
    monkeypatch.setattr(transition, "sync_commit", lambda *a, **k: None)
    before = git(clone, "rev-list", "--count", "HEAD").stdout.strip()
    cf.close_finished(clone, lookup=fake_lookup({"foo#1": MERGED}), today=TODAY)
    after = git(clone, "rev-list", "--count", "HEAD").stdout.strip()
    assert int(after) == int(before) + 1
    assert git(clone, "show", "--name-only", "--format=", "HEAD").stdout.split() == [
        "done/fresh.md"
    ]


def test_a_brief_another_writer_moved_since_the_scan_is_left_to_them(root):
    gone = brief(root, "ready", "gone", "pr:foo#1")
    later = brief(root, "ready", "later", "pr:foo#2")

    def remove_then_merged(ref):
        gone.unlink(missing_ok=True)
        return MERGED

    result = cf.close_finished(root, lookup=remove_then_merged, today=TODAY, sync=False)
    assert [c.brief_id for c in result.closed] == ["later"] and not later.exists()


def test_a_lock_timeout_skips_the_write_with_a_warning(root, monkeypatch, capsys):
    path = brief(root, "ready", "locked", "pr:foo#5")
    before = path.read_text()

    @contextlib.contextmanager
    def never_acquired(_root):
        yield False

    monkeypatch.setattr(cf, "repo_lock", never_acquired)
    result = sweep(root, {"foo#5": CLOSED})
    assert path.read_text() == before and result.annotated == []
    assert "timed out waiting for the queue lock" in capsys.readouterr().err


def test_report_lists_each_held_brief(capsys):
    held = cf.Annotation("later", "ready", "2026-12-03: kept open after merge")
    cf.report(cf.Sweep(held=[held], checked=1), dry_run=False)
    assert "kept open ready/later: 2026-12-03: kept open after merge" in capsys.readouterr().out
