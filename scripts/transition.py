#!/usr/bin/env python3
"""
transition.py — resolve a brief by fuzzy query and move it between lifecycle states.

The queue's "execute a brief" lifecycle is a fixed sequence of file mutations: set
`status`, bump `updated`, append a dated execution-log line, move the file to the matching
folder, then commit under the shared lock via git_sync. Doing that by hand in every
session is exactly the kind of repetitive, error-prone work to design away — so this
encodes it once, tested, so it can never "fail differently twice".

It is the primitive behind the `action-task` skill, but is reusable by any caller
(handoff, weekly review, a cloud worker).

Stdlib only. Every git write goes through git_sync.sync_commit (the cross-process lock);
never raw git here.

Usage:
  # find which brief a phrase refers to (ranked candidates; JSON for machines)
  python scripts/transition.py resolve "staging vm"
  python scripts/transition.py resolve "staging vm" --json

  # move a brief between states (commits via the lock unless --no-sync)
  python scripts/transition.py move <brief-id> in-progress
  python scripts/transition.py move <brief-id> done   --log "shipped; tests green"
  # done needs a closing basis: every Success criteria line ticked (and at least one), or one of
  python scripts/transition.py move <brief-id> done --settle-with "PR #12 merged"   # it was done
  python scripts/transition.py move <brief-id> done --superseded-by <successor-id>  # a successor carries it
  python scripts/transition.py move <brief-id> done --wont-do "obsolete since X"    # it will not be done
  # parked needs a reason and a date to look again, so parking cannot quietly drain the queue
  python scripts/transition.py move <brief-id> parked --reason "waiting on legal" --revisit 2026-12-15
  python scripts/transition.py move <brief-id> in-progress --log "ESCALATED — needs a login"
  # "leave it until 1 December" is a dependency on the day, released by unblock.py on it
  python scripts/transition.py move <brief-id> blocked --blocked-by date:2026-12-01
  # "once that PR merges" is a dependency on the PR, released by unblock.py when GitHub says MERGED
  python scripts/transition.py move <brief-id> blocked --blocked-by pr:owner/repo#5516

  # declare what a ready, in-progress or parked brief waits on, in place (declaration.py)
  python scripts/transition.py declare <brief-id> --no-deps
  python scripts/transition.py declare <brief-id> --blocked-by other-brief,external:vendor-reply
  # an external: blocker that waits for a PR to merge needs the reason the work cannot stack on its branch
  python scripts/transition.py declare <brief-id> --blocked-by "external:owner/repo#12 to merge" \
      --why-not-stacked "needs the migration in #12"
"""

import argparse
import datetime
import json
import pathlib
import re
import sys
from collections.abc import Callable, Mapping
from itertools import chain
from typing import Any

from _concurrency import atomic_write, repo_lock
from _paths import known_roots, resolve_root, warn
from deps import (
    CONFIRMED_KEY,
    DECLARED_FIELD,
    PROBE_KEY,
    Brief,
    QueueRef,
    blocker_number,
    date_of,
    declares_dependencies,
    fm,
    fm_repeated,
    is_date,
    is_external,
    load_queue,
    parse_list,
    probe_gaps,
    queue_name,
    read_briefs,
    ref_problem,
    resolve_queue,
    same_queue,
)
from deps import (
    brief_id as identity_of,
)
from done_guard import (
    NoClosingBasisError,
    UntickedCriteriaError,
    VendorEvidenceError,
    criteria_count,
    settle_criteria,
    unticked_criteria,
)
from exit_basis import (
    CLOSED_EVIDENCE,
    CLOSED_REASON,
    CRITERIA_BASIS,
    LEAVING_DONE,
    LEAVING_PARKED,
    PARKED_REASON,
    SUPERSEDED_BY,
    claims_no_completion,
    is_closed_question,
    require_parking,
)
from facts import lacks_evidence
from git_sync import sync_commit
from picks import note_choice
from pr_wait import PrWait, is_pr_wait
from readiness import brief_missing_fields
from stack_reason import LOG_PREFIX, STACK_REASON, recorded_reason, stack_problem
from supersession import SUPERSEDED_NOTE, Successors
from vendor_evidence import closing_problems

# Every lifecycle state == a folder of the same name.
VALID_STATUSES = ("inbox", "ready", "in-progress", "blocked", "done", "parked")
# Folders that hold briefs. inbox is left out: free-text resolve skips raw pre-briefs, but
# find_brief still reaches them by exact id so they can be closed or, once enriched, promoted.
BRIEF_DIRS = ("ready", "in-progress", "blocked", "parked", "done")
# Targets that mean "work on this", so a brief arriving from any other folder must be enriched first.
ENRICHED_STATUSES = ("ready", "in-progress", "blocked")
# What "action a task" should consider: actionable, not raw and not already finished.
RESOLVE_STATUSES = ("ready", "in-progress", "blocked", "parked")
# Default execution-log line per target state when the caller gives none.
DEFAULT_LOG = {
    "in-progress": "started",
    "done": "completed",
    "parked": "parked",
    "blocked": "blocked",
    "ready": "moved back to ready",
    "inbox": "returned to inbox",
}


