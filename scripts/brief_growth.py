"""brief_growth.py: refuse a commit that grows a brief past what a resuming session can afford to read.

A brief holds current state and git holds its history, so a brief over a limit is compacted, never committed
bigger. Only growth is refused: a brief already over a limit may always shrink or move. Stdlib only.
"""

import pathlib
import re
import subprocess
from abc import ABC, abstractmethod
from dataclasses import dataclass

from _paths import TASK_DIRS

# assumed: a resuming session reads its briefs whole; past this a few of them fill the context before any work starts.
MAX_BRIEF_BYTES = 16 * 1024
HANDOFF_HEADING = re.compile(r"^## Handoff\b", re.MULTILINE)
COMPACT = "git keeps the history, so cite the sha instead of pasting it"


class GrowthRule(ABC):
    """One measure of a brief that a commit may not push past its limit."""

    limit: int

    @abstractmethod
    def measure(self, text: str) -> int: ...

    @abstractmethod
    def explain(self, rel: str, now: int) -> str: ...

    def refusal(self, rel: str, before: str, after: str) -> str | None:
        now = self.measure(after)
        grew_past = now > self.limit and now > self.measure(before)
        return self.explain(rel, now) if grew_past else None


class SizeCap(GrowthRule):
    limit = MAX_BRIEF_BYTES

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
    def is_brief(self) -> bool:
        return self.rel.endswith(".md") and self.rel.count("/") == 1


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

    def staged_refusals(self) -> list[str]:
        """One message per rule each staged brief breaks; HEAD's copy is the baseline, so shrinking always passes."""
        pairs = (
            (s.rel, self._text(f"HEAD:{s.source}"), self._text(f":{s.rel}")) for s in self._staged()
        )
        found = (
            rule.refusal(rel, before, after) for rel, before, after in pairs for rule in self.rules
        )
        return [message for message in found if message]
