import dataclasses
import pathlib
import shutil
import subprocess
import sys

import git_sync
import host_land
import pytest
from route_config import Mode, Route
from route_deliver import (
    Copy,
    Direct,
    Host,
    StepResult,
    delivery_for,
    log_line,
    materialise,
    refresh,
    relative_to,
    tagged,
    untracked,
)
from route_state import Refused, RouteRow
from triage_brief import InboxBrief

from tests.route_helpers import make_queue, published_root_queue, write_brief
from tests.test_git_sync import committed_files, git

TODAY = "2026-12-08"


def route_to(queue: pathlib.Path, **fields) -> Route:
    return Route("shop", queue, **fields)


def inbox_brief(root: pathlib.Path, brief_id: str = "b1", **fields) -> InboxBrief:
    found = InboxBrief.read(write_brief(root, brief_id, **fields))
    assert found is not None
    return found


def python_step(code: str) -> tuple[str, ...]:
    return (sys.executable, "-c", code)


def appends(name: str, then_exit: int = 0) -> tuple[str, ...]:
    """A step that records its name in `steps.log` in the queue it runs in."""
    return python_step(
        f"import sys; open('steps.log', 'a').write('{name}\\n'); sys.exit({then_exit})"
    )


def steps_run(queue: pathlib.Path) -> list[str]:
    log = queue / "steps.log"
    return log.read_text().split() if log.exists() else []


def test_paths_are_named_relative_to_the_queue(tmp_path):
    paths = [tmp_path / "parked" / "a.md", tmp_path / "ready" / "b.md"]

    assert relative_to(tmp_path, paths) == ["parked/a.md", "ready/b.md"]


def test_the_log_line_names_where_the_brief_came_from(tmp_path):
    found = inbox_brief(make_queue(tmp_path, "src"), "b1", folder="parked")

    assert log_line(found, "shop", TODAY) == (
        f"\n{TODAY}: routed from parked/b1.md into project shop.\n"
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("---\nid: a\n---\nbody\n", "---\nid: a\nmilestone: m1\n---\nbody\n"),
        ("no frontmatter\n", "---\nmilestone: m1\n---\nno frontmatter\n"),
        ("---\nid: a\nmilestone: m0\n---\nbody\n", "---\nid: a\nmilestone: m0\n---\nbody\n"),
        ("---\nid: a\nmilestone:\n---\nbody\n", "---\nid: a\nmilestone: m1\n---\nbody\n"),
        ("---\nmilestone: # none yet\nid: a\n---\nb\n", "---\nid: a\nmilestone: m1\n---\nb\n"),
    ],
)
def test_a_milestone_is_added_unless_the_brief_names_one(text, expected):
    assert tagged(text, "m1") == expected


def test_no_milestone_leaves_the_text_alone():
    assert tagged("---\nid: a\n---\nbody\n", "") == "---\nid: a\n---\nbody\n"


def test_a_copy_lands_in_the_same_folder_of_the_route_queue(tmp_path):
    source, queue = make_queue(tmp_path, "src"), make_queue(tmp_path, "dst")
    brief = inbox_brief(source, "b1", folder="parked", body="the work")

    copy = Copy.of(brief, route_to(queue, milestone="m1"), TODAY)
    copy.write()

    assert copy.target == queue / "parked" / "b1.md"
    written = copy.target.read_text()
    assert "milestone: m1" in written and "the work" in written
    assert written.endswith(f"\n{TODAY}: routed from parked/b1.md into project shop.\n")


def test_a_copy_never_overwrites_the_projects_own_file(tmp_path):
    source, queue = make_queue(tmp_path, "src"), make_queue(tmp_path, "dst")
    brief = inbox_brief(source)
    theirs = write_brief(queue, "b1", body="their own work")

    with pytest.raises(FileExistsError, match="b1 not moved"):
        Copy.of(brief, route_to(queue), TODAY).write()

    assert "their own work" in theirs.read_text()


def test_a_copy_made_on_an_earlier_day_still_stands_but_an_edited_one_does_not(tmp_path):
    source, queue = make_queue(tmp_path, "src"), make_queue(tmp_path, "dst")
    brief = inbox_brief(source)
    Copy.of(brief, route_to(queue), "2026-01-01").write()
    again = Copy.of(brief, route_to(queue), TODAY)

    assert again.stands()

    again.target.write_text(again.target.read_text().replace("b1", "edited"))
    assert not again.stands()


