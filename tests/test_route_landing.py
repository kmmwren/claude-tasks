import pathlib
import subprocess

import git_sync
import init_queue
from route_deliver import copy_body, unlogged
from route_landing import Landing, web_url
from route_state import RouteRow

from tests.route_helpers import QUEUE_DIR, publish, published_queue, routed_copy, write_brief
from tests.test_git_sync import git


def clone_of(queue: pathlib.Path) -> pathlib.Path:
    return queue.parent


def test_the_web_url_has_no_credentials_and_no_git_suffix():
    assert web_url("git@github.com:org/repo.git") == "https://github.com/org/repo"
    assert web_url("https://user:token@github.com/org/repo.git") == "https://github.com/org/repo"
    assert web_url("https://github.com/org/repo") == "https://github.com/org/repo"


def test_a_directory_outside_any_repository_has_no_landing(tmp_path):
    assert Landing.of(tmp_path) is None


def test_a_repository_with_no_upstream_has_no_landing(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)

    assert Landing.of(tmp_path) is None


def test_a_copy_not_yet_pushed_has_not_landed(tmp_path):
    queue = published_queue(tmp_path)
    landing = Landing.of(queue)
    assert landing is not None
    _, row = routed_copy(queue)

    assert not landing.holds(row)

    git(clone_of(queue), "add", "-A")
    git(clone_of(queue), "commit", "-qm", "local only")
    assert not Landing.of(queue).holds(row)


def test_a_pushed_copy_has_landed_and_its_text_is_readable(tmp_path):
    queue = published_queue(tmp_path)
    copy, row = routed_copy(queue, body="hello")
    publish(clone_of(queue), "add b1")

    landing = Landing.of(queue)

    assert landing is not None and landing.upstream == "origin/main"
    assert landing.holds(row)
    assert landing.landed_path(row) == f"{QUEUE_DIR}/ready/b1.md"
    assert landing.read(landing.landed_path(row)) == copy.read_text()


def test_the_copy_is_found_in_the_folder_the_queue_moved_it_to(tmp_path):
    queue = published_queue(tmp_path)
    _, row = routed_copy(queue)
    publish(clone_of(queue), "add b1")
    git(clone_of(queue), "mv", f"{QUEUE_DIR}/ready/b1.md", f"{QUEUE_DIR}/done/b1.md")
    publish(clone_of(queue), "finish b1")

    landing = Landing.of(queue)

    assert landing is not None and landing.holds(row)
    assert landing.landed_path(row) == f"{QUEUE_DIR}/done/b1.md"


def test_a_brief_of_the_same_name_that_is_not_the_routed_copy_has_not_landed(tmp_path):
    queue = published_queue(tmp_path)
    _, row = routed_copy(queue)
    (queue / "ready" / "b1.md").unlink()
    write_brief(queue, "b1", folder="blocked", body="the project's own b1")
    publish(clone_of(queue), "their own b1")

    landing = Landing.of(queue)

    assert landing is not None and landing.landed_path(row) is None
    assert not landing.holds(row)


def test_the_routed_copy_is_found_past_an_unrelated_brief_of_the_same_name(tmp_path):
    queue = published_queue(tmp_path)
    _, row = routed_copy(queue, folder="parked")
    write_brief(queue, "b1", folder="blocked", body="the project's own b1")
    publish(clone_of(queue), "both")

    landing = Landing.of(queue)

    assert landing is not None
    assert landing.landed_path(row) == f"{QUEUE_DIR}/parked/b1.md"


def test_a_copy_of_another_route_of_the_same_name_is_not_this_copy(tmp_path):
    queue = published_queue(tmp_path)
    _, row = routed_copy(queue)
    elsewhere = RouteRow(row.id, "parked/b1.md", row.project, row.to, row.date)
    publish(clone_of(queue), "add b1")

    landing = Landing.of(queue)

    assert landing is not None and landing.holds(row) and not landing.holds(elsewhere)


def test_a_brief_the_upstream_lacks_is_not_held_and_has_no_text(tmp_path):
    queue = published_queue(tmp_path)
    landing = Landing.of(queue)
    assert landing is not None
    _, absent = routed_copy(queue, "absent")
    (queue / "ready" / "absent.md").unlink()

    assert landing.landed_path(absent) is None
    assert landing.read(f"{QUEUE_DIR}/ready/absent.md") is None


def test_a_copy_pushed_by_another_clone_is_seen_after_the_fetch(tmp_path):
    queue = published_queue(tmp_path)
    copy, row = routed_copy(queue)
    copy.unlink()
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "remote"), str(other)], check=True)
    for key, value in (("user.email", "t@t.t"), ("user.name", "t"), ("commit.gpgsign", "false")):
        git(other, "config", key, value)
    routed_copy(other / QUEUE_DIR)
    publish(other, "add b1 elsewhere")

    landing = Landing.of(queue)

    assert landing is not None and landing.holds(row)


def test_the_url_points_at_the_landed_file_on_the_upstream_branch(tmp_path):
    queue = published_queue(tmp_path)
    _, row = routed_copy(queue)
    publish(clone_of(queue), "add b1")
    landing = Landing.of(queue)
    assert landing is not None

    browsable = Landing(landing.top, landing.upstream, "https://example.com/org/shop")

    assert browsable.url(row) == f"https://example.com/org/shop/blob/main/{QUEUE_DIR}/ready/b1.md"


def test_a_queue_at_the_repository_root_is_found_by_its_own_paths(tmp_path):
    queue = published_queue(tmp_path)
    clone = clone_of(queue)
    init_queue.init_queue(clone, name="root-queue")
    _, row = routed_copy(clone, "r1")
    publish(clone, "root queue")

    landing = Landing.of(clone)

    assert landing is not None and landing.landed_path(row) == "ready/r1.md"


def test_a_git_command_that_times_out_means_not_landed(tmp_path, monkeypatch):
    queue = published_queue(tmp_path)

    def hung(root, *args, **kw):
        assert kw["timeout"] == git_sync.NETWORK_TIMEOUT
        raise subprocess.TimeoutExpired("git", kw["timeout"])

    monkeypatch.setattr(git_sync, "_git", hung)

    assert Landing.of(queue) is None


def test_a_copy_holds_a_route_only_while_its_content_is_the_one_the_route_settles_on(tmp_path):
    queue = published_queue(tmp_path)
    copy, row = routed_copy(queue, body="hello")
    publish(clone_of(queue), "add b1")
    landing = Landing.of(queue)
    assert landing is not None
    held = copy_body(unlogged(copy.read_text()), "")
    edited = held + "an edit the upstream does not hold\n"

    assert landing.holds_content(row, held) and landing.holds(row)
    assert not landing.holds_content(row, edited)
