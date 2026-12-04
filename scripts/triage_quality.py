#!/usr/bin/env python3
"""
triage_quality.py: what a brief must be, beyond complete, before it leaves inbox/ for ready/.

The readiness gate asks only that goal, criteria and context are present. A brief that passes it can still
be a second copy of work already queued or done, check nothing, or belong to no project. Each of those is a
Defect with one Rule; a brief with a defect stays where it is, a duplicate is folded into its sibling by the
existing triage_close fold, and a brief the router places gains its `domain` before it is called ready.

Stdlib only.
"""

import dataclasses
import enum
import pathlib
import re
from collections.abc import Callable, Iterator, Mapping, Sequence

from fingerprint import normal_title
from readiness import criteria_marks, only_generic_criteria, raw_title, real_goal
from supersession import Successors, significant_tokens
from triage_brief import InboxBrief, load_folder
from triage_close import DONE, Move, Reason
from triage_collapse import stem
from triage_promote import Promotion
from triage_route import Outcome, Router, RouterPlan

SIBLING_FOLDERS = (
    DONE,
    "ready",
)  # later folders win, so an open sibling takes the merge before a finished one
HEAD_CHARS = 2048  # enough of a brief to hold its frontmatter title
DOMAIN = "domain"
_WORD = re.compile(r"[a-z0-9]+")


class Defect(enum.StrEnum):
    DUPLICATE = "duplicate"
    GENERIC = "generic-criteria"
    UNROUTED = "unrouted"


@dataclasses.dataclass(frozen=True)
class Goal:
    """The words of a brief's Goal; two goals are one piece of work when one holds every word of the other."""

    words: frozenset[str]

    @classmethod
    def of(cls, text: str) -> "Goal":
        return cls(frozenset(_WORD.findall(real_goal(text).lower())))

    def repeats(self, other: "Goal") -> bool:
        """A substituted word makes distinct work; an empty goal is a subset of any, so it repeats."""
        return self.words <= other.words or other.words <= self.words


@dataclasses.dataclass(frozen=True)
class Sibling:
    id: str
    folder: str
    path: pathlib.Path

    @property
    def goal(self) -> Goal:
        """Empty when the file moved after the folder was listed, which keeps the stem match a duplicate."""
        try:
            return Goal.of(self.path.read_text(encoding="utf-8", errors="replace"))
        except FileNotFoundError:
            return Goal(frozenset())


@dataclasses.dataclass(frozen=True)
class Siblings:
    """The briefs in ready/ and done/, found by id stem and by title."""

    by_stem: Mapping[str, Sibling]
    by_title: Mapping[str, Sibling]

    @classmethod
    def load(cls, root: pathlib.Path) -> "Siblings":
        by_stem: dict[str, Sibling] = {}
        by_title: dict[str, Sibling] = {}
        for folder in SIBLING_FOLDERS:
            for path in sorted((root / folder).glob("*.md")):
                sibling = Sibling(path.stem, folder, path)
                by_stem[stem(path.stem)] = sibling
                title = normal_title(raw_title(_head(path)))
                if title:
                    by_title[title] = sibling
        return cls(by_stem, by_title)

    def of(self, brief: InboxBrief, folder: str) -> Sibling | None:
        """The sibling this brief repeats; between two ready briefs only the later id repeats the earlier."""
        found = self.by_stem.get(stem(brief.id)) or self.by_title.get(normal_title(brief.title))
        if found is None or found.id == brief.id:
            return None
        older = found.folder == DONE or folder != "ready" or found.id < brief.id
        return found if older else None


def _head(path: pathlib.Path) -> str:
    with path.open(encoding="utf-8", errors="replace") as handle:
        return handle.read(HEAD_CHARS)


@dataclasses.dataclass(frozen=True)
class Finding:
    brief: InboxBrief
    folder: str
    defect: Defect
    detail: str
    sibling: Sibling | None = None

    @property
    def fold(self) -> Move | None:
        """The existing duplicate move that folds this brief into its sibling.

        None for any other defect, and for a repeat of a finished brief that lacks one of the repeat's
        criteria: closing it would lose that work, so it stays held.
        """
        if self.sibling is None or not self._carried:
            return None
        survivor_folder = self.sibling.folder if self.sibling.folder == DONE else ""
        return Move(
            self.brief.id,
            self.brief.title,
            self.folder,
            Reason.DUPLICATE,
            self.detail,
            self.sibling.id,
            survivor_folder,
        )

    @property
    def _carried(self) -> bool:
        """Whether the finished sibling holds each open criterion of this brief; an open sibling takes the merge."""
        if self.sibling is None or self.sibling.folder != DONE:
            return True
        wanted = [c for c, ticked in criteria_marks(self.brief.text) if not ticked]
        return not wanted or _holds(self.sibling.path, wanted)


