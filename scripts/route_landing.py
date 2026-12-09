"""
route_landing.py: whether a route's copy has reached its queue's published branch.

A copy has landed once the upstream of the queue's repository holds it, in whichever status folder
the queue's own work has since moved it to. A file of the same name that is not the routed copy, such
as the project's own brief of that id, is not it. Until the copy lands the source brief stays where it is.
"""

import dataclasses
import pathlib
import re
import subprocess

import git_sync
from _concurrency import NETWORK_TIMEOUT
from route_deliver import unlogged
from route_state import RouteRow


def _git(repo: pathlib.Path, *args: str) -> str | None:
    """git's output, or None when it fails or a hung remote outlasts the network timeout."""
    try:
        done = git_sync._git(repo, *args, capture_output=True, text=True, timeout=NETWORK_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def web_url(remote: str) -> str:
    """The browsable form of a remote, without any credential embedded in it."""
    https = re.sub(r"^git@github\.com:", "https://github.com/", remote)
    return re.sub(r"\.git$", "", re.sub(r"//[^/@]+@", "//", https))


@dataclasses.dataclass(frozen=True)
class Landing:
    """A queue's published branch."""

    top: pathlib.Path
    upstream: str
    web: str

    @classmethod
    def of(cls, queue: pathlib.Path) -> "Landing | None":
        """None when the queue is in no repository, has no upstream, or the remote cannot be fetched."""
        found = _git(queue, "rev-parse", "--show-toplevel")
        if not found:
            return None
        top = pathlib.Path(found)
        upstream = _git(top, "rev-parse", "--abbrev-ref", "@{u}")
        remote = upstream and _git(top, "remote", "get-url", upstream.split("/")[0])
        if not upstream or not remote or _git(top, "fetch", "-q") is None:
            return None
        return cls(top, upstream, web_url(remote))

    def rel(self, target: pathlib.Path) -> str:
        return str(target.resolve().relative_to(self.top.resolve()))

    def copies(self, row: RouteRow) -> list[str]:
        """Where the upstream holds a file named like the routed copy, the recorded path first, in any status folder of its queue."""
        target = pathlib.Path(row.to)
        queue = self.rel(target.parent.parent)
        prefix = "" if queue == "." else f"{queue}/"
        folders = _git(self.top, "ls-tree", "-d", "--name-only", f"{self.upstream}:{prefix}")
        names = [f"{prefix}{folder}/{target.name}" for folder in (folders or "").splitlines()]
        found = names and _git(self.top, "ls-tree", "--name-only", self.upstream, "--", *names)
        return sorted((found or "").splitlines(), key=lambda path: path != self.rel(target))

    def landed_path(self, row: RouteRow) -> str | None:
        """Where the upstream holds the copy this route made, in whichever status folder of its queue it now sits."""
        return next((p for p in self.copies(row) if row.routed_copy(self.read(p) or "")), None)

    def holds(self, row: RouteRow) -> bool:
        return self.landed_path(row) is not None

    def holds_content(self, row: RouteRow, body: str) -> bool:
        """True when the upstream holds this route's copy reading as `body`, less the line the copy gained."""
        texts = (self.read(p) or "" for p in self.copies(row))
        return any(row.routed_copy(t) and unlogged(t) == body for t in texts)

    def read(self, path: str) -> str | None:
        """The upstream's text of a file, which `_git` returns without its final newline."""
        text = _git(self.top, "show", f"{self.upstream}:{path}")
        return None if text is None else text + "\n"

    def url(self, row: RouteRow) -> str:
        branch = self.upstream.split("/", 1)[1]
        return f"{self.web}/blob/{branch}/{self.landed_path(row) or self.rel(pathlib.Path(row.to))}"
