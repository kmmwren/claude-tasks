"""check_deps.py — each defect class is injected into an otherwise clean queue and must fire."""

import json
import os
import time

import check_deps
import host_land
import pytest

from tests.queue_helpers import MILESTONES, brief_text, make_queue
from tests.test_git_sync import git, make_repo


def _kinds(root):
    return sorted((p.kind, p.brief) for p in check_deps.check(root))


def test_clean_queue_has_no_problems(tmp_path):
    root = make_queue(
        tmp_path,
        {
            "a": {"status": "done"},
            "b": {"blocked_by": "[a]"},
            "c": {"status": "in-progress", "blocked_by": "[a]"},
        },
    )
    assert check_deps.check(root) == []


def test_injected_cycle_is_detected_and_named_once(tmp_path):
    root = make_queue(
        tmp_path,
        {
            "a": {"status": "blocked", "blocked_by": "[b]"},
            "b": {"status": "blocked", "blocked_by": "[c]"},
            "c": {"status": "blocked", "blocked_by": "[a]"},
            "free": {},
        },
    )
    problems = [p for p in check_deps.check(root) if p.kind == "cycle"]
    assert [p.detail for p in problems] == ["a -> b -> c -> a"]


def test_self_dependency_is_a_cycle(tmp_path):
    root = make_queue(tmp_path, {"a": {"status": "blocked", "tags": "[depends:a]"}})
    assert ("cycle", "a") in _kinds(root)


def test_legacy_blockers_participate_in_cycles(tmp_path):
    root = make_queue(tmp_path, {"a": {"blockers": "[b]"}, "b": {"blockers": "[a]"}})
    assert ("cycle", "a") in _kinds(root)


def test_cycle_reached_through_an_acyclic_branch_is_found_once(tmp_path):
    root = make_queue(
        tmp_path,
        {"entry": {"blocked_by": "[a]"}, "a": {"blocked_by": "[b]"}, "b": {"blocked_by": "[a]"}},
    )
    assert [k for k in _kinds(root) if k[0] == "cycle"] == [("cycle", "a")]


def test_injected_dangling_dependency_is_detected(tmp_path):
    root = make_queue(
        tmp_path,
        {
            "a": {"status": "blocked", "blocked_by": "[ghost, external:fine]"},
            "b": {"tags": "[depends:phantom]"},
        },
    )
    assert _kinds(root) == [("dangling", "a"), ("dangling", "b")]


def test_legacy_prose_in_blockers_is_not_dangling(tmp_path):
    root = make_queue(tmp_path, {"a": {"blockers": "[waiting for the vpn]"}})
    assert check_deps.check(root) == []


def test_in_progress_brief_with_unmet_dependency_is_flagged(tmp_path):
    root = make_queue(
        tmp_path,
        {
            "dep": {"status": "ready"},
            "w": {"status": "in-progress", "blocked_by": "[dep, external:login]"},
        },
    )
    problem = next(p for p in check_deps.check(root) if p.kind == "in-progress-unmet")
    assert problem.brief == "w" and problem.detail == "dep, external:login"


def test_blocked_without_reason_and_releasable_are_flagged(tmp_path):
    root = make_queue(
        tmp_path,
        {
            "dep": {"status": "done"},
            "empty": {"status": "blocked"},
            "stale": {"status": "blocked", "blocked_by": "[dep]"},
            "fine": {"status": "blocked", "blocked_by": "[external:x]"},
        },
    )
    assert _kinds(root) == [("blocked-no-reason", "empty"), ("releasable", "stale")]


def test_unknown_milestone_is_flagged_only_when_milestones_are_configured(tmp_path):
    briefs = {"a": {"milestone": "M1"}, "b": {"milestone": "M9"}, "c": {}}
    configured = make_queue(tmp_path / "cfg", briefs, milestones=MILESTONES)
    assert _kinds(configured) == [("unknown-milestone", "b")]
    unconfigured = make_queue(tmp_path / "plain", briefs)
    assert check_deps.check(unconfigured) == []


def test_unreadable_milestones_file_is_reported_not_raised(tmp_path):
    root = make_queue(tmp_path, {"a": {}}, milestones="not = [valid")
    assert [p.kind for p in check_deps.check(root)] == ["milestones-file"]


def test_find_cycles_on_empty_graph():
    assert check_deps.find_cycles({}) == []