def _holds(path: pathlib.Path, criteria: Sequence[str]) -> bool:
    successors = Successors((path,))
    tokens = significant_tokens(path.read_text())
    return all(successors.carries(c, tokens) for c in criteria)


Rule = Callable[[InboxBrief, str], Finding | None]


@dataclasses.dataclass(frozen=True)
class Vetted:
    passed: list[Promotion]
    held: list[Finding]

    @property
    def folds(self) -> list[Move]:
        return [m for f in self.held if (m := f.fold)]


@dataclasses.dataclass(frozen=True)
class Quality:
    """The quality rules, judged against the queue's other briefs and the router's plan.

    A router that is absent leaves `plan` None and the routing rule is skipped, so triage still runs
    on a machine without one. A brief the router has no view of matches no project and stays in the
    general queue; only one it is unsure between is a routing defect.
    """

    siblings: Siblings
    plan: RouterPlan | None = None

    @classmethod
    def open(cls, root: pathlib.Path, router: Router | None) -> "Quality":
        return cls(Siblings.load(root), router.plan() if router else None)

    @property
    def rules(self) -> tuple[Rule, ...]:
        return (self._duplicate, self._generic, self._unrouted)

    def finding(self, brief: InboxBrief, folder: str) -> Finding | None:
        return next(filter(None, (rule(brief, folder) for rule in self.rules)), None)

    def _duplicate(self, brief: InboxBrief, folder: str) -> Finding | None:
        sibling = self.siblings.of(brief, folder)
        if sibling is None or not Goal.of(brief.text).repeats(sibling.goal):
            return None
        detail = f"repeats {sibling.folder}/{sibling.id} by id stem or title and goal"
        return Finding(brief, folder, Defect.DUPLICATE, detail, sibling)

    def _generic(self, brief: InboxBrief, folder: str) -> Finding | None:
        if not only_generic_criteria(brief.text):
            return None
        return Finding(brief, folder, Defect.GENERIC, "every success criterion is generic")

    def _unrouted(self, brief: InboxBrief, folder: str) -> Finding | None:
        if brief.fields.get(DOMAIN) or self.plan is None:
            return None
        decision = self.plan.decide(brief)
        if decision is None or decision.outcome is Outcome.ROUTE:
            return None
        return Finding(brief, folder, Defect.UNROUTED, f"router unsure between {decision.named}")

    def routed(self, brief: InboxBrief) -> InboxBrief:
        """The brief with the `domain` the router gave it, if it had none."""
        placement = self.plan.moves.get(brief.id) if self.plan else None
        if brief.fields.get(DOMAIN) or placement is None:
            return brief
        return brief.with_field(DOMAIN, placement.project)

    def vet(self, promotions: Sequence[Promotion]) -> Vetted:
        """The promotions with no defect, each routed, and the findings for those held back."""
        passed: list[Promotion] = []
        held: list[Finding] = []
        for p in promotions:
            finding = self.finding(p.candidate, "inbox")
            if finding is None:
                passed.append(dataclasses.replace(p, candidate=self.routed(p.candidate)))
            else:
                held.append(finding)
        return Vetted(passed, held)

    def audit(self, briefs: Sequence[InboxBrief], folder: str) -> Iterator[Finding]:
        """Every defect among briefs already filed in `folder`."""
        return (f for b in briefs if (f := self.finding(b, folder)))


@dataclasses.dataclass(frozen=True)
class Rechecked:
    """The defects among the briefs already in ready/, and the folds that would settle the repeats."""

    checked: int
    findings: list[Finding]

    @property
    def counts(self) -> dict[Defect, int]:
        return {d: sum(1 for f in self.findings if f.defect is d) for d in Defect}

    @property
    def folds(self) -> list[Move]:
        return [m for f in self.findings if (m := f.fold)]

    def text(self, examples: int = 5) -> str:
        counts = ", ".join(f"{d} {n}" for d, n in self.counts.items())
        lines = [f"recheck of {self.checked} ready briefs: {counts}"]
        for defect in Defect:
            shown = [f for f in self.findings if f.defect is defect][:examples]
            lines += [f"  {f.brief.id}: {defect}: {f.detail}" for f in shown]
        return "\n".join(lines)


def recheck(root: pathlib.Path, router: Router | None) -> Rechecked:
    briefs = load_folder(root, "ready")
    return Rechecked(len(briefs), list(Quality.open(root, router).audit(briefs, "ready")))
