"""vendor_evidence: a brief that rests on vendor data is closed on real-tenant counts, and an "error test" is one.

`closing_problems(text, root, brief_path)` is what `move_brief` and `DoneBackstop` refuse on; it returns what is
wrong, so an empty result means clear. A queue tunes it in tasks.toml `[vendor_evidence]`: `data_patterns`,
`computed_patterns` and `repo_roots`, read once into a `VendorEvidenceConfig`. The dbt severity reading is
`dbt_severity`. Stdlib only.
"""

import pathlib
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from _paths import warn
from config import load_config_or_defaults
from criteria import criteria_lines
from dbt_severity import DbtRepo, Severity
from deps import fm

CONFIG_SECTION = "vendor_evidence"
GENERIC_VENDOR_DATA = (
    r"\b(?:per-)?vendor(?:s|'s)?\s+(?:data|rows?|records?|detections?|devices?|datasets?|counts?)\b",
    r"\b(?:from|in|on|across|joined to)\s+(?:the\s+|each\s+|every\s+|a\s+)?connector datasets?\b",
)
REAL_TENANT_LINE = re.compile(r"^\s*- \[([ xX])\](.*Real tenant:.*)$", re.I)
REAL_TENANT_MARK = re.compile(r"Real tenant:", re.I)
# A date such as 2026/12/08 is not a count, and a note or the sentences after the list are not items.
DATE = re.compile(r"\b\d{1,4}/\d{1,2}/\d{1,4}\b")
SENTENCE_END = re.compile(r"\.(?:\s|$)")
NOTE = re.compile(r"\s*\([^()]*\)\s*$")
# A comma before exactly three digits is a thousands separator, not the end of an item.
ITEM_SPLIT = re.compile(r";|,(?!\d{3}(?!\d))")
# Anything shaped like a count, so a malformed one is refused rather than skipped.
COUNT_LIKE = re.compile(r"\d[\d,]*\w*\s*(?:/|\bof\b)\s*\d")
COUNT_ITEM = re.compile(r"([A-Za-z][\w.-]*)\s+(\d[\d,]*)\s*/\s*(\d[\d,]*)")
# A CI job runs on fixtures, so a count it reports is a fixture's; a bare "CI" may be a configuration item.
CI_NAMED = re.compile(
    r"(?i:circle\s*-?ci)|\bCI\s+(?:job|run|pipeline)s?\b"
    r"|\b(?:in|on)\s+(?:the\s+)?CI\b(?!\s+(?:table|record|class|item)s?\b)"
)
# "not a CI job" says the count did not come from one.
NEGATED_CI = re.compile(
    r"\b(?:not|never|no)\s+(?:(?:a|an|the|in|on|via|from)\s+)*(?:CI\s+(?:job|run|pipeline)s?|CI|circle\s*-?ci)\b",
    re.I,
)
MISSING_REAL_TENANT = (
    "its criteria depend on vendor data but none is a `Real tenant:` line; add `- [ ] Real tenant: "
    "per-vendor linked/total from a query on real data: <vendor> <linked>/<total>, ...`"
)
UNTICKED_REAL_TENANT = "the `Real tenant:` criterion is unticked"
VIA_CI = "the `Real tenant:` criterion names a CI job, whose counts are a fixture's; measure them with a query on real data"
NO_COUNT = "the `Real tenant:` criterion has no `<vendor> <linked>/<total>` count"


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


def _vendor_count(item: str) -> VendorCount | None:
    found = COUNT_ITEM.fullmatch(item)
    return VendorCount(found[1], _number(found[2]), _number(found[3])) if found else None


def _without_note(head: str) -> str:
    """`head` less a trailing parenthetical (a settle note), unless that holds a count."""
    note = NOTE.search(head)
    return head[: note.start()] if note and not COUNT_LIKE.search(note.group()) else head