def test_a_step_reports_its_output_tail_and_whether_it_passed(tmp_path):
    passed = StepResult.of(python_step("print('fine')"), tmp_path)
    failed = StepResult.of(
        python_step("import sys; print('broke', file=sys.stderr); sys.exit(3)"), tmp_path
    )

    assert (passed.ok, passed.tail) == (True, "fine")
    assert (failed.ok, failed.tail) == (False, "broke")


def test_a_step_that_cannot_start_fails_with_the_reason(tmp_path):
    run = StepResult.of(("/no/such/command",), tmp_path)

    assert not run.ok and run.tail.startswith("FileNotFoundError")


def test_a_step_that_times_out_fails(tmp_path, monkeypatch):
    monkeypatch.setattr("route_deliver.STEP_TIMEOUT_S", 0.2)

    run = StepResult.of(python_step("import time; time.sleep(5)"), tmp_path)

    assert not run.ok and run.tail.startswith("TimeoutExpired")


def test_the_route_mode_picks_the_delivery(tmp_path):
    assert isinstance(delivery_for(route_to(tmp_path)), Direct)
    assert isinstance(delivery_for(route_to(tmp_path, mode=Mode.HOST)), Host)


def test_a_direct_delivery_commits_and_pushes_a_git_published_queue(tmp_path):
    queue = published_root_queue(tmp_path)
    brief = inbox_brief(make_queue(tmp_path, "src"), body="ship it")
    copy = Copy.of(brief, route_to(queue), TODAY)
    copy.write()

    assert delivery_for(route_to(queue)).at_apply([copy.target], "route: copying b1") is True

    assert "ready/b1.md" in committed_files(queue, "origin/main")
    assert git(queue, "log", "-1", "--format=%s", "origin/main").stdout.strip() == (
        "route: copying b1"
    )


def test_a_deleted_parked_source_is_committed_by_its_path_relative_to_the_queue(
    tmp_path, monkeypatch
):
    queue = make_queue(tmp_path, "dst")
    seen = {}

    def fake(message, root, ids=(), paths=()):
        seen.update(root=root, paths=list(paths))
        return True

    monkeypatch.setattr(git_sync, "sync_commit_and_push", fake)

    assert Direct(route_to(queue)).publish([queue / "parked" / "b1.md"], "m")

    assert seen == {"root": queue, "paths": ["parked/b1.md"]}


def test_a_deleted_brief_in_parked_stays_in_the_commit_scope(tmp_path):
    queue = published_root_queue(tmp_path)
    gone = write_brief(queue, "old", folder="parked")
    git(queue, "add", "-A")
    git(queue, "commit", "-qm", "park old")
    gone.unlink()

    assert Direct(route_to(queue)).publish([gone], "route: recall old")

    assert "parked/old.md" not in committed_files(queue, "origin/main")


def test_a_queue_in_no_repository_publishes_nothing(tmp_path):
    queue = make_queue(tmp_path, "dst")

    assert Direct(route_to(queue)).publish([queue / "ready" / "b1.md"], "m") is False


def test_a_host_delivery_leaves_the_copy_for_land(tmp_path, monkeypatch):
    monkeypatch.setattr(host_land, "land_host_queue", lambda *a, **k: pytest.fail("landed early"))

    assert Host(route_to(tmp_path, mode=Mode.HOST)).at_apply([tmp_path / "b.md"], "m") is True


def test_a_host_publish_runs_refresh_gate_then_land_in_order(tmp_path):
    route = route_to(
        tmp_path,
        mode=Mode.HOST,
        refresh=appends("refresh"),
        gate=appends("gate"),
        land=appends("land"),
    )

    assert Host(route).publish([tmp_path / "b.md"], "m") is True

    assert steps_run(tmp_path) == ["refresh", "gate", "land"]


def test_a_failing_gate_stops_the_landing_and_says_so(tmp_path, capsys):
    route = route_to(
        tmp_path,
        mode=Mode.HOST,
        refresh=appends("refresh"),
        gate=appends("gate", 1),
        land=appends("land"),
    )

    assert Host(route).publish([tmp_path / "b.md"], "m") is False

    assert steps_run(tmp_path) == ["refresh", "gate"]
    assert "route: shop gate failed" in capsys.readouterr().err


