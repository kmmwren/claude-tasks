"""The GitHub token launchd-started steps are given: where it comes from and what happens without one."""

import pathlib
import subprocess

import hygiene
import pytest
from gh_auth import with_github_token
from hygiene import Engine

from tests.maintain_helpers import queue_repo
from tests.test_hygiene import where_for

TOKEN = "ghp_" + "a" * 36
BARE_ENV = {"PATH": "/usr/bin"}


class Gh:
    """A stand-in for `gh auth token` that records whether it was asked."""

    def __init__(self, token: str = "", code: int = 0) -> None:
        self.token, self.code, self.asked = token, code, False

    def __call__(self, argv: list[str], **_: object) -> "subprocess.CompletedProcess[str]":
        self.asked = True
        assert argv == ["gh", "auth", "token"]
        return subprocess.CompletedProcess(argv, self.code, f"{self.token}\n", "")


def credentials(tmp_path: pathlib.Path, text: str) -> pathlib.Path:
    path = tmp_path / ".credentials"
    path.write_text(text)
    return path


@pytest.mark.parametrize("var", ["GH_TOKEN", "GITHUB_TOKEN"])
def test_a_token_already_in_the_environment_is_left_alone(tmp_path, var):
    gh = Gh(TOKEN)
    env = {**BARE_ENV, var: "from-env"}
    assert with_github_token(env, credentials(tmp_path, f"export GITHUB_TOKEN={TOKEN}"), gh) == env
    assert not gh.asked


@pytest.mark.parametrize(
    "line",
    [
        f"export GITHUB_TOKEN={TOKEN}",
        f'export GITHUB_TOKEN="{TOKEN}"',
        f"GITHUB_TOKEN='{TOKEN}'  # work",
    ],
)
def test_the_credentials_file_is_read_without_being_sourced(tmp_path, line):
    gh = Gh()
    path = credentials(tmp_path, f"export OTHER=x\n{line}\n")
    assert with_github_token(BARE_ENV, path, gh)["GH_TOKEN"] == TOKEN
    assert not gh.asked


def test_a_credentials_value_that_needs_the_shell_is_not_taken_as_a_token(tmp_path):
    path = credentials(tmp_path, 'export GITHUB_TOKEN="$(op read op://x/y)"\n')
    assert "GH_TOKEN" not in with_github_token(BARE_ENV, path, Gh())


def test_gh_auth_token_is_the_last_resort(tmp_path):
    env = with_github_token(BARE_ENV, tmp_path / "missing", Gh(TOKEN))
    assert env == {**BARE_ENV, "GH_TOKEN": TOKEN}


@pytest.mark.parametrize("gh", [Gh("", code=1), Gh(TOKEN, code=1)])
def test_no_token_leaves_the_environment_as_it_was_and_warns_without_a_secret(tmp_path, capsys, gh):
    assert with_github_token(BARE_ENV, tmp_path / "missing", gh) == BARE_ENV
    err = capsys.readouterr().err
    assert "no GitHub token found" in err and TOKEN not in err


def test_a_gh_that_cannot_run_is_no_token_not_a_crash(tmp_path):
    def broken(*_a: object, **_k: object) -> None:
        raise FileNotFoundError("gh")

    assert with_github_token(BARE_ENV, tmp_path / "missing", broken) == BARE_ENV


def test_every_hygiene_step_is_started_with_the_token(tmp_path, monkeypatch):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(hygiene, "with_github_token", lambda env: {**env, "GH_TOKEN": TOKEN})
    engine = Engine(where_for(tmp_path, queue_repo(tmp_path)), ())
    assert engine.child_env()["GH_TOKEN"] == TOKEN
