"""vendor_evidence: real-tenant counts for vendor-data criteria, and an "error test" that can fail."""

import json
import pathlib

import pytest
import vendor_evidence as ve
from vendor_evidence import (
    DbtRepo,
    RealTenantCriterion,
    Severity,
    VendorCount,
    VendorDataPatterns,
    brief_repos,
    closing_problems,
    depends_on_vendor_data,
    error_test_names,
    has_real_tenant_criterion,
    real_tenant_problems,
    real_tenant_via_ci,
    warn_severity_tests,
)

REAL = "- [x] Real tenant: per-vendor linked/total on research tenant r07 via Snowflake: "


def brief(*criteria: str, front: str = "") -> str:
    body = "\n".join(criteria)
    return f"---\nid: b\nstatus: ready\n{front}---\n\n## Goal\n\nx\n\n## Success criteria\n\n{body}\n\n## Context\n\nx\n"


def write(root: pathlib.Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def worktrees(*paths: pathlib.Path) -> str:
    return "worktrees: " + json.dumps([{"path": str(p), "branch": "b"} for p in paths]) + "\n"


@pytest.fixture()
def dbt(tmp_path):
    """A repo holding a test in each shape: singular config and yml entries."""
    repo = tmp_path / "dbtrepo"
    write(
        repo, "dbt-tests/singular_warn.sql", "{{ config(severity='warn', tags=['x']) }}\nselect 1"
    )
    write(repo, "dbt-tests/singular_error.sql", '{{ config(severity="error") }}\nselect 1')
    write(repo, "dbt-tests/singular_plain.sql", "select 1")
    yml = (
        "models:\n  - name: m\n    columns:\n      - name: c\n        data_tests:\n"
        "          - yml_warn_entry:\n              config:\n                severity: warn\n"
        "          - yml_error_entry:\n              config:\n                severity: error\n"
        "          - yml_plain_entry\n"
        "          - dbt_utils.expression_is_true:\n              name: yml_named_warn\n"
        "              config:\n                severity: warn\n"
        "          - name: yml_after_warn\n            config:\n              severity: warn\n"
    )
    write(repo, "models/schema.yml", yml)
    write(repo, "node_modules/pkg/ignored_warn.sql", "{{ config(severity='warn') }}")
    return repo


@pytest.fixture()
def projected(tmp_path):
    """A repo whose dbt_project.yml warns every test under dbt-tests, except one that sets error itself."""
    repo = tmp_path / "proj"
    project = (
        "name: 'proj'  # the project\nversion: 1\ndata_tests:\n  proj:\n    +limit: 10\n"
        "    dbt-tests:\n      +severity: warn\n    other:\n      +severity: error\nmodels:\n  x:\n    +severity: warn\n"
    )
    write(repo, "dbt_project.yml", project)
    write(repo, "dbt-tests/inherits_warn.sql", "select 1")
    write(repo, "dbt-tests/overrides_error.sql", "{{ config(severity='error') }}\nselect 1")
    write(repo, "other/inherits_error.sql", "select 1")
    return repo


# --- the vendor-data detector -----------------------------------------------------------


@pytest.mark.parametrize(
    "criterion",
    [
        "- [ ] vendor rows land in the warehouse",
        "- [x] per-vendor counts are non-zero",
        "- [ ] each vendor's detections link to a device",
        "- [ ] built from the connector datasets",
        "- [ ] joined to a connector dataset",
    ],
)
def test_vendor_data_criteria_are_detected(criterion):
    assert depends_on_vendor_data(brief(criterion))


@pytest.mark.parametrize(
    "criterion",
    [
        "- [ ] tests green",
        "- [ ] the dataset ds is fine",
        "- [ ] give the vendor a display name",
        "- [ ] a vendor rename keeps its history",
        "- [ ] per-vendor parsing code is shared",
        "- [ ] the team owns connector datasets",
        "- [ ] every ds_acme_device maps",
    ],
)
def test_a_brief_not_resting_on_vendor_data_is_not_detected(criterion):
    assert not depends_on_vendor_data(brief(criterion))


def queue_with(tmp_path, config: str) -> pathlib.Path:
    (tmp_path / "tasks.toml").write_text(config)
    (tmp_path / "ready").mkdir()
    return tmp_path


ACME = r"""[vendor_evidence]
data_patterns = ['\bds_[a-z0-9]+_']
computed_patterns = ['\bds_acme_\w*']
"""


def test_a_queue_names_its_own_vendor_datasets(tmp_path):
    patterns = VendorDataPatterns.of_queue(queue_with(tmp_path, ACME))
    assert depends_on_vendor_data(brief("- [ ] every ds_qualys_detection maps"), patterns)


def test_a_dataset_the_queue_computes_is_not_vendor_data(tmp_path):
    patterns = VendorDataPatterns.of_queue(queue_with(tmp_path, ACME))
    assert not depends_on_vendor_data(brief("- [ ] ds_acme_device resolves"), patterns)


def test_a_computed_dataset_beside_a_vendor_one_still_counts(tmp_path):
    patterns = VendorDataPatterns.of_queue(queue_with(tmp_path, ACME))
    assert depends_on_vendor_data(brief("- [ ] ds_acme_device joins ds_tenable_asset"), patterns)


def test_a_queue_without_the_section_uses_the_generic_phrases(tmp_path):
    patterns = VendorDataPatterns.of_queue(queue_with(tmp_path, 'name = "q"\n'))
    assert patterns == VendorDataPatterns.generic()


def test_a_bad_pattern_warns_and_is_skipped(tmp_path, capsys):
    patterns = VendorDataPatterns.of_queue(
        queue_with(tmp_path, "[vendor_evidence]\ndata_patterns = ['(']\n")
    )
    assert patterns == VendorDataPatterns.generic()
    assert "is not a regex" in capsys.readouterr().err


def test_closing_reads_the_patterns_of_the_queue_the_brief_is_in(tmp_path):
    root = queue_with(tmp_path, ACME)
    [problem] = closing_problems(
        brief("- [x] every ds_qualys_detection maps"), root / "ready" / "hop.md"
    )
    assert problem.startswith("hop: its criteria depend on vendor data")


def test_the_template_comment_and_prose_are_not_criteria():
    text = brief("<!-- vendors and ds_<vendor>_x need Real tenant: -->", "plain vendors prose")
    assert not depends_on_vendor_data(text)


# --- real-tenant counts ------------------------------------------------------------------

VENDOR_CRITERION = "- [x] vendor records each map to a device"


def test_a_vendor_brief_with_no_real_tenant_criterion_is_refused():
    [problem] = real_tenant_problems(brief(VENDOR_CRITERION))
    assert "none is a `Real tenant:` line" in problem


def test_a_brief_not_on_vendor_data_owes_no_real_tenant_criterion():
    assert real_tenant_problems(brief("- [x] tests green")) == []


def test_every_vendor_linked_is_allowed():
    text = brief(VENDOR_CRITERION, REAL + "qualys 812004/828137, tenable 4410/4410")
    assert real_tenant_problems(text) == []


def test_a_vendor_with_zero_linked_of_a_positive_total_is_refused():
    text = brief(VENDOR_CRITERION, REAL + "qualys 0/828137, tenable 4410/4410")
    assert real_tenant_problems(text) == ["qualys linked 0 of 828137 on the real tenant"]


def test_a_vendor_with_no_records_at_all_proves_nothing():
    assert real_tenant_problems(brief(VENDOR_CRITERION, REAL + "qualys 0/0")) == [
        "qualys has no records on the real tenant, so its count proves nothing"
    ]


def test_linked_above_total_is_refused():
    [problem] = real_tenant_problems(brief(VENDOR_CRITERION, REAL + "qualys 9/4"))
    assert "exceeds its total" in problem


def test_thousands_separators_are_read():
    assert real_tenant_problems(brief(VENDOR_CRITERION, REAL + "qualys 812,004/828,137")) == []


def test_a_ticked_criterion_with_no_count_pair_is_refused():
    [problem] = real_tenant_problems(brief(VENDOR_CRITERION, REAL + "all linked, checked by hand"))
    assert "no `<vendor> <linked>/<total>` count" in problem


def test_an_unticked_real_tenant_criterion_is_refused():
    text = brief(VENDOR_CRITERION, REAL.replace("[x]", "[ ]") + "qualys 5/5")
    assert real_tenant_problems(text) == ["the `Real tenant:` criterion is unticked"]


def test_a_settle_note_on_a_countless_criterion_does_not_supply_counts():
    text = brief(VENDOR_CRITERION, "- [x] Real tenant: per-vendor linked/total (PR 12 merged)")
    assert real_tenant_problems(text)


def test_has_real_tenant_criterion_sees_the_line_whatever_its_state():
    assert has_real_tenant_criterion(brief("- [ ] Real tenant: qualys 1/1"))
    assert not has_real_tenant_criterion(brief(VENDOR_CRITERION))


@pytest.mark.parametrize("named", ["via a CircleCI job", "in the CI job", "on CI"])
def test_a_real_tenant_criterion_naming_ci_is_found(named):
    assert real_tenant_via_ci(brief(f"- [ ] Real tenant: qualys 1/1 {named}"))


def test_a_snowflake_real_tenant_criterion_is_not_via_ci():
    assert not real_tenant_via_ci(brief(REAL + "qualys 1/1"))
    assert RealTenantCriterion.parse("- [ ] tests green") is None


def test_vendor_count_has_no_problem_when_linked():
    assert VendorCount("qualys", 3, 3).problem is None


# --- which tests a criterion calls an error test --------------------------------------------


def test_error_test_names_take_backticked_and_following_identifiers_once_each():
    text = brief(
        "- [ ] error test `vuln_detection_every_record_has_a_device` fails the build",
        "- [ ] an error test no_orphans_left proves it; `no_orphans_left` again",
    )
    assert error_test_names(text) == ["vuln_detection_every_record_has_a_device", "no_orphans_left"]


def test_plain_words_and_lines_without_error_test_name_nothing():
    text = brief(
        "- [ ] error test: `Moderate` maps to medium", "- [ ] dbt test `some_other_test` runs"
    )
    assert error_test_names(text) == []


# --- severity in the repo --------------------------------------------------------------------


def test_warn_severity_is_found_in_singular_config_yml_entries_and_not_in_error_tests(dbt):
    names = [
        "singular_warn",
        "singular_error",
        "singular_plain",
        "yml_warn_entry",
        "yml_error_entry",
        "yml_plain_entry",
        "yml_named_warn",
        "yml_after_warn",
        "ignored_warn",
        "missing_entirely",
    ]
    assert warn_severity_tests(dbt, names) == [
        "singular_warn",
        "yml_warn_entry",
        "yml_named_warn",
        "yml_after_warn",
    ]


def test_severity_distinguishes_error_from_not_found(dbt):
    repo = DbtRepo(dbt)
    assert repo.severity("singular_plain") is Severity.ERROR
    assert repo.severity("missing_entirely") is None


def test_a_project_wide_warn_covers_tests_beneath_it_unless_the_test_sets_error(projected):
    assert warn_severity_tests(
        projected, ["inherits_warn", "overrides_error", "inherits_error"]
    ) == ["inherits_warn"]


def test_a_project_default_that_covers_no_path_leaves_a_test_an_error(tmp_path):
    repo = tmp_path / "p"
    write(repo, "dbt_project.yml", "data_tests:\n  +severity: warn\n  # a note\n\nmodels: {}\n")
    write(repo, "tests/t_all.sql", "select 1")
    assert warn_severity_tests(repo, ["t_all"]) == ["t_all"]
    write(repo, "dbt_project.yml", "data_tests:\n  p:\n    nowhere:\n      +severity: warn\n")
    assert warn_severity_tests(repo, ["t_all"]) == []


def test_a_test_outside_any_dbt_project_has_no_default(tmp_path):
    write(tmp_path / "r", "t.sql", "select 1")
    assert DbtRepo(tmp_path / "r").severity("t") is Severity.ERROR


def test_a_project_default_applies_to_a_yml_entry_without_its_own_severity(tmp_path):
    repo = tmp_path / "p"
    write(repo, "dbt_project.yml", "name: p\ndata_tests:\n  p:\n    +severity: warn\n")
    write(repo, "models/s.yml", "x:\n  - plain_entry:\n      arguments: {}\n")
    assert warn_severity_tests(repo, ["plain_entry"]) == ["plain_entry"]


# --- the repo a brief's tests live in ----------------------------------------------------------


def test_an_unreadable_worktrees_value_names_no_repo():
    assert brief_repos(brief("- [ ] x", front="worktrees: [not json\n")) == []
    assert brief_repos(brief("- [ ] x", front='worktrees: {"path": "/x"}\n')) == []


def test_brief_repos_prefer_existing_worktrees_over_requires_repo(tmp_path, monkeypatch):
    here, gone = tmp_path / "here", tmp_path / "gone"
    here.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home" / "code" / "modules").mkdir(parents=True)
    front = worktrees(here, gone) + "requires-repo: acme/modules\n"
    assert brief_repos(brief("- [ ] x", front=front)) == [here]


def test_brief_repos_fall_back_to_requires_repo_under_code(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "code" / "modules").mkdir(parents=True)
    assert brief_repos(brief("- [ ] x", front="requires-repo: acme/modules\n")) == [
        tmp_path / "code" / "modules"
    ]
    assert brief_repos(brief("- [ ] x", front="requires-repo: absent\n")) == []
    assert brief_repos(brief("- [ ] x")) == []


# --- closing_problems ---------------------------------------------------------------------------


def error_test_brief(dbt: pathlib.Path, name: str, *more: str) -> str:
    return brief(f"- [x] error test `{name}` fails on a bad row", *more, front=worktrees(dbt))


def test_an_error_test_that_only_warns_is_refused(dbt):
    [problem] = closing_problems(error_test_brief(dbt, "singular_warn"))
    assert "`singular_warn` is severity warn" in problem


def test_an_error_test_at_error_severity_is_allowed(dbt):
    assert closing_problems(error_test_brief(dbt, "singular_error")) == []


def test_an_error_test_not_found_in_the_repo_cannot_be_determined(dbt):
    [problem] = closing_problems(error_test_brief(dbt, "no_such_test"))
    assert problem.startswith("COULD NOT DETERMINE") and "requires-repo" in problem


def test_an_error_test_with_no_repo_cannot_be_determined():
    text = brief("- [x] error test `some_test_name` fails")
    [problem] = closing_problems(text)
    assert problem.startswith("COULD NOT DETERMINE") and "names no existing repo" in problem


def test_rewriting_the_criterion_without_error_test_is_allowed(dbt):
    text = brief("- [x] `singular_warn` runs as a warning on beta", front=worktrees(dbt))
    assert closing_problems(text) == []


def test_closing_problems_name_the_brief_when_given_its_path(dbt):
    text = error_test_brief(dbt, "singular_warn")
    [problem] = closing_problems(text, pathlib.Path("ready/e2e-hop.md"))
    assert problem.startswith("e2e-hop: ")


def test_a_test_in_two_worktrees_warns_if_either_warns(dbt, tmp_path):
    other = tmp_path / "other"
    write(other, "t/singular_warn.sql", "{{ config(severity='error') }}")
    text = brief("- [x] error test `singular_warn` fails", front=worktrees(other, dbt))
    assert len(closing_problems(text)) == 1


def test_real_tenant_and_error_test_problems_are_reported_together(dbt):
    text = error_test_brief(dbt, "singular_warn", "- [x] vendor records each map to a device")
    assert len(closing_problems(text)) == 2


def test_the_module_exports_the_hook_api():
    assert {"depends_on_vendor_data", "real_tenant_problems", "error_test_names"} <= set(dir(ve))