def find_brief(brief_id: str, root: pathlib.Path) -> pathlib.Path | None:
    """Locate a brief across the folders by file stem, else by frontmatter `id:` (what check_deps reports).

    A stem match wins, and brief folders win over inbox. None if absent.
    """
    folders = [root / d for d in (*BRIEF_DIRS, "inbox")]
    by_stem = (d / f"{brief_id}.md" for d in folders)
    by_id = (
        f
        for d in folders
        for f, text in read_briefs(d)
        if identity_of(fm(text), f.stem) == brief_id
    )
    return next((p for p in chain(by_stem, by_id) if p.exists()), None)


def _require_enriched(brief_id: str, new_status: str, path: pathlib.Path) -> None:
    """Refuse to promote a brief that still lacks a goal, success criteria or context.

    inbox/, parked/ and done/ hold un-enriched briefs freely; only a move from one of them into
    a gated state is checked, so a brief cannot skip the gate by detouring through parked/.
    """
    source = path.parent.name
    if source in ENRICHED_STATUSES or new_status not in ENRICHED_STATUSES:
        return
    missing = brief_missing_fields(path.read_text())
    if missing:
        raise ValueError(
            f"{brief_id!r} is still in {source}/ and cannot move to {new_status} without "
            f"{', '.join(missing)}; enrich it first"
        )


def _require_declared(brief_id: str, new_status: str, path: pathlib.Path, no_deps: bool) -> None:
    """Refuse to promote a brief into work that never said what it waits on; --no-deps says "nothing"."""
    source = path.parent.name
    if no_deps or source in ENRICHED_STATUSES or new_status not in ("ready", "in-progress"):
        return
    if not declares_dependencies(fm(path.read_text())):
        raise ValueError(
            f"{brief_id!r} declares no dependencies; move it to blocked with --blocked-by <id|external:reason>, "
            f"or pass --no-deps when it depends on nothing"
        )


_FRONTMATTER = re.compile(r"(---\n)(.*?)(\n---)", re.DOTALL)


def _tokens(query: str) -> list[str]:
    """Lowercase alphanumeric tokens of length >= 2 (a lone letter would match too much)."""
    return [t for t in re.split(r"[^a-z0-9]+", query.lower()) if len(t) >= 2]


def _score(query: str, brief: dict[str, str]) -> int:
    """Relevance of a brief to a free-text query: exact id is decisive, else weighted token hits.

    Tie-breakers stop a long id that merely *contains* the words from outranking the short,
    specific id the query nearly IS: reward how much of the id the query covers (tightness)
    and a contiguous phrase match in the id or title.
    """
    bid = (brief.get("id") or "").lower()
    score = 1000 if (bid and query.strip().lower() == bid) else 0
    title = (brief.get("title") or "").lower()
    tags = (brief.get("tags") or "").lower()
    domain = (brief.get("domain") or "").lower()
    qtoks = _tokens(query)
    for tok in qtoks:
        if tok in bid:
            score += 100
        if tok in title:
            score += 40
        if tok in tags:
            score += 15
        if tok in domain:
            score += 10
    id_toks = _tokens(bid)
    if qtoks and id_toks:
        matched = sum(1 for t in id_toks if t in qtoks)
        score += 60 * matched // len(id_toks)  # tightness: fraction of the id the query covers
        if "-".join(qtoks) in bid:
            score += 60  # query phrase is contiguous in the id
    if qtoks and query.strip().lower() in title:
        score += 30  # query phrase is contiguous in the title
    return score


def resolve_brief(
    query: str, root: pathlib.Path, statuses: tuple[str, ...] = RESOLVE_STATUSES
) -> list[dict[str, Any]]:
    """Rank actionable briefs by relevance to `query`. Best first; non-matches dropped."""
    hits: list[dict[str, Any]] = []
    for d in statuses:
        for f, text in read_briefs(root / d):
            brief = fm(text)
            s = _score(query, brief)
            if s > 0:
                hits.append(
                    {
                        "id": brief.get("id", f.stem),
                        "title": brief.get("title", ""),
                        "status": d,
                        "score": s,
                        "path": f,
                    }
                )
    hits.sort(key=lambda h: (-h["score"], h["id"]))
    return hits


