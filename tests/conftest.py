import importlib
import importlib.abc
import importlib.machinery
import pathlib
import shutil
import sys
import tempfile
import tomllib
import types

import pytest

ROOT = pathlib.Path(__file__).parent.parent

# Make scripts/ importable without installing
sys.path.insert(0, str(ROOT / "scripts"))


class _GatedModulesUnderPackageName(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """mutmut names a mutant by its file path (scripts._paths); the code imports it flat (_paths)."""

    def __init__(self, names: frozenset[str]) -> None:
        self._names = names

    def find_spec(
        self, fullname: str, path: object, target: object = None
    ) -> importlib.machinery.ModuleSpec | None:
        return importlib.machinery.ModuleSpec(fullname, self) if fullname in self._names else None

    def create_module(self, spec: importlib.machinery.ModuleSpec) -> types.ModuleType:
        return importlib.import_module(f"scripts.{spec.name}")

    def exec_module(self, module: types.ModuleType) -> None:
        """Already executed under its package name by create_module."""


def _gated_module_names() -> frozenset[str]:
    mutmut = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["mutmut"]
    return frozenset(pathlib.Path(path).stem for path in mutmut["only_mutate"])


if "mutmut" in sys.modules:
    sys.meta_path.insert(0, _GatedModulesUnderPackageName(_gated_module_names()))


@pytest.fixture(autouse=True)
def _unlatched_capacity():
    """The no-capacity latch is process-wide; no test may inherit another's."""
    import headless  # imported here: scripts/ is only on the path once this module has run

    headless.reset_capacity()
    yield
    headless.reset_capacity()


@pytest.fixture(scope="session")
def _ambient_root(tmp_path_factory):
    return tmp_path_factory.mktemp("ambient")


@pytest.fixture
def _ambient_dir(_ambient_root):
    """Kept off tmp_path, which tests own; removed on teardown so a run holds one dir, not thousands."""
    path = pathlib.Path(tempfile.mkdtemp(dir=_ambient_root))
    (path / "pick-state").mkdir()
    (path / "snapshot-cache").mkdir()
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture(autouse=True)
def _isolated_pick_state(_ambient_dir, monkeypatch):
    """Transition and bump log picks; keep every test's log out of the real ~/.claude-tasks."""
    monkeypatch.setenv("CLAUDE_TASKS_STATE", str(_ambient_dir / "pick-state"))


@pytest.fixture(autouse=True)
def _no_ambient_launcher(monkeypatch):
    """A launcher in the developer's environment must not change what a test calls; each test sees its own notices."""
    from headless import LAUNCHER_ENV, LEGACY_LAUNCHER_ENV, reset_notices

    for name in (LAUNCHER_ENV, LEGACY_LAUNCHER_ENV):
        monkeypatch.delenv(name, raising=False)
    reset_notices()


@pytest.fixture(autouse=True)
def _isolated_snapshot_cache(_ambient_dir, monkeypatch):
    """Queues are read through a snapshot cache; no test may fill or read the real one."""
    from queue_snapshot import CACHE_ENV

    monkeypatch.setenv(CACHE_ENV, str(_ambient_dir / "snapshot-cache"))


@pytest.fixture(autouse=True)
def _no_ambient_router(_ambient_dir, monkeypatch):
    """The real router scores the whole live queue; a test that wants one names it through the env."""
    from triage_route import ROUTER_ENV

    monkeypatch.setenv(ROUTER_ENV, str(_ambient_dir / "no-router" / "router.py"))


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
