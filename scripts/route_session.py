"""
route_session.py: a project owned by one Claude Code session, from its first handoff to its fold.

`link_session` makes the session's queue (or adopts one), records it as a `lifecycle = "session"`
`[[route]]` of this queue, and binds the session to it. `end_session` folds each such queue back
into this one and marks its route folded. A session whose own queue is the working root reaches this
queue through the `fold_to` its `[session]` table names.
"""

import pathlib
import subprocess
import sys

from _concurrency import atomic_write
from _paths import CONFIG_FILE, binding_path, is_queue, session_queue_path, warn
from config import load_config
from init_queue import SessionLink, init_queue
from route_config import PREFIX, Lifecycle, Route
from route_state import Desk, Refused
from route_write import set_route

FOLD_TIMEOUT_S = (
    50  # under the SessionEnd hook's own timeout, so a slow fold is reported, not killed
)
FOLD_SCRIPT = pathlib.Path(__file__).with_name("fold_session.py")


def parent_desk(root: pathlib.Path) -> Desk:
    """The desk of the queue a session-linked `root` folds into; any other queue is its own desk."""
    section = load_config(root).get("session")
    parent = section.get("fold_to") if isinstance(section, dict) else None
    path = pathlib.Path(parent).expanduser() if isinstance(parent, str) and parent else None
    return Desk.of(path if path and is_queue(path) else root)


def ensure_session_table(queue: pathlib.Path, link: SessionLink) -> None:
    """A queue made without `[session]` is backfilled with a warning; one bound to another session is refused."""
    current = load_config(queue).get("session")
    if isinstance(current, dict) and current:
        if current.get("id") == link.id and current.get("lifecycle") == Lifecycle.SESSION:
            return
        raise Refused(
            f"{queue / CONFIG_FILE} is bound to session {current.get('id')!r}, not {link.id}"
        )
    warn(f"{queue / CONFIG_FILE} had no [session] table; writing it", PREFIX)
    config = queue / CONFIG_FILE
    atomic_write(config, config.read_text().rstrip("\n") + "\n" + link.toml())


def session_queue(queue: pathlib.Path, slug: str, link: SessionLink) -> pathlib.Path:
    if is_queue(queue):
        ensure_session_table(queue, link)
        return queue
    return init_queue(queue, name=slug, session=link)


def link_session(
    desk: Desk,
    slug: str,
    session: str,
    queue: pathlib.Path | None = None,
    fold_to: pathlib.Path | None = None,
) -> pathlib.Path:
    """Registers `slug` as a session project owned by `session`; returns the session's binding file."""
    try:
        binding_path(session)
    except ValueError as err:
        raise Refused(f"link-session needs --session or CLAUDE_CODE_SESSION_ID: {err}") from err
    held = desk.table.find(slug)
    if held and not held.was_linked_by(session):
        raise Refused(
            f"{slug} is already a {held.lifecycle} route of {desk.root}; link-session will not repoint it"
        )
    link = SessionLink(session, (fold_to or desk.root).expanduser().resolve())
    made = session_queue((queue or session_queue_path(slug)).expanduser(), slug, link)
    row = {"queue": str(made), "lifecycle": Lifecycle.SESSION.value, "session": session}
    set_route(desk.root, slug, row)
    return link.bind(made)


def fold(route: Route) -> bool:
    """True when the route's queue folded; a failure is reported and leaves the route a session project."""
    try:
        done = subprocess.run(
            [sys.executable, str(FOLD_SCRIPT), str(route.queue)],
            capture_output=True,
            text=True,
            timeout=FOLD_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired) as err:
        warn(f"folding {route.project} ({route.queue}) failed: {err}", PREFIX)
        return False
    if done.returncode != 0:
        warn(
            f"fold_session.py {route.queue} exited {done.returncode}: {done.stderr.strip()}", PREFIX
        )
    return done.returncode == 0


def end_session(desk: Desk, session: str) -> list[str]:
    """Folds each project the session owns; one that fails stays a session project and is reported, never raised."""
    folded = [route.project for route in desk.table.owned_by(session) if fold(route)]
    for project in folded:
        set_route(desk.root, project, {"lifecycle": Lifecycle.FOLDED.value})
    return folded