def set_field(block: str, key: str, value: str) -> str:
    """Set `key: value` in a frontmatter block, appending the line when the key is absent."""
    line = f"{key}: {value}".rstrip()
    block, n = re.subn(rf"(?m)^{re.escape(key)}:.*$", lambda _: line, block, count=1)
    return block if n else block + "\n" + line


def set_frontmatter_fields(text: str, fields: Mapping[str, str]) -> str:
    """`text` with each `key: value` of `fields` set in its frontmatter block; a brief with no block raises."""
    m = _FRONTMATTER.match(text)
    if not m:
        raise ValueError("the brief has no frontmatter block, so nothing can be written to it")
    block = m.group(2)
    for key, value in fields.items():
        block = set_field(block, key, value)
    return text[: m.start(2)] + block + text[m.end(2) :]


def ensure_frontmatter(text: str, brief_id: str, status: str, today: str) -> str:
    """Prefix a brief that has no frontmatter block with the minimal one, dated as add_task dates it."""
    if _FRONTMATTER.match(text):
        return text
    block = f"id: {brief_id}\ncreated: {today}\nupdated: {today}\nstatus: {status}"
    return f"---\n{block}\n---\n\n{text.lstrip(chr(10))}"


def _update_frontmatter(
    text: str,
    new_status: str,
    today: str,
    assignee: str | None = None,
    blocked_by: list[str] | None = None,
    declared: bool = False,
    touch: bool = True,
) -> str:
    """Set `status:`/`updated:` (plus `assignee:` and `blocked_by:` when given) in the block.

    `touch=False` leaves `updated:` alone, so a script's bookkeeping is not mistaken for the owner
    working on the brief.

    `declared` stamps `deps_declared: <today>`: the waits were judged, not backfilled.

    `assignee=None` leaves any existing claim untouched, so briefs written before the field
    existed keep transitioning unchanged; pass "" to release a claim. `blocked_by=None`
    leaves the list alone; a list replaces it. Text with no frontmatter block raises, because
    there is nowhere to write the change; `ensure_frontmatter` gives such a brief one first.
    """
    m = _FRONTMATTER.match(text)
    if not m:
        raise ValueError("the brief has no frontmatter block, so nothing can be written to it")
    block = m.group(2)
    block = re.sub(r"(?m)^status:.*$", f"status: {new_status}", block, count=1)
    if touch:
        block = re.sub(r"(?m)^updated:.*$", f"updated: {today}", block, count=1)
    if assignee is not None:
        block = set_field(block, "assignee", assignee)
    if blocked_by is not None:
        block = set_field(block, "blocked_by", "[" + ", ".join(blocked_by) + "]")
    if declared:
        block = set_field(block, DECLARED_FIELD, today)
    return text[: m.start(2)] + block + text[m.end(2) :]


def _set_repeated(block: str, key: str, values: list[str]) -> str:
    """Replace every `key:` line in a frontmatter block with one line per value (none removes them)."""
    kept = [ln for ln in block.splitlines() if not ln.startswith(f"{key}:")]
    return "\n".join(kept + [f"{key}: {v}" for v in values])


def _override_numbered(block: str, key: str, values: list[str]) -> str:
    """Set `key:` lines for the blocker numbers in `values`, keeping the lines of every other blocker."""
    numbers = {blocker_number(v) for v in values}
    kept = [
        v
        for v in (
            ln.partition(":")[2].strip() for ln in block.splitlines() if ln.startswith(f"{key}:")
        )
        if blocker_number(v) not in numbers
    ]
    return _set_repeated(block, key, sorted(kept + values, key=lambda v: blocker_number(v) or 0))


def drop_blocker_lines(block: str, number: int) -> str:
    """Remove blocker `number`'s probe and confirmation lines and renumber the later ones down by one."""
    out = []
    for line in block.splitlines():
        key, _, rest = line.partition(":")
        n = blocker_number(rest)
        if key in (PROBE_KEY, CONFIRMED_KEY) and n is not None:
            if n == number:
                continue
            if n > number:
                line = f"{key}: {n - 1}:{rest.partition(':')[2]}"
        out.append(line)
    return "\n".join(out)


def carry_blocker_lines(block: str, old: list[str], new: list[str]) -> str:
    """Renumber probe and confirmation lines to follow their blocker into `new`; a removed blocker's lines go."""
    kept, carried = [], []
    for line in block.splitlines():
        key, _, rest = line.partition(":")
        n = blocker_number(rest)
        if key not in (PROBE_KEY, CONFIRMED_KEY) or n is None:
            kept.append(line)
            continue
        blocker = old[n - 1] if 0 < n <= len(old) else None
        if blocker in new:
            carried.append((key, new.index(blocker) + 1, rest.partition(":")[2]))
    return "\n".join(kept + [f"{k}: {n}:{t}" for k, n, t in sorted(carried)])


