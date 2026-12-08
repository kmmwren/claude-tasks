"""dbt_severity: which dbt tests can fail the build, read from a checkout's files."""

import json
import pathlib

import pytest
from dbt_severity import DbtProject, DbtRepo, Severity

PROJECT = "name: proj\ntest-paths: ['dbt-tests']\n"


def warn_severity_tests(repo: pathlib.Path, names: list[str]) -> list[str]:
    dbt = DbtRepo(repo)
    return [n for n in names if dbt.severity(n) is Severity.WARN]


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
    assert DbtProject.parse(tmp_path / "dbt_project.yml", project).test_paths == expected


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
    write(repo, "models/s.yml", "data_tests:\n  - plain_entry:\n      arguments: {}\n")
    assert warn_severity_tests(repo, ["plain_entry"]) == ["plain_entry"]


def test_a_project_default_written_without_a_plus_is_still_a_default(tmp_path):
    repo = tmp_path / "p"
    write(repo, "dbt_project.yml", "name: p\ndata_tests:\n  p:\n    severity: warn\n")
    write(repo, "tests/t_plain.sql", "select 1")
    assert warn_severity_tests(repo, ["t_plain"]) == ["t_plain"]


def test_an_unreadable_file_is_skipped_with_a_warning_naming_it(dbt, capsys):
    (dbt / "dbt-tests" / "broken_link.sql").symlink_to(dbt / "nowhere.sql")
    (dbt / "models" / "broken.yml").symlink_to(dbt / "nowhere.yml")
    repo = DbtRepo(dbt)
    assert repo.severity("broken_link") is None
    assert repo.severity("singular_warn") is Severity.WARN
    err = capsys.readouterr().err
    assert "broken_link.sql" in err and "broken.yml" in err


def test_an_unreadable_dbt_project_is_skipped_with_a_warning(tmp_path, capsys):
    repo = tmp_path / "p"
    repo.mkdir()
    (repo / "dbt_project.yml").symlink_to(repo / "nowhere.yml")
    assert not DbtRepo(repo).is_dbt
    assert "dbt_project.yml" in capsys.readouterr().err


def test_each_file_is_read_once_however_many_tests_are_asked_for(dbt, monkeypatch):
    reads: list[pathlib.Path] = []
    original = pathlib.Path.read_text

    def counting(self, *args, **kwargs):
        reads.append(self)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "read_text", counting)
    repo = DbtRepo(dbt)
    for name in ("singular_warn", "yml_warn_entry", "singular_warn", "yml_warn_entry"):
        repo.severity(name)
    assert len(reads) == len(set(reads))


def test_a_model_or_column_sharing_the_tests_name_is_not_the_test(tmp_path):
    write(tmp_path, "dbt_project.yml", PROJECT)
    yml = "models:\n  - name: missing_test\n    columns:\n      - name: missing_test\n"
    write(tmp_path, "models/schema.yml", yml)
    assert DbtRepo(tmp_path).severity("missing_test") is None


def test_a_test_listed_at_its_parents_indent_is_still_under_tests(tmp_path):
    write(tmp_path, "dbt_project.yml", PROJECT)
    yml = "data_tests:\n# singular test properties\n- name: compact_warn\n  config:\n    severity: warn\n"
    write(tmp_path, "tests/props.yml", yml)
    assert DbtRepo(tmp_path).severity("compact_warn") is Severity.WARN


@pytest.mark.parametrize(
    "entry",
    [
        "          - flow_warn:\n              config: {severity: warn}\n",
        "          - flow_warn: {config: {where: 'x', severity: 'warn'}}\n",
    ],
)
def test_severity_is_read_from_an_inline_yaml_mapping(tmp_path, entry):
    write(tmp_path, "dbt_project.yml", PROJECT)
    head = "models:\n  - name: m\n    columns:\n      - name: c\n        data_tests:\n"
    write(tmp_path, "models/schema.yml", head + entry)
    assert DbtRepo(tmp_path).severity("flow_warn") is Severity.WARN


@pytest.fixture()
def built(tmp_path):
    """A repo whose files show no severity for `hidden_warn`, while dbt's own manifest resolved it to warn."""
    write(tmp_path, "dbt_project.yml", PROJECT)
    yml = (
        "models:\n  - name: m\n    data_tests:\n      - hidden_warn\n"
        "      - file_warn:\n          config:\n            severity: warn\n"
    )
    write(tmp_path, "models/s.yml", yml)
    nodes = {
        "test.p.hidden_warn": {
            "resource_type": "test",
            "name": "hidden_warn",
            "config": {"severity": "warn"},
        },
        "test.p.file_warn": {
            "resource_type": "test",
            "name": "file_warn",
            "config": {"severity": "ERROR"},
        },
        "test.p.manifest_only": {"resource_type": "test", "name": "manifest_only"},
        "model.p.model_warn": {
            "resource_type": "model",
            "name": "model_warn",
            "config": {"severity": "warn"},
        },
    }
    write(tmp_path, "target/manifest.json", json.dumps({"nodes": nodes}))
    return tmp_path


def test_the_manifest_warns_a_test_whose_files_show_no_severity(built):
    assert DbtRepo(built).severity("hidden_warn") is Severity.WARN


def test_an_older_manifest_saying_error_never_clears_a_warning_the_files_show(built):
    assert DbtRepo(built).severity("file_warn") is Severity.WARN


def test_a_test_only_in_the_manifest_is_found_and_a_model_there_is_not(built, capsys):
    repo = DbtRepo(built)
    assert repo.severity("manifest_only") is Severity.ERROR
    assert repo.severity("model_warn") is None
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("manifest", [None, '{"metadata": {}}'])
def test_a_missing_or_empty_manifest_leaves_the_files_to_decide_silently(built, capsys, manifest):
    path = built / "target" / "manifest.json"
    path.unlink()
    if manifest is not None:
        path.write_text(manifest)
    assert DbtRepo(built).severity("hidden_warn") is Severity.ERROR
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    "manifest", ["{not json", "[]", '{"nodes": {"t": {"resource_type": "test"}}}']
)
def test_an_unreadable_manifest_warns_and_the_files_still_decide(built, capsys, manifest):
    write(built, "target/manifest.json", manifest)
    repo = DbtRepo(built)
    assert repo.severity("file_warn") is Severity.WARN
    assert repo.severity("hidden_warn") is Severity.ERROR
    assert "manifest.json" in capsys.readouterr().err


def test_a_comment_between_a_test_and_its_config_does_not_end_the_test(tmp_path):
    write(tmp_path, "dbt_project.yml", PROJECT)
    yml = (
        "models:\n  - name: m\n    data_tests:\n      - commented_warn:\n"
        "      # why this only warns\n          config:\n            severity: warn\n"
    )
    write(tmp_path, "models/s.yml", yml)
    assert DbtRepo(tmp_path).severity("commented_warn") is Severity.WARN


def test_a_warning_survives_a_later_manifest_test_of_the_same_name(tmp_path):
    write(tmp_path, "dbt_project.yml", PROJECT)
    nodes = {
        "test.pkg_a.dup": {"resource_type": "test", "name": "dup", "config": {"severity": "warn"}},
        "test.pkg_b.dup": {"resource_type": "test", "name": "dup", "config": {"severity": "error"}},
    }
    write(tmp_path, "target/manifest.json", json.dumps({"nodes": nodes}))
    assert DbtRepo(tmp_path).severity("dup") is Severity.WARN
