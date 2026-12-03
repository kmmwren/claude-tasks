"""A test's git identity must never reach the developer's real git config or repositories."""

import os
import pathlib
import subprocess

import pytest

from tests.git_isolation import ambient_git_vars, isolate_git

REAL_GLOBAL_CONFIG = (
    pathlib.Path.home() / ".gitconfig"
)  # read at import, before any fixture moves HOME
PROBE = "isolation-probe@example.invalid"


def git(*args: str, cwd: pathlib.Path | None = None) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def config_value(file: pathlib.Path, key: str) -> str:
    done = subprocess.run(
        ["git", "config", "--file", str(file), key], capture_output=True, text=True
    )
    return done.stdout.strip()


def test_a_global_identity_write_lands_in_the_scratch_config_not_the_real_one(tmp_path_factory):
    scratch = pathlib.Path(os.environ.get("GIT_CONFIG_GLOBAL", REAL_GLOBAL_CONFIG))
    assert (
        tmp_path_factory.getbasetemp() in scratch.parents
    )  # checked first: never write the real file

    git("config", "--global", "user.email", PROBE)
    assert config_value(scratch, "user.email") == PROBE
    assert config_value(REAL_GLOBAL_CONFIG, "user.email") != PROBE


def test_the_system_config_is_scratch_too(tmp_path_factory):
    assert tmp_path_factory.getbasetemp() in pathlib.Path(os.environ["GIT_CONFIG_SYSTEM"]).parents


def test_a_repo_local_identity_write_ignores_an_exported_git_dir(tmp_path, monkeypatch):
    """The leak: a hook exports GIT_DIR, so `git -C <scratch> config` hits the real repo instead."""
    real, scratch = tmp_path / "real", tmp_path / "scratch"
    for repo in (real, scratch):
        git("init", "-q", str(repo))
    monkeypatch.setenv("GIT_DIR", str(real / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(real))
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", PROBE)
    assert ambient_git_vars()

    isolate_git(monkeypatch, tmp_path / "home")
    git("-C", str(scratch), "config", "user.email", PROBE)

    assert not ambient_git_vars()
    assert config_value(scratch / ".git/config", "user.email") == PROBE
    assert config_value(real / ".git/config", "user.email") == ""


@pytest.mark.parametrize(
    "name", ["GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_AUTHOR_NAME", "GIT_COMMITTER_EMAIL"]
)
def test_every_test_starts_without_ambient_git_variables(name):
    assert name not in os.environ
