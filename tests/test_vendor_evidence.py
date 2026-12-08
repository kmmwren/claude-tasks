"""vendor_evidence: real-tenant counts for vendor-data criteria, and an "error test" that can fail."""

import pathlib

import pytest
import vendor_evidence as ve
from vendor_evidence import (
    RealTenantCriterion,
    VendorCount,
    VendorDataPatterns,
    VendorEvidenceConfig,
    closing_problems,
    depends_on_vendor_data,
    error_test_names,
    has_real_tenant_criterion,
    real_tenant_problems,
    real_tenant_via_ci,
)

REAL = "- [x] Real tenant: per-vendor linked/total from a query on real data: "


def brief(*criteria: str, front: str = "") -> str:
    body = "\n".join(criteria)
    return f"---\nid: b\nstatus: ready\n{front}---\n\n## Goal\n\nx\n\n## Success criteria\n\n{body}\n\n## Context\n\nx\n"


def write(root: pathlib.Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def queue_with(tmp_path: pathlib.Path, config: str) -> pathlib.Path:
    (tmp_path / "tasks.toml").write_text(config)
    (tmp_path / "ready").mkdir()
    return tmp_path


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
        "- [ ] every acme_feed_device maps",
    ],
)
def test_a_brief_not_resting_on_vendor_data_is_not_detected(criterion):
    assert not depends_on_vendor_data(brief(criterion))


ACME = r"""[vendor_evidence]
data_patterns = ['\bacme_[a-z0-9]+_']
computed_patterns = ['\bacme_derived_\w*']
"""


def test_a_queue_names_its_own_vendor_datasets(tmp_path):
    patterns = VendorEvidenceConfig.of_queue(queue_with(tmp_path, ACME)).patterns
    assert depends_on_vendor_data(brief("- [ ] every acme_feed_detection maps"), patterns)


def test_a_dataset_the_queue_computes_is_not_vendor_data(tmp_path):
    patterns = VendorEvidenceConfig.of_queue(queue_with(tmp_path, ACME)).patterns
    assert not depends_on_vendor_data(brief("- [ ] acme_derived_device resolves"), patterns)


def test_a_computed_dataset_beside_a_vendor_one_still_counts(tmp_path):
    patterns = VendorEvidenceConfig.of_queue(queue_with(tmp_path, ACME)).patterns
    assert depends_on_vendor_data(
        brief("- [ ] acme_derived_device joins acme_feed_asset"), patterns
    )


def test_a_queue_without_the_section_uses_the_generic_phrases(tmp_path):
    patterns = VendorEvidenceConfig.of_queue(queue_with(tmp_path, 'name = "q"\n')).patterns
    assert patterns == VendorDataPatterns.generic()


def test_a_bad_pattern_warns_and_is_skipped(tmp_path, capsys):
    patterns = VendorEvidenceConfig.of_queue(
        queue_with(tmp_path, "[vendor_evidence]\ndata_patterns = ['(']\n")
    ).patterns
    assert patterns == VendorDataPatterns.generic()
    assert "is not a regex" in capsys.readouterr().err


@pytest.mark.parametrize(
    "config, warning",
    [
        ('vendor_evidence = "acme"\n', "is not a table"),
        ("[vendor_evidence]\ndata_patterns = 'acme'\n", "data_patterns must be a list of strings"),
        ("[vendor_evidence]\ndata_patterns = [1, 2]\n", "data_patterns must be a list of strings"),
        (
            "[vendor_evidence]\ncomputed_patterns = ['a', 3]\n",
            "computed_patterns must be a list of strings",
        ),
        ("[vendor_evidence]\nrepo_roots = 'x'\n", "repo_roots must be a list of strings"),
        ("[vendor_evidence]\nrepo_roots = [['x']]\n", "repo_roots must be a list of strings"),
    ],
)
def test_a_malformed_section_warns_and_falls_back_to_the_generic_phrases(
    tmp_path, capsys, config, warning
):
    root = queue_with(tmp_path, config)
    assert VendorEvidenceConfig.of_queue(root) == VendorEvidenceConfig.generic()
    text = brief("- [x] error test `some_test_name` fails", "- [x] vendor records map")
    assert closing_problems(text, root) == [ve.MISSING_REAL_TENANT]
    assert warning in capsys.readouterr().err


