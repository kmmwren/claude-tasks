"""
write_scope.py: the files one queue write is allowed to record.

A write names its briefs by id and its other files by queue-relative path. Everything else pending in the
queue's directory belongs to another writer (or to a session's work in progress) and must not ride along.
"""

import dataclasses
import pathlib
import posixpath
from collections.abc import Sequence


@dataclasses.dataclass(frozen=True)
class Scope:
    """What a write names; empty means the whole queue, which only the sweep asks for."""

    ids: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()

    @classmethod
    def of_write(cls, ids: Sequence[str], paths: Sequence[str]) -> "Scope":
        """A `.` path is the sweep naming the whole queue."""
        return cls() if "." in paths else cls(tuple(ids), tuple(paths))

    def pathspecs(self, rel: pathlib.PurePosixPath) -> list[str]:
        """Git pathspecs, relative to the host repo, for exactly the named files under queue dir `rel`."""
        named = [f":(glob){rel.as_posix()}/**/{brief_id}.md" for brief_id in self.ids]
        named += [f":(literal){posixpath.normpath((rel / path).as_posix())}" for path in self.paths]
        return named or [f":(literal){rel.as_posix()}"]