def test_cli_exit_codes_and_output(tmp_path, capsys):
    good = make_queue(tmp_path / "g", {"a": {}})
    with pytest.raises(SystemExit) as e:
        check_deps.main(["--root", str(good)])
    assert e.value.code == 0 and "dependency graph OK" in capsys.readouterr().out
    bad = make_queue(tmp_path / "b", {"a": {"blocked_by": "[ghost]"}})
    with pytest.raises(SystemExit) as e:
        check_deps.main(["--root", str(bad)])
    assert e.value.code == 1 and "dangling" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        check_deps.main(["--root", str(bad), "--json"])
    assert json.loads(capsys.readouterr().out)[0]["kind"] == "dangling"


def test_blocked_brief_waiting_only_on_a_finished_depends_tag_is_releasable(tmp_path):
    root = make_queue(
        tmp_path, {"dep": {"status": "done"}, "w": {"status": "blocked", "tags": "[depends:dep]"}}
    )
    kinds = {(p.kind, p.brief) for p in check_deps.check(root)}
    assert ("releasable", "w") in kinds
    assert ("blocked-no-reason", "w") not in kinds


def test_blocked_brief_with_external_blocker_and_no_probe_is_flagged(tmp_path):
    root = make_queue(
        tmp_path, {"a": {"status": "blocked", "blocked_by": "[external:x]", "probed": False}}
    )
    assert [p.kind for p in check_deps.check(root)] == ["blocked-no-probe"]


# --------------------------------------------------------------------------- #
# facts lint
# --------------------------------------------------------------------------- #
def _facts(root, stem, text):
    (root / "facts").mkdir(exist_ok=True)
    (root / "facts" / f"{stem}.toml").write_text(text)


def test_a_facts_file_that_matches_its_brief_is_clean(tmp_path):
    root = make_queue(tmp_path, {"a": {}})
    _facts(root, "a", 'brief = "a"\n')
    assert check_deps.check(root) == []


def test_a_queue_without_a_facts_folder_is_clean(tmp_path):
    assert check_deps.check(make_queue(tmp_path, {"a": {}})) == []


def test_a_facts_file_with_no_brief_of_that_id_is_an_orphan(tmp_path):
    root = make_queue(tmp_path, {"a": {}})
    _facts(root, "gone", 'brief = "gone"\n')
    assert _kinds(root) == [("facts-orphan", "gone")]


def test_a_facts_file_naming_another_brief_is_a_mismatch(tmp_path):
    root = make_queue(tmp_path, {"a": {}, "b": {}})
    _facts(root, "a", 'brief = "b"\n')
    problems = check_deps.check(root)
    assert [(p.kind, p.brief) for p in problems] == [("facts-brief-mismatch", "a")]
    assert "'b'" in problems[0].detail


def test_a_facts_file_naming_no_brief_is_a_mismatch(tmp_path):
    root = make_queue(tmp_path, {"a": {}})
    _facts(root, "a", 'shipped = "yes"\n')
    assert _kinds(root) == [("facts-brief-mismatch", "a")]


def test_a_facts_file_that_is_not_toml_is_unreadable(tmp_path):
    root = make_queue(tmp_path, {"a": {}})
    _facts(root, "a", "this is = = not toml\n")
    assert _kinds(root) == [("facts-unreadable", "a")]


def test_an_orphan_that_is_also_unreadable_reports_both(tmp_path):
    root = make_queue(tmp_path, {"a": {}})
    _facts(root, "gone", "= bad\n")
    assert _kinds(root) == [("facts-orphan", "gone"), ("facts-unreadable", "gone")]


def test_a_parked_brief_with_no_blocked_by_is_undeclared(tmp_path):
    root = make_queue(tmp_path, {"p": {"status": "parked"}})
    path = root / "parked" / "p.md"
    path.write_text(
        "".join(ln for ln in path.read_text().splitlines(True) if not ln.startswith("blocked_by:"))
    )
    assert _kinds(root) == [("undeclared", "p")]


def _without_declaration(root, status, bid):
    path = root / status / f"{bid}.md"
    path.write_text(
        "".join(ln for ln in path.read_text().splitlines(True) if not ln.startswith("blocked_by:"))
    )


@pytest.mark.parametrize("status", ["ready", "in-progress"])
def test_a_live_brief_with_no_blocked_by_is_undeclared(tmp_path, status):
    root = make_queue(tmp_path, {"a": {"status": status}})
    _without_declaration(root, status, "a")
    assert _kinds(root) == [("undeclared", "a")]


@pytest.mark.parametrize("status", ["ready", "in-progress"])
def test_an_empty_blocked_by_declares_depending_on_nothing(tmp_path, status):
    root = make_queue(tmp_path, {"a": {"status": status, "blocked_by": "[]"}})
    assert check_deps.check(root) == []