@dataclass(frozen=True)
class CountList:
    """The `<vendor> <linked>/<total>` items a `Real tenant:` line ends in, and the text that failed to be one.

    The list is the comma or semicolon separated items after the line's last colon, up to the first sentence end;
    every item must be a count, and a count anywhere else on the line is refused.
    """

    counts: tuple[VendorCount, ...] = ()
    unreadable: tuple[str, ...] = ()

    @classmethod
    def read(cls, after_label: str) -> "CountList":
        head = _without_note(SENTENCE_END.split(DATE.sub(" ", after_label), 1)[0])
        if not COUNT_LIKE.search(head):
            return cls()
        lead, _, listed = head.rpartition(":")
        items = [item for raw in ITEM_SPLIT.split(listed) if (item := raw.strip())]
        parsed = [(item, _vendor_count(item)) for item in items]
        stray = [lead.strip()] if COUNT_LIKE.search(lead) else []
        return cls(tuple(c for _, c in parsed if c), (*stray, *(i for i, c in parsed if c is None)))


@dataclass(frozen=True)
class RealTenantCriterion:
    ticked: bool
    line: str
    counts: tuple[VendorCount, ...]
    unreadable: tuple[str, ...] = ()

    @classmethod
    def parse(cls, criterion: str) -> "RealTenantCriterion | None":
        found = REAL_TENANT_LINE.match(criterion)
        if not found:
            return None
        line = found.group(2).strip()
        listed = CountList.read(REAL_TENANT_MARK.split(line, 1)[1])
        return cls(found.group(1) != " ", line, listed.counts, listed.unreadable)

    @property
    def via_ci(self) -> bool:
        return bool(CI_NAMED.search(NEGATED_CI.sub(" ", self.line)))

    @property
    def problems(self) -> list[str]:
        state = (
            (not self.ticked, UNTICKED_REAL_TENANT),
            (self.via_ci, VIA_CI),
            (not (self.counts or self.unreadable), NO_COUNT),
        )
        unreadable = (
            f"the `Real tenant:` criterion has `{item}` where a `<vendor> <linked>/<total>` item is needed"
            for item in self.unreadable
        )
        return [
            *(why for bad, why in state if bad),
            *unreadable,
            *(p for c in self.counts if (p := c.problem)),
        ]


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
                CONFIG_SECTION,
            )
    return tuple(out)


def _table(root: pathlib.Path | None) -> Mapping[str, object]:
    """The queue's `[vendor_evidence]` table; anything but a table warns and counts as absent."""
    if root is None:
        return {}
    section = load_config_or_defaults(root, CONFIG_SECTION).get(CONFIG_SECTION, {})
    if isinstance(section, dict):
        return section
    warn(f"[{CONFIG_SECTION}] is not a table; ignoring it", CONFIG_SECTION)
    return {}


def _strings(table: Mapping[str, object], key: str) -> tuple[str, ...]:
    """The list of strings under `key`; any other value warns and counts as absent."""
    value = table.get(key, [])
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return tuple(str(v) for v in value)
    warn(f"[{CONFIG_SECTION}] {key} must be a list of strings; ignoring it", CONFIG_SECTION)
    return ()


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
    def of_table(cls, table: Mapping[str, object]) -> "VendorDataPatterns":
        data = (*GENERIC_VENDOR_DATA, *_strings(table, "data_patterns"))
        return cls(_compiled(data), _compiled(_strings(table, "computed_patterns")))

    def names_vendor_data(self, line: str) -> bool:
        for computed in self.computed:
            line = computed.sub(" ", line)
        return any(p.search(line) for p in self.data)


GENERIC = VendorDataPatterns.generic()


@dataclass(frozen=True)
class VendorEvidenceConfig:
    """A queue's `[vendor_evidence]` table, parsed once: its vendor-data patterns and where `requires-repo` repos live."""

    patterns: VendorDataPatterns
    repo_roots: tuple[pathlib.Path, ...] = ()

    @classmethod
    def generic(cls) -> "VendorEvidenceConfig":
        return cls(GENERIC)

    @classmethod
    def of_queue(cls, root: pathlib.Path | None) -> "VendorEvidenceConfig":
        """A relative `repo_roots` entry sits beside the queue; no queue means the generic phrases and no repos."""
        table = _table(root)
        roots = (
            tuple(root / pathlib.Path(r).expanduser() for r in _strings(table, "repo_roots"))
            if root
            else ()
        )
        return cls(VendorDataPatterns.of_table(table), roots)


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


