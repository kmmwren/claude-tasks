"""done_guard: a brief in done/ has no open success criterion, and a brief in parked/ says why.

`transition.move_brief` refuses the move; `DoneBackstop` is the net under every other writer (a hand
`mv`, a script that writes done/ or parked/ directly): it returns a brief that skipped the rule to the
folder it came from before the commit that would publish it. A settled, superseded or won't-do brief has
every criterion ticked, so an unticked line in done/ is exactly the evidence that no check ran, and a
brief with no criteria needs a `closed_reason:` that stands without them. A parked brief needs the
`parked_reason:` that `move_brief` and `add_task.py --status parked` write. Stdlib only.
"""

import datetime
import itertools
import pathlib
import re
import subprocess
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import ClassVar

from _concurrency import atomic_write
from criteria import SECTION, criteria_lines
from deps import fm
from exit_basis import PARKED_REASON, claims_no_completion, has_closing_basis
from vendor_evidence import closing_problems

UNTICKED = re.compile(r"^\s*- \[ \]")
OPEN_BOX = re.compile(r"^(\s*- )\[ \](.*)$", re.M)
STATUS_LINE = re.compile(r"(?m)^status:.*$")
OPEN_FOLDERS = ("inbox", "ready", "in-progress", "blocked", "parked")
LOG_HEADING = "## Execution log"
SAME_NOTE = "same"


class UntickedCriteriaError(ValueError):
    """A brief cannot be marked done while its success criteria are still open."""

    def __init__(self, brief_id: str, lines: list[str]):
        self.lines = lines
        listing = "\n".join(f"  {ln.strip()}" for ln in lines)
        super().__init__(
            f"{brief_id!r} has {len(lines)} unticked success criteria; not moved to done:\n{listing}"
        )


class VendorEvidenceError(ValueError):
    """A brief resting on vendor data is not done without real-tenant counts, or while its error test only warns."""

    def __init__(self, brief_id: str, problems: list[str]):
        self.problems = problems
        listing = "\n".join(f"  {p}" for p in problems)
        super().__init__(f"{brief_id!r} lacks vendor evidence; not moved to done:\n{listing}")


class NoClosingBasisError(ValueError):
    """A brief with no criteria to tick and no stated reason has nothing that shows why it is done."""

    def __init__(self, brief_id: str):
        super().__init__(
            f"{brief_id!r} has no success criteria and no closing basis; not moved to done. "
            "Say why: --settle-with <evidence> (it was done), --superseded-by <id> (a successor "
            "carries it) or --wont-do <reason> (it will not be done)."
        )


def criteria_count(text: str) -> int:
    """How many `- [ ]` or `- [x]` lines the Success criteria section holds; 0 without the section."""
    return len(criteria_lines(text))


def unticked_criteria(text: str) -> list[str]:
    """The unticked `- [ ]` lines in the brief's Success criteria section, in order."""
    return [line for line in criteria_lines(text) if UNTICKED.match(line)]


def settle_criteria(text: str, note: str, only: Callable[[str], bool] | None = None) -> str:
    """Tick open Success criteria lines, appending `note`, for a brief whose work the world already settled.

    The first ticked line carries `note` and the rest say `(same)`, so a close costs one note however many
    criteria it ticks. `only` limits the ticking to the lines it accepts, for evidence that covers some
    criteria and not all.
    """
    section = SECTION.search(text)
    if not section:
        return text
    wanted = only or (lambda line: True)
    notes = itertools.chain([note], itertools.repeat(SAME_NOTE))

    def tick(box: re.Match[str]) -> str:
        return (
            f"{box.group(1)}[x]{box.group(2)} ({next(notes)})"
            if wanted(box.group(0))
            else box.group(0)
        )

    ticked = OPEN_BOX.sub(tick, section.group(1))
    return text[: section.start(1)] + ticked + text[section.end(1) :]


def _log_line(text: str, line: str) -> str:
    if LOG_HEADING in text:
        return text.rstrip("\n") + "\n" + line + "\n"
    return text.rstrip("\n") + f"\n\n{LOG_HEADING}\n\n" + line + "\n"


