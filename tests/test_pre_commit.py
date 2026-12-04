"""pre_commit.main is the hook body: it refuses staged briefs that lack their basis and never blocks on its own failure."""

import pathlib
import runpy
import subprocess

import pre_commit
import pytest

from tests.test_done_guard import OPEN, TICKED, brief, seed
from tests.test_git_sync import git, make_repo


def staged_into_done(tmp_path: pathlib.Path, monkeypatch, criteria: str) -> pathlib.Path:
    """A queue repo, with the working directory inside it, holding one brief staged into done/."""
    repo = make_repo(tmp_path)
    seed(repo, "ready", "filed", criteria)
    git(repo, "mv", "ready/filed.md", "done/filed.md")
    (repo / "done" / "filed.md").write_text(brief("filed", criteria, "done"))
    git(repo, "add", "-A")
    monkeypatch.chdir(repo)
    return repo


def test_main_refuses_a_staged_brief_with_an_open_criterion_and_names_it(
    tmp_path, monkeypatch, capsys
):
    staged_into_done(tmp_path, monkeypatch, OPEN)

    assert pre_commit.main() == 1

    assert "pre-commit refused: done/filed.md: not done" in capsys.readouterr().err


def test_main_lets_a_fully_ticked_brief_through_silently(tmp_path, monkeypatch, capsys):
    staged_into_done(tmp_path, monkeypatch, TICKED)

    assert pre_commit.main() == 0

    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    "failure", [OSError("disk gone"), subprocess.CalledProcessError(128, "git rev-parse")]
)
def test_main_lets_the_commit_through_when_the_check_itself_fails(
    failure, tmp_path, monkeypatch, capsys
):
    def broken() -> pathlib.Path:
        raise failure

    monkeypatch.setattr(pre_commit, "_top", broken)

    assert pre_commit.main() == 0

    assert "done-guard could not check the staged briefs" in capsys.readouterr().err


def test_run_as_a_script_exits_with_the_hook_verdict(tmp_path, monkeypatch):
    staged_into_done(tmp_path, monkeypatch, OPEN)

    with pytest.raises(SystemExit) as exited:
        runpy.run_path(pre_commit.__file__, run_name="__main__")

    assert exited.value.code == 1
