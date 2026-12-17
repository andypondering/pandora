# Agents

Pandora ships agent definitions; each installed one becomes a command (`pandora claude`).
This page covers what is the same for every agent. Each agent's own page covers it from
start to finish, with its own examples:

- **[claude](../reference/agents/claude.md)**: Anthropic's Claude Code
- **[codex](../reference/agents/codex.md)**: OpenAI's Codex CLI
- **[agy](../reference/agents/agy.md)**: Google's Antigravity CLI
- **[copilot](../reference/agents/copilot.md)**: GitHub's Copilot CLI
- **[kimi](../reference/agents/kimi.md)**: Moonshot AI's Kimi Code
- **[opencode](../reference/agents/opencode.md)**: the open source coding agent, for any model provider
- **[pi](../reference/agents/pi.md)**: Earendil's minimal coding agent, for any model provider
- **[qwen](../reference/agents/qwen.md)**: Alibaba's Qwen Code

## Enabling an agent

Agents are installed at build time, in the project's committed `.pandora/Dockerfile`.
`pandora init` writes one line per known agent, each commented. **The line is the switch**:
uncommented, the agent is installed; commented, it isn't.

```dockerfile
FROM ghcr.io/andypondering/pandora:0.2

# Agents: uncomment an agent's line to install it, then run `pandora up`.
# RUN pandora-install agy:latest
RUN pandora-install claude:latest
# RUN pandora-install codex:latest
# RUN pandora-install copilot:latest
# RUN pandora-install kimi:latest
# RUN pandora-install opencode:latest
# RUN pandora-install pi:latest
# RUN pandora-install qwen:latest

# Extensions: uncomment a line to install it, then run `pandora up`.
# RUN pandora-install podman

# Project build steps
```

To add an agent later, uncomment its line and run `pandora up`. Projects with the same
lines share Docker's cached layers.

The argument is `<name>[:<version>]`, as Docker's `image:tag`:

| Line | Installs |
|---|---|
| `pandora-install claude:latest` | the latest release |
| `pandora-install claude:2.1.332` | that version, if the agent can pin |
| `pandora-install claude:stable` | a release channel, if the agent has them |
| `pandora-install claude` | what the agent's installer picks with no version |

Which versions each agent takes: its page. An unknown name, or a `:` with no version
after it (`claude:`), fails the build. The same command installs extensions
([images.md](../reference/images.md#extensions)).

`pandora-install` records each installed agent in the image; Pandora reads that list
to know which agent commands to allow, which volumes to mount and which domains to allow.

## Signing in

The first run of an agent in a project asks you to sign in, as it would on your host. Its
sign-in and sessions are stored in per-project volumes, so they survive `stop`, `down` and
recreates, but not `down -v`. The agent's sign-in domains are allowed automatically.

You sign in once **per project**: agents keep session data by directory, and per-project
volumes keep one project's sessions out of another's container.

## Permission prompts

Pandora runs agents with their skip-permissions args (each agent's page lists them): that
is its point. To get the prompts back, in your user config or the project's local file:

```toml
[claude]
skip_permissions = false
```

It applies from the next agent run.

## Your agent settings

Bring your own agent files: mount the folder that holds them, then link each file where the
agent looks for it, or pass it with an agent flag, in the agent's own table. Each agent's
page has a full example. For claude:

```toml
[claude]
mounts = ["type=bind,src=/path/to/claude,dst=/mnt/claude,readonly"]
symlinks = ["/mnt/claude/CLAUDE.md:~/.claude/CLAUDE.md"]
```

An agent's `mounts`, `symlinks` and `firewall.allowlist` are merged into the top-level keys
while the agent is installed in the project's image, so one config can hold every agent's.
`symlinks` is shorthand for a short `ln -s` script `up` runs;
[config.md](../reference/config.md#symlinks) shows it. An agent's `args` go before your own on every run.

- **Mount the folder, not each file.** A single-file mount keeps the file it saw at start: an
  editor that saves by writing a new file and renaming it leaves the container on the old
  content. Through a folder mount, edits on your host show up at once.
- **Link files into the agent's own dir, not over it.** The agent writes sessions and logs
  there, so link single files. A link path that is a real directory is refused. A whole
  folder can be linked where nothing is yet: `"/mnt/tool:~/.config/tool"`.
- **A file the agent rewrites goes through a flag, not a link.** An agent that saves a file
  by writing a new one over it replaces your link with a copy
  ([agy's `settings.json`](../reference/agents/agy.md#your-agy-settings)).
- **`readonly`**: the agent can't change your host files; edit them on your host. Drop
  `readonly` and the agent can write those host files.
- The mount point is yours to pick; `/mnt/<name>` keeps clear of the image's own paths.
- A link added later only needs `pandora up`; a new mount needs `up` to recreate the agent
  container (it asks).

## Other repos in the project

With `repos` ([multi-repo.md](multi-repo.md)), the agent starts in the primary's clone.
What each agent loads from the other clones is its own behaviour; Pandora passes nothing
extra:

| | from a repo inside the start dir | from a repo beside it |
|---|---|---|
| **claude** | its `CLAUDE.md`, `AGENTS.md` and skills once Claude reads a file there (the Read tool, not `cat`); never its settings, hooks or `.mcp.json` | with `--add-dir`: its skills, commands and subagents; its `CLAUDE.md` only with `CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD=1` |
| **codex** | nothing: instructions and `.codex/` load from the project root down to the start dir, once | nothing: `--add-dir` grants write access only |
| **agy** | nothing: `AGENTS.md` and `.agents/` load from the start dir up to its repo root | with `--add-dir`: its `.agents/` config, but agy's shell then runs in the folder that sorts first |

To work with all of a repo's own config, start the agent there: Claude's `/cd <path>` moves
the session and loads that repo's settings, hooks and MCP servers; Codex takes
`pandora codex --cd /workspaces/<dest>`. What every agent loads is the start dir's:
shared instructions belong in the primary, a thin parent's `CLAUDE.md` or `AGENTS.md`.

## Updates

Agents in Pandora are updated by rebuilding the project image, never by updating
themselves: an agent that can replace its own binary can also plant commands that you and
Pandora run, and the container drifts from the image you built. Each agent definition turns
the agent's self-update off where the agent has an env switch for it; codex has only a
config key, which its page recommends. Why, with the tests behind it:
[self-update.md](../explanation/self-update.md).

```sh
pandora build --no-cache    # reinstalls every layer, the agent at its latest release
pandora up                  # sees the new image and asks to recreate the agent container
```

`--no-cache` is needed because Docker caches the install line as written: the same line
never reinstalls. To pin a version instead, write it on the line (`claude:2.1.332`), if the
agent supports it. A changed line rebuilds from that line on, as any Dockerfile change.
Recreating keeps the volumes: sign-in and sessions stay.

## How a definition is built

Definitions are data, in `src/pandora/data/agents/<name>/`:

| File | Holds |
|---|---|
| `agent.toml` | `command`, `skip_permissions` (the args that skip its prompts), `[skip_permissions_after]` (subcommand -> its own skip args, for an agent that refuses them before a subcommand; empty: the bare command only), `skip_permissions_unless` (flags the agent refuses beside its skip args, such as kimi's `-p`: a run that passes one, in its args or `<agent>.args`, gets no skip args), `[env]`, `[volumes]` (name -> path in the container) |
| `install.sh` | run as root at image build with the version: `install.sh <version\|latest>`; installs any distro packages it needs itself, and removes the ones needed only at build |
| `allowlist` | runtime domains, one per line; read on the host, never in the image |

Adding an agent to Pandora means adding such a directory; the CLI needs no change.
