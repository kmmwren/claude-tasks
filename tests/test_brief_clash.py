import pathlib
import subprocess

from _brief_clash import BriefClash, settle_clashes


def _repo(tmp_path: pathlib.Path) -> pathlib.Path:
    subprocess.run(["git", "init", "-q", "-b", "main", str(tmp_path)], check=True)
    for key, value in (("commit.gpgsign", "false"), ("user.email", "t@t.t"), ("user.name", "t")):
        subprocess.run(["git", "-C", str(tmp_path), "config", key, value], check=True)
    (tmp_path / "done").mkdir()
    (tmp_path / "done" / "x.md").write_text("closed\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-qm", "seed"], check=True)
    return tmp_path


def test_between_keeps_the_later_lifecycle_state_whichever_comes_first():
    ready, done = pathlib.PurePath("ready/x.md"), pathlib.PurePath("done/x.md")

    assert BriefClash.between(ready, done) == BriefClash(kept=done, dropped=ready)
    assert BriefClash.between(done, ready) == BriefClash(kept=done, dropped=ready)


def test_settling_reports_failure_when_git_has_nothing_to_commit(tmp_path, capsys):
    repo = _repo(tmp_path)
    clash = BriefClash(kept=pathlib.PurePath("done/x.md"), dropped=pathlib.PurePath("inbox/x.md"))

    assert settle_clashes(repo, [clash]) is False
    assert "settled" not in capsys.readouterr().out


def test_settling_nothing_commits_nothing(tmp_path):
    repo = _repo(tmp_path)

    assert settle_clashes(repo, []) is True
    log = subprocess.run(
        ["git", "-C", str(repo), "log", "--format=%s"], capture_output=True, text=True
    )
    assert log.stdout.splitlines() == ["seed"]
