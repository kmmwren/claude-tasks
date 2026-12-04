"""Builders for the goal tests: queues with `[[goals]]`, `parent:` links and routed stubs."""

import pathlib

import init_queue

PROJECT = """
[project]
slug = "{slug}"

[[milestones]]
id = "m1"
plain = "First milestone"
[[milestones]]
id = "m2"
plain = "Second milestone"
[[milestones]]
id = "m3"
plain = "Third milestone"

[[goals]]
id = "alpha"
title = "Alpha goal"
words = "Alpha is done when m1 and m2 are"
milestones = ["m1", "m2"]

[[goals]]
id = "beta"
title = "Beta goal"
words = "Beta is done when m3 is"
milestones = ["m3"]
"""


def brief(
    bid: str,
    *,
    status: str = "ready",
    parent: str = "",
    milestone: str = "",
    blocked_by: str = "[]",
) -> str:
    return f"""---
id: {bid}
title: Title of {bid}
status: {status}
type: todo
importance: 3
autonomy: full
tags: []
blockers: []
blocked_by: {blocked_by}
parent: {parent}
milestone: {milestone}
---

## Goal

g

## Execution log

2026-06-01: captured.
"""


def goal_queue(
    tmp_path: pathlib.Path,
    slug: str,
    briefs: dict[str, dict[str, str]] | None = None,
    *,
    project: str | None = None,
) -> pathlib.Path:
    """A queue `<tmp>/<slug>/.tasks` with a project.toml (the default one unless `project` is given)."""
    root = init_queue.init_queue(tmp_path / slug / ".tasks", name="demo")
    (root / "project.toml").write_text(PROJECT.format(slug=slug) if project is None else project)
    for bid, kwargs in (briefs or {}).items():
        kwargs = dict(kwargs)
        status = kwargs.setdefault("status", "ready")
        (root / status / f"{bid}.md").write_text(brief(bid, **kwargs))
    return root


def route(queue: pathlib.Path, bid: str, to: str) -> None:
    """Leave the stub a routed brief leaves behind in `queue`."""
    (queue / "routed").mkdir(exist_ok=True)
    (queue / "routed" / f"{bid}.md").write_text(
        f"---\nid: {bid}\nrouted-to: {to}\nrouted-on: 2026-11-27\n---\n\nMoved.\n"
    )
