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
session data by directory, and per-project volumes keep one project's sessions, and its
sign-ins, out of another project's container.

Whole config directories are never shared across projects: they hold hooks, plugins, MCP
servers and instruction files (where a write in one project runs code in every other
project's container), and every project clones under `/workspaces/<dest>`, so similarly named
projects would collide on session paths.

To sign in once across projects, Pandora offers two opt-in mechanisms depending on the
agent: passing a token via [`env`](../reference/config.md#env), or setting
[`<agent>.auth = "shared"`](../reference/config.md#agent-settings) where the agent keeps its
sign-in apart from its settings and sessions (such as codex's `auth.json`). Sharing a
writable store lets any project using it overwrite or delete the shared sign-in, so it ships
off by default ([security.md](security.md#loosenings)).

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