def _update_probes(
    text: str,
    new_status: str,
    probes: list[str],
    confirmed: list[str],
    old_blocked_by: list[str],
    blocked_by: list[str],
) -> str:
    """Blocked briefs carry their `blocked_probe:` lines; leaving blocked/ drops them with the blocker."""
    m = _FRONTMATTER.match(text)
    if not m:
        return text
    block = carry_blocker_lines(m.group(2), old_blocked_by, blocked_by)
    if new_status != "blocked":
        block = _set_repeated(_set_repeated(block, PROBE_KEY, []), CONFIRMED_KEY, [])
    else:
        for key, values in ((PROBE_KEY, probes), (CONFIRMED_KEY, confirmed)):
            if values:
                block = _override_numbered(block, key, values)
    return text[: m.start(2)] + block + text[m.end(2) :]


def _require_probes(brief_id: str, text: str, blocked_by: list[str]) -> None:
    """Refuse a move into blocked/ while any `external:` blocker has no probe a script can run."""
    gaps = probe_gaps(blocked_by, fm_repeated(text))
    if gaps:
        raise ValueError(
            f"{brief_id!r} cannot enter blocked/: blocker(s) {gaps} have no probe. Add `blocked_probe: N: <command>` "
            "(exit 0 = cleared, 10 = still blocked, anything else = unverified) or `blocked_probe: N: human` "
            "with a dated `blocked_confirmed: N: <YYYY-MM-DD> <who>` line, via --probe and --confirmed."
        )


def _set_fields(text: str, fields: Mapping[str, str]) -> str:
    """Set each `key: value` in the frontmatter block, each value flattened onto one line.

    A brief with no block raises, so a caller that asked for a record never gets a silent no-op.
    """
    if not fields:
        return text
    return set_frontmatter_fields(text, {k: " ".join(v.split()) for k, v in fields.items()})


def _append_log(text: str, today: str, message: str) -> str:
    """Append a dated line to the Execution log (creating the section if it is missing)."""
    line = f"{today}: {message}"
    if "## Execution log" in text:
        return text.rstrip("\n") + "\n" + line + "\n"
    return text.rstrip("\n") + "\n\n## Execution log\n\n" + line + "\n"


def find_successor(successor: str, root: pathlib.Path) -> pathlib.Path | None:
    """The brief a `--superseded-by` item names: `<queue>:<id>` in that known queue, else a plain id in `root`."""
    ref = QueueRef.parse(successor)
    if ref is None:
        return find_brief(successor, root)
    target = resolve_queue(ref.queue, known_roots(root))
    return None if target is None else find_brief(ref.id, target)


def _unresolved_successor(brief_id: str, ref: QueueRef, root: pathlib.Path) -> ValueError:
    roots = known_roots(root)
    known = ", ".join(sorted({queue_name(r) for r in roots}))
    why = ref_problem(ref, roots) or f"{ref}: no such brief"
    return ValueError(
        f"unresolved successor: {why}; known queues: {known}; {brief_id!r} was NOT moved"
    )


def _successor_finder(brief_id: str, root: pathlib.Path) -> Callable[[str], pathlib.Path | None]:
    """`find_successor`, except a `<queue>:<id>` that names nothing raises with the known queues listed."""

    def find(sid: str) -> pathlib.Path | None:
        path = find_successor(sid, root)
        ref = QueueRef.parse(sid)
        if path is None and ref:
            raise _unresolved_successor(brief_id, ref, root)
        return path

    return find


def _supersede(
    brief_id: str, text: str, successor_ids: list[str], root: pathlib.Path, own: pathlib.Path
) -> str:
    """Require every successor to be a live brief other than `own`.

    Then tick the open criteria as carried, or raise naming those they lack.
    """
    # Resolved even with no open criteria: a dangling successor would otherwise be recorded as the close basis.
    successors = Successors.resolve(brief_id, own, successor_ids, _successor_finder(brief_id, root))
    open_lines = unticked_criteria(text)
    if not open_lines:
        return text
    successors.require_carried(brief_id, open_lines)
    return settle_criteria(
        text, f"superseded: carried to {', '.join(dict.fromkeys(successor_ids))}"
    )


