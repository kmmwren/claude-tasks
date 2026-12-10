#!/usr/bin/env python3
"""
decision_consistency.py: find the open documents that still describe what a recorded decision replaced.

A decision names its nouns (the identifiers and phrases a contradicting brief would use) on a `**Nouns:**`
line, or in a `| Nouns | ... |` table row; backticked spans in its body are a floor. An open document must
either not name those nouns or cite the decision (file stem, slug or `D-NNN` id). A line
`Consistent with D-069: <why>` marks a document checked and left unchanged.

The matching is pure: a `Decision` and a `Corpus` of `Document`s in, `Finding`s out. check_deps.py feeds it the
queue's open briefs and a decisions directory; a host may build its own corpus (more folders, upstream copies).

  python scripts/decision_consistency.py <decision file> --roots <queue root> ... [--nouns a,b]
"""

import argparse
import dataclasses
import functools
import pathlib
import re
import sys
from collections import Counter
from collections.abc import Iterable, Sequence

OPEN_FOLDERS = ("inbox", "ready", "in-progress", "blocked", "parked")
# Shorter backticked spans are generic words: VERIFIED 2026-12-10, all 93 across 40 decisions (main, dt, live, ...).
MIN_FLOOR_NOUN = 5
# A noun in more open documents names a common tool: VERIFIED 2026-12-10, counts fall from 30 to 23 here.
MAX_DOCUMENTS_PER_NOUN = 25
# One shared noun is vocabulary, two is the decision's territory: VERIFIED 2026-12-10, 213 findings drop to 28.
MIN_NOUNS_PER_DOCUMENT = 2
RECORD_ID = re.compile(r"^D-\d+")
STEM_PREFIX = re.compile(r"^(?:\d{4}-\d{2}-\d{2}|D-\d+)-")
# A record retires itself on a `**Superseded by:**` line or a heading opening with "Superseded", optionally
# after "Update <date>:"; a heading that only mentions the word, or a fenced example, does not.
SUPERSEDED_LINE = re.compile(
    r"^(?:\*\*Superseded by:\*\*|#{2,}[ \t]+(?:Update\b[^:\n]*:[ \t]*)?Superseded\b)", re.I | re.M
)
NOUNS_LINE = re.compile(r"\*\*Nouns:\*\*[ \t]*(.+)", re.I)
NOUNS_ROW = re.compile(r"^\|[ \t]*Nouns[ \t]*\|[ \t]*(.+?)[ \t]*\|?[ \t]*$", re.I | re.M)
BACKTICKED = re.compile(r"`([^`\n]+)`")
FENCED = re.compile(r"```.*?```", re.S)
SEPARATORS = re.compile(r"[-_\s]+")
PLACEHOLDER = re.compile(r"[<>*]")


def squash(text: str) -> str:
    """Lowercase with `-`, `_` and whitespace as one separator, so `entity chain` matches `refresh-entity-chain`."""
    return SEPARATORS.sub(" ", text.lower()).strip()


class Phrase:
    """A noun or citation matched on word boundaries after squashing."""

    def __init__(self, text: str) -> None:
        self.text = text
        self._squashed = squash(text)
        self._pattern = re.compile(r"(?<![a-z0-9])" + re.escape(self._squashed) + r"(?![a-z0-9])")

    def in_text(self, text: str) -> bool:
        return self.in_squashed(squash(text))

    def in_squashed(self, squashed: str) -> bool:
        # The leading lookbehind defeats the regex literal-prefix scan, so a substring test rules most text out first.
        return self._squashed in squashed and bool(self._pattern.search(squashed))


def split_declared(raw: str) -> tuple[str, ...]:
    """Backticked spans when the line has any, else its comma or semicolon separated items."""
    items = BACKTICKED.findall(raw) or re.split(r"[,;]", raw)
    return tuple(item.strip() for item in items if item.strip())


def declared_nouns(text: str) -> tuple[str, ...]:
    found = [m.group(1) for pattern in (NOUNS_LINE, NOUNS_ROW) for m in pattern.finditer(text)]
    return tuple(noun for raw in found for noun in split_declared(raw))


def floor_nouns(text: str) -> tuple[str, ...]:
    spans = (s.strip() for s in BACKTICKED.findall(FENCED.sub("", text)))
    return tuple(s for s in spans if len(s) >= MIN_FLOOR_NOUN and not PLACEHOLDER.search(s))


def unique(items: Iterable[str]) -> tuple[str, ...]:
    """First spelling of each phrase, since `entity chain` and `entity-chain` match the same text."""
    first: dict[str, str] = {}
    for item in items:
        first.setdefault(squash(item), item)
    return tuple(first.values())


@dataclasses.dataclass(frozen=True)
class Decision:
    name: str
    nouns: tuple[str, ...]
    declared: bool
    superseded: bool = False

    @classmethod
    def from_text(cls, name: str, text: str, override: Sequence[str] = ()) -> "Decision":
        """`override` stands in for the file's own nouns, for a retro run against a decision that has none."""
        stem = pathlib.Path(name).stem
        if override:
            return cls(stem, unique(override), True)
        named = declared_nouns(text)
        nouns = unique([*named, *floor_nouns(text)])
        return cls(stem, nouns, bool(named), bool(SUPERSEDED_LINE.search(FENCED.sub("", text))))

    @classmethod
    def from_file(cls, path: pathlib.Path, override: Sequence[str] = ()) -> "Decision":
        return cls.from_text(
            path.name, path.read_text(encoding="utf-8", errors="replace"), override
        )

    @property
    def slug(self) -> str:
        return STEM_PREFIX.sub("", self.name)

    @property
    def record_id(self) -> str:
        match = RECORD_ID.match(self.name)
        return match.group(0) if match else ""

    @property
    def cite(self) -> str:
        """The shortest spelling a document can cite it by."""
        return self.record_id or self.name

    def citations(self) -> list[Phrase]:
        return [Phrase(c) for c in unique([self.name, self.slug, self.record_id]) if c]

    def cited_in(self, text: str) -> bool:
        return any(c.in_text(text) for c in self.citations())

    @property
    def nouns_required(self) -> int:
        """A decision naming one noun can still be contradicted, so the bar never exceeds what it names."""
        return min(MIN_NOUNS_PER_DOCUMENT, len(self.nouns))


