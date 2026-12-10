#!/usr/bin/env python3
"""
host_land.py: ship a queue that lives inside another repo, without touching that repo's checkout.

A project queue (`<repo>/projects/x/.tasks`) has no repo of its own, so `git_sync` cannot commit it
there. `land_host_queue` copies the queue's pending files into a temporary worktree cut from the host's
`origin/<default>`, records them as one commit and pushes it to `origin/<default>`, rebasing and retrying when
origin moved. Only when the default branch refuses the push (protected branch, a hook gate) does the commit go
to `wip/tasks-<queue-slug>` instead, and the land says so. The host's index, HEAD and working files stay as
they were until the host advances onto the commit.

  python scripts/host_land.py <queue>
"""

import _compat  # noqa: F401  - version guard; must run before the imports and annotations below

# isort: split
import contextlib
import dataclasses
import datetime
import enum
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable, Iterator

from _concurrency import NETWORK_TIMEOUT, repo_lock
from _credentials import carries_credential
from _default_branch import default_branch
from _log_conflict import Rebase
from _paths import PROJECT_MARKER, is_brief
from _rescue import Advance, advance_or_rescue
from done_guard import DoneBackstop, scope_of

DEFAULT_MESSAGE = "queue: sync uncommitted briefs"
WIP_PREFIX = "wip/tasks-"
PUSH_ATTEMPTS = (
    3  # pushes to the default branch before it is called a refusal; each lost race rebases first
)
STATE_PREFIX = ".tasks-"  # the per-clone lock and marks, which sit in the queue when it has no .git


class LandError(RuntimeError):
    """A git step failed; the queue's files are safe on disk and the next land retries."""


