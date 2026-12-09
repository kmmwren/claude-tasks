#!/usr/bin/env python3
"""
triage_brief.py — an inbox brief as the triage sees it: its text plus the facts derived from it.

Edits return a new InboxBrief, so a candidate can be checked against the readiness gate
before anything touches disk.

Stdlib only.
"""

import dataclasses
import functools
import hashlib
import pathlib
import re

from deps import fm, parse_list, read_briefs
from readiness import EXECUTION_LOG, brief_missing_fields, raw_title, section
from transition import set_field
from triage_sources import cited_sources

GENERATED_BY = "inbox-triage"
UNCHECKED = "unchecked"
NOTES = "Notes / open questions"
NO_NOTES = frozenset({"", "_none_"})
FRONTMATTER = re.compile(r"(---\n)(.*?)(\n---)", re.DOTALL)


@dataclasses.dataclass(frozen=True)
class InboxBrief:
    path: pathlib.Path
    text: str

    @property
    def id(self) -> str:
        return self.path.stem

    @functools.cached_property
    def fields(self) -> dict[str, str]:
        return fm(self.text)

    @property
    def unchecked(self) -> bool:
        """Filed straight to ready/ by a capture, so the dedup and done checks have not yet run on it."""
        return bool(self.fields.get(UNCHECKED))

    @functools.cached_property
    def digest(self) -> str:
        """Identifies this text, so a classification can tell whether the brief changed since."""
        return hashlib.sha256(self.text.encode()).hexdigest()

    @property
    def structured(self) -> bool:
        """Filed through add_task with frontmatter, as opposed to a raw capture the enrich skill has yet to shape."""
        return bool(FRONTMATTER.match(self.text)) and bool(raw_title(self.text))

    @classmethod
    def read(cls, path: pathlib.Path) -> "InboxBrief | None":
        """None for a brief moved or closed since it was listed: another writer's move is not a failure."""
        try:
            return cls(path, path.read_text(errors="replace"))
        except FileNotFoundError:
            return None

    @property
    def status(self) -> str:
        """The lifecycle folder the brief sits in."""
        return self.path.parent.name

    @property
    def title(self) -> str:
        return raw_title(self.text) or self.id

    @property
    def headline(self) -> str:
        """What names the brief: its id (the file name), title and tags."""
        return f"{self.id} {self.title} {' '.join(self.tags)}"

    @property
    def tags(self) -> tuple[str, ...]:
        return tuple(sorted(parse_list(self.fields.get("tags", ""))))

    @functools.cached_property
    def missing(self) -> list[str]:
        return brief_missing_fields(self.text)

    @property
    def context(self) -> str:
        return section(self.text, "Context")

    @functools.cached_property
    def sources(self) -> set[str]:
        """Sources the brief's author cited; the execution log only records which tool filed it."""
        return cited_sources(EXECUTION_LOG.sub("", self.text))

    def with_field(self, key: str, value: str) -> "InboxBrief":
        """This brief with frontmatter `key: value` set."""
        text = FRONTMATTER.sub(
            lambda m: m.group(1) + set_field(m.group(2), key, value) + m.group(3),
            self.text,
            count=1,
        )
        return dataclasses.replace(self, text=text)

    def without_field(self, key: str) -> "InboxBrief":
        """This brief with the frontmatter line for `key` removed."""
        line = re.compile(rf"(?m)^{re.escape(key)}:.*\n?")
        text = FRONTMATTER.sub(
            lambda m: m.group(1) + line.sub("", m.group(2)) + m.group(3), self.text, count=1
        )
        return dataclasses.replace(self, text=text)

    def with_section(self, name: str, body: str) -> "InboxBrief":
        """This brief with the `## name` section's body replaced, marked as generated."""
        pattern = re.compile(
            rf"(^##[ \t]+{re.escape(name)}[ \t]*\n).*?(?=^##\s|\Z)", re.DOTALL | re.MULTILINE
        )
        text, found = pattern.subn(
            lambda m: f"{m.group(1)}\n{body.strip()}\n\n", self.text, count=1
        )
        text = text if found else self.text.rstrip("\n") + f"\n\n## {name}\n\n{body.strip()}\n"
        return dataclasses.replace(self, text=text).with_field("generated-by", GENERATED_BY)

    @property
    def notes(self) -> str:
        return section(self.text, NOTES).strip()

    def with_note(self, line: str) -> "InboxBrief":
        """This brief with `line` added to its notes, unless they already say it."""
        if line in self.notes:
            return self
        kept = "" if self.notes in NO_NOTES else f"{self.notes}\n"
        return self.with_section(NOTES, kept + line)


def load_folder(root: pathlib.Path, folder: str) -> list[InboxBrief]:
    """Every structured brief in root/folder, in id order; raw captures are left for the enrich skill."""
    briefs = (InboxBrief(f, text) for f, text in read_briefs(root / folder))
    return [b for b in briefs if b.structured]


def _oldest_first(brief: InboxBrief) -> tuple[str, str]:
    """Sort key: `created:` (ISO dates sort as text; none sorts first, its age being unknown), then file name."""
    return brief.fields.get("created", ""), brief.path.name


def load_inbox(root: pathlib.Path) -> list[InboxBrief]:
    """Every structured inbox brief, oldest first, so a `--limit` or an out-of-capacity cut falls on the newest."""
    return sorted(load_folder(root, "inbox"), key=_oldest_first)
