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
from done_guard import criteria_count, unticked_criteria
from facts import lacks_evidence
from triage_questions import ANSWERED

LOGS = (
    "routed.jsonl",
    "closed.jsonl",
)  # a brief deleted from an open folder is accounted for by either
UNRECORDED = "unrecorded"
SUPERSEDED = "superseded"
QUESTION = "question"
EXPIRED = "expired"  # a question closed on its default, as against ANSWERED by her
# Only these two sections can say the work was done; Context may cite the PR that motivated it.
_SECTIONS = re.compile(
    r"^## (?:Success criteria|Execution log)[ \t]*\n(.*?)(?=^## |\Z)", re.M | re.S
)
_REFERENCE = re.compile(
    r"https?://github\.com/[\w.-]+/[\w.-]+/(?:pull|commit|issues)/\w+"
    r"|(?<![\w/.-])[\w.-]+/[\w.-]+#\d+"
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

    def exists(self, brief_id: str) -> bool:
        return brief_id in self._paths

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
        """True when the brief itself points at what was done, or at the brief that carries it."""
        read = self._read(brief_id)
        if read is None:
            return False
        text, fields = read
        return bool(
            fields.get("closed_evidence")
            or self._supersession_exists(brief_id, fields.get("superseded_by", ""))
            or self._all_criteria_ticked(text)
            or self._question_closed(fields)
            or _REFERENCE.search("\n".join(_SECTIONS.findall(text)))
            or not lacks_evidence(self.root, brief_id)
        )

    @staticmethod
    def _all_criteria_ticked(text: str) -> bool:
        """At least one success criterion and none left open: the ticks are the evidence."""
        return criteria_count(text) > 0 and not unticked_criteria(text)

    @staticmethod
    def _question_closed(fields: dict[str, str]) -> bool:
        """A question the store closed, answered or expired on its default; an open one has neither."""
        return (
            fields.get("type") == QUESTION
            and fields.get("outcome") in (ANSWERED, EXPIRED)
            and bool(fields.get("answered_at"))
        )

    def _supersession_exists(self, brief_id: str, value: str) -> bool:
        return any(t != brief_id and t in self._paths for t in _ID_TOKEN.findall(value))
