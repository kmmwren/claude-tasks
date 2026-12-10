"""Tests for _paths.py — resolving which queue directory the scripts operate on.

The scripts live in the plugin; the queue is the user's data elsewhere. resolve_root
decides where, from (1) an env var, (2) a project-local .tasks/ found by walking up, or
(3) the ~/tasks default. require_queue refuses to operate on an uninitialised directory.
"""

import _paths
import pytest


def test_public_constants_are_the_documented_contract():
    # These are the user-facing contract (env var, marker dir, default location, config
    # filename, lifecycle folders). Pin them to literals so a change can't slip through.
    assert _paths.ENV_VAR == "CLAUDE_TASKS_DIR"
    assert _paths.PROJECT_MARKER == ".tasks"
    assert _paths.DEFAULT_ROOT == "~/tasks"
    assert _paths.CONFIG_FILE == "tasks.toml"
    assert _paths.TASK_DIRS == ("inbox", "ready", "in-progress", "blocked", "done", "parked")


def test_env_var_wins(tmp_path):
    target = tmp_path / "somewhere"
    root = _paths.resolve_root(env={_paths.ENV_VAR: str(target)}, cwd=tmp_path)
    assert root == target


def test_env_var_expands_user():
    root = _paths.resolve_root(env={_paths.ENV_VAR: "~/myqueue"}, cwd="/tmp")
    assert root == _paths.pathlib.Path("~/myqueue").expanduser()


def test_walks_up_to_project_marker(tmp_path):
    (tmp_path / _paths.PROJECT_MARKER).mkdir()
    deep = tmp_path / "a" / "b" / "c"
    deep.mkdir(parents=True)
    root = _paths.resolve_root(env={}, cwd=deep)
    assert root == tmp_path / _paths.PROJECT_MARKER


def test_marker_in_cwd_itself(tmp_path):
    (tmp_path / _paths.PROJECT_MARKER).mkdir()
    root = _paths.resolve_root(env={}, cwd=tmp_path)
    assert root == tmp_path / _paths.PROJECT_MARKER


def test_falls_back_to_default(tmp_path):
    # nothing in env, no .tasks/ anywhere up the tree → the ~/tasks default
    root = _paths.resolve_root(env={}, cwd=tmp_path)
    assert root == _paths.pathlib.Path(_paths.DEFAULT_ROOT).expanduser()


def test_empty_env_var_ignored(tmp_path):
    # an empty string must not be treated as a real override
    root = _paths.resolve_root(env={_paths.ENV_VAR: ""}, cwd=tmp_path)
    assert root == _paths.pathlib.Path(_paths.DEFAULT_ROOT).expanduser()


def test_is_queue_true_when_config_present(tmp_path):
    (tmp_path / _paths.CONFIG_FILE).write_text("name = 'x'\n")
    assert _paths.is_queue(tmp_path) is True


def test_is_queue_false_when_absent(tmp_path):
    assert _paths.is_queue(tmp_path) is False


def test_require_queue_returns_root_when_initialised(tmp_path):
    (tmp_path / _paths.CONFIG_FILE).write_text("name = 'x'\n")
    assert _paths.require_queue(tmp_path) == tmp_path


def test_require_queue_raises_with_guidance(tmp_path):
    with pytest.raises(SystemExit) as exc:
        _paths.require_queue(tmp_path)
    msg = str(exc.value)
    assert msg.startswith("No task queue at")  # names the missing queue
    assert msg.rstrip().endswith("to create one.")  # points at the fix
    assert "/tasks-init" in msg


# --------------------------------------------------------------------------- #
# strip_comment — the shared frontmatter value cleaner
# --------------------------------------------------------------------------- #
def test_strip_comment_drops_a_trailing_comment():
    assert _paths.strip_comment("ready # inbox | ready | done") == "ready"


def test_strip_comment_treats_a_whole_comment_as_empty():
    assert _paths.strip_comment("# OPTIONAL who has claimed this. Empty = unclaimed.") == ""