def names_copies(*names: str, prefix: str = "ready") -> tuple[str, ...]:
    """A gate that fails, naming each of `names` still under `prefix/`, and passes once none is left."""
    return python_step(
        "import os, sys\n"
        f"left = [n for n in {list(names)!r} if os.path.exists('{prefix}/' + n)]\n"
        f"[print('rejected {prefix}/' + n) for n in left]\n"
        "sys.exit(1 if left else 0)"
    )


def copies_in(queue: pathlib.Path, *names: str) -> list[pathlib.Path]:
    (queue / "ready").mkdir(parents=True, exist_ok=True)
    found = [queue / "ready" / name for name in names]
    for path in found:
        path.write_text("copy\n")
    return found


def test_a_gate_naming_an_uncommitted_copy_removes_it_and_the_rest_land(tmp_path, capsys):
    kept, culled = copies_in(tmp_path, "a.md", "b.md")
    route = route_to(
        tmp_path,
        mode=Mode.HOST,
        refresh=appends("refresh"),
        gate=names_copies("b.md"),
        land=appends("land"),
    )

    assert Host(route).publish([kept, culled], "m") is True

    assert kept.exists() and not culled.exists()
    assert steps_run(tmp_path) == ["refresh", "refresh", "land"]
    assert "gate rejected b" in capsys.readouterr().err


def test_a_gate_naming_a_copy_by_a_path_to_it_from_land_dir_removes_it(tmp_path):
    queue = tmp_path / "q"
    (copy,) = copies_in(queue, "b.md")
    route = route_to(
        queue,
        mode=Mode.HOST,
        gate=names_copies("b.md", prefix="q/ready"),
        land=appends("land"),
        land_dir="..",
    )

    assert Host(route).publish([copy], "m") is False

    assert not copy.exists()
    assert not (tmp_path / "steps.log").exists()


def test_a_gate_naming_no_copy_stops_the_landing_and_keeps_every_copy(tmp_path):
    copies = copies_in(tmp_path, "a.md")
    route = route_to(tmp_path, mode=Mode.HOST, gate=appends("gate", 1), land=appends("land"))

    assert Host(route).publish(copies, "m") is False

    assert copies[0].exists()
    assert steps_run(tmp_path) == ["gate"]


def test_a_gate_that_rejects_every_copy_lands_nothing_and_does_not_say_the_rest_land(
    tmp_path, capsys
):
    copies = copies_in(tmp_path, "a.md", "b.md")
    route = route_to(
        tmp_path, mode=Mode.HOST, gate=names_copies("a.md", "b.md"), land=appends("land")
    )

    assert Host(route).publish(copies, "m") is False

    assert not any(c.exists() for c in copies)
    assert steps_run(tmp_path) == []
    err = capsys.readouterr().err
    assert "gate rejected a" in err and "the rest land" not in err


def test_a_gate_that_names_copies_but_fails_for_another_reason_keeps_them_and_reports_it(
    tmp_path, capsys
):
    copies = copies_in(tmp_path, "a.md", "b.md")
    gate = python_step(
        "import sys\n"
        "print('checked ready/a.md ok'); print('checked ready/b.md ok')\n"
        "print('broken link in docs/index.md'); sys.exit(1)"
    )
    route = route_to(tmp_path, mode=Mode.HOST, gate=gate, land=appends("land"))

    assert Host(route).publish(copies, "m") is False

    assert all(c.read_text() == "copy\n" for c in copies)
    assert steps_run(tmp_path) == []
    err = capsys.readouterr().err
    assert "gate failed" in err and "broken link in docs/index.md" in err
    assert "the rest land" not in err


def test_a_git_error_in_the_queues_repository_leaves_every_copy_uncullable(tmp_path, capsys):
    (copy,) = copies_in(tmp_path, "a.md")
    git(tmp_path, "init", "-q")
    (tmp_path / ".git" / "index").write_text("not an index")
    route = route_to(tmp_path, mode=Mode.HOST, gate=names_copies("a.md"), land=appends("land"))

    assert untracked(tmp_path, [copy]) == []
    assert Host(route).publish([copy], "m") is False

    assert copy.exists()
    assert "gate failed" in capsys.readouterr().err


