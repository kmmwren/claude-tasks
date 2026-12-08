"""dbt_severity: whether a dbt test can fail the build, read from a checkout's files without running dbt.

A singular test is a `.sql` file under the project's `test-paths`; a generic one is a yml entry. Its severity is the
test's own `config(severity=...)`, else the nearest `+severity:` in `dbt_project.yml`, else error. A project's
`target/manifest.json`, when dbt has written one, is one more definition, so a layout the text reader misses still warns.
Stdlib only.
"""

import itertools
import json
import os
import pathlib
import re
from collections.abc import Iterator
from dataclasses import dataclass
from enum import Enum
from functools import cached_property

from _paths import warn


class Severity(Enum):
    WARN = "warn"
    ERROR = "error"


SKIP_DIRS = frozenset({".git", "node_modules", "target", "dbt_packages", ".venv", "venv"})
SINGULAR_CONFIG = re.compile(r"config\s*\((.*?)\)\s*\}\}", re.S)
SINGULAR_SEVERITY = re.compile(r"severity\s*=\s*['\"](\w+)['\"]")
YAML_SEVERITY = re.compile(
    r"(?:^\s*-?\s*|[{,]\s*)['\"]?\+?severity['\"]?:\s*['\"]?(warn|error)\b", re.M | re.I
)
PROJECT_NAME = re.compile(r"^name:\s*['\"]?([^'\"\s#]+)", re.M)
PROJECT_TESTS_KEYS = ("tests", "data_tests")
TEST_PATHS = re.compile(r"^test-paths:[ \t]*(.*(?:\n(?:[ \t]+|-).*)*)", re.M)
PATH_NAME = re.compile(r"[\w./][\w./-]*")
DEFAULT_TEST_PATHS = ("tests",)
MANIFEST = ("target", "manifest.json")


def _severity(word: str) -> Severity:
    return Severity.WARN if word.lower() == "warn" else Severity.ERROR


def _manifest_severities(path: pathlib.Path) -> dict[str, list[Severity]]:
    """Every severity dbt resolved for each test name at its last parse; an absent manifest is empty, an unreadable one warns."""
    try:
        nodes = json.loads(path.read_text()).get("nodes", {})
        tests = (n for n in nodes.values() if n.get("resource_type") == "test")
        found: dict[str, list[Severity]] = {}
        for n in tests:
            found.setdefault(n["name"], []).append(
                _severity(str(n.get("config", {}).get("severity")))
            )
        return found
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, AttributeError, KeyError, TypeError) as e:
        warn(f"cannot read {path} ({e}); using the yml and sql files only", "dbt_severity")
        return {}


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


@dataclass(frozen=True)
class ProjectDefault:
    """One `+severity:` under a dbt_project.yml tests section, and the path keys it applies beneath."""

    keys: tuple[str, ...]
    severity: Severity

    def covers(self, directories: tuple[str, ...]) -> bool:
        n = len(self.keys)
        return any(directories[i : i + n] == self.keys for i in range(len(directories) - n + 1))


def _entries(text: str) -> Iterator[tuple[int, str, str]]:
    """Each `key: value` line of a YAML file as (indent, key, unquoted value), comments dropped."""
    for raw in text.splitlines():
        line = raw.split("#")[0].rstrip()
        key, sep, value = line.strip().partition(":")
        if line.strip() and sep:
            yield _indent(line), key, value.strip().strip("'\"")


def _paths(text: str) -> Iterator[tuple[str, tuple[str, ...], str, str]]:
    """Each nested `key: value` line with its top-level section and the keys it sits under."""
    stack: list[tuple[int, str]] = []
    top = ""
    for indent, key, value in _entries(text):
        if indent == 0:
            top, stack = key, []
            continue
        while stack and stack[-1][0] >= indent:
            stack.pop()
        yield top, tuple(k for _, k in stack), key, value
        if not value:
            stack.append((indent, key))


def _project_defaults(text: str, project_name: str) -> list[ProjectDefault]:
    return [
        ProjectDefault(tuple(k for k in path if k != project_name), _severity(value))
        for top, path, key, value in _paths(text)
        if top in PROJECT_TESTS_KEYS
        and key.lstrip("+") == "severity"
        and value.lower() in ("warn", "error")
    ]


def _test_paths(text: str) -> tuple[str, ...]:
    found = TEST_PATHS.search(text)
    names = PATH_NAME.findall(re.sub(r"#.*", "", found.group(1))) if found else []
    return tuple(names) or DEFAULT_TEST_PATHS


@dataclass(frozen=True)
class DbtProject:
    root: pathlib.Path
    defaults: tuple[ProjectDefault, ...]
    test_paths: tuple[str, ...] = DEFAULT_TEST_PATHS

    @classmethod
    def parse(cls, path: pathlib.Path, text: str) -> "DbtProject":
        name = PROJECT_NAME.search(text)
        defaults = tuple(_project_defaults(text, name.group(1) if name else ""))
        return cls(path.parent, defaults, _test_paths(text))

    def default_for(self, file: pathlib.Path) -> Severity | None:
        directories = file.relative_to(self.root).parts[:-1]
        covering = [d for d in self.defaults if d.covers(directories)]
        return max(covering, key=lambda d: len(d.keys)).severity if covering else None

    def holds_test(self, file: pathlib.Path) -> bool:
        return any(file.is_relative_to(self.root / p) for p in self.test_paths)


