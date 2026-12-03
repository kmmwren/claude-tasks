#!/usr/bin/env python3
"""
config.py — load a queue's tasks.toml with sane defaults.

Config is the per-user skin over the shared engine: a project name (used in the board
title), the list of domains a brief's `domain:` can take, and a timezone for any date
logic. All optional — an absent or partial file just falls back to the defaults, so a
vanilla queue works with no config at all.
"""

import os
import pathlib
import tomllib
from typing import Any

from _paths import warn

DEFAULTS: dict[str, Any] = {
    "name": "tasks",
    "domains": [],
    "timezone": "UTC",
    "fleet_blockers_dir": "",  # unset = fleet-blocker lane off
    "retired_into": "",  # a path to the queue that replaced this one; set = writes are refused
}


def load_config(root: str | os.PathLike[str]) -> dict[str, Any]:
    """Merge tasks.toml over the defaults. Unknown keys are preserved (forward-compat)."""
    cfg = dict(DEFAULTS)
    path = pathlib.Path(root) / "tasks.toml"
    if path.is_file():
        with path.open("rb") as fh:
            cfg.update(tomllib.load(fh))
    return cfg


def load_config_or_defaults(
    root: str | os.PathLike[str], reader: str, shown_as: str = ""
) -> dict[str, Any]:
    """`load_config`, but an unreadable tasks.toml warns under `reader` and yields the defaults.

    `shown_as` names the file in that warning when its real path means nothing to the reader."""
    try:
        return load_config(root)
    except (OSError, ValueError) as e:
        shown = shown_as or pathlib.Path(root) / "tasks.toml"
        warn(f"cannot read {shown} ({e}); using the defaults", reader)
        return dict(DEFAULTS)


def _folded_into(cfg: dict[str, Any]) -> str:
    """Where a folded session queue's briefs went; empty for any other queue."""
    session = cfg.get("session")
    if isinstance(session, dict) and session.get("lifecycle") == "folded":
        return str(session.get("fold_to") or "")
    return ""


def retired_into(root: str | os.PathLike[str]) -> pathlib.Path | None:
    """The queue that replaced `root`, from `retired_into` or a folded session's `fold_to`; None while it is live."""
    cfg = load_config_or_defaults(root, "retired")
    target = cfg["retired_into"] or _folded_into(cfg)
    if not target:
        return None
    return pathlib.Path(
        os.path.normpath(pathlib.Path(root) / pathlib.Path(str(target)).expanduser())
    )


def require_live(root: pathlib.Path) -> pathlib.Path:
    """Return `root`, or exit naming the queue that replaced it when it is retired."""
    successor = retired_into(root)
    if successor is not None:
        raise SystemExit(
            f"{root} is retired; its work now lives in {successor}. Write there (--root {successor})."
        )
    return root