def _closing_fields(
    settle_with: str | None, superseded_by: list[str] | None, wont_do: str | None
) -> dict[str, str]:
    """The `closed_reason:` (and evidence or successors) the basis a brief closes on records; a won't-do is never a completion."""
    if wont_do:
        return {CLOSED_REASON: "wont-do", CLOSED_EVIDENCE: wont_do}
    if superseded_by:
        successors = ", ".join(dict.fromkeys(superseded_by))
        return {CLOSED_REASON: "superseded", SUPERSEDED_BY: f"[{successors}]"}
    if settle_with:
        return {CLOSED_REASON: "evidence", CLOSED_EVIDENCE: settle_with}
    return {CLOSED_REASON: CRITERIA_BASIS}


def _closed_text(
    brief_id: str,
    text: str,
    settle_with: str | None,
    superseded_by: list[str] | None,
    wont_do: str | None,
    root: pathlib.Path,
    path: pathlib.Path,
    closing: Mapping[str, str],
) -> str:
    """The brief's text ready for done/: open criteria ticked on a stated basis, else refused.

    Without a basis the brief must already show every criterion ticked, and at least one: an
    empty list proves nothing, so it is refused rather than let through. A close that claims no completion
    (`closing` says won't do, superseded or duplicate) skips the vendor evidence `closing_problems` checks.
    """
    if superseded_by:
        text = _supersede(brief_id, text, superseded_by, root, path)
    if settle_with:
        text = settle_criteria(text, settle_with)
    if wont_do:
        text = settle_criteria(text, f"not done: won't do: {wont_do}")
    open_lines = unticked_criteria(text)
    if open_lines:
        raise UntickedCriteriaError(brief_id, open_lines)
    owes_evidence = not claims_no_completion({**fm(text), **closing})
    if owes_evidence and (problems := closing_problems(text, root, path)):
        raise VendorEvidenceError(brief_id, problems)
    if not (
        settle_with
        or superseded_by
        or wont_do
        or criteria_count(text)
        or is_closed_question(fm(text))
    ):
        raise NoClosingBasisError(brief_id)
    return text


def _without_keys(text: str, keys: tuple[str, ...]) -> str:
    """`text` with each of `keys` removed from its frontmatter block; text with no block is unchanged."""
    m = _FRONTMATTER.match(text)
    if not m:
        return text
    kept = [ln for ln in m.group(2).splitlines() if ln.partition(":")[0] not in keys]
    return text[: m.start(2)] + "\n".join(kept) + text[m.end(2) :]


def _check_blockers(brief_id: str, blocked_by: list[str], root: pathlib.Path) -> None:
    """Refuse a self-block, an unknown blocker id, a malformed `date:` or `pr:`, or a `<queue>:<id>` naming no known brief."""
    if brief_id in blocked_by:
        raise ValueError(f"{brief_id!r} cannot be blocked by itself")
    bad_dates = [b for b in blocked_by if is_date(b) and date_of(b) is None]
    if bad_dates:
        raise ValueError(f"malformed date blocker(s) {bad_dates}; write date:YYYY-MM-DD")
    bad_prs = [b for b in blocked_by if is_pr_wait(b) and PrWait.parse(b) is None]
    if bad_prs:
        raise ValueError(f"malformed pr blocker(s) {bad_prs}; write pr:owner/repo#N")
    if not blocked_by:
        return  # nothing to look up; reading the whole queue per move would make a bulk sweep quadratic
    known = {b.id for b in load_queue(root)}
    refs = [ref for item in blocked_by if (ref := QueueRef.parse(item))]
    unknown = [
        b
        for b in blocked_by
        if not (is_external(b) or is_date(b) or is_pr_wait(b))
        and b not in known
        and QueueRef.parse(b) is None
    ]
    if unknown:
        raise ValueError(
            f"unknown blocker id(s) {unknown}; use a brief id, <queue>:<id>, date:YYYY-MM-DD or external:<reason>"
        )
    roots = known_roots(root)
    problems = [p for ref in refs if (p := ref_problem(ref, roots))]
    if problems:
        raise ValueError(f"unresolved blocker(s): {'; '.join(problems)}")


def _warn_missing_evidence(brief_id: str, text: str, root: pathlib.Path) -> None:
    """Say so when a brief that requires evidence is done without any; the move is never blocked."""
    if Brief(brief_id, "done", fm(text)).evidence_required and lacks_evidence(root, brief_id):
        warn(f"{brief_id} requires evidence but facts/{brief_id}.toml records none")