def test_closing_reads_the_patterns_of_the_queue_it_is_given(tmp_path):
    root = queue_with(tmp_path, ACME)
    [problem] = closing_problems(
        brief("- [x] every acme_feed_detection maps"), root, root / "ready" / "hop.md"
    )
    assert problem.startswith("hop: its criteria depend on vendor data")


def test_the_template_comment_and_prose_are_not_criteria():
    text = brief("<!-- vendors and acme_feed_x need Real tenant: -->", "plain vendors prose")
    assert not depends_on_vendor_data(text)


# --- real-tenant counts ------------------------------------------------------------------

VENDOR_CRITERION = "- [x] vendor records each map to a device"


def problems_of(line: str) -> list[str]:
    return real_tenant_problems(brief(VENDOR_CRITERION, line))


def test_a_vendor_brief_with_no_real_tenant_criterion_is_refused():
    [problem] = real_tenant_problems(brief(VENDOR_CRITERION))
    assert "none is a `Real tenant:` line" in problem


def test_a_brief_not_on_vendor_data_owes_no_real_tenant_criterion():
    assert real_tenant_problems(brief("- [x] tests green")) == []


def test_every_vendor_linked_is_allowed():
    assert problems_of(REAL + "acme 812004/828137, globex 4410/4410") == []


def test_semicolons_and_a_trailing_settle_note_are_allowed():
    assert problems_of(REAL + "acme 812/828; globex 44/44 (PR 12 merged, checked)") == []


def test_a_vendor_with_zero_linked_of_a_positive_total_is_refused():
    assert problems_of(REAL + "acme 0/828137, globex 4410/4410") == [
        "acme linked 0 of 828137 on the real tenant"
    ]


def test_a_vendor_with_no_records_at_all_proves_nothing():
    assert problems_of(REAL + "acme 0/0") == [
        "acme has no records on the real tenant, so its count proves nothing"
    ]


def test_linked_above_total_is_refused():
    [problem] = problems_of(REAL + "acme 9/4")
    assert "exceeds its total" in problem


def test_thousands_separators_are_read():
    assert problems_of(REAL + "acme 812,004/828,137") == []


def test_the_brief_wording_with_sentences_after_the_list_parses():
    line = (
        "- [ ] Real tenant: per-vendor linked/total on the real tenant landed: acme 0/0, globex 0/0. "
        "Counts are filled from the query before the brief closes; any vendor at 0 blocks done."
    )
    assert len(problems_of(line)) == 3 and "acme has no records" in problems_of(line)[1]
    filled = line.replace("acme 0/0, globex 0/0", "acme 4/5, globex 7/7").replace("[ ]", "[x]")
    assert problems_of(filled) == []


@pytest.mark.parametrize(
    "counts",
    [
        "acme 812/828, globex: 0/500",
        "globex (0/500)",
        "acme 812/828, globex (0/500)",
        "initech=0/12",
        "rapid 0 of 40",
        "sentinel 0k/3k",
        "acme 812/828 and globex 0/500",
        "globex 0/500: acme 812/828",
        "acme 812/828, all linked",
    ],
)
def test_a_count_in_any_other_shape_is_refused_not_skipped(counts):
    assert problems_of(REAL + counts)


def test_an_unreadable_item_is_named_in_the_problem():
    problems = problems_of(REAL + "acme 812/828, globex (0/500)")
    assert any("`globex (0/500)`" in p for p in problems)
    assert not any("acme" in p for p in problems)


def test_a_date_is_not_a_count():
    assert problems_of(REAL + "acme 5/5") == []
    assert problems_of("- [x] Real tenant: measured 2026/12/08 from a query: acme 5/5") == []
    assert problems_of("- [x] Real tenant: measured 2026/12/08") == [ve.NO_COUNT]


