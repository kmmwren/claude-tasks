"""
route_state.py: what routing remembers, under the queue it routes out of.

<queue>/.routing/routed.jsonl is the change-only record of every route: a brief is copied first and
settled once its copy has landed. <queue>/.routing/decisions.json holds the verdict on each judged
brief against its content digest, so a brief is judged once per change. <queue>/routed/<id>.md is
the pointer left where a settled brief was.
"""

import contextlib
import dataclasses
import json
import pathlib
import re
from collections.abc import Iterable, Iterator

from _concurrency import atomic_write, exclusive_lock
from _paths import warn
from route_config import PREFIX, RouteTable
from transition import find_brief
from triage_brief import InboxBrief

STATE_DIR = ".routing"
POINTERS = "routed"
GENERIC = "generic"  # the verdict that leaves a brief where it is
ALERTED = "alerted"  # the judge could not place it, so the owner was told
KEPT = (
    GENERIC,
    ALERTED,
)  # the verdicts that leave a brief in this queue; any other names a project
ENDING = ("settled", "closed", "recalled")
LOCK_WAIT_S = 60.0


class LedgerBusy(RuntimeError):
    """Another run holds the lock this one needs."""


class Refused(ValueError):
    """A routing request that cannot be carried out as asked; the message says why."""


class RouteNotCommitted(RuntimeError):
    """The source queue would not commit a change, so it was rolled back."""


@dataclasses.dataclass(frozen=True)
class RouteRow:
    """One change-only row of routed.jsonl."""

    id: str
    source: str
    project: str
    to: str
    date: str
    event: str = "copied"
    digest: str = ""  # the source text the project queue's published branch is to hold
    materialised: str = ""  # the source text of the copy last written to disk, published or not

    @classmethod
    def of(cls, row: dict[str, str]) -> "RouteRow":
        """Rows written before the digests were recorded read with none."""
        return cls(
            row["id"],
            row["from"],
            row["project"],
            row["to"],
            row["date"],
            row.get("event", "copied"),
            row.get("digest", ""),
            row.get("materialised", ""),
        )

    def row(self) -> dict[str, str]:
        return {
            "id": self.id,
            "from": self.source,
            "project": self.project,
            "to": self.to,
            "date": self.date,
            "event": self.event,
            "digest": self.digest,
            "materialised": self.materialised,
        }

    @property
    def queue(self) -> pathlib.Path:
        """The project queue holding the copy, whichever status folder the copy sits in."""
        return pathlib.Path(self.to).parent.parent

    def current(self, root: pathlib.Path) -> pathlib.Path:
        """Where the brief sits under `root` now, since enrichment moves it out of the recorded folder.

        A brief found nowhere keeps the recorded path, so it is skipped and retried.
        """
        return find_brief(self.id, root) or root / self.source

    def finished(self, root: pathlib.Path) -> bool:
        found = self.current(root)
        return found.exists() and found.parent.name == "done"

    def ended(self, event: str, today: str) -> "RouteRow":
        return dataclasses.replace(self, date=today, event=event)

    def edited(self, source: InboxBrief) -> bool:
        """True when `source` is not the text this row copied; a row with no recorded digest never is."""
        return bool(self.digest) and source.digest != self.digest

    def stale(self, root: pathlib.Path) -> bool:
        """True when the source has been edited since it was copied."""
        source = InboxBrief.read(self.current(root))
        return source is not None and self.edited(source)

    @property
    def copy_digest(self) -> str:
        """The source text the copy on disk was last made from; a row that never re-copied made it from `digest`."""
        return self.materialised or self.digest

    @property
    def unpublished(self) -> bool:
        """True when the copy on disk is of a later source than the one the published branch is known to hold."""
        return bool(self.digest) and self.copy_digest != self.digest

    def recopied(self, source: InboxBrief, today: str) -> "RouteRow":
        """This route as of `source` written into the copy; the published digest waits for `published`."""
        return dataclasses.replace(self, date=today, event="copied", materialised=source.digest)

    def published(self, today: str) -> "RouteRow":
        """This route once the published branch holds the copy on disk."""
        return dataclasses.replace(self, date=today, event="copied", digest=self.copy_digest)

    def routed_copy(self, text: str) -> bool:
        """True when `text` is the copy this route made: it carries the line the copy gained when it was written."""
        where = f"routed from {re.escape(self.source)} into project {re.escape(self.project)}"
        return re.search(rf"^\d{{4}}-\d{{2}}-\d{{2}}: {where}\.$", text, re.MULTILINE) is not None