def _with_status(text: str, status: str) -> str:
    head, sep, rest = text.partition("\n---\n")
    return STATUS_LINE.sub(f"status: {status}", head, count=1) + sep + rest if sep else text


CLOSE_FIX = (
    "Close it with `transition.py move <id> done --settle-with <evidence>`, `--superseded-by <id>` "
    "or `--wont-do <reason>`."
)
VENDOR_FIX = (
    "Tick a `Real tenant:` criterion with `<vendor> <linked>/<total>` counts from a query on real data, "
    "set the named dbt test to severity error, or close it with --wont-do or --superseded-by."
)
PARK_FIX = (
    "Park it with `transition.py move <id> parked --reason <why> --revisit YYYY-MM-DD`, or file it "
    "with `add_task.py --status parked --reason <why> --revisit YYYY-MM-DD`."
)


@dataclass(frozen=True)
class Refusal:
    """Why a brief may not stay in a folder: what its log records, what the warning says, how to do it properly."""

    log: str
    warning: str
    fix: str


class ExitRule(ABC):
    """What a brief newly filed in `folder` must show; `fallback` takes one whose origin is unknown."""

    folder: ClassVar[str]
    fallback: ClassVar[str]

    @abstractmethod
    def refusal(self, text: str, root: pathlib.Path, path: pathlib.Path) -> Refusal | None:
        """None when the brief may stay, else why it may not; `root` is its queue and `path` its file, for the vendor checks."""


def _vendor_refusal(problems: list[str]) -> Refusal:
    count = len(problems)
    return Refusal(
        f"{count} vendor-evidence problems ({'; '.join(problems)})",
        f"{count} vendor-evidence problems",
        VENDOR_FIX,
    )


def _open_refusal(text: str) -> Refusal | None:
    """The refusal for a brief with open criteria, or none to tick, when no stated basis explains them."""
    if open_lines := unticked_criteria(text):
        names = "; ".join(ln.strip().removeprefix("- [ ]").strip() for ln in open_lines)
        count = len(open_lines)
        return Refusal(
            f"{count} success criteria still open ({names})",
            f"{count} open success criteria",
            CLOSE_FIX,
        )
    if criteria_count(text):
        return None
    why = "no success criteria and no closing basis"
    return Refusal(why, why, CLOSE_FIX)


class DoneRule(ExitRule):
    folder = "done"
    fallback = "ready"

    def refusal(self, text: str, root: pathlib.Path, path: pathlib.Path) -> Refusal | None:
        fields = fm(text)
        if claims_no_completion(fields):
            return None
        # An evidence close claims the work is done, so it owes the vendor evidence too.
        if problems := closing_problems(text, root, path):
            return _vendor_refusal(problems)
        # A close on stated evidence explains why its criteria stay unticked.
        return None if has_closing_basis(fields) else _open_refusal(text)


class ParkedRule(ExitRule):
    folder = "parked"
    fallback = "inbox"

    def refusal(self, text: str, root: pathlib.Path, path: pathlib.Path) -> Refusal | None:
        if fm(text).get(PARKED_REASON):
            return None
        return Refusal(f"no {PARKED_REASON}", f"no {PARKED_REASON}", PARK_FIX)


RULES: tuple[ExitRule, ...] = (DoneRule(), ParkedRule())


@dataclass(frozen=True)
class Reverted:
    """One brief the backstop returned to the folder it came from."""

    brief: str
    folder: str
    rule: ExitRule
    refusal: Refusal

    @property
    def warning(self) -> str:
        return (
            f"  (warning: {self.brief} was in {self.rule.folder}/ with {self.refusal.warning}; "
            f"returned to {self.folder}/ and noted in its Execution log. {self.refusal.fix})"
        )

    @property
    def log_line(self) -> str:
        return (
            f"done-guard: not {self.rule.folder}, {self.refusal.log}; "
            f"returned to {self.folder}/ before the commit."
        )


@dataclass(frozen=True)
class Refused:
    """One brief staged into done/ or parked/ without its basis, as the commit hook reports it."""

    rel: str
    rule: ExitRule
    refusal: Refusal

    @property
    def message(self) -> str:
        return f"{self.rel}: not {self.rule.folder}, {self.refusal.log}. {self.refusal.fix}"