def test_a_ticked_criterion_with_no_count_pair_is_refused():
    assert problems_of(REAL + "all linked, checked by hand") == [ve.NO_COUNT]


def test_an_unticked_real_tenant_criterion_is_refused():
    assert problems_of(REAL.replace("[x]", "[ ]") + "acme 5/5") == [ve.UNTICKED_REAL_TENANT]


def test_a_settle_note_on_a_countless_criterion_does_not_supply_counts():
    assert problems_of("- [x] Real tenant: per-vendor linked/total (PR 12 merged)") == [ve.NO_COUNT]


def test_has_real_tenant_criterion_sees_the_line_whatever_its_state():
    assert has_real_tenant_criterion(brief("- [ ] Real tenant: acme 1/1"))
    assert not has_real_tenant_criterion(brief(VENDOR_CRITERION))


@pytest.mark.parametrize(
    "named", ["via a CircleCI job", "in the CI job", "on CI", "from a CI run", "in CI"]
)
def test_a_real_tenant_criterion_naming_ci_is_found(named):
    assert real_tenant_via_ci(brief(f"- [ ] Real tenant: {named}: acme 1/1"))


@pytest.mark.parametrize(
    "line",
    [
        "- [x] Real tenant: acme 1/1 CI records linked",
        "- [x] Real tenant: linked in CI records: acme 1/1",
        "- [x] Real tenant: the CI table, acme 1/1",
        "- [x] Real tenant: a query on real data: acme 1/1",
    ],
)
def test_a_configuration_item_is_not_a_ci_job(line):
    assert not real_tenant_via_ci(brief(line))


def test_a_real_tenant_criterion_via_ci_is_a_closing_problem():
    problems = problems_of("- [x] Real tenant: counted in the CI job: acme 5/5")
    assert problems == [ve.VIA_CI]


def test_a_real_tenant_criterion_from_a_query_is_not_via_ci():
    assert not real_tenant_via_ci(brief(REAL + "acme 1/1"))
    assert RealTenantCriterion.parse("- [ ] tests green") is None


def test_vendor_count_has_no_problem_when_linked():
    assert VendorCount("acme", 3, 3).problem is None


# --- which tests a criterion calls an error test --------------------------------------------


def test_error_test_names_take_the_name_right_after_the_words_once_each():
    text = brief(
        "- [ ] error test `vuln_detection_every_record_has_a_device` fails the build",
        "- [ ] an error test no_orphans_left proves it; `no_orphans_left` again",
    )
    assert error_test_names(text) == ["vuln_detection_every_record_has_a_device", "no_orphans_left"]


def test_a_name_later_on_the_line_is_not_the_error_test():
    text = brief("- [ ] error test `a_real_test` fails when `some_model_name` is empty")
    assert error_test_names(text) == ["a_real_test"]


def test_a_test_a_criterion_says_is_severity_error_is_an_error_test():
    text = brief(
        "- [ ] The dbt test `vuln_detection_every_record_has_a_device` is severity error, not warn",
        "- [ ] dbt test `other_check` runs; severity error is set elsewhere",
    )
    assert error_test_names(text) == ["vuln_detection_every_record_has_a_device"]


def test_plain_words_and_lines_without_error_test_name_nothing():
    text = brief(
        "- [ ] error test: `Moderate` maps to medium", "- [ ] dbt test `some_other_test` runs"
    )
    assert error_test_names(text) == []


def test_a_backticked_test_name_without_an_underscore_is_an_error_test():
    text = brief(
        "- [ ] error test `orphans` fails the build",
        "- [ ] dbt test `strays` is severity error",
        "- [ ] an error test fails the build",
    )
    assert error_test_names(text) == ["orphans", "strays"]


# --- closing_problems ---------------------------------------------------------------------------


@pytest.fixture()
def dbt_queue(tmp_path):
    """A queue whose repo_roots hold a dbt repo `dbtrepo` with a warning and an error singular test."""
    root = queue_with(tmp_path, '[vendor_evidence]\nrepo_roots = ["repos"]\n')
    repo = root / "repos" / "dbtrepo"
    write(repo, "dbt_project.yml", "name: p\ntest-paths: ['dbt-tests']\n")
    write(repo, "dbt-tests/singular_warn.sql", "{{ config(severity='warn') }}\nselect 1")
    write(repo, "dbt-tests/singular_error.sql", '{{ config(severity="error") }}\nselect 1')
    write(repo, "models/model_warn.sql", "{{ config(severity='warn') }}\nselect 1")
    return root