def pending_of(rows: Iterable[RouteRow]) -> list[RouteRow]:
    """Routes copied and not yet ended; a copy made after an ending (a brief routed again once recalled) is pending."""
    open_: dict[tuple[str, str], RouteRow] = {}
    for r in rows:
        if r.event in ENDING:
            open_.pop((r.id, r.to), None)
        else:
            open_[(r.id, r.to)] = r
    return list(open_.values())


class Ledger:
    def __init__(self, root: pathlib.Path) -> None:
        self.root = root
        self.dir = root / STATE_DIR
        self.log = self.dir / "routed.jsonl"

    def rows(self) -> list[RouteRow]:
        if not self.log.exists():
            return []
        rows = []
        for n, line in enumerate(self.log.read_text().splitlines(), 1):
            if not line:
                continue
            try:
                rows.append(RouteRow.of(json.loads(line)))
            except (ValueError, KeyError, TypeError) as err:
                warn(f"skipping {self.log.name} line {n}: {type(err).__name__}: {err}", PREFIX)
        return rows

    def pending(self) -> list[RouteRow]:
        return pending_of(self.rows())

    def append(self, rows: Iterable[RouteRow]) -> None:
        self.dir.mkdir(exist_ok=True)
        with self.log.open("a") as fh:
            fh.writelines(json.dumps(r.row()) + "\n" for r in rows)

    def retract(self, rows: Iterable[RouteRow]) -> None:
        """Removes exactly these rows, so a rollback never erases a row another writer added since."""
        drop = [json.dumps(r.row()) for r in rows]
        kept = []
        for line in self.log.read_text().splitlines():
            if line in drop:
                drop.remove(line)
            else:
                kept.append(line)
        self.log.write_text("".join(line + "\n" for line in kept))

    @contextlib.contextmanager
    def locked(self, name: str = "routed", wait: float = LOCK_WAIT_S) -> Iterator[None]:
        """Hold the lock `name`; LedgerBusy when it stays held past `wait`."""
        self.dir.mkdir(exist_ok=True)
        with exclusive_lock(self.dir / f"{name}.lock", timeout=wait, poll=0.05) as held:
            if not held:
                raise LedgerBusy(f"{name} is being written by another run")
            yield


class Decisions:
    def __init__(self, root: pathlib.Path) -> None:
        self.path = root / STATE_DIR / "decisions.json"

    def load(self) -> dict[str, dict[str, str]]:
        try:
            stored = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}
        if not isinstance(stored, dict):
            return {}
        return {i: d for i, d in stored.items() if isinstance(d, dict)}

    def verdicts(self, briefs: Iterable[InboxBrief]) -> dict[str, str]:
        """The verdict on each brief decided at its current content, from one read of the file."""
        stored = self.load()
        return {
            b.id: stored[b.id].get("verdict", GENERIC)
            for b in briefs
            if stored.get(b.id, {}).get("digest") == b.digest
        }

    def record(self, decisions: Iterable[tuple[InboxBrief, str]]) -> None:
        fresh = {c.id: {"verdict": verdict, "digest": c.digest} for c, verdict in decisions}
        if fresh:
            atomic_write(self.path, json.dumps({**self.load(), **fresh}, indent=1) + "\n")

    def alerted(self) -> set[str]:
        return {i for i, d in self.load().items() if d.get("verdict") == ALERTED}


@dataclasses.dataclass(frozen=True)
class Desk:
    """A queue's routing: what it declares, what it has routed and what it has decided."""

    root: pathlib.Path
    table: RouteTable
    ledger: Ledger
    decisions: Decisions

    @classmethod
    def of(cls, root: pathlib.Path) -> "Desk":
        return cls(root, RouteTable.from_queue(root), Ledger(root), Decisions(root))

    def pointer(self, row: RouteRow) -> pathlib.Path:
        return self.root / POINTERS / f"{row.id}.md"
