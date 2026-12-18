# Pandora

Run coding agents YOLO in a firewalled container.

Pandora runs a coding agent with its permission prompts turned off, inside a Docker
container whose network is limited to an allowlist, working on its own git clone of your
repo. The agent never, by itself, runs code on your host or reaches past the allowlist: its
work comes back as commits you review before you run or merge them.

How Pandora holds that line:

- **The agent can't change its firewall.** The rules live in a separate container; the
  agent's container has no capabilities.
- **The agent can't change how its container runs.** Pandora reads its config on the host,
  from your main worktree, and no config grants privileges or capabilities (unless you
  need and turn on
  [`nested_containers`](https://github.com/andypondering/pandora/blob/main/docs/explanation/docker-in-docker.md#containers-inside-the-agent-container)).
- **The agent can't plant code that host git runs.** Your repo is never mounted: the agent
  works in its own clone, and host git never opens it.

Status: alpha.

Supported agents:

- [agy](https://antigravity.google): Google's Antigravity CLI
- [claude](https://claude.com/product/claude-code): Anthropic's Claude Code
- [codex](https://openai.com/codex/): OpenAI's Codex CLI
- [copilot](https://docs.github.com/en/copilot/how-tos/copilot-cli): GitHub's Copilot CLI
- [kimi](https://www.kimi.com/code): Moonshot AI's Kimi Code
- [opencode](https://opencode.ai): the open source coding agent, for any model provider
- [pi](https://pi.dev): Earendil's minimal coding agent, for any model provider
- [qwen](https://qwenlm.github.io/qwen-code-docs/): Alibaba's Qwen Code

## Requirements

- Linux, with Docker Engine (rootful)
- Python >= 3.11
- git: it carries commits between your repo and the agent's clone

## Installation

```sh
curl -fsSL https://github.com/andypondering/pandora/releases/latest/download/install.sh | sh
```

The script installs the latest release to `~/.local/share/pandora/<version>` and links
`pandora` and `git-remote-pandora` into `~/.local/bin` (`XDG_DATA_HOME` and `XDG_BIN_HOME`
move them). Both must be on your `PATH`: `git-remote-pandora` is the git remote helper that
moves commits between your repo and the agent's clone. The script doesn't edit your shell
profile; if `~/.local/bin` is not on your `PATH`, it prints the line for you to add.

- Needs `curl`, `sha256sum` and Python >= 3.11 (no third-party Python dependencies).
- Run again to upgrade, or pass `sh -s -- --version X.Y.Z` for a specific release.
- Uninstall: `rm ~/.local/bin/pandora ~/.local/bin/git-remote-pandora` and
  `rm -r ~/.local/share/pandora`.

To read and check the script before running it:

```sh
curl -fsSLO https://github.com/andypondering/pandora/releases/latest/download/install.sh
curl -fsSLO https://github.com/andypondering/pandora/releases/latest/download/SHA256SUMS
sha256sum -c --ignore-missing SHA256SUMS
# or: gh attestation verify install.sh -R andypondering/pandora
sh install.sh
```

Or install Pandora from PyPI as a Python tool, which puts both commands in `~/.local/bin`:

```sh
uv tool install pandora-agentbox   # or: pipx install pandora-agentbox
```

A tool install is a copy: after a release, upgrade it with `uv tool upgrade pandora-agentbox`
or `pipx upgrade pandora-agentbox`.

Or run Pandora from a checkout:

```sh
git clone https://github.com/andypondering/pandora.git
cd pandora
ln -s "$PWD/pandora" ~/.local/bin/pandora
ln -s "$PWD/git-remote-pandora" ~/.local/bin/git-remote-pandora
```

## Quick start

In your repo (it needs at least one commit):

```sh
pandora init
```

This writes `.pandora/` (a Dockerfile, the project's `config.toml`, a `.gitignore` for your
own `config.local.toml`) and, if missing, your user config `~/.config/pandora/config.toml`.

Enable an agent in `.pandora/Dockerfile` by uncommenting its line:

```dockerfile
# RUN pandora-install agy:latest
RUN pandora-install claude:latest
# RUN pandora-install codex:latest
# RUN pandora-install copilot:latest
# RUN pandora-install kimi:latest
# RUN pandora-install opencode:latest
# RUN pandora-install pi:latest
# RUN pandora-install qwen:latest
```

Allow the domains your project needs in `.pandora/config.toml` (the agent's own are allowed
already):

```toml
firewall.allowlist = ["github.com", "api.github.com", "registry.npmjs.org"]
```

Run the agent:

```sh
pandora claude
```

The first run pulls Pandora's images, builds your project's, creates the containers, seeds the agent's clone with your
branches and tags, and adds a `pandora` remote to your repo. Sign in when the agent asks;
the sign-in persists for this project.

Take the agent's work back, and send it yours, with plain git:

```sh
git fetch pandora                  # the agent's branches, as pandora/*
git log -p main..pandora/main      # review
git merge pandora/main
git push pandora                   # your branches, into the agent's origin/*
```

## How it works

```
host                                  Docker
──────────────────────────            ─────────────────────────────────────────────
pandora CLI ── reads .pandora/        firewall container   owns the network namespace,
   │           and your config           (NET_ADMIN)       nftables allowlist
   │                                         │
your repo ── git fetch/push pandora   agent container      --network container:<firewall>
   │                                     (no capabilities) the agent, in /workspaces/<repo>
git-remote-pandora ── docker exec ──▶    │
                                      volume: the agent's clone; volumes: its sign-in
```

The agent may do anything *inside* its container. It has two ways out, each also its way to
the data it needs: on your side, git, plus the doors you open in config (mounts, env,
ports, tokens); on the network side, the firewall's allowlist. Pandora keeps the
container's own wall sealed unless you trade some of it for nested containers or a Docker
socket. The decisions left to you: what data and access you hand over, which domains the
agent reaches, and how sealed its container is
([security.md](https://github.com/andypondering/pandora/blob/main/docs/explanation/security.md)).

## Commands

`pandora AGENT` runs an agent; `init`, `up`, `down`, `start`, `stop`, `logs`, `exec` and
the rest manage its containers:
[cli.md](https://github.com/andypondering/pandora/blob/main/docs/reference/cli.md).

## Configuration

Four config files: system (`/etc/pandora/config.toml`), user
(`~/.config/pandora/config.toml`), project (`.pandora/config.toml`, committed) and local
(`.pandora/config.local.toml`, gitignored). `.pandora/Dockerfile`, committed, holds the
base image, the agents and your project's build steps:
[config.md](https://github.com/andypondering/pandora/blob/main/docs/reference/config.md),
[images.md](https://github.com/andypondering/pandora/blob/main/docs/reference/images.md).

## Documentation

How-to:

- [Allow a domain, see what the firewall blocked](https://github.com/andypondering/pandora/blob/main/docs/how-to/firewall.md)
- [Take the agent's work, send yours, sign commits](https://github.com/andypondering/pandora/blob/main/docs/how-to/git.md)
- [Enable, sign in, configure and update agents](https://github.com/andypondering/pandora/blob/main/docs/how-to/agents.md)
- [Give the agent secrets, files and system packages](https://github.com/andypondering/pandora/blob/main/docs/how-to/dev-env.md)
- [Work on several repos at once](https://github.com/andypondering/pandora/blob/main/docs/how-to/multi-repo.md)
- [See the agent's work running](https://github.com/andypondering/pandora/blob/main/docs/how-to/dev-server.md)
- [Run the app on Docker, or containers in the agent's](https://github.com/andypondering/pandora/blob/main/docs/how-to/docker-in-docker.md)
- [Refresh, verify or build Pandora's images](https://github.com/andypondering/pandora/blob/main/docs/how-to/images.md)
- [Move or rename the repo](https://github.com/andypondering/pandora/blob/main/docs/how-to/git.md#move-or-rename-the-repo)
- [Try a config change in a worktree](https://github.com/andypondering/pandora/blob/main/docs/how-to/config.md#try-a-config-change-in-a-worktree)

Reference: [commands](https://github.com/andypondering/pandora/blob/main/docs/reference/cli.md),
[configuration](https://github.com/andypondering/pandora/blob/main/docs/reference/config.md),
[images](https://github.com/andypondering/pandora/blob/main/docs/reference/images.md),
each agent ([claude](https://github.com/andypondering/pandora/blob/main/docs/reference/agents/claude.md),
[codex](https://github.com/andypondering/pandora/blob/main/docs/reference/agents/codex.md),
[agy](https://github.com/andypondering/pandora/blob/main/docs/reference/agents/agy.md),
[copilot](https://github.com/andypondering/pandora/blob/main/docs/reference/agents/copilot.md),
[kimi](https://github.com/andypondering/pandora/blob/main/docs/reference/agents/kimi.md),
[opencode](https://github.com/andypondering/pandora/blob/main/docs/reference/agents/opencode.md),
[pi](https://github.com/andypondering/pandora/blob/main/docs/reference/agents/pi.md),
[qwen](https://github.com/andypondering/pandora/blob/main/docs/reference/agents/qwen.md)).

Explanation: [security](https://github.com/andypondering/pandora/blob/main/docs/explanation/security.md),
[the firewall](https://github.com/andypondering/pandora/blob/main/docs/explanation/firewall.md),
[git and the clone](https://github.com/andypondering/pandora/blob/main/docs/explanation/git.md),
[how agents run](https://github.com/andypondering/pandora/blob/main/docs/explanation/agents.md),
[the agent's dev environment](https://github.com/andypondering/pandora/blob/main/docs/explanation/dev-env.md),
[several repos in one project](https://github.com/andypondering/pandora/blob/main/docs/explanation/multi-repo.md),
[the agent's dev server](https://github.com/andypondering/pandora/blob/main/docs/explanation/dev-server.md),
[Docker for the agent's work](https://github.com/andypondering/pandora/blob/main/docs/explanation/docker-in-docker.md).

Deeper reading (optional): [filtering egress by hostname](https://github.com/andypondering/pandora/blob/main/docs/explanation/hostname-filtering.md),
[why a shared working tree isn't enough](https://github.com/andypondering/pandora/blob/main/docs/explanation/shared-tree.md),
[comparing coding-agent sandboxes](https://github.com/andypondering/pandora/blob/main/docs/explanation/alternatives.md).

## Your responsibilities

Pandora's protections are structural and ask nothing of you per run. What they can't cover
is yours ([security.md](https://github.com/andypondering/pandora/blob/main/docs/explanation/security.md#your-responsibilities)):

- **Review what the agent hands over before you run or apply it.** Its commits, as a pull
  request from an untrusted contributor: build scripts, test config, `.gitattributes`, CI
  files are code you will run. Changes to `.pandora/`, from the agent, a teammate or a repo
  you clone: Pandora applies your main worktree's copy at every `up`, and its `Dockerfile`
  builds without the firewall.
- **Choose what you hand the agent.** Anything it can read can leave through an allowed
  domain: give it dev-only, scoped credentials.
- **Loosen only on purpose.** A read-write mount, `nested_containers`, `ports`, a Docker
  socket, a token in `env` or `env_file`, `<agent>.auth = "shared"`, a shared agent config
  volume, a signing key or agent
  socket, and `firewall.check_hostnames = false` each give the agent something it can use by
  itself. Each ships off, with its warning at its key
  ([security.md](https://github.com/andypondering/pandora/blob/main/docs/explanation/security.md#loosenings)).

## Limits

- **Allowed domains accept anything** the agent sends, DNS queries for names under them
  included.
- **Names, not content**: the firewall checks the name in web traffic (ports 80, 443), so
  allowing a shared-content name (`raw.githubusercontent.com`) opens everyone's content
  there. Other ports filter by address: a CDN's other sites on an address the agent looked
  up are reachable there.
- **Tokens are in the agent's reach**: a token you pass sits in its container.
- **Build steps** in `.pandora/Dockerfile` run without the firewall.
- **Every branch's whole history** reaches the agent, including secrets committed once and
  deleted since.
- **A container is not a VM**: Pandora relies on Docker's isolation against kernel escapes.
- **Only commits travel** between your repo and the clone; other files are copied by hand.
- **Submodules are not seeded** into the clone.

The security limits in full: [security.md](https://github.com/andypondering/pandora/blob/main/docs/explanation/security.md#what-pandora-does-not-protect-against).

## Development

For working on Pandora itself. Dev tools run through [uv](https://docs.astral.sh/uv/);
Pandora itself needs only Python's standard library (`./pandora` runs from the checkout).

```sh
uv run pytest              # unit tests (more in Tests below)
uv run ty check            # typecheck
uv run ruff check          # lint
```

How Pandora's parts fit together, module by module:
[ARCHITECTURE.md](https://github.com/andypondering/pandora/blob/main/ARCHITECTURE.md).

Keep `__version__` in `src/pandora/__init__.py` in step with `pyproject.toml`'s version (a
test checks it). The image tags follow it ([images.md](https://github.com/andypondering/pandora/blob/main/docs/reference/images.md#versions)).

### Tests

Most logic is pure (it takes and returns plain data) and is unit-tested without Docker.
Docker tests cover images, the firewall's behaviour, clone mode and the lifecycle against a
real daemon: they need a Linux host with rootful Docker Engine, so an agent inside Pandora
itself cannot run them.

| Command | Runs | When |
|---|---|---|
| `uv run pytest` | unit tests, no Docker | every change |
| `uv run pytest -m docker` | Docker tests on the default distro (Debian), no agent downloads | day to day, on the host |
| `uv run pytest --distros` | Docker tests on every base image distro (Debian, Arch) | a change to a base image |
| `uv run pytest --agents` | Docker tests plus the real agent installs, on Debian | a change to an agent's definition or `install.sh` |
| `uv run pytest --full` | both: the agent installs on every distro too | before a release; a regression run |

Each of `--distros`, `--agents` and `--full` implies `-m docker`; `-m agents --agents`
runs the agent install tests alone.