def error_test_brief(name: str, *more: str, repo: str = "acme/dbtrepo") -> str:
    return brief(
        f"- [x] error test `{name}` fails on a bad row", *more, front=f"requires-repo: {repo}\n"
    )


def test_an_error_test_that_only_warns_is_refused(dbt_queue):
    [problem] = closing_problems(error_test_brief("singular_warn"), dbt_queue)
    assert "`singular_warn` is severity warn" in problem


def test_an_error_test_at_error_severity_is_allowed(dbt_queue):
    assert closing_problems(error_test_brief("singular_error"), dbt_queue) == []


def test_an_error_test_not_found_in_the_dbt_repo_cannot_be_determined(dbt_queue):
    [problem] = closing_problems(error_test_brief("no_such_test"), dbt_queue)
    assert problem.startswith("COULD NOT DETERMINE") and "requires-repo" in problem


def test_a_sql_file_under_models_is_not_the_error_test(dbt_queue):
    [problem] = closing_problems(error_test_brief("model_warn"), dbt_queue)
    assert problem.startswith("COULD NOT DETERMINE")


def test_a_pytest_style_error_test_in_a_repo_without_dbt_closes(tmp_path):
    root = queue_with(tmp_path, '[vendor_evidence]\nrepo_roots = ["repos"]\n')
    write(root / "repos" / "pyrepo", "tests/test_parse.py", "def test_parse_bad_input(): ...\n")
    text = error_test_brief("test_parse_bad_input", repo="acme/pyrepo")
    assert closing_problems(text, root) == []


def test_an_error_test_in_a_brief_with_no_repo_is_not_checked(tmp_path):
    text = brief("- [x] error test `test_parse_bad_input` fails")
    assert closing_problems(text, queue_with(tmp_path, "")) == []
    assert closing_problems(text) == []


def test_an_error_test_in_a_repo_not_under_any_root_is_refused(tmp_path):
    root = queue_with(tmp_path, '[vendor_evidence]\nrepo_roots = ["repos"]\n')
    [problem] = closing_problems(error_test_brief("singular_warn"), root)
    assert (
        "COULD NOT DETERMINE" in problem and "not under any [vendor_evidence] repo_roots" in problem
    )


def test_a_repo_roots_entry_is_expanded_and_the_first_holder_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    write(tmp_path / "home" / "src" / "dbtrepo", "dbt_project.yml", "name: p\n")
    write(
        tmp_path / "home" / "src" / "dbtrepo",
        "tests/singular_warn.sql",
        "{{ config(severity='warn') }}",
    )
    (tmp_path / "q").mkdir()
    root = queue_with(tmp_path / "q", '[vendor_evidence]\nrepo_roots = ["nowhere", "~/src"]\n')
    [problem] = closing_problems(error_test_brief("singular_warn"), root)
    assert "severity warn" in problem


def test_rewriting_the_criterion_without_error_test_is_allowed(dbt_queue):
    text = brief(
        "- [x] `singular_warn` runs as a warning on beta", front="requires-repo: dbtrepo\n"
    )
    assert closing_problems(text, dbt_queue) == []


def test_closing_problems_name_the_brief_when_given_its_path(dbt_queue):
    text = error_test_brief("singular_warn")
    [problem] = closing_problems(text, dbt_queue, pathlib.Path("ready/e2e-hop.md"))
    assert problem.startswith("e2e-hop: ")


def test_real_tenant_and_error_test_problems_are_reported_together(dbt_queue):
    text = error_test_brief("singular_warn", "- [x] vendor records each map to a device")
    assert len(closing_problems(text, dbt_queue)) == 2


# --- the queue's config, parsed once --------------------------------------------------------


