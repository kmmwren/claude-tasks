---
description: Scaffold a new claude-tasks queue (lifecycle folders, config, brief template)
argument-hint: "[path] [--name <project-name>] [--session <id> --fold-to <queue>]"
---

Create a new task queue.

Run the init script, passing through whatever the user gave in `$ARGUMENTS` (a target
path and optional `--name`). If they gave no path, default to `~/tasks`:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/init_queue.py" ${ARGUMENTS:-~/tasks}
```

This creates the lifecycle folders (`inbox/ ready/ in-progress/ done/ parked/`), a
`view/` directory, a `tasks.toml` config, a `_template.md` brief template, and a
`.gitignore`. The presence of `tasks.toml` is what marks a directory as a queue.

## Session-linked queue

A long-running session that wants its own queue, folded back into a parent queue when the
session ends, passes both flags together:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/init_queue.py" <path> \
  --session "$CLAUDE_CODE_SESSION_ID" --fold-to <parent queue path>
```

This appends a `[session]` table to `tasks.toml` (`id`, `lifecycle = "session"`, `fold_to`)
and writes the binding file `$CLAUDE_TASKS_SESSIONS/<id>.toml` (default
`~/.claude-tasks/sessions`) holding `root = "<abs queue path>"`. The session id must match
`[A-Za-z0-9_-]+`. When the session ends, a SessionEnd hook runs `scripts/fold_session.py <root>`:
every brief outside `done/` moves to the same status folder in `fold_to`, a pointer stub with
`moved_to: <new path>` stays behind, the lifecycle becomes `"folded"` and the binding file is
deleted. Running it twice is safe, and it commits through `git_sync` when the queues are git repos.

When the queue is inside a git repo, init also runs `scripts/queue_git_setup.py`, which installs the
brief merge driver and the post-merge check. Git config and hooks are not part of a clone, so run
`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/queue_git_setup.py" <queue>` after cloning a queue repo.

After it runs:

1. Tell the user where the queue was created.
2. Explain how the scripts will find it (resolution order): the `$CLAUDE_TASKS_DIR`
   environment variable, else the queue bound to `$CLAUDE_CODE_SESSION_ID` through its
   binding file, else a `.tasks/` directory found by walking up from the working
   directory, else `~/tasks`. If they created it somewhere non-default, suggest they
   either set `CLAUDE_TASKS_DIR` or name the directory `.tasks` inside a project.
3. Offer to `git init` the queue if it isn't already under version control — the whole
   point is that the queue is greppable, diffable, and syncable.
4. **Offer to back the queue up to a remote.** A local-only queue has no backup and
   can't sync across machines. Offer to create a GitHub repo and push to it, using
   whatever GitHub tooling is available (the `gh` CLI or a GitHub MCP server (Model Context Protocol)):
   - **Default to a PRIVATE repo.** A queue contains real task content — work tickets,
     customer names, internal system details, half-formed ideas — that should not be
     public. Create the repo private unless the user explicitly chooses otherwise.
   - **If the user asks for a public repo, warn them first** that the queue holds
     sensitive task content and confirm before pushing. Never push a queue to a public
     repo without an explicit, informed confirmation.
   - The queue repo is separate from the claude-tasks *plugin* repo. This means a user
     can keep, e.g., a work queue and a personal queue in two different private repos,
     fully isolated from each other. Suggest a descriptive repo name (e.g.
     `team-tasks`) rather than reusing the plugin's name.
5. Optionally open `tasks.toml` so they can set the project `name`, the list of
   `domains` their briefs can use, and any `[priority] tag_weights`.