def test_a_legacy_blockers_entry_counts_as_a_declaration(tmp_path):
    root = make_queue(tmp_path, {"b": {}, "a": {"blockers": "[b]"}})
    _without_declaration(root, "ready", "a")
    assert ("undeclared", "a") not in _kinds(root)


# --- unshipped: a brief left in a host checkout ---------------------------------------------


def _nested_brief(tmp_path, age_hours):
    repo = make_repo(tmp_path)
    queue = repo / "project" / ".tasks"
    (queue / "ready").mkdir(parents=True)
    brief = queue / "ready" / "waiting.md"
    brief.write_text(brief_text("waiting"))
    aged = time.time() - age_hours * 3600
    os.utime(brief, (aged, aged))
    return queue


def _unshipped(root):
    return [(p.brief, p.detail) for p in check_deps.check(root) if p.kind == "unshipped"]


def test_an_untracked_brief_in_a_host_checkout_past_six_hours_is_unshipped(tmp_path):
    queue = _nested_brief(tmp_path, age_hours=7)

    assert _unshipped(queue) == [("waiting", "not landed from clone")]


def test_a_fresh_brief_in_a_host_checkout_is_not_yet_unshipped(tmp_path):
    queue = _nested_brief(tmp_path, age_hours=1)

    assert _unshipped(queue) == []


def test_the_unshipped_key_does_not_change_as_the_brief_ages(tmp_path):
    queue = _nested_brief(tmp_path, age_hours=7)
    first = _unshipped(queue)
    aged = time.time() - 30 * 3600
    os.utime(queue / "ready" / "waiting.md", (aged, aged))

    assert _unshipped(queue) == first


def test_a_queue_that_owns_its_repo_has_no_unshipped_findings(tmp_path):
    repo = make_repo(tmp_path)
    brief = repo / "ready" / "waiting.md"
    brief.write_text(brief_text("waiting"))
    aged = time.time() - 30 * 3600
    os.utime(brief, (aged, aged))

    assert _unshipped(repo) == []


def _two_queues(tmp_path, waiter):
    alpha = make_queue(tmp_path, {"dep": {"status": "done"}}, project_name="alpha")
    beta = make_queue(tmp_path, {"w": waiter}, project_name="beta")
    return alpha, beta


def test_a_qualified_blocker_that_resolves_is_not_dangling(tmp_path):
    alpha, beta = _two_queues(tmp_path, {"status": "blocked", "blocked_by": "[alpha:dep]"})
    kinds = {(p.kind, p.brief) for p in check_deps.check(beta, roots=[alpha, beta])}
    assert ("dangling", "w") not in kinds
    assert ("releasable", "w") in kinds


@pytest.mark.parametrize("ref", ["zeta:dep", "alpha:gone"])
def test_a_qualified_blocker_naming_nothing_is_dangling(tmp_path, ref):
    alpha, beta = _two_queues(tmp_path, {"status": "blocked", "blocked_by": f"[{ref}]"})
    dangling = [p for p in check_deps.check(beta, roots=[alpha, beta]) if p.kind == "dangling"]
    assert len(dangling) == 1 and dangling[0].detail.startswith(ref)


def test_check_reads_the_known_queues_from_the_environment(tmp_path, monkeypatch):
    alpha, beta = _two_queues(tmp_path, {"status": "blocked", "blocked_by": "[alpha:dep]"})
    monkeypatch.setenv("CLAUDE_TASKS_ROOTS", str(alpha))
    assert ("dangling", "w") not in _kinds(beta)
    monkeypatch.delenv("CLAUDE_TASKS_ROOTS")
    assert ("dangling", "w") in _kinds(beta)


def test_a_valid_date_is_no_dangling_id_and_a_malformed_one_is_flagged(tmp_path):
    root = make_queue(
        tmp_path,
        {
            "a": {"status": "blocked", "blocked_by": "[date:2099-01-01]"},
            "b": {"status": "blocked", "blocked_by": "[date:soon]"},
        },
    )
    assert _kinds(root) == [("bad-date", "b")]


def test_a_blocked_brief_whose_date_has_passed_is_releasable(tmp_path):
    root = make_queue(tmp_path, {"a": {"status": "blocked", "blocked_by": "[date:2000-01-01]"}})
    assert _kinds(root) == [("releasable", "a")]


def test_a_host_whose_status_cannot_be_read_reports_nothing_unshipped(tmp_path, monkeypatch):
    queue = _nested_brief(tmp_path, age_hours=7)
    assert _unshipped(queue) == [("waiting", "not landed from clone")]

    def unreadable(_self):
        raise host_land.LandError("git status: fatal")

    monkeypatch.setattr(host_land.HostQueue, "pending", unreadable)

    assert _unshipped(queue) == []


