#!/usr/bin/env python3
"""
brief_ids.py — one id, one brief: where each id is filed now, and whether any id was lost since a git ref.

Two questions, both answered through `deps.load_queue` so a brief is parsed in one place only:

  filed_twice   an id filed in more than one state folder, or in more than one queue of the host repo
  lost_since    an id a ref (a merge parent, the pre-rebase tip) filed that the queue no longer files

The first guards what writers cannot see (a stale view re-creating a closed id); the second guards what
git cannot see (a rename on one side and a delete on the other merges as a silent delete).
"""

import dataclasses
import io
import pathlib
import subprocess
import tarfile
import tempfile
from collections.abc import Callable, Iterable, Sequence

from _paths import CONFIG_FILE
from deps import BRIEF_DIRS, Brief, load_queue
from host_land import HostQueue, LandError

QUEUE_MARKER = f":(glob)**/{CONFIG_FILE}"


def _git(cwd: pathlib.Path, *args: str) -> bytes:
    """Git's raw stdout in `cwd`; a failure raises LandError naming the subcommand."""
    run = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True)
    if run.returncode != 0:
        raise LandError(f"git {args[0]}: {run.stderr.decode(errors='replace').strip()}")
    return run.stdout


def _host_queues(root: pathlib.Path) -> list[pathlib.Path]:
    """`root` and every other queue (a folder holding tasks.toml) in the repo that holds it."""
    host = HostQueue.of(root)
    if host is None:
        return [root.resolve()]
    listed = _git(
        host.top, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", QUEUE_MARKER
    )
    siblings = ((host.top / name.decode()).parent.resolve() for name in listed.split(b"\0") if name)
    return [host.root, *(q for q in siblings if q != host.root)]


def _place(queue: pathlib.Path, top: pathlib.Path, brief: Brief) -> str:
    """Where one brief sits: its state folder, prefixed by its queue's path inside the host repo."""
    rel = queue.relative_to(top).as_posix() if queue != top else ""
    return "/".join(part for part in (rel, brief.status) if part and part != ".")


def _places_of(
    root: pathlib.Path, briefs_of: Callable[[pathlib.Path], Iterable[Brief]]
) -> dict[str, list[str]]:
    """Every id filed in `root` or its host repo's queues -> each place it sits, as `briefs_of` reads them."""
    host = HostQueue.of(root)
    top = host.top if host else root.resolve()
    places: dict[str, list[str]] = {}
    for queue in _host_queues(root):
        for brief in briefs_of(queue):
            places.setdefault(brief.id, []).append(_place(queue, top, brief))
    return places


def filed_twice(root: pathlib.Path, own: Iterable[Brief]) -> dict[str, list[str]]:
    """Each id `root` files that is filed more than once in it or its host repo -> every place it sits."""
    mine = {b.id for b in own}
    return {
        i: sorted(p) for i, p in _places_of(root, load_queue).items() if i in mine and len(p) > 1
    }


def duplicated_since(
    root: pathlib.Path, refs: Sequence[str], own: Iterable[Brief]
) -> dict[str, list[str]]:
    """The ids `filed_twice` reports that none of `refs` already filed twice: what a merge or rebase added."""
    inherited = {
        i
        for ref in refs
        for i, places in _places_of(root, lambda queue: _briefs_at(queue, ref)).items()
        if len(places) > 1
    }
    return {i: p for i, p in filed_twice(root, own).items() if i not in inherited}


@dataclasses.dataclass(frozen=True)
class Lost:
    """An id a ref filed in `folder` that the queue now files nowhere."""

    id: str
    ref: str
    folder: str


def _export(root: pathlib.Path, ref: str, dest: pathlib.Path) -> None:
    """Write the briefs `root` held at `ref` into `dest`, in the same state folders."""
    archive = io.BytesIO(_git(root, "archive", "--format=tar", ref))
    try:
        tar = tarfile.open(fileobj=archive)
    except tarfile.ReadError:  # git writes an all-zero archive for a folder the ref lacks
        return
    with tar:
        for member in tar:
            parts = pathlib.PurePosixPath(member.name).parts
            source = tar.extractfile(member) if member.isfile() else None
            if source and len(parts) == 2 and parts[0] in BRIEF_DIRS and parts[1].endswith(".md"):
                (dest / parts[0]).mkdir(exist_ok=True)
                (dest / member.name).write_bytes(source.read())


def _briefs_at(root: pathlib.Path, ref: str) -> list[Brief]:
    """The briefs `root` held at `ref`; none when the queue did not exist there, LandError on a bad ref."""
    with tempfile.TemporaryDirectory() as scratch:
        _export(root, ref, pathlib.Path(scratch))
        return load_queue(pathlib.Path(scratch))


def lost_since(root: pathlib.Path, refs: Sequence[str], now: Iterable[Brief]) -> list[Lost]:
    """Every id any of `refs` filed that `now` files nowhere, once per id and ref."""
    kept = {b.id for b in now}
    return [
        Lost(b.id, ref, b.status) for ref in refs for b in _briefs_at(root, ref) if b.id not in kept
    ]
