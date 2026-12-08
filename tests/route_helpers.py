"""Builders for the routing tests: queues with a [routing] table and [[route]] tables, briefs, and a published queue."""

import datetime
import json
import pathlib
import shlex
import subprocess
import sys
from collections.abc import Sequence

import init_queue
import route_judge
from route_judge import JudgeOutcome, judge
from route_plan import plan
from route_state import Desk, RouteRow
from triage_alerts import AlertLedger

from tests.test_git_sync import git, make_repo

QUEUE_DIR = ".tasks"


def toml_list(items: Sequence[str]) -> str:
    return "[" + ", ".join(f'"{item}"' for item in items) + "]"


def route_block(project: str, queue: pathlib.Path | str, **fields: object) -> str:
    """One `[[route]]` table; a list field is written as a TOML array, anything else as a string."""
    lines = ["[[route]]", f'project = "{project}"', f'queue = "{queue}"']
    for key, value in fields.items():
        written = toml_list(value) if isinstance(value, list) else f'"{value}"'
        lines.append(f"{key} = {written}")
    return "\n".join(lines) + "\n"


def routing_block(**fields: Sequence[str] | str) -> str:
    lines = ["[routing]"]
    for key, value in fields.items():
        written = f'"{value}"' if isinstance(value, str) else toml_list(value)
        lines.append(f"{key} = {written}")
    return "\n".join(lines) + "\n"


def make_queue(parent: pathlib.Path, name: str, *tables: str) -> pathlib.Path:
    """A scaffolded queue called `name` under `parent`, with `tables` appended to its tasks.toml."""
    root = init_queue.init_queue(parent / name / QUEUE_DIR, name=name)
    config = root / "tasks.toml"
    config.write_text(config.read_text() + "\n" + "\n".join(tables))
    return root


def write_brief(
    root: pathlib.Path,
    brief_id: str,
    title: str = "",
    body: str = "",
    folder: str = "ready",
    tags: Sequence[str] = (),
) -> pathlib.Path:
    """A brief in `folder` whose title and body are exactly what the caller says, for scoring."""
    path = root / folder / f"{brief_id}.md"
    path.write_text(
        f"---\nid: {brief_id}\ntitle: {title or brief_id}\nstatus: {folder}\n"
        f"tags: {toml_list(tags)}\n---\n\n{body}\n"
    )
    return path


def desk_with(
    tmp_path: pathlib.Path, *routes: str, routing: str = "", targets: Sequence[str] = ()
) -> tuple[Desk, dict[str, pathlib.Path]]:
    """A source queue routing to one queue per name in `targets`; returns its desk and the target queues.

    Each `routes` entry is a `route_block` that may use `{name}` to name a target's path.
    """
    queues = {name: make_queue(tmp_path, name) for name in targets}
    filled = [block.format(**{n: q for n, q in queues.items()}) for block in routes]
    source = make_queue(tmp_path, "source", routing, *filled)
    return Desk.of(source), queues


def published_queue(tmp_path: pathlib.Path) -> pathlib.Path:
    """A clone holding a `.tasks` queue, pushed to a bare origin it tracks; returns the queue directory."""
    clone = make_repo(tmp_path)
    queue = init_queue.init_queue(clone / QUEUE_DIR, name="shop")
    publish(clone, "queue")
    subprocess.run(["git", "-C", str(clone), "branch", "-q", "-u", "origin/main"], check=True)
    return queue


def publish(clone: pathlib.Path, message: str) -> None:
    git(clone, "add", "-A")
    git(clone, "commit", "-qm", message)
    git(clone, "push", "-q", "origin", "main")


def published_root_queue(parent: pathlib.Path, name: str = "shop") -> pathlib.Path:
    """A queue that is the top of its own repository, pushed to a bare origin it tracks.

    Such a queue is delivered to directly; one inside a larger repository is landed as a host.
    """
    clone = make_repo(parent / name)
    init_queue.init_queue(clone, name=name)
    publish(clone, "queue")
    subprocess.run(["git", "-C", str(clone), "branch", "-q", "-u", "origin/main"], check=True)
    return clone