class DoneBackstop:
    """Before a commit, move each brief newly filed in done/ or parked/ without its basis back where it came from."""

    def __init__(self, root: pathlib.Path, today: str | None = None):
        self.root = root
        self.today = today or datetime.date.today().isoformat()

    def _git(self, *args: str) -> list[str]:
        out = subprocess.run(
            ["git", "-C", str(self.root), *args], capture_output=True, text=True
        ).stdout
        return [p for p in out.split("\0") if p]

    def _staged_in(self, folder: str) -> set[str]:
        return {
            p
            for p in self._git(
                "diff",
                "-z",
                "--cached",
                "--relative",
                "--name-only",
                "--diff-filter=AR",
                "--",
                folder,
            )
            if p.endswith(".md") and p.count("/") == 1
        }

    def _new_in(self, folder: str) -> list[str]:
        """Briefs added or renamed into `folder` that HEAD does not hold: untracked, or staged as an add or rename."""
        untracked = self._git("ls-files", "-z", "--others", "--exclude-standard", "--", folder)
        loose = {p for p in untracked if p.endswith(".md") and p.count("/") == 1}
        return sorted(loose | self._staged_in(folder))

    def _staged_text(self, rel: str) -> str:
        """The brief as the commit will record it, which can differ from the working tree."""
        return subprocess.run(
            ["git", "-C", str(self.root), "show", f":{rel}"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    def staged_refusals(self) -> list[Refused]:
        """Each brief the index adds or renames into done/ or parked/ without its basis; the tree is left as it is."""
        found = ((rule, rel) for rule in RULES for rel in sorted(self._staged_in(rule.folder)))
        checked = (
            (rule, rel, rule.refusal(self._staged_text(rel), self.root, self.root / rel))
            for rule, rel in found
        )
        return [Refused(rel, rule, refusal) for rule, rel, refusal in checked if refusal]

    def _vacated(self, name: str, rule: ExitRule) -> str:
        """The open folder `name` was removed from (a deletion not yet committed), else the rule's fallback."""
        gone = {
            *self._git("ls-files", "-z", "--deleted"),
            *self._git("diff", "-z", "--cached", "--relative", "--name-only", "--diff-filter=D"),
        }
        origins = (f for f in OPEN_FOLDERS if f != rule.folder and f"{f}/{name}" in gone)
        return next(origins, rule.fallback)

    def _revert(self, rel: str, rule: ExitRule) -> Reverted | None:
        path = self.root / rel
        text = path.read_text()
        refusal = rule.refusal(text, self.root, path)
        if refusal is None:
            return None
        reverted = Reverted(path.stem, self._vacated(path.name, rule), rule, refusal)
        back = _with_status(text, reverted.folder)
        atomic_write(
            self.root / reverted.folder / path.name,
            _log_line(back, f"{self.today}: {reverted.log_line}"),
        )
        path.unlink()
        self._git("reset", "-q", "HEAD", "--", rel)
        return reverted

    def run(self, in_scope: Callable[[str], bool] = lambda rel: True) -> list[Reverted]:
        """Revert every in-scope brief filed without its basis and print one warning each; never raises on a bad file."""
        reverted = []
        for rule in RULES:
            for rel in filter(in_scope, self._new_in(rule.folder)):
                try:
                    found = self._revert(rel, rule)
                except (OSError, UnicodeDecodeError) as err:
                    print(f"  (warning: done-guard could not check {rel}: {err})")
                    continue
                if found:
                    print(found.warning)
                    reverted.append(found)
        return reverted


def scope_of(ids: Iterable[str], paths: Sequence[str]) -> Callable[[str], bool]:
    """Whether a done/ or parked/ path is part of the commit: a sweep (`.`) takes all, otherwise a named id or path."""
    wanted = set(ids)
    sweep = any(p in (".", "") for p in paths)
    return lambda rel: (
        sweep
        or pathlib.PurePath(rel).stem in wanted
        or any(rel == p or rel.startswith(p.rstrip("/") + "/") for p in paths)
    )