def binding_decisions(directory: pathlib.Path) -> list[Decision]:
    """The decisions in `directory` that name their nouns and are not superseded, by file name.

    One that names no nouns has only its backticked floor, which flags too many unrelated documents to report.
    """
    found = (_readable_decision(path) for path in sorted(directory.glob("*.md")))
    return [d for d in found if d is not None and d.declared and not d.superseded]


def _readable_decision(path: pathlib.Path) -> Decision | None:
    try:
        return Decision.from_file(path)
    except OSError as e:
        print(f"decision_consistency: skipped unreadable {path}: {e.strerror}", file=sys.stderr)
        return None


@dataclasses.dataclass(frozen=True)
class Finding:
    path: pathlib.Path
    noun: str
    line: int


@dataclasses.dataclass(frozen=True)
class Document:
    """An open document: the working copy, and the upstream's copy when its checkout has an upstream."""

    path: pathlib.Path
    working: str
    upstream: str | None = None
    retired: bool = False

    @functools.cached_property
    def lines(self) -> tuple[str, ...]:
        """The working copy's lines, squashed once rather than for every noun of every decision."""
        return tuple(squash(line) for line in self.working.splitlines())

    @functools.cached_property
    def _searchable(self) -> str:
        return "\n".join(self.lines)

    @functools.cached_property
    def _citable(self) -> tuple[str, ...]:
        return tuple(squash(t) for t in (self.working, self.upstream) if t is not None)

    def cites(self, decision: Decision) -> bool:
        return any(c.in_squashed(t) for c in decision.citations() for t in self._citable)

    def first_line(self, noun: Phrase) -> int:
        """The 1-based line that first names the noun, or 0 when none does."""
        if not noun.in_squashed(self._searchable):
            return 0
        return next((i for i, line in enumerate(self.lines, 1) if noun.in_squashed(line)), 0)


class Corpus:
    """The open documents a decision is checked against."""

    def __init__(self, documents: Iterable[Document]) -> None:
        self._documents = sorted(documents, key=lambda d: d.path)

    def documents(self) -> list[Document]:
        return list(self._documents)


def queue_corpus(roots: Iterable[pathlib.Path]) -> Corpus:
    """The briefs in the open folders of each queue root; a brief that cannot be read is skipped."""
    documents: list[Document] = []
    for root in roots:
        for folder in OPEN_FOLDERS:
            for path in sorted((root / folder).glob("*.md")):
                try:
                    documents.append(
                        Document(path, path.read_text(encoding="utf-8", errors="replace"))
                    )
                except OSError:
                    continue
    return Corpus(documents)


def matches(decision: Decision, corpus: Corpus) -> list[Finding]:
    """The first line of each document naming one of the decision's nouns without citing the decision."""
    nouns = [Phrase(n) for n in decision.nouns]
    found: list[Finding] = []
    for doc in corpus.documents():
        if not (doc.retired or doc.cites(decision)):
            found += [Finding(doc.path, n.text, line) for n in nouns if (line := doc.first_line(n))]
    return found


def findings_for(decision: Decision, corpus: Corpus) -> list[Finding]:
    """The matches worth reporting: no broad noun, and enough nouns per document.

    Broad nouns go first, so a common tool never makes up a document's count. An edit after the decision
    does not clear a document, since an edit to another section leaves the contradiction standing; only a
    citation does.
    """
    found = matches(decision, corpus)
    broad = broad_nouns(found)
    by_path: dict[pathlib.Path, list[Finding]] = {}
    for f in found:
        if f.noun not in broad:
            by_path.setdefault(f.path, []).append(f)
    return [f for items in by_path.values() if len(items) >= decision.nouns_required for f in items]


def broad_nouns(findings: Sequence[Finding]) -> dict[str, int]:
    counts = Counter(f.noun for f in findings)
    return {noun: n for noun, n in counts.items() if n > MAX_DOCUMENTS_PER_NOUN}


def render(findings: Sequence[Finding]) -> str:
    by_path: dict[pathlib.Path, list[Finding]] = {}
    for f in findings:
        by_path.setdefault(f.path, []).append(f)
    return "\n".join(
        f"  {path}:{items[0].line} names " + ", ".join(f"`{i.noun}`" for i in items)
        for path, items in by_path.items()
    )


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="List open briefs that name a decision's nouns without citing it."
    )
    ap.add_argument("decision", type=pathlib.Path)
    ap.add_argument(
        "--nouns", default="", help="comma separated nouns, used in place of the file's Nouns line"
    )
    ap.add_argument("--roots", nargs="+", required=True, type=pathlib.Path, help="queue roots")
    args = ap.parse_args(argv)
    decision = Decision.from_file(args.decision, split_declared(args.nouns))
    found = findings_for(decision, queue_corpus(args.roots))
    state = "declared" if decision.declared else "floor only, no Nouns line"
    print(f"{decision.name}: {len(decision.nouns)} nouns ({state})")
    print(render(found) or "  no open brief names them without citing the decision")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())  # pragma: no cover
