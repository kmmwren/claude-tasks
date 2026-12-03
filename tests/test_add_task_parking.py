"""Filing straight into parked/ records the reason the exit audit and the commit backstop read."""

import subprocess

import add_task
import init_queue
import pytest
from deps import fm
from done_guard import DoneBackstop

TITLE = ["--title", "Rotate the leaked key", "--context", "Leaked in o/r#4."]
PARK = ["--status", "parked", "--reason", "waiting on legal", "--revisit", "2026-12-15"]


@pytest.fixture
def queue(tmp_path):
    return init_queue.init_queue(tmp_path / "q", name="demo")


def file_brief(queue, *extra):
    add_task.main([*TITLE, "--root", str(queue), "--no-sync", *extra])


def test_a_parked_filing_records_its_reason_and_revisit_date(queue):
    file_brief(queue, *PARK)
    fields = fm((queue / "parked" / "rotate-the-leaked-key.md").read_text())
    assert fields["parked_reason"] == "waiting on legal" and fields["revisit"] == "2026-12-15"


@pytest.mark.parametrize(
    ("flags", "message"),
    [
        (["--status", "parked"], "moving to parked needs --reason"),
        (["--status", "parked", "--reason", "legal"], "moving to parked needs --revisit"),
        (
            ["--reason", "legal", "--revisit", "2026-12-15"],
            "only apply when moving a brief to parked",
        ),
    ],
)
def test_a_filing_without_the_parking_basis_is_refused_and_files_nothing(
    queue, capsys, flags, message
):
    with pytest.raises(SystemExit):
        file_brief(queue, *flags)
    assert message in capsys.readouterr().err
    assert not list(queue.glob("*/rotate-the-leaked-key.md"))


def test_a_parked_filing_passes_the_commit_backstop_and_one_without_a_reason_would_not(queue):
    subprocess.run(["git", "-C", str(queue), "init", "-q"], check=True)
    file_brief(queue, *PARK)
    path = queue / "parked" / "rotate-the-leaked-key.md"
    assert DoneBackstop(queue).run() == []
    path.write_text(path.read_text().replace("parked_reason: waiting on legal\n", ""))
    assert [r.brief for r in DoneBackstop(queue).run()] == ["rotate-the-leaked-key"]
