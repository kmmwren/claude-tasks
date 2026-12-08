"""vendor_evidence: a brief that rests on vendor data is closed on real-tenant counts, and an "error test" is one.

`closing_problems(text, brief_path)` is what `move_brief` and `DoneBackstop` refuse on; hooks import the parts:
`depends_on_vendor_data(text)`, `real_tenant_problems(text)`, `error_test_names(text)` and
`warn_severity_tests(repo, names)`. Each returns what is wrong, so an empty result means clear. Stdlib only.
"""

import json
import os
import pathlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from functools import cached_property

from _paths import warn
from config import load_config_or_defaults
from criteria import criteria_lines
from deps import fm

CONFIG_SECTION = "vendor_evidence"
GENERIC_VENDOR_DATA = (
    r"\b(?:per-)?vendor(?:s|'s)?\s+(?:data|rows?|records?|detections?|devices?|datasets?|counts?)\b",
    r"\b(?:from|in|on|across|joined to)\s+(?:the\s+|each\s+|every\s+|a\s+)?connector datasets?\b",
)
REAL_TENANT_LINE = re.compile(r"^\s*- \[([ xX])\](.*Real tenant:.*)$", re.I)
COUNT_PAIR = re.compile(r"([A-Za-z][\w.-]*)\s+(\d[\d,]*)\s*/\s*(\d[\d,]*)")
# A CI job cannot reach the research tenant, so a count it reports is a fixture's.
CI_NAMED = re.compile(r"circle\s*-?ci|\bCI\b", re.I)
MISSING_REAL_TENANT = (
    "its criteria depend on vendor data but none is a `Real tenant:` line; add `- [ ] Real tenant: "
    "per-vendor linked/total on research tenant <id> via Snowflake: <vendor> <linked>/<total>`"
)


@dataclass(frozen=True)
class VendorCount:
    vendor: str
    linked: int
    total: int

    @property
    def problem(self) -> str | None:
        if self.total == 0:
            return f"{self.vendor} has no records on the real tenant, so its count proves nothing"
        if self.linked == 0:
            return f"{self.vendor} linked 0 of {self.total} on the real tenant"
        if self.linked > self.total:
            return f"{self.vendor} linked {self.linked} exceeds its total {self.total}"
        return None


def _number(digits: str) -> int:
    return int(digits.replace(",", ""))


@dataclass(frozen=True)
class RealTenantCriterion:
    ticked: bool
    line: str
    counts: tuple[VendorCount, ...]

    @classmethod
    def parse(cls, criterion: str) -> "RealTenantCriterion | None":
        found = REAL_TENANT_LINE.match(criterion)
        if not found:
            return None
        pairs = COUNT_PAIR.findall(found.group(2))
        counts = tuple(
            VendorCount(v, _number(linked), _number(total)) for v, linked, total in pairs
        )
        return cls(found.group(1) != " ", found.group(2).strip(), counts)

    @property
    def via_ci(self) -> bool:
        return bool(CI_NAMED.search(self.line))

    @property
    def problems(self) -> list[str]:
        unticked = [] if self.ticked else ["the `Real tenant:` criterion is unticked"]
        bare = (
            []
            if self.counts
            else ["the `Real tenant:` criterion has no `<vendor> <linked>/<total>` count"]
        )
        return [*unticked, *bare, *(p for c in self.counts if (p := c.problem))]


def real_tenant_criteria(text: str) -> list[RealTenantCriterion]:
    parsed = (RealTenantCriterion.parse(line) for line in criteria_lines(text))
    return [c for c in parsed if c]


def _compiled(patterns: Iterable[str]) -> tuple[re.Pattern[str], ...]:
    out = []
    for pattern in patterns:
        try:
            out.append(re.compile(pattern, re.I))
        except re.error as e:
            warn(
                f"[{CONFIG_SECTION}] pattern {pattern!r} is not a regex ({e}); ignoring it",
                "vendor_evidence",
            )
    return tuple(out)


