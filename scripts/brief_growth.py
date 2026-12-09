"""brief_growth.py: refuse a commit that grows a brief past what a resuming session can afford to read.

A brief holds current state and git holds its history, so a brief over a limit is compacted, never committed
bigger. Only growth is refused: a brief already over a limit may always shrink, and may take a move's few bytes.
Stdlib only.
"""

import math
import pathlib
import re
import subprocess
from abc import ABC, abstractmethod
from dataclasses import dataclass

from _paths import TASK_DIRS

# INFERRED from the queue (5766 briefs: median 1706 B, p90 3253 B, p99 10922 B, 20 over 16 KB): 16 KB is ~10x
# the median, so the cap catches only outliers while a session that reads its briefs whole stays affordable.
MAX_BRIEF_BYTES = 16 * 1024
# A move or claim rewrites frontmatter and appends one log line (~26 B measured); a close adds its basis. 512 B
# lets an already-over-cap brief take one such commit; larger growth is still refused.
OVER_CAP_SLACK = 512
# Slack is measured from HEAD each commit, so alone it would let an over-cap brief creep up for ever. INFERRED
# margin: 3x the cap is 48 KB, which holds 16 of the 20 over-cap briefs (the other 4 run 66-110 KB); an edit that
# is not a move never takes a brief past it, and a brief already past it takes only moves until compacted.
HARD_CEILING = 3 * MAX_BRIEF_BYTES
HANDOFF_HEADING = re.compile(r"^## Handoff\b", re.MULTILINE)
COMPACT = "git keeps the history, so cite the sha instead of pasting it"


class GrowthRule(ABC):
    """One measure of a brief that a commit may not push past its limit."""

    limit: int
    slack: int = 0  # growth a brief already past `limit` may still take in one commit
    hard: float = (
        math.inf
    )  # a brief past `limit` never grows beyond this; one already beyond it never grows

    @abstractmethod
    def measure(self, text: str) -> int: ...

    @abstractmethod
    def explain(self, rel: str, now: int) -> str: ...

    def refusal(self, rel: str, before: str, after: str, moved: bool = False) -> str | None:
        was, now = self.measure(before), self.measure(after)
        return self.explain(rel, now) if now > self.ceiling(was, moved) else None

    def ceiling(self, was: int, moved: bool = False) -> float:
        """The most a commit may leave a brief measuring `was` at HEAD.

        A move takes its slack at any size, so a brief past `hard` can still be claimed or closed; any other
        edit stops at `hard`, so repeated small edits cannot creep a brief past it.
        """
        if was <= self.limit:
            return self.limit
        grown = was + self.slack
        return grown if moved else max(was, min(grown, self.hard))


class SizeCap(GrowthRule):
    limit = MAX_BRIEF_BYTES
    slack = OVER_CAP_SLACK
    hard = HARD_CEILING

    def measure(self, text: str) -> int:
        return len(text.encode())

    def explain(self, rel: str, now: int) -> str:
        return (
            f"{rel}: {now} bytes, over the {self.limit}-byte brief cap. Compact it to current state "
            f"(goal, criteria, state, next step); {COMPACT}."
        )


class SingleHandoff(GrowthRule):
    limit = 1

    def measure(self, text: str) -> int:
        return len(HANDOFF_HEADING.findall(text))

    def explain(self, rel: str, now: int) -> str:
        return f"{rel}: {now} '## Handoff' sections. Replace the earlier one in place; {COMPACT}."


RULES: tuple[GrowthRule, ...] = (SizeCap(), SingleHandoff())


@dataclass(frozen=True)
class Staged:
    """A brief the index adds, modifies or renames, with the path HEAD knew it by."""

    rel: str
    source: str

    @staticmethod
    def parse(fields: list[str]) -> list["Staged"]:
        """Read `git diff --name-status -z` output, where a rename carries its source path before its target."""
        found, i = [], 0
        while i < len(fields):
            renamed = fields[i].startswith(("R", "C"))
            source, rel = (fields[i + 1], fields[i + 2]) if renamed else (fields[i + 1],) * 2
            found.append(Staged(rel, source))
            i += 3 if renamed else 2
        return found

    @property
    def moved(self) -> bool:
        return self.rel != self.source

    @property
    def is_brief(self) -> bool:
        return self.rel.endswith(".md") and self.rel.count("/") == 1


@dataclass(frozen=True)
class Refusal:
    """Why a staged brief may not be committed as it stands."""

    staged: Staged
    message: str

    @property
    def brief_id(self) -> str:
        return pathlib.PurePath(self.staged.rel).stem


class BriefGrowth:
    """The staged briefs a commit would grow past a rule's limit."""

    def __init__(self, root: pathlib.Path, rules: tuple[GrowthRule, ...] = RULES):
        self.root = root
        self.rules = rules

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(self.root), *args],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
        )

    def _staged(self) -> list[Staged]:
        out = self._git(
            "diff",
            "-z",
            "--cached",
            "--relative",
            "--name-status",
            "--find-renames",
            "--diff-filter=AMR",
            "--",
            *TASK_DIRS,
        ).stdout
        return [s for s in Staged.parse([f for f in out.split("\0") if f]) if s.is_brief]

    def _text(self, spec: str) -> str:
        shown = self._git("show", spec)
        return shown.stdout if shown.returncode == 0 else ""

    def staged_growth(self) -> list[Refusal]:
        """One refusal per rule each staged brief breaks; HEAD's copy is the baseline, so shrinking always passes."""
        found = []
        for staged in self._staged():
            before, after = self._text(f"HEAD:{staged.source}"), self._text(f":{staged.rel}")
            found += [
                Refusal(staged, m)
                for r in self.rules
                if (m := r.refusal(staged.rel, before, after, staged.moved))
            ]
        return found

    def staged_refusals(self) -> list[str]:
        return [refusal.message for refusal in self.staged_growth()]
