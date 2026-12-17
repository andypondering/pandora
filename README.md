# Pandora

Run coding agents YOLO in a firewalled container.

Pandora runs a coding agent with its permission prompts turned off, inside a Docker
container whose network is limited to an allowlist, working on its own git clone of your
repo. You get the agent's speed without handing it your machine: its work comes back as
commits you review and merge.

It closes three holes of the usual "firewall inside a dev container" setup:

- **The agent can't change its firewall.** The rules live in a separate container; the
  agent's container has no capabilities.
- **The agent can't change how its container runs.** Pandora reads its config on the host,
  from your main worktree: the agent's changes to it apply only once you merge them, and no
  config sets privileges or capabilities.
- **The agent can't plant code that host git runs.** Your repo is never mounted: the agent
  works in its own clone, and host git never opens it.

Status: alpha. Supported agents: claude (Anthropic's Claude Code), codex (OpenAI's
Codex CLI), agy (Google's Antigravity CLI), copilot (GitHub's Copilot CLI), opencode
(open source, any model provider), kimi (Moonshot AI's Kimi Code), pi (Earendil's minimal agent,
any model provider) and qwen (Alibaba's Qwen Code). Runs on Linux with rootful Docker Engine.

## Requirements

- Linux, with Docker Engine (rootful)
- Python >= 3.11
- git

## Installation

```sh
curl -fsSL https://github.com/andypondering/pandora/releases/latest/download/install.sh | sh
```

The script installs the latest release to `~/.local/share/pandora/<version>` and links
`pandora` and `git-remote-pandora` into `~/.local/bin` (`XDG_DATA_HOME` and `XDG_BIN_HOME`
move them). Both must be on your `PATH`: `git-remote-pandora` is the git remote helper that
moves commits between your repo and the agent's clone. The script doesn't edit your shell
profile; if `~/.local/bin` is not on your `PATH`, it prints the line to add.

- It needs `curl`, `sha256sum` and Python >= 3.11. Pandora has no dependencies beyond the
  Python standard library.
- It checks the download against the release's `SHA256SUMS`.
- Pandora runs with the `python3` that was on your `PATH` at install time: run the script
  again to switch.
- Run it again to upgrade; it keeps one version. `sh -s -- --version 0.1.0` instead of `sh`
  installs a given release.
- It refuses to replace a `pandora` or `git-remote-pandora` it didn't install: remove that
  file first.
- To uninstall: `rm ~/.local/bin/pandora ~/.local/bin/git-remote-pandora` and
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

- **[security.md](https://github.com/andypondering/pandora/blob/main/docs/explanation/security.md)**: the threat model, what Pandora trusts, what it leaves
  to you.
- **[firewall.md](https://github.com/andypondering/pandora/blob/main/docs/explanation/firewall.md)**: a separate firewall container owns the agent's
  network.
- **[git.md](https://github.com/andypondering/pandora/blob/main/docs/explanation/git.md)**: clone mode and the `pandora` remote.

## Commands

| Command | Does |
|---|---|
| `pandora AGENT [ARGS...]` | makes sure the containers run, then runs the agent |
| `init` | writes the project's and your config files when missing |
| `up [--recreate] [--force]` | builds, creates, starts or recreates the containers; seeds the clone |
| `down [-v] [--force]` | removes the containers; with `-v`, the project's volumes too |
| `move NEW [--force]` (or `mv`) | moves or renames the repo and its Pandora project |
| `repair [OLD] [--force]` | after you moved or renamed the repo: carries its Pandora project to the new path |
| `start`, `stop`, `restart` | starts, stops or restarts the containers, keeping them |
| `build [--no-cache]` | builds the project image |
| `config` | prints the effective config |
| `ls [-a] [-q] [--format F]` | lists the projects on this machine; `-a` adds stopped ones and leftover volumes |
| `firewall reload` (or `fw reload`) | applies the `firewall.*` settings to the running firewall; the agent keeps running |
| `logs [-f] [-n N] [firewall\|pandora]` | the firewall's log (blocked lookups, packets and connections, reloads) and Pandora's activity log, merged; one of them by name |
| `fw logs [-f] [-n N]` | `logs firewall` |
| `exec [OPTIONS] COMMAND` | `docker exec` in the clone, while Pandora serves its `origin`; an agent's command gets the agent's flags |
| `cp`, `top`, `ps` | Docker's own commands, aimed at the project's containers |

Details: [cli.md](https://github.com/andypondering/pandora/blob/main/docs/reference/cli.md).

## Configuration

Four config files, each taking every key; a later one wins, lists are combined:

| File | Who writes it |
|---|---|
| system: `/etc/pandora/config.toml` | the host's admin, optional |
| user: `~/.config/pandora/config.toml` | you, every project |
| project: `.pandora/config.toml`, committed | your team |
| local: `.pandora/config.local.toml`, gitignored | you, this project |

`.pandora/Dockerfile`, committed, holds the base image, the agents and your project's build
steps.

Details: [config.md](https://github.com/andypondering/pandora/blob/main/docs/reference/config.md), [images.md](https://github.com/andypondering/pandora/blob/main/docs/reference/images.md), [agents.md](https://github.com/andypondering/pandora/blob/main/docs/how-to/agents.md).

## Common tasks

**Allow a domain.** Add it to an allowlist, then `pandora fw reload`: the firewall applies
it, and the agent keeps running. (`pandora up` shows the change and asks to recreate the
containers instead.)

**Apply config changes.** `pandora up`. The agent command and `start` never rebuild or
recreate: they use the containers as they are.

**After a reboot.** The containers are stopped. `pandora claude` (or `start`, or `up`) starts
them again.

**See what the firewall blocked.** `pandora logs firewall -f`. **See what the agent fetched
and pushed.** `pandora logs pandora`.

**Work on several repos at once.** List the others in `repos`
(`repos = ["../backend"]`), then `pandora up`: each gets its own clone under `/workspaces`,
for the same agent: [multi-repo.md](https://github.com/andypondering/pandora/blob/main/docs/how-to/multi-repo.md).

**Use your own agent settings.** Mount the folder that holds them, and link each file where
the agent looks with `symlinks`: [agents.md](https://github.com/andypondering/pandora/blob/main/docs/how-to/agents.md#your-agent-settings).

**Give the agent a secret or an ignored file.** Env, env files, or a read-only mount outside
the clone plus a symlink: [dev-env.md](https://github.com/andypondering/pandora/blob/main/docs/how-to/dev-env.md).

```toml
# .pandora/config.local.toml
env = ["OPENAI_API_KEY"]   # your shell's value
mounts = ["type=bind,src=~/.config/myproject,dst=/opt/config,readonly"]
```

**See the agent's work running.** Run its branch in your own dev server
(`git fetch pandora`, then check it out); the agent tests its own copy in its container.
Opening the agent's server on your host is a loosening, off by default (`ports`): read
[dev-server.md](https://github.com/andypondering/pandora/blob/main/docs/explanation/dev-server.md) first.

**Copy files in or out.**

```sh
pandora cp ./data.json :data.json       # a relative :PATH is in the clone
pandora cp :report.html .
```

**Open a shell in the agent's container.** `pandora exec bash`.

**Install a system package.** There is no `sudo` in the agent's container. Add it to
`.pandora/Dockerfile` and run `pandora up`; for a one-off, `pandora exec --privileged -u root
bash`, which can change the firewall: read [dev-env.md](https://github.com/andypondering/pandora/blob/main/docs/how-to/dev-env.md#system-packages-and-root)
first.

**Update the agent.** `pandora build --no-cache`, then `pandora up`
([agents.md](https://github.com/andypondering/pandora/blob/main/docs/how-to/agents.md)).

**Move or rename the repo.** `pandora move NEW`; or after your own `mv`, `pandora repair`
in the new place carries the clone and the agents' volumes over ([cli.md](https://github.com/andypondering/pandora/blob/main/docs/reference/cli.md#moving-or-renaming-the-repo)).

**Start over.** `pandora down -v` removes the containers and the project's volumes: the
clone (with any commits you haven't fetched) and the agent's sign-in. It asks first.

## Your responsibilities

Pandora's protections are structural and ask nothing of you per run. What they can't cover
is yours. Details: [security.md](https://github.com/andypondering/pandora/blob/main/docs/explanation/security.md).

**Review `.pandora/` changes.** `.pandora/` holds the config Pandora runs its containers
with, and Pandora applies your main worktree's copy as-is at every `up`, with no approval
step. Review changes to it before you trust it to cage your agent:

- an allowlist entry lets the agent send data to that domain;
- a mount, a host env value (bare `KEY`) or an env file hands the agent your host files or
  secrets;
- `Dockerfile` changes what runs in the container, and its `RUN` steps run at build time
  **without the firewall**;
- changes arrive through the agent's commits you merge, your other worktrees, a worktree
  you run `pandora -W` in, teammates, or a repo you clone: read a cloned repo's
  `.pandora/` before your first `up` there. If you have the agent edit Pandora's config,
  review its commits before merging.

**Review the agent's commits** as a pull request from an untrusted contributor: build
scripts, test config, `.gitattributes`, CI files are code you will run.

**Choose what you hand the agent.** Anything it can read can leave through an allowlisted
domain: give it dev-only, scoped credentials. And know what these choices give away:

- a **read-write mount** lets the agent write that host path ([dev-env.md](https://github.com/andypondering/pandora/blob/main/docs/how-to/dev-env.md));
- **`nested_containers`** lets the agent run containers behind the firewall, and reach more
  of the host's kernel through user namespaces
  ([docker-in-docker.md](https://github.com/andypondering/pandora/blob/main/docs/explanation/docker-in-docker.md#containers-inside-the-agent-container));
- a **Docker socket mount** is root on the Docker host, and containers started through it
  bypass the firewall; running the app on your Docker keeps the sandbox
  ([docker-in-docker.md](https://github.com/andypondering/pandora/blob/main/docs/explanation/docker-in-docker.md));
- a port in **`ports`**, opened in your browser, runs the agent's page there unreviewed,
  past the firewall ([dev-server.md](https://github.com/andypondering/pandora/blob/main/docs/explanation/dev-server.md));
- **`protocol.pandora.allow always`**, set globally, lets any repo's `.gitmodules` reach your
  Pandora clones: set it per repo ([git.md](https://github.com/andypondering/pandora/blob/main/docs/explanation/git.md#submodules)).

## Limits

- **Allowed domains accept anything** the agent sends, DNS queries for names under them
  included.
- **Names, not content**: the firewall checks the name in web traffic (ports 80, 443), so
  allowing a shared-content name (`raw.githubusercontent.com`) opens everyone's content
  there. Other ports filter by address: a CDN's other sites on an address the agent looked
  up are reachable there.
- **Every branch's whole history** reaches the agent, including secrets committed once and
  deleted since.
- **Only commits travel** between your repo and the clone; other files are copied by hand.
- **Moving or renaming your repo** gives it a new, empty clone: fetch first.
- **Eight agents so far** (claude, codex, agy, copilot, kimi, opencode, pi, qwen); Linux with rootful Docker Engine only.
- **Sign-in is per project.**
- **Submodules are not seeded** into the clone.

## Development

For working on Pandora itself. Dev tools run through [uv](https://docs.astral.sh/uv/);
Pandora itself needs only Python's standard library (`./pandora` runs from the checkout).

```sh
uv run pytest              # unit tests (more in Tests below)
uv run ty check            # typecheck
uv run ruff check          # lint
```

Layout:

| Path | Holds |
|---|---|
| `pandora`, `git-remote-pandora` | sh wrappers that run the Python package from the checkout |
| `install.sh` | the release installer ([Installation](#installation)), a release asset |
| `src/pandora/cli.py` | argument parsing, dispatch |
| `src/pandora/project.py` | the project: main worktree, key, names, state dir |
| `src/pandora/config.py` | config files: load, validate, merge; templates |
| `src/pandora/containers.py` | the agent container's arguments; `up`, `down`, `start`, `stop` |
| `src/pandora/firewall.py` | allowlist, ruleset, the firewall container and its checks |
| `src/pandora/images.py` | base, project, `-uid` and firewall image builds |
| `src/pandora/clone.py`, `remote.py` | clone mode: the `pandora` remote, seeding, the remote helper |
| `src/pandora/passthrough.py` | `exec`, `cp`, `top`, `ps`, `logs` |
| `src/pandora/activity.py` | the activity log: writing, rotating, merging with the firewall's |
| `src/pandora/docker.py` | every docker call, and the labels Pandora sets |
| `src/pandora/agents.py`, `data/agents/` | agent definitions, as data ([agents.md](https://github.com/andypondering/pandora/blob/main/docs/how-to/agents.md#how-a-definition-is-built)) |
| `src/pandora/data/extensions/` | extensions' `install.sh` ([images.md](https://github.com/andypondering/pandora/blob/main/docs/reference/images.md#extensions)) |
| `src/pandora/data/` | Dockerfiles, the firewall's entrypoint, config templates |
| `src/pandora/data/seccomp/nested.json`, `tools/seccomp_nested.py` | the agent's seccomp profile with `nested_containers`: Docker's default plus the namespace and mount calls; the script regenerates it from a pinned upstream commit |

Keep `__version__` in `src/pandora/__init__.py` in step with `pyproject.toml`'s version (a
test checks it). The image tags follow it ([images.md](https://github.com/andypondering/pandora/blob/main/docs/reference/images.md#versions)).

### Tests

Most logic is pure (it takes and returns plain data) and is unit-tested without Docker.
Docker tests cover images, the firewall's behaviour, clone mode and the lifecycle against a
real daemon: they need a Linux host with rootful Docker Engine, so an agent inside Pandora
cannot run them.

| Command | Runs | When |
|---|---|---|
| `uv run pytest` | unit tests, no Docker | every change |
| `uv run pytest -m docker` | Docker tests on the default distro (Debian), no agent downloads | day to day, on the host |
| `uv run pytest --distros` | Docker tests on every base image distro (Debian, Arch) | a change to a base image |
| `uv run pytest --agents` | Docker tests plus the real agent installs, on Debian | a change to an agent's definition or `install.sh` |
| `uv run pytest --full` | both: the agent installs on every distro too | before a release; a regression run |

Each of `--distros`, `--agents` and `--full` implies `-m docker`. Agent installs on a distro
other than Debian (such as codex's cosign through pacman) run only with `--full`.
`-m agents --agents` runs the agent installs alone. Tests that install a pinned codex,
opencode, copilot, kimi, pi or qwen release read its GitHub release metadata from `tests/data/<agent>-releases/`, sparing
GitHub's API rate limit (60 calls an hour per IP); only the `latest` installs (`--agents`) call the API.