@dataclass(frozen=True)
class VendorDataPatterns:
    """What marks a criterion as resting on vendor data. A queue names its own vendor datasets in tasks.toml
    `[vendor_evidence]`: `data_patterns` add to the generic phrases, and text a `computed_patterns` entry
    matches (a dataset the queue derives itself) is struck from the line first."""

    data: tuple[re.Pattern[str], ...]
    computed: tuple[re.Pattern[str], ...] = ()

    @classmethod
    def generic(cls) -> "VendorDataPatterns":
        return cls(_compiled(GENERIC_VENDOR_DATA))

    @classmethod
    def of_queue(cls, root: pathlib.Path | None) -> "VendorDataPatterns":
        if root is None:
            return cls.generic()
        section = load_config_or_defaults(root, "vendor_evidence").get(CONFIG_SECTION, {})
        data = (*GENERIC_VENDOR_DATA, *section.get("data_patterns", ()))
        return cls(_compiled(data), _compiled(section.get("computed_patterns", ())))

    @classmethod
    def of_brief(cls, brief_path: pathlib.Path | None) -> "VendorDataPatterns":
        """A brief sits in `<queue>/<status>/`, so its queue's config is two levels up."""
        return cls.of_queue(brief_path.parent.parent if brief_path else None)

    def names_vendor_data(self, line: str) -> bool:
        for computed in self.computed:
            line = computed.sub(" ", line)
        return any(p.search(line) for p in self.data)


GENERIC = VendorDataPatterns.generic()


def depends_on_vendor_data(text: str, patterns: VendorDataPatterns = GENERIC) -> bool:
    """Whether a Success criteria line names vendor data, by the generic phrases or the queue's own patterns."""
    return any(patterns.names_vendor_data(line) for line in criteria_lines(text))


def has_real_tenant_criterion(text: str) -> bool:
    return bool(real_tenant_criteria(text))


def real_tenant_via_ci(text: str) -> bool:
    return any(c.via_ci for c in real_tenant_criteria(text))


def real_tenant_problems(text: str, patterns: VendorDataPatterns = GENERIC) -> list[str]:
    """Why the brief's vendor-data criteria lack real-tenant evidence; empty when none depend on vendor data."""
    if not depends_on_vendor_data(text, patterns):
        return []
    found = real_tenant_criteria(text)
    return [p for c in found for p in c.problems] if found else [MISSING_REAL_TENANT]


ERROR_TEST_LINE = re.compile(r"error tests?\b", re.I)
BACKTICKED = re.compile(r"`([A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+)`")
AFTER_ERROR_TEST = re.compile(r"error tests?\s+([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b", re.I)


def error_test_names(text: str) -> list[str]:
    """The tests a Success criteria line calls an "error test", by backticked or snake_case name, once each."""
    lines = (ln for ln in criteria_lines(text) if ERROR_TEST_LINE.search(ln))
    names = (n for ln in lines for n in (*BACKTICKED.findall(ln), *AFTER_ERROR_TEST.findall(ln)))
    return list(dict.fromkeys(names))


class Severity(Enum):
    WARN = "warn"
    ERROR = "error"


SKIP_DIRS = frozenset({".git", "node_modules", "target", "dbt_packages", ".venv", "venv"})
SINGULAR_CONFIG = re.compile(r"config\s*\((.*?)\)\s*\}\}", re.S)
SINGULAR_SEVERITY = re.compile(r"severity\s*=\s*['\"](\w+)['\"]")
YAML_SEVERITY = re.compile(r"^\s*-?\s*['\"]?\+?severity['\"]?:\s*['\"]?(warn|error)\b", re.M | re.I)
PROJECT_NAME = re.compile(r"^name:\s*['\"]?([^'\"\s#]+)", re.M)
PROJECT_TESTS_KEYS = ("tests", "data_tests")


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


@dataclass(frozen=True)
class DbtProject:
    root: pathlib.Path
    defaults: tuple[ProjectDefault, ...]

    @classmethod
    def read(cls, path: pathlib.Path) -> "DbtProject":
        text = path.read_text(errors="replace")
        name = PROJECT_NAME.search(text)
        return cls(path.parent, tuple(_project_defaults(text, name.group(1) if name else "")))

    def default_for(self, file: pathlib.Path) -> Severity | None:
        directories = file.relative_to(self.root).parts[:-1]
        covering = [d for d in self.defaults if d.covers(directories)]
        return max(covering, key=lambda d: len(d.keys)).severity if covering else None


def _project_defaults(text: str, project_name: str) -> list[ProjectDefault]:
    found: list[ProjectDefault] = []
    stack: list[tuple[int, str]] = []
    in_tests = False
    for raw in text.splitlines():
        line = raw.split("#")[0].rstrip()
        key, sep, value = line.strip().partition(":")
        if not (line.strip() and sep):
            continue
        indent = _indent(line)
        if indent == 0:
            in_tests, stack = key in PROJECT_TESTS_KEYS, []
            continue
        while stack and stack[-1][0] >= indent:
            stack.pop()
        value = value.strip().strip("'\"")
        if in_tests and key == "+severity" and value.lower() in ("warn", "error"):
            keys = tuple(k for _, k in stack if k != project_name)
            found.append(ProjectDefault(keys, _severity(value)))
        elif not value:
            stack.append((indent, key))
    return found