def move_brief(
    brief_id: str,
    new_status: str,
    root: pathlib.Path,
    log: str | None = None,
    today: str | None = None,
    assignee: str | None = None,
    blocked_by: list[str] | None = None,
    only_if: Callable[[], bool] | None = None,
    probes: list[str] | None = None,
    confirmed: list[str] | None = None,
    no_deps: bool = False,
    settle_with: str | None = None,
    superseded_by: list[str] | None = None,
    fields: Mapping[str, str] | None = None,
    wont_do: str | None = None,
    reason: str | None = None,
    revisit: str | None = None,
    why_not_stacked: str | None = None,
) -> pathlib.Path:
    """Move a brief to `new_status`, updating its frontmatter and log, atomically under repo_lock.

    The read-modify-write-rename is wrapped in repo_lock so two concurrent actors moving
    the same brief serialize: whichever acquires the lock first moves the file; the second
    finds the source path gone and raises ValueError (claimed by another actor).

    Strategy: locate the source path BEFORE acquiring the lock (read-only, no contention),
    then re-verify it still exists INSIDE the lock before writing. This makes the claim
    atomic even across threads that both ran find_brief concurrently.

    A non-empty `assignee` is also checked against the current one under the lock and
    raises ValueError rather than stealing another actor's claim; `assignee=""` releases
    whoever holds it. Moving to `blocked` needs a non-empty `blocked_by` (ids, or
    `external:<reason>`) so a blocked brief always says what it waits for. Leaving blocked/ or
    passing `no_deps` writes `[]`; any other move leaves the field exactly as it was, absent
    included, because the key's presence is the declaration. `only_if` is re-evaluated under the lock; when it is false the brief is
    left alone and ValueError is raised. Moving to done refuses while a Success criteria line is
    unticked: `settle_with` ticks each with that note (the evidence the caller already holds),
    `superseded_by` (every successor must resolve to a live brief outside done/) ticks them
    once a successor carries each, and `wont_do` ticks them as "not done" for a brief that will not be done. With none of those the brief needs at least one
    criterion, all ticked. A brief whose criteria rest on vendor data also needs real-tenant counts and no
    warn-severity "error test" (VendorEvidenceError), unless the close claims no completion (won't-do, superseded, duplicate). The basis lands in `closed_reason:`; won't-do is exclusive with the other two
    so it can never be counted as completed. Moving to parked needs `reason` and an ISO `revisit` date,
    written as `parked_reason:` and `revisit:` and into the log line. An `external:` blocker that waits
    for a pull request to merge is refused without `why_not_stacked` (why the work cannot stack on that
    PR's branch), which is written as `why_not_stacked:` and into the log line. Callers commit separately via
    sync_commit. `fields` sets extra frontmatter keys, after those. Returns the new path.
    """
    if new_status not in VALID_STATUSES:
        raise ValueError(f"invalid status: {new_status!r} (one of {VALID_STATUSES})")
    if settle_with and SUPERSEDED_NOTE.search(settle_with):
        raise ValueError(
            f"settle_with cannot record a supersession ({settle_with!r}): it ticks criteria "
            "without checking they were carried. Use superseded_by (--superseded-by) instead."
        )
    if superseded_by and new_status != "done":
        raise ValueError("superseded_by only applies when moving a brief to done")
    if wont_do and new_status != "done":
        raise ValueError("wont_do only applies when moving a brief to done")
    if wont_do is not None and not wont_do.strip():
        raise ValueError("wont_do needs the reason it will not be done")
    if wont_do and (settle_with or superseded_by):
        raise ValueError(
            "--wont-do cannot be combined with --settle-with or --superseded-by: "
            "a brief that will not be done must not be recorded as done or superseded"
        )
    if wont_do:
        wont_do = " ".join(wont_do.split())
    parking = require_parking(new_status, reason, revisit)
    if assignee is not None:
        assignee = assignee.strip()  # a whitespace-only claim is a release, not a claimant
    if new_status == "blocked" and not blocked_by:
        raise ValueError("moving to blocked needs --blocked-by (brief ids or external:<reason>)")
    blocked_by = (blocked_by or []) if new_status == "blocked" else []
    _check_blockers(brief_id, blocked_by, root)
    if problem := stack_problem(blocked_by, why_not_stacked):
        raise ValueError(problem)
    stacking = {STACK_REASON: recorded_reason(why_not_stacked)} if why_not_stacked else {}
    path = find_brief(brief_id, root)
    if path is None:
        raise ValueError(f"no brief with id {brief_id!r}")
    # Only a judgement may write `[]`: the blockers resolved, or the caller said "nothing".
    written = (
        blocked_by
        if new_status == "blocked"
        else []
        if no_deps or path.parent.name == "blocked"
        else None
    )
    _require_enriched(brief_id, new_status, path)
    _require_declared(brief_id, new_status, path, no_deps)
    today = today or datetime.date.today().isoformat()
    default = f"superseded by {', '.join(dict.fromkeys(superseded_by))}" if superseded_by else None
    message = log or default or DEFAULT_LOG.get(new_status, "moved")
    if parking:
        message = f"{message}: {parking[PARKED_REASON]} (revisit {revisit})"
    if stacking:
        message = f"{message}; {LOG_PREFIX} {stacking[STACK_REASON]}"
    with repo_lock(root) as acquired:
        if not acquired:
            raise RuntimeError(f"timed out waiting for the queue lock; {brief_id!r} was NOT moved")
        # Re-verify the source still exists: another actor may have claimed it
        # (moved/deleted it) while we were waiting for the lock.
        if not path.exists():
            raise ValueError(f"no brief with id {brief_id!r} (claimed by another actor)")
        if only_if is not None and not only_if():
            raise ValueError(f"{brief_id!r} changed while waiting for the lock; not moved")
        # A brief written without frontmatter gets the minimal block first, so every field below has a home.
        text = ensure_frontmatter(path.read_text(), path.stem, path.parent.name, today)
        # Checked under the lock on the text about to be moved, so a caller that ignored a failed
        # tick step still cannot land an open brief in done/.
        closing: dict[str, str] = {}
        if new_status == "done":
            closing = {**_closing_fields(settle_with, superseded_by, wont_do), **(fields or {})}
            text = _closed_text(
                brief_id, text, settle_with, superseded_by, wont_do, root, path, closing
            )
        if assignee:
            held = fm(text).get("assignee", "")
            if held and held != assignee:
                raise ValueError(
                    f"{brief_id!r} is already claimed by {held!r}; refusing to reassign it "
                    f"to {assignee!r}. Coordinate with them, or release it first with "
                    f'--assignee "".'
                )
        old_blocked_by = parse_list(fm(text).get("blocked_by", ""))
        text = _update_frontmatter(
            text, new_status, today, assignee=assignee, blocked_by=written, declared=no_deps
        )
        text = _update_probes(
            text, new_status, probes or [], confirmed or [], old_blocked_by, blocked_by
        )
        if new_status == "blocked":
            _require_probes(brief_id, text, blocked_by)
        text = _without_keys(text, (*LEAVING_DONE, *LEAVING_PARKED, STACK_REASON))
        text = _set_fields(text, {**closing, **parking, **stacking, **(fields or {})})
        text = _append_log(text, today, message)
        new_path = root / new_status / path.name
        atomic_write(new_path, text)
        if new_path != path:
            path.unlink()
    if new_status == "done":
        _warn_missing_evidence(brief_id, text, root)
    return new_path