def test_a_brief_deleted_from_a_host_checkout_is_a_mirrored_deletion_not_unshipped(tmp_path):
    queue = _nested_brief(tmp_path, age_hours=7)
    repo = queue.parent.parent
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "track the brief")
    (queue / "ready" / "waiting.md").unlink()

    host = host_land.HostQueue.of(queue)
    assert host is not None and host.pending() == ["project/.tasks/ready/waiting.md"]
    assert _unshipped(queue) == []


def _write_brief(root, bid, text):
    (root / "ready" / f"{bid}.md").write_text(text)


def test_a_key_declared_twice_is_reported_with_its_line_numbers(tmp_path):
    root = make_queue(tmp_path, {"a": {}})
    text = brief_text("a").replace("milestone: \n", "milestone: E2E\nmilestone: inv-m4\n")
    _write_brief(root, "a", text)
    [problem] = check_deps.check(root)
    lines = [n for n, line in enumerate(text.splitlines(), 1) if line.startswith("milestone:")]
    assert problem == check_deps.Problem(
        "duplicate-frontmatter-key", "a", f"`milestone:` on lines {lines[0]}, {lines[1]}"
    )


def test_probe_keys_repeat_by_design_and_indented_lines_are_not_keys(tmp_path):
    root = make_queue(
        tmp_path,
        {"a": {"status": "blocked", "blocked_by": "[external:x, external:y]"}},
    )
    path = root / "blocked" / "a.md"
    path.write_text(path.read_text().replace("---\n\n", "notes:\n  - id: 1\n  - id: 2\n---\n\n", 1))
    assert check_deps.check(root) == []


# --- vendor evidence lint -------------------------------------------------------------------

VENDOR_BODY = "## Goal\n\ng\n\n## Success criteria\n\n- [ ] vendor records each map to a device\n"
REAL_LINE = "- [ ] Real tenant: per-vendor linked/total from a query on real data: acme 1/2\n"


def _vendor_kinds(root):
    wanted = ("vendor-data-no-real-tenant", "real-tenant-via-ci")
    return sorted((p.kind, p.brief) for p in check_deps.check(root) if p.kind in wanted)


@pytest.mark.parametrize("status", ["ready", "in-progress", "blocked"])
def test_an_open_vendor_data_brief_with_no_real_tenant_criterion_is_flagged(tmp_path, status):
    extra = {"blocked_by": "[done-one]"} if status == "blocked" else {}
    root = make_queue(
        tmp_path,
        {"v": {"status": status, "body": VENDOR_BODY, **extra}, "done-one": {"status": "done"}},
    )
    assert _vendor_kinds(root) == [("vendor-data-no-real-tenant", "v")]


def test_a_vendor_data_brief_with_a_real_tenant_criterion_is_clean(tmp_path):
    root = make_queue(tmp_path, {"v": {"body": VENDOR_BODY + REAL_LINE}})
    assert _vendor_kinds(root) == []


def test_the_lint_reads_the_queue_s_own_vendor_dataset_patterns(tmp_path):
    body = "## Goal\n\ng\n\n## Success criteria\n\n- [ ] every acme_feed_detection maps\n"
    root = make_queue(tmp_path, {"v": {"body": body}})
    assert _vendor_kinds(root) == []
    with (root / "tasks.toml").open("a") as fh:
        fh.write("\n[vendor_evidence]\ndata_patterns = ['\\bacme_[a-z0-9]+_']\n")
    assert _vendor_kinds(root) == [("vendor-data-no-real-tenant", "v")]


def test_a_done_or_non_vendor_brief_is_not_flagged_for_a_missing_criterion(tmp_path):
    other = "## Goal\n\ng\n\n## Success criteria\n\n- [ ] tests green\n"
    root = make_queue(
        tmp_path, {"d": {"status": "done", "body": VENDOR_BODY}, "n": {"body": other}}
    )
    assert _vendor_kinds(root) == []


def test_a_real_tenant_criterion_naming_circleci_is_flagged(tmp_path):
    body = VENDOR_BODY + REAL_LINE.replace("from a query on real data", "via a CircleCI job")
    root = make_queue(tmp_path, {"v": {"body": body}})
    assert _vendor_kinds(root) == [("real-tenant-via-ci", "v")]


def test_a_done_brief_with_a_ci_real_tenant_criterion_is_left_alone(tmp_path):
    body = VENDOR_BODY + REAL_LINE.replace("from a query on real data", "via a CI job")
    root = make_queue(tmp_path, {"v": {"status": "done", "body": body}})
    assert _vendor_kinds(root) == []