def _owner_block(lines: list[str], at: int) -> list[str]:
    """The YAML list item or mapping that the line `at` belongs to, from its owner line to the next sibling."""
    owner = at
    if not lines[at].lstrip().startswith("-"):
        parents = (
            j
            for j in range(at - 1, -1, -1)
            if lines[j].strip() and _indent(lines[j]) < _indent(lines[at])
        )
        owner = next(parents, at)
    base = _indent(lines[owner])
    block = [lines[owner]]
    for line in lines[owner + 1 :]:
        if line.strip() and _indent(line) <= base:
            break
        block.append(line)
    return block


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

    def _default(self, file: pathlib.Path) -> Severity | None:
        owners = [p for p in self._projects if file.is_relative_to(p.root)]
        return owners[-1].default_for(file) if owners else None

    def _singular(self, name: str) -> list[Severity]:
        out = []
        for path in (p for p in self._files[".sql"] if p.stem == name):
            config = SINGULAR_CONFIG.search(path.read_text(errors="replace"))
            word = SINGULAR_SEVERITY.search(config.group(1)) if config else None
            out.append(_severity(word.group(1)) if word else self._default(path) or Severity.ERROR)
        return out

    def _declared(self, name: str) -> list[Severity]:
        entry = re.compile(rf"^\s*-?\s*(?:name:\s*)?['\"]?{re.escape(name)}['\"]?\s*:?\s*$")
        out = []
        for path in (*self._files[".yml"], *self._files[".yaml"]):
            lines = path.read_text(errors="replace").splitlines()
            for at in (i for i, line in enumerate(lines) if entry.match(line)):
                word = YAML_SEVERITY.search("\n".join(_owner_block(lines, at)))
                out.append(
                    _severity(word.group(1)) if word else self._default(path) or Severity.ERROR
                )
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


def _worktree_paths(raw: str) -> list[pathlib.Path]:
    try:
        entries = json.loads(raw)
    except ValueError:
        return []
    items = entries if isinstance(entries, list) else []
    return [
        pathlib.Path(e["path"]).expanduser() for e in items if isinstance(e, dict) and e.get("path")
    ]


def brief_repos(text: str) -> list[pathlib.Path]:
    """The checkouts the brief's tests live in: its existing `worktrees:` paths, else `requires-repo:` under ~/code."""
    fields = fm(text)
    existing = [p for p in _worktree_paths(fields.get("worktrees", "")) if p.is_dir()]
    slug = fields.get("requires-repo", "")
    fallback = pathlib.Path.home() / "code" / slug.rsplit("/", 1)[-1] if slug else None
    return existing or ([fallback] if fallback and fallback.is_dir() else [])


def _undetermined(names: list[str], why: str) -> str:
    return (
        f"COULD NOT DETERMINE whether error test(s) {', '.join(names)} can fail: {why}; set `requires-repo:` "
        "(or `worktrees:`) to the repo that holds them, or rewrite the criterion without 'error test'"
    )


def _test_problem(name: str, repos: list[DbtRepo]) -> str | None:
    found = [s for r in repos if (s := r.severity(name))]
    if not found:
        return _undetermined([name], "no such test in the brief's repo")
    if Severity.WARN in found:
        return f"error test `{name}` is severity warn, so it cannot fail the build; set it to error or rewrite the criterion"
    return None


def error_test_problems(text: str) -> list[str]:
    names = error_test_names(text)
    if not names:
        return []
    repos = [DbtRepo(r) for r in brief_repos(text)]
    if not repos:
        return [_undetermined(names, "the brief names no existing repo")]
    return [p for n in names if (p := _test_problem(n, repos))]


def closing_problems(text: str, brief_path: pathlib.Path | None = None) -> list[str]:
    """Everything that stops the brief closing as done: missing or zero real-tenant counts, a warning called an error test."""
    patterns = VendorDataPatterns.of_brief(brief_path)
    problems = [*real_tenant_problems(text, patterns), *error_test_problems(text)]
    return [f"{brief_path.stem}: {p}" for p in problems] if brief_path else problems