@pytest.mark.parametrize(
    "failure",
    [OSError("git gone"), subprocess.TimeoutExpired("git", 1)],
    ids=["oserror", "timeout"],
)
def test_a_git_that_cannot_list_files_leaves_every_copy_uncullable(tmp_path, monkeypatch, failure):
    (copy,) = copies_in(tmp_path, "a.md")
    git(tmp_path, "init", "-q")
    real_run = subprocess.run

    def run(argv, *args, **kwargs):
        if "ls-files" in argv:
            raise failure
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)

    assert untracked(tmp_path, [copy]) == []


def test_a_refresh_that_fails_after_a_copy_is_set_aside_restores_it_and_lands_nothing(
    tmp_path, capsys
):
    kept, culled = copies_in(tmp_path, "a.md", "b.md")
    needs_b = python_step(
        "import os, sys\nprint('b.md is gone')\nsys.exit(0 if os.path.exists('ready/b.md') else 1)"
    )
    route = route_to(
        tmp_path, mode=Mode.HOST, refresh=needs_b, gate=names_copies("b.md"), land=appends("land")
    )

    assert Host(route).publish([kept, culled], "m") is False

    assert kept.read_text() == culled.read_text() == "copy\n"
    assert steps_run(tmp_path) == []
    assert "route: shop refresh failed: b.md is gone" in capsys.readouterr().err


def test_a_copy_that_cannot_be_set_aside_leaves_the_others_restored_and_the_gate_reported(
    tmp_path, monkeypatch, capsys
):
    first, second = copies_in(tmp_path, "a.md", "b.md")
    moved = shutil.move
    calls: list[str] = []

    def move(src, dst):
        calls.append(str(src))
        if len(calls) == 2:
            raise OSError("disk full")
        return moved(src, dst)

    monkeypatch.setattr(shutil, "move", move)
    route = route_to(
        tmp_path, mode=Mode.HOST, gate=names_copies("a.md", "b.md"), land=appends("land")
    )

    assert Host(route).publish([first, second], "m") is False

    assert first.read_text() == second.read_text() == "copy\n"
    assert steps_run(tmp_path) == []
    err = capsys.readouterr().err
    assert "route: shop gate failed" in err and "gate rejected" not in err


@pytest.mark.parametrize("step", ["refresh", "land"])
def test_a_refresh_or_land_step_that_fails_is_reported_by_name_and_stops_the_rest(
    tmp_path, capsys, step
):
    steps = {
        "refresh": appends("refresh"),
        "gate": appends("gate"),
        "land": appends("land"),
        step: python_step(f"import sys; print('{step} broke'); sys.exit(2)"),
    }
    route = route_to(tmp_path, mode=Mode.HOST, **steps)

    assert Host(route).publish([tmp_path / "b.md"], "m") is False

    assert steps_run(tmp_path) == {"refresh": [], "land": ["refresh", "gate"]}[step]
    assert f"route: shop {step} failed: {step} broke" in capsys.readouterr().err


def test_a_queue_in_no_repository_has_every_path_uncommitted(tmp_path):
    (copy,) = copies_in(tmp_path, "a.md")

    assert untracked(tmp_path, [copy]) == [copy]


def test_a_copy_git_already_tracks_is_never_removed_by_the_gate(tmp_path):
    (tracked,) = copies_in(tmp_path, "a.md")
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", "ready/a.md")
    git(tmp_path, "-c", "user.email=t@t.t", "-c", "user.name=t", "commit", "-qm", "seed")
    route = route_to(tmp_path, mode=Mode.HOST, gate=names_copies("a.md"), land=appends("land"))

    assert Host(route).publish([tracked], "m") is False

    assert tracked.exists()
    assert steps_run(tmp_path) == []


def test_steps_run_from_land_dir_with_the_queue_below_it(tmp_path):
    queue = tmp_path / "q"
    queue.mkdir()
    where = python_step("import os; open('where.txt', 'w').write(os.getcwd())")
    route = route_to(queue, mode=Mode.HOST, land=where, land_dir="..")

    assert Host(route).publish([], "m") is True

    assert (tmp_path / "where.txt").read_text() == str(tmp_path.resolve())