def routed_copy(
    queue: pathlib.Path, brief_id: str = "b1", folder: str = "ready", body: str = ""
) -> tuple[pathlib.Path, RouteRow]:
    """A brief in `queue` carrying the line a routed copy gains, and the row that routed it from ready/."""
    copy = write_brief(queue, brief_id, body=body, folder=folder)
    copy.write_text(
        copy.read_text() + f"\n{DAY}: routed from ready/{brief_id}.md into project shop.\n"
    )
    return copy, RouteRow(brief_id, f"ready/{brief_id}.md", "shop", str(copy), DAY.isoformat())


def desk_routing_to(
    tmp_path: pathlib.Path,
    target: pathlib.Path,
    project: str = "shop",
    **fields: object,
) -> Desk:
    """A source queue with one route, `project`, into `target`; the terms default to the project name."""
    fields.setdefault("terms", [project])
    return Desk.of(make_queue(tmp_path, "source", route_block(project, target, **fields)))


DAY = datetime.date(2026, 12, 8)
CART = route_block("cart", "{cart}", names=["Checkout"], terms=["cart-api"])
SEARCH = route_block("search", "{search}", terms=["indexer"])

FAKE_JUDGE = """\
import json, pathlib, sys, time

here = pathlib.Path(__file__).parent
spec = json.loads((here / "spec.json").read_text())
asked = json.load(sys.stdin)
with (here / "calls.jsonl").open("a") as log:
    log.write(json.dumps(asked) + "\\n")
time.sleep(spec.get("sleep", 0))
if "stderr" in spec:
    print(spec["stderr"], file=sys.stderr)
if "stdout" in spec:
    sys.stdout.write(spec["stdout"])
else:
    answers = spec.get("answers", {})
    json.dump({b["id"]: answers.get(b["id"], spec.get("otherwise", "generic")) for b in asked
               if b["id"] not in spec.get("omit", [])}, sys.stdout)
sys.exit(spec.get("exit", 0))
"""


class FakeNotifier:
    """Stands in for the session notifier: keeps what it was asked to say and whether it delivers."""

    def __init__(self, delivers: bool = True) -> None:
        self.delivers = delivers
        self.messages: list[str] = []

    def __call__(self, text: str) -> bool:
        self.messages.append(text)
        return self.delivers


def fake_judge(directory: pathlib.Path) -> str:
    """The `[routing] judge` command running the fake judge written into `directory`."""
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "judge.py"
    script.write_text(FAKE_JUDGE)
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"


class Judging:
    """A desk whose `[routing] judge` is a fake command whose answers a test writes into spec.json."""

    def __init__(self, tmp_path: pathlib.Path) -> None:
        self.dir = tmp_path / "fake-judge"
        command = fake_judge(self.dir)
        self.desk, self.queues = desk_with(
            tmp_path, CART, SEARCH, routing=routing_block(judge=command), targets=["cart", "search"]
        )
        self.says()

    def says(self, **spec: object) -> None:
        (self.dir / "spec.json").write_text(json.dumps(spec))

    def calls(self) -> list[list[dict]]:
        log = self.dir / "calls.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def weak(self, *ids: str) -> None:
        """Briefs that mention the cart-api once: one weak score, so ambiguous."""
        for brief_id in ids:
            write_brief(self.desk.root, brief_id, body="touches the cart-api once")

    def run(self, notifier: FakeNotifier, today: datetime.date = DAY) -> JudgeOutcome:
        return judge(self.desk, plan(self.desk), notifier, today)

    def raised(self) -> dict[str, datetime.date]:
        return AlertLedger(self.desk.ledger.dir, route_judge.ROUTE_ALERT_STATE).raised
