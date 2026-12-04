#!/usr/bin/env python3
"""
fingerprint.py — the normalised identity of a brief: its title plus the sources it cites.

Two captures of one task share a fingerprint whatever their casing, punctuation or whether a PR is
written as a URL or `owner/repo#N`. A same title citing different sources is a different task, so
it does not match. add_task.py refuses or merges on a match; triage marks the later briefs as
duplicates of the first.

Stdlib only.
"""

import dataclasses
import pathlib
import re
from collections.abc import Iterable, Iterator

from deps import fm, parse_list, read_briefs
from readiness import EXECUTION_LOG, raw_title
from slack_links import is_thread_key, permalink_key
from triage_brief import FRONTMATTER, UNCHECKED
from triage_sources import GH_ISSUE, cited_sources

ACTIVE_FOLDERS = ("inbox", "ready", "in-progress", "blocked", "parked")


def normal_title(title: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", title.casefold()))


def canonical_source(source: str) -> str:
    """A PR or issue as `owner/repo#N`, a Slack permalink as its thread key, any other reference without a trailing slash."""
    if m := GH_ISSUE.fullmatch(source):
        return f"{m[1]}#{m[2]}".lower()
    if key := permalink_key(source):
        return key
    return source.rstrip("/")


def authored_body(text: str) -> str:
    """The brief without its frontmatter and its execution log, which only records which tool filed it."""
    m = FRONTMATTER.match(text)
    return EXECUTION_LOG.sub("", text[m.end() :] if m else text)


@dataclasses.dataclass(frozen=True)
class Fingerprint:
    title: str
    sources: frozenset[str]

    @classmethod
    def of_text(cls, text: str) -> "Fingerprint":
        title = raw_title(text)
        sources = cited_sources(f"{title}\n{authored_body(text)}")
        return cls(normal_title(title), frozenset(map(canonical_source, sources)))


@dataclasses.dataclass(frozen=True)
class Located:
    id: str
    folder: str
    path: pathlib.Path
    root: pathlib.Path
    created: str
    unchecked: bool = False

    @property
    def awaiting_check(self) -> bool:
        """A ready/ brief a capture filed there, whose dedup has not yet run."""
        return self.folder == "ready" and self.unchecked

    @property
    def rank(self) -> tuple[bool, bool, str, str]:
        """Briefs past the inbox come first, checked ones ahead of unchecked, then the earliest filed."""
        return self.folder == "inbox", self.unchecked, self.created, self.id


def active_briefs(root: pathlib.Path) -> Iterator[tuple[Located, str]]:
    """Each active brief in `root` with its text."""
    for folder in ACTIVE_FOLDERS:
        for path, text in read_briefs(root / folder):
            fields = fm(text)
            created, unchecked = fields.get("created", ""), bool(fields.get(UNCHECKED))
            yield Located(path.stem, folder, path, root, created, unchecked), text


def index(root: pathlib.Path) -> dict[Fingerprint, list[Located]]:
    """Every active brief grouped by fingerprint, the one to keep first in each group."""
    groups: dict[Fingerprint, list[Located]] = {}
    for where, text in active_briefs(root):
        groups.setdefault(Fingerprint.of_text(text), []).append(where)
    return {fp: sorted(members, key=lambda m: m.rank) for fp, members in groups.items()}


def find_duplicate(root: pathlib.Path, fingerprint: Fingerprint) -> Located | None:
    """The brief a new capture with this fingerprint repeats, if any."""
    return next(iter(index(root).get(fingerprint, [])), None)


def thread_keys(tags: Iterable[str]) -> frozenset[str]:
    return frozenset(filter(is_thread_key, tags))


def find_thread(roots: Iterable[pathlib.Path], keys: frozenset[str]) -> Located | None:
    """The active brief carrying a Slack thread key in the first of `roots` that holds one, as the key is the thread's one identity whatever the title or queue."""
    for root in roots if keys else ():
        held = [
            where
            for where, text in active_briefs(root)
            if keys & set(parse_list(fm(text).get("tags", "")))
        ]
        if held:
            return min(held, key=lambda m: m.rank)
    return None
