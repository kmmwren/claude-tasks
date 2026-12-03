"""A nested queue's land never leaves one brief id in two state dirs on the default branch."""

import host_land

from tests.test_git_sync import _clone_other, _push_from_other, git
from tests.test_host_land_default import (
    BRIEF,
    WIP,
    _host_with_queue,
    _remote_files,
)

PARKED = "project/.tasks/parked/x.md"


def _origin_files_x_in(tmp_path, rel):
    other = _clone_other(tmp_path)
    (other / rel).parent.mkdir(parents=True, exist_ok=True)
    _push_from_other(other, rel, "filed there first")


def test_a_land_refuses_a_brief_whose_id_origin_files_in_another_folder_and_names_both(
    tmp_path, capsys
):
    _, queue = _host_with_queue(tmp_path)
    _origin_files_x_in(tmp_path, PARKED)

    assert host_land.land_host_queue(queue)

    assert BRIEF not in _remote_files(tmp_path)
    out = capsys.readouterr().out
    assert f"parked on origin/{WIP}" in out
    assert BRIEF in out and PARKED in out


def test_a_move_to_another_folder_is_not_a_rival_of_the_copy_it_replaces(tmp_path):
    repo, queue = _host_with_queue(tmp_path)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "seed queue")
    git(repo, "push", "-q", "origin", "main")
    (queue / "parked").mkdir()
    (queue / "ready" / "x.md").rename(queue / "parked" / "x.md")

    assert host_land.land_host_queue(queue)

    assert PARKED in _remote_files(tmp_path) and BRIEF not in _remote_files(tmp_path)


def test_the_same_file_name_in_another_queue_of_the_host_is_not_a_rival(tmp_path):
    _, queue = _host_with_queue(tmp_path)
    _origin_files_x_in(tmp_path, "elsewhere/.tasks/parked/x.md")

    assert host_land.land_host_queue(queue)

    assert BRIEF in _remote_files(tmp_path) and _remote_files(tmp_path, WIP) == set()
