import pathlib
import sys

import pytest

# Make scripts/ importable without installing
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "scripts"))


@pytest.fixture(autouse=True)
def _unlatched_capacity():
    """The no-capacity latch is process-wide; no test may inherit another's."""
    import headless  # imported here: scripts/ is only on the path once this module has run

    headless.reset_capacity()
    yield
    headless.reset_capacity()


@pytest.fixture(autouse=True)
def _isolated_pick_state(tmp_path_factory, monkeypatch):
    """Transition and bump log picks; keep every test's log out of the real ~/.claude-tasks."""
    monkeypatch.setenv("CLAUDE_TASKS_STATE", str(tmp_path_factory.mktemp("pick-state")))


@pytest.fixture(autouse=True)
def _no_ambient_launcher(monkeypatch):
    """A launcher in the developer's environment must not change what a test calls; each test sees its own notices."""
    from headless import LAUNCHER_ENV, LEGACY_LAUNCHER_ENV, reset_notices

    for name in (LAUNCHER_ENV, LEGACY_LAUNCHER_ENV):
        monkeypatch.delenv(name, raising=False)
    reset_notices()


@pytest.fixture(autouse=True)
def _isolated_snapshot_cache(tmp_path_factory, monkeypatch):
    """Queues are read through a snapshot cache; no test may fill or read the real one."""
    from queue_snapshot import CACHE_ENV

    monkeypatch.setenv(CACHE_ENV, str(tmp_path_factory.mktemp("snapshot-cache")))


@pytest.fixture(autouse=True)
def _no_ambient_router(tmp_path_factory, monkeypatch):
    """The real router scores the whole live queue; a test that wants one names it through the env."""
    from triage_route import ROUTER_ENV

    monkeypatch.setenv(ROUTER_ENV, str(tmp_path_factory.mktemp("no-router") / "router.py"))


@pytest.fixture(autouse=True)
def _no_ambient_hygiene(monkeypatch):
    """A tick's tidy-up runs real scripts and may call headless Claude; a test that wants steps passes its own."""
    import hygiene

    monkeypatch.setattr(hygiene, "STEPS", ())


@pytest.fixture(autouse=True)
def _no_ambient_question_store(monkeypatch):
    """The real question store is Katherine's; a test that wants a poster passes its own."""
    import triage
    from triage_questions import unposted

    monkeypatch.setattr(triage, "store_poster", lambda: unposted)


@pytest.fixture
def vanish_on_first_read(monkeypatch):
    """Arm a path that another session moves out of its folder after it was listed but before it is read."""

    def arm(path: pathlib.Path) -> None:
        original = type(path).read_text

        def read_text(self, *args, **kwargs):
            if self == path:
                self.unlink(missing_ok=True)
            return original(self, *args, **kwargs)

        monkeypatch.setattr(type(path), "read_text", read_text)

    return arm


@pytest.fixture(autouse=True)
def _no_ambient_github_token(monkeypatch):
    """A tick's child environment would read the developer's ~/.credentials and ask `gh`; a test that wants a token patches its own."""
    import hygiene

    monkeypatch.setattr(hygiene, "with_github_token", dict)


@pytest.fixture(autouse=True)
def _isolated_goal_host(tmp_path_factory, monkeypatch):
    """A move binds a session and renders checklists; no test may touch the real goal bindings or checklists."""
    host = tmp_path_factory.mktemp("goal-host")
    monkeypatch.setenv("CLAUDE_CHECKLISTS_DIR", str(host / "checklists"))
    monkeypatch.setenv("GOAL_BINDING_SCRIPT", str(host / "no-goal-binding.py"))
    for name in ("CLAUDE_SESSION_ID", "CLAUDE_CODE_SESSION_ID"):
        monkeypatch.delenv(name, raising=False)