def _owner(lines: list[str], at: int) -> int:
    if lines[at].lstrip().startswith("-"):
        return at
    shallower = (
        j
        for j in range(at - 1, -1, -1)
        if lines[j].strip() and _indent(lines[j]) < _indent(lines[at])
    )
    return next(shallower, at)


def _parent(lines: list[str], at: int) -> int | None:
    """The line holding line `at`; a list item may sit at its parent key's own indent."""
    level = _indent(lines[at])
    item = lines[at].lstrip().startswith("-")
    for j in range(at - 1, -1, -1):
        text = lines[j].lstrip()
        if not text or text.startswith("#"):
            continue
        if _indent(lines[j]) < level or (item and _indent(lines[j]) == level and text[0] != "-"):
            return j
    return None


def _key(line: str) -> str:
    return line.strip().lstrip("-").strip().partition(":")[0].strip("'\"")


def _under_tests(lines: list[str], at: int) -> bool:
    """Whether line `at` sits beneath a `tests:` or `data_tests:` key, so a model or column of the same name is not a test."""
    parent = _parent(lines, at)
    while parent is not None and _key(lines[parent]) not in PROJECT_TESTS_KEYS:
        parent = _parent(lines, parent)
    return parent is not None


def _owner_block(lines: list[str], at: int) -> list[str]:
    """The YAML list item or mapping that the line `at` belongs to, from its owner line to the next sibling."""
    owner = _owner(lines, at)
    base = _indent(lines[owner])
    inside = itertools.takewhile(
        lambda ln: not ln.strip() or ln.lstrip().startswith("#") or _indent(ln) > base,
        lines[owner + 1 :],
    )
    return [lines[owner], *inside]


@dataclass(frozen=True)
class DbtRepo:
    """The dbt tests a checkout defines, read from its files (no dbt run), with their effective severity."""

    root: pathlib.Path

    @cached_property
    def _files(self) -> dict[str, list[pathlib.Path]]:
        by_suffix: dict[str, list[pathlib.Path]] = {".sql": [], ".yml": [], ".yaml": []}
        for here, dirs, names in os.walk(self.root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for name in names:
                if (suffix := pathlib.Path(name).suffix) in by_suffix:
                    by_suffix[suffix].append(pathlib.Path(here, name))
        return by_suffix

    @cached_property
    def _texts(self) -> dict[pathlib.Path, str | None]:
        return {}

    def _text(self, path: pathlib.Path) -> str | None:
        """The file's text, read once; an unreadable file warns, is skipped and reads as None."""
        if path not in self._texts:
            try:
                self._texts[path] = path.read_text(errors="replace")
            except OSError as e:
                warn(f"cannot read {path} ({e.strerror or e}); skipping it", "dbt_severity")
                self._texts[path] = None
        return self._texts[path]

    @cached_property
    def _projects(self) -> list[DbtProject]:
        found = (p for p in self._files[".yml"] if p.name == "dbt_project.yml")
        texts = ((p, self._text(p)) for p in found)
        projects = (DbtProject.parse(p, text) for p, text in texts if text is not None)
        return sorted(projects, key=lambda p: len(p.root.parts))

    @cached_property
    def _manifests(self) -> list[dict[str, list[Severity]]]:
        return [_manifest_severities(p.root.joinpath(*MANIFEST)) for p in self._projects]

    @property
    def is_dbt(self) -> bool:
        """Whether the checkout holds a dbt project; without one no test in it has a dbt severity."""
        return bool(self._projects)

    def _default(self, file: pathlib.Path) -> Severity | None:
        owners = [p for p in self._projects if file.is_relative_to(p.root)]
        return owners[-1].default_for(file) if owners else None

    def _or_default(self, file: pathlib.Path, word: re.Match[str] | None) -> Severity:
        return _severity(word.group(1)) if word else self._default(file) or Severity.ERROR

    def _singular(self, name: str) -> list[Severity]:
        in_tests = (p for p in self._files[".sql"] if any(d.holds_test(p) for d in self._projects))
        out = []
        for path in (p for p in in_tests if p.stem == name):
            if (text := self._text(path)) is None:
                continue
            config = SINGULAR_CONFIG.search(text)
            word = SINGULAR_SEVERITY.search(config.group(1)) if config else None
            out.append(self._or_default(path, word))
        return out

    def _declared(self, name: str) -> list[Severity]:
        entry = re.compile(rf"^\s*-?\s*(?:name:\s*)?['\"]?{re.escape(name)}['\"]?\s*(?::.*)?$")
        out = []
        for path in (*self._files[".yml"], *self._files[".yaml"]):
            if (text := self._text(path)) is None:
                continue
            lines = text.splitlines()
            matched = (i for i, line in enumerate(lines) if entry.match(line))
            for at in (i for i in matched if _under_tests(lines, i)):
                block = "\n".join(_owner_block(lines, at))
                out.append(self._or_default(path, YAML_SEVERITY.search(block)))
        return out

    def severity(self, name: str) -> Severity | None:
        """WARN when any definition of the test warns, ERROR when it is defined and none does, None when not found."""
        built = (s for m in self._manifests for s in m.get(name, []))
        found = [*self._singular(name), *self._declared(name), *built]
        if not found:
            return None
        return Severity.WARN if Severity.WARN in found else Severity.ERROR
