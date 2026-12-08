"""dbt_severity: which dbt tests can fail the build, read from a checkout's files."""

import pathlib

import pytest
from dbt_severity import DbtProject, DbtRepo, Severity, warn_severity_tests

PROJECT = "name: proj\ntest-paths: ['dbt-tests']\n"


def write(root: pathlib.Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture()
def dbt(tmp_path):
    """A dbt repo holding a test in each shape: singular config and yml entries."""
    repo = tmp_path / "dbtrepo"
    write(repo, "dbt_project.yml", PROJECT)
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
        "name: 'proj'  # the project\nversion: 1\ntest-paths: ['dbt-tests', 'other']\n"
        "data_tests:\n  proj:\n    +limit: 10\n"
        "    dbt-tests:\n      +severity: warn\n    other:\n      +severity: error\nmodels:\n  x:\n    +severity: warn\n"
    )
    write(repo, "dbt_project.yml", project)
    write(repo, "dbt-tests/inherits_warn.sql", "select 1")
    write(repo, "dbt-tests/overrides_error.sql", "{{ config(severity='error') }}\nselect 1")
    write(repo, "other/inherits_error.sql", "select 1")
    return repo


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


def test_a_sql_file_outside_the_test_paths_is_not_a_singular_test(dbt):
    write(dbt, "models/in_models_warn.sql", "{{ config(severity='warn') }}\nselect 1")
    assert DbtRepo(dbt).severity("in_models_warn") is None


@pytest.mark.parametrize(
    "project, expected",
    [
        ("name: p\n", ("tests",)),
        ("name: p\ntest-paths: ['a', \"b/c\"]\n", ("a", "b/c")),
        ("name: p\ntest-paths:\n  - a  # note\n  - b\nmodels: {}\n", ("a", "b")),
        ("name: p\ntest-paths:\n- a\nmodels: {}\n", ("a",)),
        ("name: p\ntest-paths: []\n", ("tests",)),
    ],
)
def test_the_test_paths_come_from_the_project_and_default_to_tests(tmp_path, project, expected):
    write(tmp_path, "dbt_project.yml", project)
    assert DbtProject.read(tmp_path / "dbt_project.yml").test_paths == expected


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


def test_a_checkout_without_a_dbt_project_is_not_dbt_and_has_no_singular_tests(tmp_path):
    write(tmp_path / "r", "t.sql", "select 1")
    repo = DbtRepo(tmp_path / "r")
    assert not repo.is_dbt and repo.severity("t") is None


def test_a_project_default_applies_to_a_yml_entry_without_its_own_severity(tmp_path):
    repo = tmp_path / "p"
    write(repo, "dbt_project.yml", "name: p\ndata_tests:\n  p:\n    +severity: warn\n")
    write(repo, "models/s.yml", "x:\n  - plain_entry:\n      arguments: {}\n")
    assert warn_severity_tests(repo, ["plain_entry"]) == ["plain_entry"]
