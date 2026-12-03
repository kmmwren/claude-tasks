"""
_brief_merge.py: three-way merge of one brief, frontmatter key by key and body by text.

A line merge cannot see that frontmatter is a set of keys: `merge=union` interleaves two versions of the
block into one with doubled keys, and a plain text merge conflicts on neighbouring keys. Here each key merges
alone: a key one side changed takes that side's value; list keys (tags, blocked_by, requirements, ...) take
base plus what either side added, minus what either side removed; a scalar both sides changed takes the
side with the later `updated`. `id` must agree. Anything else is a conflict, returned as a text merge with
conflict markers. The body merges as Execution-log appends (`_log_merge`), else as git merges text.
"""

import dataclasses
import pathlib
import re
import subprocess
import tempfile
from collections.abc import Mapping

from _log_merge import merge_log_appends
from _paths import strip_comment
from deps import REPEATABLE_KEYS, parse_list

LIST_KEYS = frozenset(
    {"tags", "blockers", "blocked_by", "blocks", "related", "requirements", "needs"}
)
ID_KEY = "id"
UPDATED_KEY = "updated"
_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---(?=\n|\Z)", re.DOTALL)
_KEY_LINE = re.compile(r"^([A-Za-z_][\w-]*):")

Fields = Mapping[str, tuple[str, ...]]  # key -> the raw text of each declaration of it, in order


@dataclasses.dataclass(frozen=True)
class Merged:
    text: str
    clean: bool  # False: `text` carries conflict markers, or an unmergeable frontmatter


@dataclasses.dataclass(frozen=True)
class Brief:
    """A brief split into its frontmatter declarations and everything after the closing `---`."""

    fields: Fields
    body: str

    @classmethod
    def parse(cls, text: str) -> "Brief | None":
        """The split brief, or None when it has no frontmatter block."""
        block = _FRONTMATTER.match(text)
        if block is None:
            return None
        fields: dict[str, list[str]] = {}
        key = ""
        for line in block.group(1).split("\n"):
            found = _KEY_LINE.match(line)
            key = found.group(1) if found else key
            if not key:
                return None  # text before the first key: not a block this merge understands
            if found:
                fields.setdefault(key, []).append(line)
            else:
                fields[key][-1] += "\n" + line
        return cls({k: tuple(v) for k, v in fields.items()}, text[block.end() :])

    def value(self, key: str) -> str:
        """A key's last declared value, comment and quotes dropped; empty when absent."""
        declared = self.fields.get(key, ())
        return strip_comment(declared[-1].partition(":")[2]) if declared else ""


def _render(fields: Fields, body: str) -> str:
    return "---\n" + "\n".join(line for lines in fields.values() for line in lines) + "\n---" + body


def _items(declared: tuple[str, ...]) -> list[str]:
    return parse_list(strip_comment(declared[0].partition(":")[2])) if declared else []


def _merge_list(
    key: str, base: tuple[str, ...], ours: tuple[str, ...], theirs: tuple[str, ...]
) -> tuple[str, ...]:
    """Base plus what either side added, minus what either side removed, ours first."""
    b, o, t = _items(base), _items(ours), _items(theirs)
    dropped = (set(b) - set(o)) | (set(b) - set(t))
    merged = [i for i in dict.fromkeys([*o, *t]) if i not in dropped]
    for side, items in ((ours, o), (theirs, t)):
        if items == merged:
            return side
    return (f"{key}: [{', '.join(merged)}]",)


def _merge_repeated(
    base: tuple[str, ...], ours: tuple[str, ...], theirs: tuple[str, ...]
) -> tuple[str, ...]:
    """Repeatable keys (`blocked_probe:`) merge as sets of declarations."""
    dropped = (set(base) - set(ours)) | (set(base) - set(theirs))
    return tuple(d for d in dict.fromkeys([*ours, *theirs]) if d not in dropped)


def _newer(ours: Brief, theirs: Brief) -> str | None:
    """Which side `updated` later, or None when they tie."""
    mine, other = ours.value(UPDATED_KEY), theirs.value(UPDATED_KEY)
    return None if mine == other else ("ours" if mine > other else "theirs")


def _merge_key(
    key: str, sides: tuple[tuple[str, ...], ...], newer: str | None
) -> tuple[str, ...] | None:
    """The merged declarations of one key, or None when the sides cannot be reconciled."""
    base, ours, theirs = sides
    if ours == theirs or theirs == base:
        return ours
    if ours == base:
        return theirs
    if key == ID_KEY:
        return None
    if key in REPEATABLE_KEYS:
        return _merge_repeated(base, ours, theirs)
    if len(ours) > 1 or len(theirs) > 1:
        return None  # a doubled key is already corrupt: no merge picks between the copies
    if key in LIST_KEYS:
        return _merge_list(key, base, ours, theirs)
    return {"ours": ours, "theirs": theirs}.get(newer or "")


def merge_frontmatter(base: Brief, ours: Brief, theirs: Brief) -> Fields | None:
    """The merged frontmatter, or None when `id` differs or a key cannot be reconciled."""
    if ours.value(ID_KEY) != theirs.value(ID_KEY):
        return None
    newer = _newer(ours, theirs)
    merged: dict[str, tuple[str, ...]] = {}
    for key in dict.fromkeys([*ours.fields, *theirs.fields, *base.fields]):
        sides = tuple(b.fields.get(key, ()) for b in (base, ours, theirs))
        declared = _merge_key(key, sides, newer)
        if declared is None:
            return None
        if declared:
            merged[key] = declared
    return merged


def _text_merge(base: str, ours: str, theirs: str) -> Merged:
    """git's own three-way text merge; the result carries conflict markers when it is not clean."""
    with tempfile.TemporaryDirectory() as scratch:
        paths = []
        for name, text in (("ours", ours), ("base", base), ("theirs", theirs)):
            path = pathlib.Path(scratch) / name
            path.write_text(text)
            paths.append(str(path))
        run = subprocess.run(
            ["git", "merge-file", "-p", "-L", "ours", "-L", "base", "-L", "theirs", *paths],
            capture_output=True,
            text=True,
        )
    if run.returncode < 0 or run.returncode > 127:
        raise RuntimeError(f"git merge-file failed: {run.stderr.strip()}")
    return Merged(run.stdout, run.returncode == 0)


def _merge_body(base: str, ours: str, theirs: str) -> Merged:
    if ours == theirs or theirs == base:
        return Merged(ours, True)
    if ours == base:
        return Merged(theirs, True)
    appended = merge_log_appends(base, ours, theirs)
    return Merged(appended, True) if appended is not None else _text_merge(base, ours, theirs)


def merge_briefs(base: str, ours: str, theirs: str) -> Merged:
    """`ours` and `theirs` merged onto `base`; `ours` is the side the merge runs on, `theirs` the one joining it."""
    parsed = tuple(Brief.parse(text) for text in (base, ours, theirs))
    b, o, t = parsed
    if b is None or o is None or t is None:
        return _text_merge(base, ours, theirs)
    fields = merge_frontmatter(b, o, t)
    if fields is None:
        return Merged(_text_merge(base, ours, theirs).text, False)
    body = _merge_body(b.body, o.body, t.body)
    return Merged(_render(fields, body.text), body.clean)
