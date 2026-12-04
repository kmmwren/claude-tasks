"""
drain_evidence: what the queue's briefs and logs say about a move drain.py found in git history.

A move is only a line in a commit; whether it is real work or housekeeping is in the brief as it is
now (it may have moved on since) and in the routing and closing logs. Reading the brief where it is
now is why a brief's `closed_reason`, evidence and supersession are judged from its current path.
Stdlib only.
"""

import _compat  # noqa: F401  - version guard; must run before the imports and annotations below

# isort: split
import json
import pathlib
import re

from _paths import TASK_DIRS, warn
from deps import fm
from exit_basis import CLOSED_REASON, CRITERIA_BASIS
from facts import lacks_evidence
from readiness import section
from triage_questions import ANSWERED

LOGS = (
    "routed.jsonl",
    "closed.jsonl",
)  # a brief deleted from an open folder is accounted for by either
UNRECORDED = "unrecorded"
SUPERSEDED = "superseded"
# Only these sections can say the work was done; Context and Evidence describe the problem.
_SECTIONS = re.compile(
    r"^## (?:Success criteria|Execution log|Log|Resolution|Outcome|Done)[ \t]*\n(.*?)(?=^## |\Z)",
    re.M | re.S,
)
_REFERENCE = re.compile(
    r"https?://github\.com/[\w.-]+/[\w.-]+/(?:pull|commit|issues)/\w+"
    r"|(?<![\w.-])[\w.-]+#\d+"  # repo#N and owner/repo#N
    # a commit sha, bare or after repo@; needing a digit and a letter keeps words and numbers out
    r"|(?<![\w.-])(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}(?![\w-]|\.\w)"
    r"|(?<![\w/.:-])~?/?[\w.-]+(?:/[\w.-]+)+\.\w{1,5}\b"  # a repo-relative file path
)
# A fold names the brief that carries the work: "collapsed into X", "superseded by project:X".
_FOLD = re.compile(
    r"(?:collapsed into|superseded by|duplicate of|folded into|carried to)[:\s`'\"*\[(]+"
    r"(?:([\w-]+):)?([\w-]+)",
    re.I,
)
# These closed_reason labels only name a basis; the evidence, successor or reason they promise is checked apart.
_LABEL_ONLY = frozenset({"evidence", "superseded", "wont-do", CRITERIA_BASIS})
DONE = "done"
EXPIRED = "expired"
# The store outcomes for a question that closed on its default, as against ANSWERED by her.
ON_DEFAULT = frozenset({EXPIRED, "decided"})
# questions_store.NO_DEFAULT: what an expired question holds when it named no default answer.
NO_DEFAULT = (
    "No answer yet: do not take the step this asks about; carry on with the rest of the work."
)
_ID_TOKEN = re.compile(r"[^\s,\[\]'\"]+")


class DrainError(Exception):
    """The queue's history or files could not be read."""


def recorded_ids(root: pathlib.Path) -> set[str]:
    """Every brief id the routing or closing log names; an unreadable row is skipped with a warning."""
    ids: set[str] = set()
    for name in LOGS:
        path = root / name
        if not path.exists():
            continue
        try:
            lines = path.read_text(errors="replace").splitlines()
        except OSError as e:
            raise DrainError(f"cannot read {path}: {e}") from e
        for number, line in enumerate(filter(str.strip, lines), 1):
            try:
                ids.add(str(json.loads(line)["id"]))
            except (ValueError, KeyError, TypeError):
                warn(f"{name} row {number} is unreadable and is skipped", "drain")
    return ids


class Briefs:
    """The briefs as they are now, found by id across every state folder and read at most once."""

    def __init__(self, root: pathlib.Path) -> None:
        self.root = root
        self._paths = {p.stem: p for folder in TASK_DIRS for p in (root / folder).glob("*.md")}
        self._fields: dict[str, tuple[str, dict[str, str]] | None] = {}
        self.recorded = recorded_ids(root)

    def exists(self, brief_id: str) -> bool:
        return brief_id in self._paths

    def left_done(self, brief_id: str) -> bool:
        """True when the brief is now outside done/: it was reopened, so its move to done was not a close."""
        path = self._paths.get(brief_id)
        return path is not None and path.parent.name != DONE

    def _read(self, brief_id: str) -> tuple[str, dict[str, str]] | None:
        if brief_id not in self._fields:
            path = self._paths.get(brief_id)
            self._fields[brief_id] = self._load(path) if path else None
        return self._fields[brief_id]

    @staticmethod
    def _load(path: pathlib.Path) -> tuple[str, dict[str, str]]:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise DrainError(f"cannot read {path}: {e}") from e
        return text, fm(text)

    def basis(self, brief_id: str) -> str:
        """Why the brief was closed: its `closed_reason`, `superseded` when only `superseded_by` says so."""
        read = self._read(brief_id)
        fields = read[1] if read else {}
        if fields.get("closed_reason"):
            return fields["closed_reason"]
        return SUPERSEDED if fields.get("superseded_by") else UNRECORDED

    def has_reference(self, brief_id: str) -> bool:
        """True when the brief, or a log about it, points at what was done or at the brief carrying it."""
        if brief_id in self.recorded:
            return True
        read = self._read(brief_id)
        if read is None:
            return False
        text, fields = read
        cited = "\n".join(_SECTIONS.findall(text))
        return bool(
            fields.get("closed_evidence")
            or fields.get(CLOSED_REASON, "") not in ("", *_LABEL_ONLY)
            or self._answered(text, fields)
            or self._supersession_exists(brief_id, fields.get("superseded_by", ""))
            or _REFERENCE.search(cited)
            or self._fold_exists(brief_id, cited)
            or not lacks_evidence(self.root, brief_id)
        )

    def expired_unanswered(self, brief_id: str) -> bool:
        """True for a question closed on its default with no default answer: no work was claimed, none gamed."""
        read = self._read(brief_id)
        return read is not None and read[1].get("outcome") in ON_DEFAULT and _no_answer(read[0])

    @staticmethod
    def _answered(text: str, fields: dict[str, str]) -> bool:
        """A question closed on its default counts as answered only when a real default answer stood."""
        outcome = fields.get("outcome")
        return outcome == ANSWERED or (outcome in ON_DEFAULT and not _no_answer(text))

    def _fold_exists(self, brief_id: str, text: str) -> bool:
        """True when the log names another brief that carries the work (in any queue when `project:`)."""
        return any(
            project or self._carries(brief_id, target) for project, target in _FOLD.findall(text)
        )

    def _carries(self, brief_id: str, target: str) -> bool:
        """True when `target` is another brief, in a state folder or routed away, that can carry the work."""
        return target != brief_id and (target in self._paths or self._routed(target))

    def _routed(self, brief_id: str) -> bool:
        """A routed brief leaves a pointer stub in routed/, which is not a state folder."""
        return (self.root / "routed" / f"{brief_id}.md").exists()

    def _supersession_exists(self, brief_id: str, value: str) -> bool:
        return any(self._carries(brief_id, t) for t in _ID_TOKEN.findall(value))


def _no_answer(text: str) -> bool:
    return " ".join(section(text, "Answer").split()) in ("", NO_DEFAULT)
