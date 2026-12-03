"""
pr_wait.py: the `pr:owner/repo#N` blocker, a brief waiting for one pull request to merge.

The entry is typed, never a command: it is parsed against one pattern, and only a repo and a
number that match are ever handed to GitHub. `unblock.py` reads the state and releases the brief
once it is MERGED; a closed, unmerged or unreadable pull request leaves the brief blocked.

Stdlib only.
"""

import dataclasses
import re

PR_PREFIX = "pr:"
_PR_WAIT = re.compile(rf"{PR_PREFIX}([\w.-]+/[\w.-]+)#(\d+)", re.ASCII)


@dataclasses.dataclass(frozen=True)
class PrWait:
    """A `pr:owner/repo#N` blocker: met once that pull request has merged."""

    repo: str
    number: int

    @classmethod
    def parse(cls, item: str) -> "PrWait | None":
        """The wait an item spells, None for anything that is not exactly `pr:owner/repo#N`."""
        m = _PR_WAIT.fullmatch(item)
        return cls(m[1], int(m[2])) if m else None

    def __str__(self) -> str:
        return f"{PR_PREFIX}{self.repo}#{self.number}"


def is_pr_wait(item: str) -> bool:
    return item.startswith(PR_PREFIX)