# A backticked name is any identifier; a bare one needs an underscore, so a prose word is never a test name.
ERROR_TEST = re.compile(
    r"error tests?\s+(?:`([A-Za-z]\w*)`|([A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+))", re.I
)
SEVERITY_ERROR_TEST = re.compile(r"\btests?\s+`([A-Za-z]\w*)`(?=[^.;]*\bseverity\s+error\b)", re.I)


def error_test_names(text: str) -> list[str]:
    """Each test a Success criteria line calls an "error test" or says is "severity error", once each."""
    found = (
        name
        for line in criteria_lines(text)
        for pattern in (ERROR_TEST, SEVERITY_ERROR_TEST)
        for match in pattern.finditer(line)
        for name in match.groups()
        if name
    )
    return list(dict.fromkeys(found))


def _named_repo(slug: str, repo_roots: tuple[pathlib.Path, ...]) -> pathlib.Path | None:
    """The first `repo_roots` directory named like the slug's last segment; `.` and `..` name no repo."""
    name = slug.rstrip("/").rsplit("/", 1)[-1]
    if name in ("", ".", ".."):
        return None
    return next((p for r in repo_roots if (p := r / name).is_dir()), None)


def _enclosing_checkout(root: pathlib.Path | None) -> pathlib.Path | None:
    """The git checkout the queue sits in, for a brief that names no repo."""
    return next((p for p in (root, *root.parents) if (p / ".git").exists()), None) if root else None


def _why_unchecked(repo: pathlib.Path | None) -> str:
    if repo is None:
        return "the brief has no `requires-repo:` and its queue is in no git checkout"
    return f"{repo} holds no dbt project"


def _dbt_repo(
    text: str, config: VendorEvidenceConfig, root: pathlib.Path | None, names: list[str]
) -> DbtRepo | None:
    """The dbt checkout `requires-repo:` names, else the one holding the queue; None, warning, when it has no dbt project.

    Raises UnresolvedRepo when the named repo is under no `repo_roots` entry."""
    slug = fm(text).get("requires-repo", "")
    repo = _named_repo(slug, config.repo_roots) if slug else _enclosing_checkout(root)
    dbt = DbtRepo(repo) if repo else None
    if dbt and dbt.is_dbt:
        return dbt
    if slug and repo is None:
        raise UnresolvedRepo(
            f"requires-repo {slug!r} is not under any [{CONFIG_SECTION}] repo_roots"
        )
    warn(
        f"error test(s) {', '.join(names)} not checked: {_why_unchecked(repo)}",
        CONFIG_SECTION,
    )
    return None


class UnresolvedRepo(Exception):
    """The brief names a repo that no `repo_roots` entry holds, so its error tests cannot be looked up."""


def _undetermined(name: str, why: str = "no such test in the brief's dbt repo") -> str:
    return (
        f"COULD NOT DETERMINE whether error test `{name}` can fail: {why}; "
        "set `requires-repo:` to the repo that holds it, or rewrite the criterion without 'error test'"
    )


def _test_problem(name: str, dbt: DbtRepo) -> str | None:
    severity = dbt.severity(name)
    if severity is None:
        return _undetermined(name)
    if severity is Severity.WARN:
        return f"error test `{name}` is severity warn, so it cannot fail the build; set it to error or rewrite the criterion"
    return None


def error_test_problems(
    text: str, config: VendorEvidenceConfig, root: pathlib.Path | None = None
) -> list[str]:
    """Each named error test that is a dbt warning, not found, or in a named repo that cannot be found.

    A found repo with no dbt project holds non-dbt tests, so it is not checked."""
    names = error_test_names(text)
    try:
        dbt = _dbt_repo(text, config, root, names) if names else None
    except UnresolvedRepo as unresolved:
        return [_undetermined(n, str(unresolved)) for n in names]
    return [p for n in names if dbt and (p := _test_problem(n, dbt))]


def closing_problems(
    text: str, root: pathlib.Path | None = None, brief_path: pathlib.Path | None = None
) -> list[str]:
    """Everything that stops the brief closing as done: missing or zero real-tenant counts, a warning called an error test."""
    config = VendorEvidenceConfig.of_queue(root)
    problems = [
        *real_tenant_problems(text, config.patterns),
        *error_test_problems(text, config, root),
    ]
    return [f"{brief_path.stem}: {p}" for p in problems] if brief_path else problems
