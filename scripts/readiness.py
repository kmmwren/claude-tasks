#!/usr/bin/env python3
"""
readiness.py — what a brief must carry before it leaves inbox/ for ready/ or in-progress/.

add_task.py enforces it when a brief is filed ready; transition.py enforces it when an
inbox file is promoted. One definition keeps the two gates from drifting apart. A brief
filed to inbox/ gets placeholder stubs for these fields, so the stubs count as missing.

Stdlib only.
"""

import re
from collections.abc import Sequence

READY_FIELDS = ("goal", "criteria", "context")
# What add_task writes into a brief that was given no context.
PLACEHOLDER_CONTEXT = "_none recorded_"
# The whole `## Execution log` section, heading included, up to the next `##` heading.
EXECUTION_LOG = re.compile(r"^##[ \t]+Execution log\b.*?(?=^##\s|\Z)", re.DOTALL | re.MULTILINE)
_CRITERION = re.compile(r"^\s*[-*]\s*\[(?P<mark>[ xX])\]\s*(?P<text>.+?)\s*$", re.MULTILINE)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
# Templates write these where a field is still to be filled in.
_STUB = re.compile(r"#*\s*(?:todo|tbd)\.?", re.IGNORECASE)
# Criteria that restate "the request is handled" and so check nothing; a brief whose every criterion
# is one of these has no way to be shown done. Matched whole, ignoring case and a trailing full stop.
GENERIC_CRITERIA = (
    re.compile(r"the request in the message is done or answered"),
    re.compile(r"each ask above is done or tracked(?: in the kept session)?"),
    re.compile(r"the (?:task|request|work) is (?:done|complete|completed|finished)"),
)


def placeholder_goal(title: str) -> str:
    """The goal add_task writes into a brief that was given none."""
    return title


def placeholder_criterion(title: str) -> str:
    """The criterion add_task writes into a brief that was given none."""
    return f"{title} is done."


def raw_title(text: str) -> str:
    """The `title:` line as add_task wrote it; fm() would cut a title like `Review PR #42` at the `#`."""
    m = re.search(r"^title:[ \t]*(.*?)[ \t]*$", text, re.MULTILINE)
    return m.group(1) if m else ""


def section(body: str, name: str) -> str:
    """Text under the `## name` heading, up to the next heading; empty when the heading is absent."""
    m = re.search(rf"^##\s+{re.escape(name)}\s*\n(.*?)(?=^##\s|\Z)", body, re.DOTALL | re.MULTILINE)
    return m.group(1).strip() if m else ""


def real_goal(text: str) -> str:
    """The brief's Goal text, empty when it is absent, add_task's placeholder or a template stub."""
    text = _HTML_COMMENT.sub("", text)
    goal = section(text, "Goal")
    return "" if goal == placeholder_goal(raw_title(text)) or _STUB.fullmatch(goal) else goal


def missing_ready_fields(goal: str, criteria: Sequence[str], context: str) -> list[str]:
    """Names from READY_FIELDS that are empty, in READY_FIELDS order."""
    present = {"goal": goal.strip(), "criteria": criteria, "context": context.strip()}
    return [name for name in READY_FIELDS if not present[name]]


def criteria_marks(text: str) -> list[tuple[str, bool]]:
    """Each real success criterion of a brief as (text, ticked); add_task's placeholder and stubs are no criterion.

    HTML comments are prompts to the enricher, so a criterion like `<!-- define when enriching -->` is no criterion;
    a `# TODO` or `TBD` stub is no value either.
    """
    text = _HTML_COMMENT.sub("", text)
    placeholder = placeholder_criterion(raw_title(text))
    return [
        (m["text"], m["mark"] != " ")
        for m in _CRITERION.finditer(section(text, "Success criteria"))
        if m["text"] != placeholder and not _STUB.fullmatch(m["text"])
    ]


def all_criteria_ticked(text: str) -> bool:
    """At least one real success criterion, and every one of them ticked."""
    marks = criteria_marks(text)
    return bool(marks) and all(ticked for _, ticked in marks)


def is_generic_criterion(text: str) -> bool:
    """Whether the criterion matches one of GENERIC_CRITERIA."""
    normal = " ".join(text.lower().split()).rstrip(".")
    return any(pattern.fullmatch(normal) for pattern in GENERIC_CRITERIA)


def only_generic_criteria(text: str) -> bool:
    """At least one real criterion, and every one of them generic."""
    marks = criteria_marks(text)
    return bool(marks) and all(is_generic_criterion(c) for c, _ in marks)


def brief_missing_fields(text: str) -> list[str]:
    """READY_FIELDS a brief's text leaves empty or at add_task's placeholder."""
    text = _HTML_COMMENT.sub("", text)
    context = section(text, "Context")
    return missing_ready_fields(
        real_goal(text),
        [c for c, _ in criteria_marks(text)],
        "" if context == PLACEHOLDER_CONTEXT or _STUB.fullmatch(context) else context,
    )
