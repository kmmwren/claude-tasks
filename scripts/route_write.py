"""
route_write.py: set keys of one `[[route]]` table in a queue's tasks.toml, keeping the file's comments and layout.

A route that is not there yet is appended. The result must parse and carry the new values, or
nothing is written.
"""

import pathlib
import re
import tomllib
from collections.abc import Mapping
from typing import Any

import _toml
from _concurrency import atomic_write
from route_config import PREFIX

_HEADER = re.compile(r"^\s*\[")
_ROUTE = re.compile(r"^\s*\[\[route\]\]\s*(#.*)?$")


def _end(lines: list[str], start: int) -> int:
    return next((n for n in range(start + 1, len(lines)) if _HEADER.match(lines[n])), len(lines))


def _names(lines: list[str], start: int, end: int, project: str) -> bool:
    try:
        return tomllib.loads("".join(lines[start + 1 : end])).get("project") == project
    except tomllib.TOMLDecodeError:
        return False


def _span(lines: list[str], project: str) -> tuple[int, int] | None:
    """The line range of the `[[route]]` table whose project is `project`, header included."""
    starts = (n for n, line in enumerate(lines) if _ROUTE.match(line))
    spans = ((n, _end(lines, n)) for n in starts)
    return next(((a, b) for a, b in spans if _names(lines, a, b, project)), None)


def _line(key: str, value: str) -> str:
    return _toml.dumps({key: value})


def _set_key(lines: list[str], span: tuple[int, int], key: str, value: str) -> None:
    start, end = span
    at = next(
        (n for n in range(start + 1, end) if re.match(rf"^\s*{re.escape(key)}\s*=", lines[n])), None
    )
    if at is not None:
        lines[at] = _line(key, value)
        return
    last = max((n for n in range(start + 1, end) if lines[n].strip()), default=start)
    lines[last] = lines[last].rstrip("\n") + "\n"
    lines.insert(last + 1, _line(key, value))


def _appended(text: str, project: str, values: Mapping[str, str]) -> str:
    table = _toml.dumps({"route": [{"project": project, **values}]})
    return text.rstrip("\n") + ("\n\n" if text.strip() else "") + table


def _edited(text: str, project: str, values: Mapping[str, str]) -> str:
    lines = text.splitlines(keepends=True)
    span = _span(lines, project)
    if span is None:
        return _appended(text, project, values)
    for key, value in values.items():
        span = _span(lines, project) or span
        _set_key(lines, span, key, value)
    return "".join(lines)


def _carries(text: str, project: str, values: Mapping[str, str]) -> bool:
    rows = tomllib.loads(text).get("route", [])
    row: Mapping[str, Any] = next((r for r in rows if r.get("project") == project), {})
    return all(row.get(key) == value for key, value in values.items())


def set_route(root: pathlib.Path, project: str, values: Mapping[str, str]) -> None:
    """Add or update `project`'s `[[route]]` table in the queue at `root`."""
    config = root / "tasks.toml"
    with _toml.locked(config):
        text = config.read_text() if config.exists() else ""
        new = _edited(text, project, values)
        if not _carries(new, project, values):
            raise ValueError(f"{PREFIX}: writing {sorted(values)} for {project} did not round-trip")
        atomic_write(config, new)
