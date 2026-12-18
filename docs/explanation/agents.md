# How Pandora runs agents

Pandora installs coding agents into the project's image and runs them without their
permission prompts. Tasks (enable, sign in, configure, update):
[how-to/agents.md](../how-to/agents.md).

## Agents are part of the project image

Each `RUN pandora-install <agent>` line in `.pandora/Dockerfile` installs an agent at build
time and records its name in the image. Pandora reads that list to know which agent
commands to run, which volumes to mount and which domains to allow. Installing at build
rather than at each start keeps Docker's layer cache: a recreate downloads nothing, and the
agent's download hosts never need to be on the allowlist.

## Why you sign in once per project

Each agent's sign-in, settings and sessions live in volumes of the project. Agents keep
session data by directory, and per-project volumes keep one project's sessions, hooks,
plugins, MCP servers and sign-ins out of another project's container.

To sign in once across projects, Pandora offers three opt-in options (all off by default,
[security.md](security.md#loosenings)):

1. Passing a token via [`env`](../reference/config.md#env).
2. Setting [`<agent>.auth = "shared"`](../reference/config.md#agent-settings) where the
   agent keeps its sign-in apart from its settings and sessions (such as codex's
   `auth.json` or pi's `auth.json`). Sharing a writable store lets any project using it
   overwrite or delete the shared sign-in.
3. Mounting a container-only shared named volume over an agent's config directory via
   [`mounts`](../reference/config.md#mounts) for agents without a separable sign-in store,
   or when sharing settings and sessions across trusted projects is wanted. Your host's
   agent directory stays separate, while participating projects merge into one trust
   boundary (cross-project hooks, MCP servers, plugins and sessions), concurrent runs can
   race on writes depending on the agent CLI, and repos sharing a directory name collide
   under `/workspaces/<dest>` unless `dest` differs.

## Why agents run without permission prompts

The container and its firewall are the sandbox, so Pandora runs each agent with its
skip-permissions args: a prompt asked by the hundred gets approved unread
([security.md](security.md#how-pandora-treats-you)). `skip_permissions = false` brings the
prompts back. Some agents still ask one question of their own once per project, such as
claude's warning about its skip flag; their pages say how to answer it.

## Why agents update only by a rebuild

An agent that can replace its own binary or write to a folder on `PATH` could shadow
commands that Pandora or a root shell runs (including git pack transport during host
fetches), and allowing release hosts such as general object storage onto the runtime
allowlist opens an exfiltration channel. Self-updating also drifts the container away from
the image you reviewed.

Each agent's binary is installed root-owned outside `$HOME`, with no user-writable folder
on `PATH`, and Pandora sets each agent's update-disabling environment variables where
available. For agents that only offer a config file switch (Codex, Kimi Code and Qwen
Code), their agent reference pages list the recommended setting. To update an agent,
rebuild the image ([how-to/agents.md](../how-to/agents.md#update-an-agent)).
