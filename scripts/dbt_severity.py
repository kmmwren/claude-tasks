"""dbt_severity: whether a dbt test can fail the build, read from a checkout's files without running dbt.

A singular test is a `.sql` file under the project's `test-paths`; a generic one is a yml entry. Its severity is the
test's own `config(severity=...)`, else the nearest `+severity:` in `dbt_project.yml`, else error. Stdlib only.
"""

import itertools
import os
import pathlib
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from enum import Enum
from functools import cached_property


class Severity(Enum):
    WARN = "warn"
    ERROR = "error"


SKIP_DIRS = frozenset({".git", "node_modules", "target", "dbt_packages", ".venv", "venv"})
SINGULAR_CONFIG = re.compile(r"config\s*\((.*?)\)\s*\}\}", re.S)
SINGULAR_SEVERITY = re.compile(r"severity\s*=\s*['\"](\w+)['\"]")
YAML_SEVERITY = re.compile(r"^\s*-?\s*['\"]?\+?severity['\"]?:\s*['\"]?(warn|error)\b", re.M | re.I)
PROJECT_NAME = re.compile(r"^name:\s*['\"]?([^'\"\s#]+)", re.M)
PROJECT_TESTS_KEYS = ("tests", "data_tests")
TEST_PATHS = re.compile(r"^test-paths:[ \t]*(.*(?:\n(?:[ \t]+|-).*)*)", re.M)
PATH_NAME = re.compile(r"[\w./][\w./-]*")
DEFAULT_TEST_PATHS = ("tests",)


def _severity(word: str) -> Severity:
    return Severity.WARN if word.lower() == "warn" else Severity.ERROR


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
        if top in PROJECT_TESTS_KEYS and key == "+severity" and value.lower() in ("warn", "error")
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
    def read(cls, path: pathlib.Path) -> "DbtProject":
        text = path.read_text(errors="replace")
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


def _owner_block(lines: list[str], at: int) -> list[str]:
    """The YAML list item or mapping that the line `at` belongs to, from its owner line to the next sibling."""
    owner = _owner(lines, at)
    base = _indent(lines[owner])
    inside = itertools.takewhile(
        lambda ln: not ln.strip() or _indent(ln) > base, lines[owner + 1 :]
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
    def _projects(self) -> list[DbtProject]:
        found = (p for p in self._files[".yml"] if p.name == "dbt_project.yml")
        return sorted((DbtProject.read(p) for p in found), key=lambda p: len(p.root.parts))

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
            config = SINGULAR_CONFIG.search(path.read_text(errors="replace"))
            out.append(
                self._or_default(
                    path, SINGULAR_SEVERITY.search(config.group(1)) if config else None
                )
            )
        return out

    def _declared(self, name: str) -> list[Severity]:
        entry = re.compile(rf"^\s*-?\s*(?:name:\s*)?['\"]?{re.escape(name)}['\"]?\s*:?\s*$")
        out = []
        for path in (*self._files[".yml"], *self._files[".yaml"]):
            lines = path.read_text(errors="replace").splitlines()
            for at in (i for i, line in enumerate(lines) if entry.match(line)):
                block = "\n".join(_owner_block(lines, at))
                out.append(self._or_default(path, YAML_SEVERITY.search(block)))
        return out

    def severity(self, name: str) -> Severity | None:
        """WARN when any definition of the test warns, ERROR when it is defined and none does, None when not found."""
        found = [*self._singular(name), *self._declared(name)]
        if not found:
            return None
        return Severity.WARN if Severity.WARN in found else Severity.ERROR


def warn_severity_tests(repo: pathlib.Path, names: Iterable[str]) -> list[str]:
    """The named tests that are warnings in `repo`: singular `config(severity='warn')`, yml `severity: warn` or a project `+severity: warn`."""
    dbt = DbtRepo(repo)
    return [n for n in names if dbt.severity(n) is Severity.WARN]