def test_the_config_holds_the_patterns_and_the_repo_roots_of_the_queue(tmp_path):
    config = VendorEvidenceConfig.of_queue(queue_with(tmp_path, ACME + 'repo_roots = ["repos"]\n'))
    assert config.repo_roots == (tmp_path / "repos",)
    assert depends_on_vendor_data(brief("- [ ] every acme_feed_detection maps"), config.patterns)


def test_the_config_is_frozen_and_generic_without_a_queue():
    config = VendorEvidenceConfig.of_queue(None)
    assert config == VendorEvidenceConfig.generic() and config.repo_roots == ()
    with pytest.raises(AttributeError):
        config.repo_roots = ()  # type: ignore[misc]


def test_closing_problems_reads_the_queue_config_once(tmp_path, monkeypatch):
    root = queue_with(tmp_path, ACME)
    reads = []
    original = ve.load_config_or_defaults
    monkeypatch.setattr(ve, "load_config_or_defaults", lambda *a: reads.append(a) or original(*a))
    closing_problems(brief("- [x] error test `a_test_name` fails"), root)
    assert len(reads) == 1


# --- an error test in a brief that names no repo --------------------------------------------


def queue_in(checkout: pathlib.Path) -> pathlib.Path:
    """An empty-config queue in a `queue` folder of the checkout."""
    (checkout / "queue").mkdir()
    return queue_with(checkout / "queue", "")


@pytest.fixture()
def checkout(tmp_path):
    """A git checkout holding a dbt project with a warning test, and a queue inside it."""
    (tmp_path / ".git").mkdir()
    write(tmp_path, "dbt_project.yml", "name: p\n")
    write(tmp_path, "tests/singular_warn.sql", "{{ config(severity='warn') }}\nselect 1")
    return queue_in(tmp_path)


def test_a_brief_with_no_repo_is_checked_against_the_checkout_holding_its_queue(checkout):
    [problem] = closing_problems(brief("- [x] error test `singular_warn` fails"), checkout)
    assert "`singular_warn` is severity warn" in problem


def test_an_unchecked_error_test_is_named_in_a_warning(tmp_path, capsys):
    (tmp_path / ".git").mkdir()
    root = queue_in(tmp_path)
    assert closing_problems(brief("- [x] error test `singular_warn` fails"), root) == []
    err = capsys.readouterr().err
    assert "singular_warn" in err and "not checked" in err and "no dbt project" in err


def test_a_brief_with_no_repo_and_no_checkout_warns_it_is_not_checked(tmp_path, capsys):
    text = brief("- [x] error test `singular_warn` fails")
    assert closing_problems(text, queue_with(tmp_path, "")) == []
    assert "singular_warn" in capsys.readouterr().err


def test_a_repo_not_under_any_root_names_the_refused_test(tmp_path):
    root = queue_with(tmp_path, '[vendor_evidence]\nrepo_roots = ["repos"]\n')
    [problem] = closing_problems(error_test_brief("singular_warn"), root)
    assert "`singular_warn`" in problem


@pytest.mark.parametrize("slug", ["acme/.", "acme/..", ".."])
def test_a_repo_slug_ending_in_a_dot_segment_names_no_checkout(tmp_path, slug):
    root = queue_with(tmp_path, '[vendor_evidence]\nrepo_roots = ["repos"]\n')
    write(root, "dbt_project.yml", "name: p\n")
    write(root, "tests/singular_warn.sql", "{{ config(severity='warn') }}")
    (root / "repos").mkdir()
    [problem] = closing_problems(error_test_brief("singular_warn", repo=slug), root)
    assert "COULD NOT DETERMINE" in problem and "not under any" in problem


@pytest.mark.parametrize(
    "line",
    [
        "- [x] Real tenant: not a CI job, a query on real data: acme 1/1",
        "- [x] Real tenant: never in CI, a query on real data: acme 1/1",
        "- [x] Real tenant: this is not a CircleCI count: acme 1/1",
    ],
)
def test_a_negated_ci_mention_is_not_via_ci(line):
    assert not real_tenant_via_ci(brief(line))