def test_strip_comment_leaves_a_plain_value_untouched():
    assert _paths.strip_comment("alice") == "alice"


def test_strip_comment_keeps_a_hash_with_no_leading_space():
    # a mid-word # is part of the value, not a comment marker
    assert _paths.strip_comment("issue#42") == "issue#42"


def test_strip_comment_keeps_a_hash_inside_a_tag_list():
    assert _paths.strip_comment("[a#b, c#d]") == "[a#b, c#d]"


def test_strip_comment_keeps_a_spaced_hash_inside_a_quoted_value_and_drops_the_quotes():
    assert _paths.strip_comment(' "fix PRs (#1, #2)"') == "fix PRs (#1, #2)"
    assert _paths.strip_comment(" 'see #3' # owner note") == "see #3"


def test_strip_comment_treats_an_unclosed_quote_as_plain_text():
    assert _paths.strip_comment(' "half #open') == '"half'


def test_strip_comment_strips_only_at_the_first_spaced_hash():
    assert _paths.strip_comment("a # b # c") == "a"


def test_strip_comment_handles_a_tab_before_the_hash():
    assert _paths.strip_comment("ready\t# a comment") == "ready"


def test_strip_comment_strips_a_comment_after_a_hash_bearing_value():
    # the value's own # survives; only the spaced-off comment goes
    assert _paths.strip_comment("issue#42 # the tracking id") == "issue#42"


def test_strip_comment_returns_empty_for_an_empty_value():
    assert _paths.strip_comment("") == ""


def test_strip_comment_strips_surrounding_whitespace():
    assert _paths.strip_comment("  ready  ") == "ready"


def test_strip_comment_drops_a_bare_trailing_hash():
    # an empty comment is still a comment
    assert _paths.strip_comment("ready #") == "ready"


def test_strip_comment_reads_a_lone_hash_as_empty():
    assert _paths.strip_comment("#") == ""


def test_strip_comment_keeps_a_leading_hash_value_that_is_indented():
    # a value that is nothing but a comment, however indented, is an empty value
    assert _paths.strip_comment("   # just a comment") == ""


# --------------------------------------------------------------------------- #
# session bindings
# --------------------------------------------------------------------------- #
def test_session_constants_are_the_documented_contract():
    assert _paths.SESSION_ENV == "CLAUDE_CODE_SESSION_ID"
    assert _paths.SESSIONS_ENV == "CLAUDE_TASKS_SESSIONS"
    assert _paths.DEFAULT_SESSIONS == "~/.claude-tasks/sessions"


def _bound(tmp_path, root_line):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "s1.toml").write_text(root_line)
    return {_paths.SESSIONS_ENV: str(sessions), _paths.SESSION_ENV: "s1"}


def test_bound_session_queue_is_used(tmp_path):
    queue = tmp_path / "q"
    queue.mkdir()
    (queue / _paths.CONFIG_FILE).write_text("")
    env = _bound(tmp_path, f'root = "{queue}"\n')
    assert _paths.resolve_root(env=env, cwd=tmp_path) == queue


def test_env_override_beats_the_binding(tmp_path):
    env = _bound(tmp_path, f'root = "{tmp_path}"\n')
    assert _paths.resolve_root(
        env={**env, _paths.ENV_VAR: "/x"}, cwd=tmp_path
    ) == _paths.pathlib.Path("/x")


@pytest.mark.parametrize("root_line", ['root = "/no/such/queue"\n', "root = [\n", "root = 3\n"])
def test_unusable_binding_falls_through(tmp_path, root_line):
    env = _bound(tmp_path, root_line)
    assert (
        _paths.resolve_root(env=env, cwd=tmp_path)
        == _paths.pathlib.Path(_paths.DEFAULT_ROOT).expanduser()
    )


def test_invalid_session_id_is_ignored(tmp_path):
    env = {_paths.SESSION_ENV: "../etc", _paths.SESSIONS_ENV: str(tmp_path)}
    assert _paths.session_root(env) is None


