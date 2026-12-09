#!/usr/bin/env python3
"""
route.py: route a queue's briefs into the project queues its tasks.toml declares.

  route.py plan [--project P]               what would move, what needs a judge, what stays
  route.py apply P ID... [--no-commit]      copy briefs into project P's queue
  route.py decide ID VERDICT                record a project, or "generic" to keep the brief here
  route.py recall ID                        undo a route that has landed
  route.py settle                           replace landed briefs with pointers
  route.py land                             publish copies that have not landed, then settle
  route.py tick [--no-judge]                settle, plan, apply, judge, land: the scheduled run
  route.py which NAME [--text T] [--dest-root D]
                                            the project queue a session's work files into
  route.py link-session SLUG [--session S] [--queue Q] [--fold-to F]
                                            make SLUG a project owned by one session
  route.py end-session [--session S]        fold every project the session owns back into this queue

Routes and the optional judge are declared in tasks.toml; see route_config.py. A session project is
a route with lifecycle = "session"; the commands that name a session also work from its own queue.
"""

import argparse
import datetime
import json
import os
import pathlib
import sys
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from _paths import SESSION_ENV, require_queue, resolve_root
from route_apply import APPLY_ERRORS, apply, apply_each, land_routes, settle, settle_quietly
from route_home import resolve
from route_judge import judge
from route_plan import Plan, plan
from route_recall import recall
from route_session import end_session, link_session, parent_desk
from route_state import GENERIC, Desk, Refused, RouteNotCommitted
from transition import find_brief
from triage_brief import InboxBrief
from triage_route import RouterPlan, routes_by_project

Handler = Callable[[Desk, argparse.Namespace], int]
FAILURES = (*APPLY_ERRORS, RouteNotCommitted)


def now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def print_json(found: Mapping[str, Any]) -> None:
    print(json.dumps(found, indent=1))


def moves_by_project(current: Plan) -> dict[str, list[str]]:
    return routes_by_project(RouterPlan.of(current).decide_all(v.brief for v in current.moves))


def run_judge(desk: Desk, current: Plan) -> dict[str, Any]:
    """The judge's outcome; one that dies costs this run its judging and never its landing."""
    try:
        return judge(desk, current).to_json()
    except Exception as err:  # noqa: BLE001 - whatever the judge command does, the run must still land
        print(
            f"route: the judge failed, landing without it: {type(err).__name__}: {err}",
            file=sys.stderr,
        )
        return {"error": f"{type(err).__name__}: {err}"}


def tick(desk: Desk, use_judge: bool = True) -> dict[str, Any]:
    settle_quietly(desk)
    current = plan(desk)
    desk.decisions.record([(v.brief, GENERIC) for v in current.shared])
    moves = moves_by_project(current)
    failed = apply_each(desk, moves)
    report: dict[str, Any] = {
        "at": now(),
        "applied": [i for ids in moves.values() for i in ids if i not in failed],
        "apply_failed": failed,
        "shared": len(current.shared),
    }
    if use_judge and desk.table.routing.judge:
        report["judged"] = run_judge(desk, current)
    report["landed"] = land_routes(desk)
    return report


def show_plan(desk: Desk, args: argparse.Namespace) -> int:
    print_json(plan(desk, args.project).to_json(desk))
    return 0


def run_apply(desk: Desk, args: argparse.Namespace) -> int:
    for target in apply(desk, args.project, args.ids, not args.no_commit):
        print(target)
    return 0


def decide(desk: Desk, args: argparse.Namespace) -> int:
    path = find_brief(args.id, desk.root)
    brief = InboxBrief.read(path) if path else None
    if brief is None:
        raise Refused(f"no brief {args.id} in {desk.root}")
    if args.verdict != GENERIC and desk.table.find(args.verdict) is None:
        raise Refused(f"{args.verdict!r} is neither {GENERIC!r} nor a project of this queue")
    desk.decisions.record([(brief, args.verdict)])
    return 0


def run_recall(desk: Desk, args: argparse.Namespace) -> int:
    row = recall(desk, args.id)
    print(f"{row.id} recalled from {row.project}")
    return 0


def run_settle(desk: Desk, args: argparse.Namespace) -> int:
    for row in settle(desk):
        print(f"{row.id} -> {row.project}")
    return 0


def run_land(desk: Desk, args: argparse.Namespace) -> int:
    published = land_routes(desk)
    print(f"route land {now()}: published {', '.join(published) or 'nothing'}")
    return 0


def run_tick(desk: Desk, args: argparse.Namespace) -> int:
    print_json(tick(desk, not args.no_judge))
    return 0


def run_which(desk: Desk, args: argparse.Namespace) -> int:
    text = sys.stdin.read() if args.text == "-" else args.text
    print_json(resolve(desk, args.name, text, args.session, args.dest_root).to_json())
    return 0


def run_link_session(desk: Desk, args: argparse.Namespace) -> int:
    print(link_session(desk, args.slug, args.session, args.queue, args.fold_to))
    return 0


def run_end_session(desk: Desk, args: argparse.Namespace) -> int:
    for project in end_session(desk, args.session):
        print(f"folded {project}")
    return 0


HANDLERS: dict[str, Handler] = {
    "plan": show_plan,
    "apply": run_apply,
    "decide": decide,
    "recall": run_recall,
    "settle": run_settle,
    "land": run_land,
    "tick": run_tick,
    "which": run_which,
    "link-session": run_link_session,
    "end-session": run_end_session,
}
SESSION_COMMANDS = frozenset(
    {"which", "link-session", "end-session"}
)  # these act on the queue a session folds into


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("plan").add_argument("--project", default="")
    apply_ = sub.add_parser("apply")
    apply_.add_argument("project")
    apply_.add_argument("ids", nargs="+")
    apply_.add_argument("--no-commit", action="store_true")
    decide_ = sub.add_parser("decide")
    decide_.add_argument("id")
    decide_.add_argument("verdict", help="a project of this queue, or 'generic'")
    sub.add_parser("recall").add_argument("id", help="a brief whose copy landed in a project queue")
    sub.add_parser("settle")
    sub.add_parser("land")
    sub.add_parser("tick").add_argument("--no-judge", action="store_true")
    which = sub.add_parser("which")
    which.add_argument("name", help="the session's name")
    which.add_argument("--text", default="", help="the open items' text; '-' reads stdin")
    which.add_argument(
        "--dest-root", type=pathlib.Path, help="a worktree of the repository holding the queue"
    )
    link = sub.add_parser("link-session")
    link.add_argument("slug")
    link.add_argument("--queue", type=pathlib.Path)
    link.add_argument("--fold-to", type=pathlib.Path)
    for session_command in (which, link, sub.add_parser("end-session")):
        session_command.add_argument("--session", default=os.environ.get(SESSION_ENV, ""))
    return ap


def main(argv: Sequence[str] | None = None, root: pathlib.Path | None = None) -> int:
    args = parser().parse_args(argv)
    queue = require_queue(root or resolve_root())
    desk = parent_desk(queue) if args.cmd in SESSION_COMMANDS else Desk.of(queue)
    try:
        return HANDLERS[args.cmd](desk, args)
    except FAILURES as err:
        print(f"route: {type(err).__name__}: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())  # pragma: no cover