def _git(cwd: pathlib.Path, *args: str, timeout: float | None = None) -> str:
    """Git's stdout in `cwd`; a failure or a timeout raises LandError naming the subcommand."""
    try:
        run = subprocess.run(
            ["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired as e:
        raise LandError(f"git {args[0]} timed out after {e.timeout:.0f}s") from e
    if run.returncode != 0:
        raise LandError(f"git {args[0]}: {run.stderr.strip()}")
    return run.stdout


def _status_paths(porcelain: str) -> Iterable[str]:
    """Every path in `status --porcelain -z`; a rename yields both its new and its old path."""
    entries = iter(e for e in porcelain.split("\0") if e)
    for entry in entries:
        yield entry[3:]
        if entry[0] in "RC":
            yield next(entries)


@dataclasses.dataclass(frozen=True)
class Scope:
    """The briefs (`ids`) and queue-relative `paths` one write names; a land ships only what they cover."""

    ids: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()

    @property
    def covers(self) -> Callable[[str], bool]:
        return scope_of(self.ids, self.paths)


@dataclasses.dataclass(frozen=True)
class HostQueue:
    """A queue directory and the repo that holds it."""

    root: pathlib.Path
    top: pathlib.Path

    @classmethod
    def of(cls, root: pathlib.Path) -> "HostQueue | None":
        """The queue's host repo; None when `root` is in no repo or is the top of its own."""
        try:
            top = pathlib.Path(_git(root, "rev-parse", "--show-toplevel").strip()).resolve()
        except LandError:
            return None
        return None if top == root.resolve() else cls(root.resolve(), top)

    @property
    def rel(self) -> pathlib.Path:
        return self.root.relative_to(self.top)

    @property
    def slug(self) -> str:
        """The queue's place in the host, `projects/x/.tasks` becoming `projects-x`."""
        parts = [p for p in self.rel.parts if p != PROJECT_MARKER] or [self.top.name]
        return re.sub(r"[^A-Za-z0-9]+", "-", "-".join(parts)).strip("-") or "queue"

    @property
    def branch(self) -> str:
        return f"{WIP_PREFIX}{self.slug}"

    def pending(self, scope: Scope | None = None) -> list[str]:
        """Host-relative paths under the queue that the host has not recorded: new, changed or gone.

        With a `scope`, only those it covers: another entry staged in the host is not this write's to record.
        """
        out = _git(
            self.top,
            "status",
            "--porcelain",
            "-z",
            "--untracked-files=all",
            "--",
            f":(literal){self.rel.as_posix()}",
        )
        paths = {
            p for p in _status_paths(out) if not pathlib.PurePath(p).name.startswith(STATE_PREFIX)
        }
        return sorted(p for p in paths if scope is None or scope.covers(self._within(p)))

    def _within(self, host_rel: str) -> str:
        """`host_rel` relative to the queue root."""
        return pathlib.PurePath(host_rel).relative_to(self.rel).as_posix()

    def return_unsettled_done(self, root: pathlib.Path, scope: Scope | None = None) -> None:
        """Send a brief this land would ship into done/ or parked/ without its closing basis or park reason back where it came from."""
        pending = set(self.pending(scope))
        DoneBackstop(root).run(lambda rel: (self.rel / rel).as_posix() in pending)

    def shippable(self, scope: Scope | None = None) -> list[str]:
        """`pending` less the files that carry a credential, which stay local, and the deletions of a named brief still on disk."""
        pending = self.pending(scope)
        held = [p for p in pending if self._carries_credential(p)]
        if held:  # a count, not names: the paths come from scanning credential-bearing files
            print(
                f"  (refused: {len(held)} held back for looking like a credential. "
                "Left unshipped; `git status` lists them. Remove the secret, then re-sync.)"
            )
        gone = self._vanished_while_present(pending, scope)
        if gone:
            print(
                f"  (held back: {len(gone)} deletion(s) of a named brief that still exists on disk "
                "under another state. Left unshipped; `git status` lists them.)"
            )
        return [p for p in pending if p not in held and p not in gone]

    def _vanished_while_present(self, pending: list[str], scope: Scope | None) -> set[str]:
        """Pending paths of a named brief that are gone from disk although a copy sits unchanged in another state.

        A move has both halves pending, so only a disappearance with a settled twin is held back.
        """
        if scope is None:
            return set()
        twins = {p.name for p in self._on_disk_briefs() if self._host_rel(p) not in pending}
        return {
            p
            for p in pending
            if pathlib.PurePath(p).stem in scope.ids
            and is_brief(p)
            and not (self.top / p).exists()
            and pathlib.PurePath(p).name in twins
        }

    def _host_rel(self, path: pathlib.Path) -> str:
        return path.relative_to(self.top).as_posix()

    def _on_disk_briefs(self) -> list[pathlib.Path]:
        """Every brief file now under the queue."""
        return [p for p in self.root.glob("*/*.md") if is_brief(p) and p.is_file()]

    def _carries_credential(self, rel: str) -> bool:
        try:
            return carries_credential((self.top / rel).read_text(errors="ignore"))
        except OSError:
            return False  # deleted or unreadable: nothing to leak


@contextlib.contextmanager
def _worktree(queue: HostQueue, start: str) -> Iterator[pathlib.Path]:
    """A detached throwaway checkout of `start`, removed on exit.

    Detached, because a leftover worktree that has the wip branch checked out would otherwise defer every land.
    """
    with tempfile.TemporaryDirectory(prefix="host-land-") as tmp:
        wt = pathlib.Path(tmp) / "wt"
        _git(queue.top, "worktree", "add", "-q", "--detach", str(wt), start)
        try:
            yield wt
        finally:
            subprocess.run(
                ["git", "-C", str(queue.top), "worktree", "remove", "--force", str(wt)],
                capture_output=True,
            )


def _mirror(top: pathlib.Path, wt: pathlib.Path, paths: Iterable[str]) -> None:
    """Make `wt` hold what `top` holds at each path: copied in when present, removed when gone."""
    for rel in paths:
        source, dest = top / rel, wt / rel
        if source.exists() or source.is_symlink():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest, follow_symlinks=False)
        else:
            dest.unlink(missing_ok=True)


def _record(wt: pathlib.Path, message: str) -> bool:
    """Commit what was mirrored; False when origin's branch already holds all of it."""
    _git(wt, "add", "--all")
    if not _git(wt, "diff", "--cached", "--name-only").strip():
        return False
    _git(wt, "commit", "-q", "-m", message)
    return True


def _fetch(queue: HostQueue, default: str) -> None:
    _git(queue.top, "fetch", "-q", "origin", default, timeout=NETWORK_TIMEOUT)


def _refusal(stderr: str) -> str:
    """The first line git or the remote's hook printed, which names what refused."""
    lines = [ln.strip() for ln in stderr.splitlines() if ln.strip() and not ln.startswith("To ")]
    return lines[0].removeprefix("remote:").strip()[:160] if lines else "no reason given"


def _push(wt: pathlib.Path, ref: str, *flags: str) -> str | None:
    """Push `HEAD` to `ref` on origin; None when it went, else why it did not (a timeout is a failure).

    The push runs in its own process group so a timeout also kills what the host's pre-push hook spawned.
    """
    push = subprocess.Popen(
        ["git", "-C", str(wt), "push", "-q", *flags, "origin", f"HEAD:{ref}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        _, stderr = push.communicate(timeout=NETWORK_TIMEOUT)
    except subprocess.TimeoutExpired:
        os.killpg(push.pid, signal.SIGKILL)
        push.communicate()
        return f"push timed out after {NETWORK_TIMEOUT:.0f}s"
    return None if push.returncode == 0 else _refusal(stderr)


def _tip(top: pathlib.Path, default: str) -> str:
    return _git(top, "rev-parse", f"origin/{default}").strip()


def _push_default(queue: HostQueue, wt: pathlib.Path, default: str) -> str | None:
    """Push the recorded commit to origin's default branch; None once it is there, else why it was refused.

    A push that fails while origin's tip has moved lost a race, so the commit is rebased onto the new tip
    and sent again. A push that fails with the tip where it was is a refusal: protected branch, a failing hook.
    """
    for _ in range(PUSH_ATTEMPTS):
        tip = _tip(queue.top, default)
        failure = _push(wt, f"refs/heads/{default}")
        if failure is None:
            return None
        _fetch(queue, default)
        if _tip(queue.top, default) == tip:
            return failure
        rebased = Rebase.onto_origin(wt, default).run()
        if not rebased.completed:
            return rebased.reason
    return f"origin/{default} moved on every one of {PUSH_ATTEMPTS} attempts"


def _land_on_default(queue: HostQueue, paths: list[str], message: str, default: str) -> str | None:
    """The queue's pending files as one commit on origin's default branch; None when landed, else why not."""
    with _worktree(queue, f"origin/{default}") as wt:
        _mirror(queue.top, wt, paths)
        return _push_default(queue, wt, default) if _record(wt, message) else None


def _park_on_wip(queue: HostQueue, paths: list[str], message: str, default: str) -> None:
    """The wip branch is rebuilt from origin's default each time and only this pushes it, so the push forces.

    Fetching first makes a commit the default branch took after all (a lost acknowledgement) record nothing.
    """
    _fetch(queue, default)
    _git(queue.top, "config", f"branch.{queue.branch}.remote", "origin")
    _git(queue.top, "config", f"branch.{queue.branch}.merge", f"refs/heads/{queue.branch}")
    with _worktree(queue, f"origin/{default}") as wt:
        _mirror(queue.top, wt, paths)
        if _record(wt, message):
            failure = _push(wt, f"refs/heads/{queue.branch}", "--force")
            if failure is not None:
                raise LandError(f"git push: {failure}")


def _ship(queue: HostQueue, paths: list[str], message: str) -> None:
    """Land `paths` on origin's default branch; park them on the wip branch, and say so, if it refuses."""
    default = default_branch(queue.top)
    _fetch(queue, default)
    refused = _land_on_default(queue, paths, message, default)
    if refused is None:
        return
    _park_on_wip(queue, paths, message, default)
    print(
        f"  (host land parked on origin/{queue.branch}: origin/{default} refused it ({refused}). "
        f"Merge that branch into {default} to land it.)"
    )


class Standing(enum.Enum):
    """Where a host checkout stands against origin's already-fetched default branch."""

    LEVEL = "level"  # at or ahead of origin: nothing to take in
    BEHIND = "behind"  # on the default branch, holding no commit origin lacks
    OFF_DEFAULT = "off-default"  # somebody's work in progress; never moved
    DIVERGED = (
        "diverged"  # on the default branch with a commit origin lacks, and origin has moved on
    )


def _holds(top: pathlib.Path, ancestor: str, descendant: str) -> bool:
    """True when `descendant` contains every commit of `ancestor`."""
    try:
        _git(top, "merge-base", "--is-ancestor", ancestor, descendant)
    except LandError:
        return False
    return True


def host_standing(queue: HostQueue) -> Standing:
    """The host's place against origin's default; a detached HEAD counts as off the default branch."""
    default = default_branch(queue.top)
    ref = f"origin/{default}"
    if _holds(queue.top, ref, "HEAD"):
        return Standing.LEVEL
    try:
        on_default = _git(queue.top, "symbolic-ref", "--short", "-q", "HEAD").strip() == default
    except LandError:
        return Standing.OFF_DEFAULT
    if not on_default:
        return Standing.OFF_DEFAULT
    return Standing.BEHIND if _holds(queue.top, "HEAD", ref) else Standing.DIVERGED


def _today() -> str:
    return datetime.date.today().isoformat()


def _report(result: Advance, default: str) -> None:
    if result.rescue:
        print(
            f"  (host checkout held {len(result.rescue.paths)} uncommitted edits that blocked the advance; "
            f"rescued to tag {result.rescue.tag})"
        )
    if not result.advanced:
        print(f"  (host checkout not advanced to origin/{default}: {result.detail or 'refused'})")


def level_host(queue: HostQueue) -> tuple[Standing, Advance | None]:
    """Fetch origin's default and, when the host is behind it, advance it, rescuing edits that block the move.

    A LandError means the fetch failed and nothing moved; a refused advance is reported in the Advance.
    """
    default = default_branch(queue.top)
    _git(queue.top, "fetch", "-q", "origin", default, timeout=NETWORK_TIMEOUT)
    standing = host_standing(queue)
    if standing is not Standing.BEHIND:
        return standing, None
    return standing, advance_or_rescue(queue.top, default, _today())


def _advance_host(queue: HostQueue) -> None:
    """Bring the host checkout up to origin's default once the wip branch has merged there; never raises.

    A checkout on another branch, or ahead of origin, is somebody's work in progress and is never moved.
    """
    if host_standing(queue) is Standing.BEHIND:
        default = default_branch(queue.top)
        _report(advance_or_rescue(queue.top, default, _today()), default)


def _locked(root: pathlib.Path, lock_held: bool) -> contextlib.AbstractContextManager[bool]:
    return contextlib.nullcontext(True) if lock_held else repo_lock(root)


def land_host_queue(
    root: pathlib.Path,
    message: str = DEFAULT_MESSAGE,
    *,
    lock_held: bool = False,
    scope: Scope | None = None,
) -> bool:
    """Ship the queue's pending files to the host's default branch (its wip branch if refused); True when none is left behind.

    False means deferred (no host repo, lock held, or a git step failed) and the files stay on disk.
    `lock_held` means the caller already holds the queue lock, which cannot be taken twice. A `scope`
    limits the land to the briefs and paths a write named; without one every pending file ships.
    """
    queue = HostQueue.of(root)
    if queue is None:
        return False
    with _locked(root, lock_held) as acquired:
        if not acquired:
            print("  (host land deferred: lock held; your files are safe on disk.)")
            return False
        try:
            queue.return_unsettled_done(root, scope)
            paths = queue.shippable(scope)
            if paths:
                _ship(queue, paths, message)
        except LandError as e:
            print(f"  (host land deferred: {e}; your files are safe on disk.)")
            return False
        if paths:
            _advance_host(queue)
    return True


def main(argv: list[str] | None = None) -> None:
    root = pathlib.Path((sys.argv[1:] if argv is None else argv)[0]).expanduser()
    queue = HostQueue.of(root)
    if queue is None:
        sys.exit(f"{root} is not a queue inside another repo")
    ok = land_host_queue(root)
    print(f"landed on origin/{queue.branch}" if ok else "deferred")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()  # pragma: no cover