def test_binding_path_refuses_traversal():
    with pytest.raises(ValueError, match=r"^invalid session id '\.\./x'$"):
        _paths.binding_path("../x", {})


def test_warn_is_one_stderr_line_with_a_prefix_a_caller_can_change(capsys):
    _paths.warn("one thing")
    _paths.warn("another", prefix="prioritise")
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.splitlines() == ["warning: one thing", "prioritise: another"]


@pytest.mark.parametrize(
    "path, expected",
    [
        ("queue/ready/a.md", True),
        ("queue/done/a.md", True),
        ("queue/docs/a.md", False),
        ("queue/ready/a.txt", False),
        ("queue/ready", False),
    ],
)
def test_is_brief_needs_both_a_markdown_file_and_a_state_directory(path, expected):
    assert _paths.is_brief(path) is expected


def _queue_at(path):
    path.mkdir(parents=True)
    (path / _paths.CONFIG_FILE).write_text("name = 'q'\n")
    return path


def test_cwd_that_is_a_nested_queue_wins_over_the_env_var_and_the_repo_level_queue(tmp_path):
    _queue_at(tmp_path / ".tasks")
    nested = _queue_at(tmp_path / "x" / ".tasks")
    elsewhere = _queue_at(tmp_path / "elsewhere")
    assert _paths.resolve_root(env={_paths.ENV_VAR: str(elsewhere)}, cwd=nested) == nested
    assert _paths.resolve_root(env={}, cwd=nested) == nested


def test_cwd_inside_a_queue_resolves_that_queue(tmp_path):
    queue = _queue_at(tmp_path / "personal")
    (queue / "ready").mkdir()
    elsewhere = _queue_at(tmp_path / "elsewhere")
    root = _paths.resolve_root(env={_paths.ENV_VAR: str(elsewhere)}, cwd=queue / "ready")
    assert root == queue


def test_cwd_in_an_uninitialised_tasks_dir_does_not_override_the_env_var(tmp_path):
    (tmp_path / _paths.PROJECT_MARKER).mkdir()
    elsewhere = _queue_at(tmp_path / "elsewhere")
    root = _paths.resolve_root(env={_paths.ENV_VAR: str(elsewhere)}, cwd=tmp_path)
    assert root == elsewhere


def test_enclosing_queue_is_none_outside_every_queue(tmp_path):
    assert _paths.enclosing_queue(tmp_path) is None


def test_session_queue_path_reads_the_env_it_is_given_not_the_process_environment(
    tmp_path, monkeypatch
):
    monkeypatch.setenv(_paths.HOME_ENV, str(tmp_path / "process-home"))
    env = {_paths.HOME_ENV: str(tmp_path / "home")}

    assert _paths.session_queue_path("spike", env) == tmp_path / "home" / "queues" / "spike"


def test_session_queue_path_falls_back_to_the_default_home_when_unset_or_empty(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("HOME", str(tmp_path))
    expected = tmp_path / ".claude-tasks" / "queues" / "spike"

    assert _paths.session_queue_path("spike", {}) == expected
    assert _paths.session_queue_path("spike", {_paths.HOME_ENV: ""}) == expected


def test_session_queue_path_expands_a_home_relative_setting(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))

    assert (
        _paths.session_queue_path("spike", {_paths.HOME_ENV: "~/elsewhere"})
        == tmp_path / "elsewhere" / "queues" / "spike"
    )


def test_session_queue_path_reads_the_process_environment_when_given_none(tmp_path, monkeypatch):
    monkeypatch.setenv(_paths.HOME_ENV, str(tmp_path / "home"))

    assert _paths.session_queue_path("spike") == tmp_path / "home" / "queues" / "spike"


def test_lifecycle_orders_every_state_dir_exactly_once():
    assert sorted(_paths.LIFECYCLE) == sorted(_paths.TASK_DIRS)
    assert _paths.LIFECYCLE.index("inbox") < _paths.LIFECYCLE.index("done")
    assert _paths.LIFECYCLE[-1] == "done"