DECISION = "2026-12-07-entity-chain-deploys-snowflake-native"
NOUNS = "**Nouns:** `refresh-entity-chain`, `ECS task`\n"


def _decisions(tmp_path, monkeypatch, **files):
    directory = tmp_path / "decisions"
    directory.mkdir(exist_ok=True)
    for name, text in files.items():
        (directory / f"{name}.md").write_text(text)
    monkeypatch.setenv("CLAUDE_DECISIONS_DIR", str(directory))
    return directory


def _contradictions(root):
    return [p for p in check_deps.check(root) if p.kind == "decision-contradiction"]


def test_a_brief_naming_a_decisions_nouns_without_citing_it_is_flagged(tmp_path, monkeypatch):
    _decisions(tmp_path, monkeypatch, **{DECISION: f"# Snowflake-native\n\n{NOUNS}"})
    stale = "## Goal\n\nAdd a refresh-entity-chain job to the ECS task.\n"
    root = make_queue(tmp_path, {"stale": {"body": stale}, "clean": {}})
    [problem] = _contradictions(root)
    assert problem.brief == "stale"
    assert problem.detail == (
        f"names `refresh-entity-chain`, `ECS task` of decision {DECISION} without citing it; "
        f"update it, or add `Consistent with {DECISION}: <why>`"
    )


def test_a_brief_citing_the_decision_or_already_done_is_not_flagged(tmp_path, monkeypatch):
    _decisions(tmp_path, monkeypatch, **{DECISION: NOUNS})
    cited = f"## Goal\n\nConsistent with {DECISION}: no job.\nrefresh-entity-chain\n"
    named = "## Goal\n\nrefresh-entity-chain\n"
    root = make_queue(
        tmp_path, {"cited": {"body": cited}, "old": {"status": "done", "body": named}}
    )
    assert _contradictions(root) == []


def test_only_a_declared_unsuperseded_decision_binds(tmp_path, monkeypatch):
    _decisions(
        tmp_path,
        monkeypatch,
        **{
            "2026-01-01-floor-only": "**Decision:** use `refresh-entity-chain`\n",
            "2026-01-02-superseded": "**Superseded by:** newer.md\n" + NOUNS,
        },
    )
    root = make_queue(tmp_path, {"b": {"body": "## Goal\n\nrefresh-entity-chain\n"}})
    assert _contradictions(root) == []


def test_a_noun_in_too_many_briefs_names_a_common_tool_and_is_skipped(tmp_path, monkeypatch):
    _decisions(tmp_path, monkeypatch, **{DECISION: NOUNS})
    crowd = {f"c{i}": {"body": "## Goal\n\nthe ECS task\n"} for i in range(26)}
    root = make_queue(tmp_path, {**crowd, "stale": {"body": "## Goal\n\nrefresh-entity-chain\n"}})
    assert _contradictions(root) == []


def test_a_brief_naming_one_noun_is_not_flagged(tmp_path, monkeypatch):
    _decisions(tmp_path, monkeypatch, **{DECISION: NOUNS})
    root = make_queue(tmp_path, {"b": {"body": "## Goal\n\nthe refresh-entity-chain job\n"}})
    assert _contradictions(root) == []


@pytest.mark.parametrize("updated", ["2026-12-06", "2026-12-07", "2026-12-09", ""])
def test_a_two_noun_brief_is_flagged_however_recently_it_was_updated(
    tmp_path, monkeypatch, updated
):
    _decisions(tmp_path, monkeypatch, **{DECISION: NOUNS})
    body = "## Goal\n\nAdd a refresh-entity-chain job to the ECS task.\n"
    root = make_queue(tmp_path, {"stale": {"body": body, "updated": updated}})
    assert [p.brief for p in _contradictions(root)] == ["stale"]


def test_a_brief_updated_after_the_decision_is_cleared_by_citing_it(tmp_path, monkeypatch):
    _decisions(tmp_path, monkeypatch, **{DECISION: NOUNS})
    body = f"## Goal\n\nConsistent with {DECISION}: no runner. refresh-entity-chain, ECS task.\n"
    root = make_queue(tmp_path, {"cited": {"body": body, "updated": "2026-12-09"}})
    assert _contradictions(root) == []


def test_a_missing_decisions_directory_reports_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_DECISIONS_DIR", str(tmp_path / "absent"))
    root = make_queue(tmp_path, {"b": {"body": "## Goal\n\nrefresh-entity-chain\n"}})
    assert _contradictions(root) == []