def _print_table(hits: list[dict[str, Any]]) -> None:
    print(f"{'score':>5}  {'status':<12} id  —  title")
    for h in hits:
        print(f"{h['score']:>5}  {h['status']:<12} {h['id']}  —  {h['title']}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Resolve and transition queue briefs.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("resolve", help="find which brief a phrase refers to")
    r.add_argument("query")
    r.add_argument("--root", default=None)
    r.add_argument("--json", action="store_true")

    m = sub.add_parser("move", help="transition a brief to a new lifecycle state")
    m.add_argument("brief_id")
    m.add_argument("status", choices=VALID_STATUSES)
    m.add_argument("--root", default=None)
    m.add_argument("--log", default=None, help="execution-log line (default per target state)")
    m.add_argument(
        "--assignee",
        default=None,
        help="claim the brief for someone (person or agent); '' releases it",
    )
    m.add_argument(
        "--blocked-by",
        default=None,
        help="comma-separated brief ids, <queue>:<id>, external:<reason> or date:YYYY-MM-DD (required for blocked)",
    )
    m.add_argument(
        "--probe",
        action="append",
        default=None,
        help="`N: <command>` probe for blocker N of --blocked-by (repeatable; `N: human` needs --confirmed)",
    )
    m.add_argument(
        "--confirmed",
        action="append",
        default=None,
        help="`N: <YYYY-MM-DD> <who>` confirming a `human` probe for blocker N is still blocked (repeatable)",
    )
    m.add_argument(
        "--no-deps",
        action="store_true",
        help="declare that a brief promoted out of inbox/ or parked/ depends on nothing",
    )
    m.add_argument(
        "--why-not-stacked",
        default=None,
        metavar="REASON",
        help="needed for an external: blocker that waits for a PR to merge: why the work cannot be "
        "stacked on that PR's branch (recorded as why_not_stacked:)",
    )
    m.add_argument(
        "--settle-with",
        default=None,
        metavar="EVIDENCE",
        help="close with open criteria ticked, each annotated with this evidence (a merged PR, a commit)",
    )
    m.add_argument(
        "--superseded-by",
        action="append",
        metavar="SUCCESSOR_ID",
        help="close as superseded (repeatable); open criteria must already be in a successor",
    )
    m.add_argument(
        "--wont-do",
        default=None,
        metavar="REASON",
        help="close a brief that will not be done (vague, obsolete); recorded as won't-do, never as completed",
    )
    m.add_argument("--reason", default=None, help="why it is parked (required for parked)")
    m.add_argument(
        "--revisit",
        default=None,
        metavar="YYYY-MM-DD",
        help="when to look again (required for parked)",
    )
    m.add_argument("--today", default=None, help="override date (testing)")
    m.add_argument("--no-sync", action="store_true", help="skip the git commit/push")

    d = sub.add_parser("declare", help="write a brief's blocked_by in place, without moving it")
    d.add_argument("brief_id")
    what = d.add_mutually_exclusive_group(required=True)
    what.add_argument(
        "--blocked-by",
        help="comma-separated brief ids, <queue>:<id>, external:<reason> or date:YYYY-MM-DD",
    )
    what.add_argument("--no-deps", action="store_true", help="the brief depends on nothing")
    d.add_argument(
        "--why-not-stacked",
        default=None,
        metavar="REASON",
        help="needed for an external: blocker that waits for a PR to merge: why the work cannot be "
        "stacked on that PR's branch (recorded as why_not_stacked:)",
    )
    d.add_argument("--root", default=None)
    d.add_argument("--log", default=None, help="execution-log line")
    d.add_argument("--today", default=None, help="override date (testing)")
    d.add_argument("--no-sync", action="store_true", help="skip the git commit/push")

    a = ap.parse_args(argv)
    root = pathlib.Path(a.root) if a.root else resolve_root()
    if a.cmd == "declare":
        from declaration import (
            run_declare,
        )  # declaration imports this module; defer to break the cycle

        run_declare(a, root)
        return

    if a.cmd == "resolve":
        hits = resolve_brief(a.query, root)
        if a.json:
            print(
                json.dumps(
                    [
                        {
                            "id": h["id"],
                            "title": h["title"],
                            "status": h["status"],
                            "score": h["score"],
                            "path": str(h["path"]),
                        }
                        for h in hits
                    ],
                    indent=2,
                )
            )
            return
        if not hits:
            print(f"No matching brief for: {a.query}")
            return
        _print_table(hits)
        return

    # An assignee is one frontmatter line; a newline in it would inject further keys.
    if a.assignee is not None and ("\n" in a.assignee or "\r" in a.assignee):
        print("error: --assignee must be a single line (no newlines)", file=sys.stderr)
        sys.exit(1)

    try:
        new_path = move_brief(
            a.brief_id,
            a.status,
            root,
            log=a.log,
            today=a.today,
            assignee=a.assignee,
            blocked_by=parse_list(a.blocked_by or ""),
            probes=a.probe,
            confirmed=a.confirmed,
            no_deps=a.no_deps,
            settle_with=a.settle_with,
            superseded_by=a.superseded_by,
            wont_do=a.wont_do,
            reason=a.reason,
            revisit=a.revisit,
            why_not_stacked=a.why_not_stacked,
        )
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
    touched = _cascade(a.brief_id, root, a.today) if a.status == "done" else []
    local = next((t for t in touched if same_queue(t.root, root)), None)
    if not a.no_sync:
        sync_commit(
            f"brief({a.brief_id}): → {a.status}",
            root,
            ids=[new_path.stem, *(local.ids if local else [])],
        )
        for other in (t for t in touched if t is not local):
            sync_commit(
                f"brief({a.brief_id}): done in {queue_name(root)}, dependents updated",
                other.root,
                ids=other.ids,
            )
    if a.status == "in-progress":
        note_choice(root, "pick", a.brief_id)
    print(f"{a.brief_id} → {a.status}: {new_path}")
    if a.status == "done":
        print(_next_line(root))


def _cascade(brief_id: str, root: pathlib.Path, today: str | None) -> list[Any]:
    """Tell dependents what landed and release what is free, in this queue and every known one."""
    from cascade import cascade_done  # cascade imports this module; defer to break the cycle

    touched = cascade_done(root, brief_id, known_roots(root), today=today)
    for t in touched:
        prefix = "" if same_queue(t.root, root) else f"{queue_name(t.root)}:"
        for released_id in t.released:
            print(f"unblocked {prefix}{released_id} → ready")
    return touched


def _next_line(root: pathlib.Path) -> str:
    """What the picker would start next, so the session names it or continues into it."""
    from prioritise import next_runnable  # prioritise imports this module's neighbours; defer

    top = next_runnable(root)
    if top is None:
        return "next: nothing runnable in ready/"
    return f"next: {top['id']}  —  {top.get('title', '')}  (score {top['_score']:g})"


if __name__ == "__main__":
    main()  # pragma: no cover