def test_a_host_route_with_no_land_command_lands_the_host_queue(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(
        host_land, "land_host_queue", lambda root, message: seen.append((root, message)) or True
    )
    route = route_to(tmp_path, mode=Mode.HOST, gate=appends("gate"))

    assert Host(route).publish([tmp_path / "b.md"], "route: landing 1 brief(s)") is True

    assert seen == [(tmp_path, "route: landing 1 brief(s)")]
    assert steps_run(tmp_path) == ["gate"]


def test_a_missing_copy_is_remade_from_its_source_where_the_row_recorded_it(tmp_path):
    source, queue = make_queue(tmp_path, "src"), make_queue(tmp_path, "dst")
    write_brief(source, "b1", body="fix me")
    target = queue / "ready" / "b1.md"
    row = RouteRow("b1", "ready/b1.md", "shop", str(target), TODAY)

    assert materialise(route_to(queue), [row], source) == [target]

    assert "fix me" in target.read_text()


def test_a_copy_already_there_is_kept_untouched(tmp_path):
    source, queue = make_queue(tmp_path, "src"), make_queue(tmp_path, "dst")
    write_brief(source, "b1", body="from the source")
    target = write_brief(queue, "b1", body="edited in the project")
    row = RouteRow("b1", "ready/b1.md", "shop", str(target), TODAY)

    assert materialise(route_to(queue), [row], source) == [target]

    assert "edited in the project" in target.read_text()


def test_a_row_whose_source_and_copy_are_both_gone_is_skipped(tmp_path):
    source, queue = make_queue(tmp_path, "src"), make_queue(tmp_path, "dst")
    row = RouteRow("b1", "ready/b1.md", "shop", str(queue / "ready" / "b1.md"), TODAY)

    assert materialise(route_to(queue), [row], source) == []


def routed(queue: pathlib.Path, source: pathlib.Path) -> tuple[Copy, RouteRow]:
    """The copy of a source brief into `queue`, written, with the row that recorded it."""
    brief = InboxBrief.read(source)
    assert brief is not None
    copy = Copy.of(brief, route_to(queue), TODAY)
    copy.write()
    return copy, RouteRow(brief.id, f"ready/{brief.id}.md", "shop", str(copy.target), TODAY)


def test_a_copy_finds_a_brief_of_its_name_in_any_status_folder_of_the_queue(tmp_path):
    source, queue = make_queue(tmp_path, "src"), make_queue(tmp_path, "dst")
    brief = inbox_brief(source)
    copy = Copy.of(brief, route_to(queue), TODAY)
    assert copy.holder() is None

    theirs = write_brief(queue, "b1", folder="blocked")

    assert copy.holder() == theirs


def test_a_copy_refuses_an_id_the_queue_holds_in_another_folder(tmp_path):
    source, queue = make_queue(tmp_path, "src"), make_queue(tmp_path, "dst")
    brief = inbox_brief(source)
    write_brief(queue, "b1", folder="parked")

    with pytest.raises(FileExistsError, match="parked/b1.md already exists"):
        Copy.of(brief, route_to(queue), TODAY).write()

    assert not (queue / "ready" / "b1.md").exists()


def test_a_rewrite_puts_the_sources_new_text_over_the_copy_it_made(tmp_path):
    source, queue = make_queue(tmp_path, "src"), make_queue(tmp_path, "dst")
    path = write_brief(source, "b1", body="first")
    copy, row = routed(queue, path)
    write_brief(source, "b1", body="second")
    edited = InboxBrief.read(path)
    assert edited is not None

    assert Copy(edited, route_to(queue), TODAY, copy.target).rewrite(row)

    text = copy.target.read_text()
    assert "second" in text and "first" not in text and row.routed_copy(text)


def test_a_rewrite_of_an_unchanged_copy_changes_nothing(tmp_path):
    source, queue = make_queue(tmp_path, "src"), make_queue(tmp_path, "dst")
    copy, row = routed(queue, write_brief(source, "b1"))
    before = copy.target.read_text()

    assert not copy.rewrite(row)

    assert copy.target.read_text() == before


def test_a_rewrite_refuses_a_file_that_is_not_the_copy_the_row_made(tmp_path):
    source, queue = make_queue(tmp_path, "src"), make_queue(tmp_path, "dst")
    copy, row = routed(queue, write_brief(source, "b1"))
    write_brief(queue, "b1", body="the project's own work")

    with pytest.raises(Refused, match="not the copy routed from ready/b1.md"):
        copy.rewrite(row)

    assert "the project's own work" in copy.target.read_text()


def test_a_rewrite_refuses_a_copy_that_is_gone(tmp_path):
    source, queue = make_queue(tmp_path, "src"), make_queue(tmp_path, "dst")
    copy, row = routed(queue, write_brief(source, "b1"))
    copy.target.unlink()

    with pytest.raises(Refused, match="b1 not updated"):
        copy.rewrite(row)


def edited_row(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path, RouteRow, pathlib.Path]:
    """A source, its published copy, the row that recorded the source's first text, and the source after an edit."""
    source, queue = make_queue(tmp_path, "src"), make_queue(tmp_path, "dst")
    path = write_brief(source, "b1", body="first")
    first = InboxBrief.read(path)
    assert first is not None
    _, row = routed(queue, path)
    row = dataclasses.replace(row, digest=first.digest)
    write_brief(source, "b1", body="second")
    return source, queue, row, path


def test_refresh_recopies_an_edited_source_and_returns_its_row_at_the_new_text(tmp_path, capsys):
    source, queue, row, path = edited_row(tmp_path)
    edited = InboxBrief.read(path)
    assert edited is not None

    fresh = refresh(route_to(queue), [row], source)

    assert [(r.id, r.materialised, r.digest, r.event) for r in fresh] == [
        ("b1", edited.digest, row.digest, "copied")
    ]
    assert "second" in (queue / "ready" / "b1.md").read_text()
    assert "b1 was edited after it was copied; re-copied into shop" in capsys.readouterr().err


def test_refresh_leaves_a_source_that_has_not_changed_alone(tmp_path, capsys):
    source, queue, row, path = edited_row(tmp_path)
    write_brief(source, "b1", body="first")

    assert refresh(route_to(queue), [row], source) == []

    assert "first" in (queue / "ready" / "b1.md").read_text()
    assert capsys.readouterr().err == ""


def test_refresh_skips_a_row_that_has_no_source_left(tmp_path):
    source, queue, row, path = edited_row(tmp_path)
    path.unlink()

    assert refresh(route_to(queue), [row], source) == []


def test_refresh_skips_a_row_that_never_recorded_a_digest(tmp_path):
    source, queue, row, _ = edited_row(tmp_path)

    assert refresh(route_to(queue), [dataclasses.replace(row, digest="")], source) == []


def test_refresh_warns_and_skips_a_copy_that_is_not_the_one_the_row_made(tmp_path, capsys):
    source, queue, row, _ = edited_row(tmp_path)
    write_brief(queue, "b1", body="the project's own work")

    assert refresh(route_to(queue), [row], source) == []

    assert "b1 not re-copied" in capsys.readouterr().err


def test_refresh_leaves_a_copy_the_project_edited_alone_and_warns(tmp_path, capsys):
    source, queue, row, _ = edited_row(tmp_path)
    copy = queue / "ready" / "b1.md"
    copy.write_text(copy.read_text().replace("first", "the project's rewrite"))

    assert refresh(route_to(queue), [row], source) == []

    assert "the project's rewrite" in copy.read_text() and "second" not in copy.read_text()
    assert "b1 not re-copied" in capsys.readouterr().err


def test_a_rewrite_refuses_a_copy_the_project_edited_since_it_was_made(tmp_path):
    source, queue, row, path = edited_row(tmp_path)
    copy = queue / "ready" / "b1.md"
    copy.write_text(copy.read_text() + "the project's note\n")
    edited = InboxBrief.read(path)
    assert edited is not None

    with pytest.raises(Refused, match="edited in shop since it was copied"):
        Copy(edited, route_to(queue), TODAY, copy).rewrite(row)

    assert "the project's note" in copy.read_text()


def test_refresh_returns_the_row_of_a_copy_that_already_holds_the_edit(tmp_path, capsys):
    source, queue, row, path = edited_row(tmp_path)
    refresh(route_to(queue), [row], source)
    capsys.readouterr()

    fresh = refresh(route_to(queue), [row], source)

    assert [r.id for r in fresh] == ["b1"] and capsys.readouterr().err == ""


def test_a_missing_copy_whose_id_the_queue_holds_elsewhere_is_not_remade(tmp_path, capsys):
    source, queue = make_queue(tmp_path, "src"), make_queue(tmp_path, "dst")
    write_brief(source, "b1")
    write_brief(queue, "b1", folder="blocked")
    row = RouteRow("b1", "ready/b1.md", "shop", str(queue / "ready" / "b1.md"), TODAY)

    assert materialise(route_to(queue), [row], source) == []

    assert not (queue / "ready" / "b1.md").exists()
    assert "b1 not re-copied" in capsys.readouterr().err
