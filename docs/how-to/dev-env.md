# The agent's dev environment

Tasks for giving the agent's clone what it needs to run: secrets, ignored files, tools and
system packages. Why the clone lacks them, and why mounts sit outside it:
[explanation/dev-env.md](../explanation/dev-env.md).

## Choose how to hand something over

Whatever the agent can read can leave through an allowed domain, and a token works from
anywhere the firewall allows ([security.md](../explanation/security.md#choose-what-you-hand-the-agent)).
Give it dev-only, narrowly scoped tokens, never your personal ones. The ways in, from the
least handed over to the most:

1. **Per-run env** (`pandora exec -e`): one run only.
2. **A copy** (`pandora cp`): one file, as it was when copied.
3. **A read-only mount**: the host path, read live, for as long as it is mounted.
4. **Env from config** (`env`, `env_file`): every process and agent in the container, and
   stored in the container's config on the Docker host (`docker inspect`)
   ([`env`](../reference/config.md#env)).
5. **A read-write mount**: the agent also writes that host path
   ([`mounts`](../reference/config.md#mounts)).

Put personal values and secrets in your user config or the project's local file
(`.pandora/config.local.toml`), so they stay out of git.

## Pass env values

In your user config or `.pandora/config.local.toml`:

```toml
env = ["DATABASE_URL=postgres://localhost/dev", "OPENAI_API_KEY"]  # bare KEY: your shell's value
env_file = ["~/.config/pandora/myproject.env"]
```

Then `pandora up`: env from config is fixed when the agent container is created, so `up`
shows the change and asks to recreate. An env file is Docker's format, not dotenv's
([`env_file`](../reference/config.md#env_file)).

For one agent run only, with no recreate:

```sh
pandora exec -e OPENAI_API_KEY --env-file ./scratch.env claude
```

## Give the agent an ignored file

Mount a host dir **outside** the clone, read-only, then point the path your project expects
at it with a symlink in the clone, which `up` makes
([`symlinks`](../reference/config.md#symlinks)):

```toml
# .pandora/config.local.toml
mounts = ["type=bind,src=~/.config/myproject,dst=/opt/config,readonly"]
symlinks = ["/opt/config/local.yml:/workspaces/myproject/config/local.yml"]
```

Then `pandora up`: mounts are fixed at create, so it asks to recreate. To make the link
once by hand instead: `pandora exec ln -s /opt/config/local.yml config/local.yml`.

Gotchas:

- **Mount the dir, not a single file**
  ([why](agents.md#use-your-own-agent-settings)).
- **A missing mount leaves a dangling symlink**: the project fails to read it, loudly.
- **A read-write mount** lets the agent write that host path as your user. Write
  `readonly` unless the agent must write it ([`mounts`](../reference/config.md#mounts)).

## Copy files in or out

```sh
pandora cp ./fixtures/big.json :fixtures/big.json   # a relative :PATH is in the clone
pandora cp :report.html ./report.html
```

A copy is not a sync. A file copied out was written by the agent: review it before you run
or apply it. For the agent's code, prefer commits: `git fetch pandora`
([how-to/git.md](git.md#take-the-agents-work)).

## Share a scratch dir

For notes, scripts and outputs you pass back and forth often, mount a dir outside any repo
read-write, and link it into the clone. Both sides see the same files at once, with no
copying:

```toml
# .pandora/config.local.toml
mounts = ["type=bind,src=~/.local/share/pandora-scratch/myproject,dst=/mnt/scratchpad"]
symlinks = ["/mnt/scratchpad:/workspaces/myproject/scratchpad"]
```

Create the dir before `up`, and add `/scratchpad` to your repo's `.gitignore` so the agent
doesn't commit the link. It is a read-write mount
([`mounts`](../reference/config.md#mounts)): anything the agent wrote there needs your
review before you run or apply it, as with `pandora cp`. The agent can still change a file
after you've read it, so copy out what you mean to run, review the copy, and run that.
Don't point host tools at the dir (git, editors, a host-side agent).

## Set things up by hand

```sh
pandora exec bash                    # a shell as agent, in the clone
```

Files under `/workspaces` (the clone's volume) and in the agents' volumes persist. The rest
of the container's filesystem lasts until the container is recreated (`up` after a change,
or `down`). Tools the project always needs belong in `.pandora/Dockerfile`
([images.md](../reference/images.md)).

Tools that install per user need no root: `pip install --user`, `uv tool install`,
`npm install -g --prefix ~/.local`, `cargo install`, `go install`, etc. They need their
registry's domains in the allowlist. They land in bin dirs under your home (`~/.local/bin`,
`~/.cargo/bin`, `~/go/bin`), which the images' `PATH` leaves out, so root and Pandora's own
calls never run a command the agent can replace
([agents.md](../explanation/agents.md#why-agents-update-only-by-a-rebuild)). Call them by path,
or add the dir to `PATH` in your shell.

## Lifecycle commands

Each point in a project's life has a hook in the layer that owns it. Pandora adds one key,
`post_start`, and passes the rest to Docker, git and the agents:

| When | Where | How |
|---|---|---|
| image build | `.pandora/Dockerfile` | `RUN` steps ([images.md](../reference/images.md)) |
| each container start, before anything else | the image's `ENTRYPOINT` | a script ending in `exec "$@"`; Pandora keeps the image's entrypoint and only sets the command (`sleep infinity`). It runs as `agent`, before the first clone is seeded, and Pandora doesn't wait for it |
| after each start Pandora makes | `post_start` | shell lines in the clone ([config.md](../reference/config.md#post_start)) |
| each agent session | the agent's own hooks | e.g. Claude Code's `SessionStart` hooks, in the agent settings you link in ([agents.md](agents.md#use-your-own-agent-settings)) |
| the agent's pushes reach your repo | the activity log | `pandora logs -f` shows each fetch. No git hook fires: Pandora runs host git with hooks off, so the repo's config can't run code on your host |
| on your host, before `up` | your shell | a script or make target that runs `pandora up` |

There is no hook for "the clone is new". The clone lives in its volume, so set-up work in it
(`node_modules`, `.venv`) outlasts container recreates. It is needed again only for a new
clone (a project's first `up`, after `down -v`, a repo added to `repos`) and after an image
change (dependencies built against the old runtime). Put the check in the project's own
setup script, which inspects the clone each time:

```sh
#!/bin/sh
# bin/setup: safe to run any time
set -e
[ -d node_modules ] || npm ci
uv sync                      # a no-op when nothing changed
```

Then run it by hand after the first `up` and after an image change
(`pandora exec bin/setup`), or let it run on its own: from `post_start`
(`post_start = ["bin/setup"]`), from the agent's session hook, or with a line in AGENTS.md
telling the agent to run it first.

## System packages and root

The agent container has no `sudo`, no capabilities and `no-new-privileges` (for
`nested_containers`, see [docker-in-docker.md](../explanation/docker-in-docker.md)), so
neither the agent nor anything it runs can become a privileged root. A system package or a
change under `/etc` is yours to make, in one of two ways.

### Recommended: the project image

Add the step to `.pandora/Dockerfile` (or to files it copies from `.pandora/`), then
rebuild and recreate:

```dockerfile
# .pandora/Dockerfile
RUN apt-get update && apt-get install -y --no-install-recommends postgresql-client \
  && rm -rf /var/lib/apt/lists/*
```

```sh
pandora up   # builds, then asks to recreate the containers
```

Build steps run as root, with the build's network, not the firewall's: package mirrors need
no allowlist entry, and a change to `.pandora/Dockerfile` from a teammate or the agent's
commits needs your review before you run `up`
([security.md](../explanation/security.md#what-pandora-does-not-protect-against)). The
change survives recreation and reaches your team through git; recreating keeps the volumes
(the clone and the agent's sign-in).

### One-off: a privileged root shell

For a quick fix you don't want to keep, open a root shell with every capability:

```sh
pandora exec --privileged -u root bash
```

Hack away. `--privileged` applies to this shell only; the agent's processes stay
unprivileged.

- **You can change the firewall.** This shell runs in the agent container, which shares the
  firewall's network namespace, so with `NET_ADMIN` and `NET_RAW` it, and anything it
  starts, can change the rules or send around them. Don't start a service from it, and
  don't run anything the agent wrote (a script in the clone, a binary it could have
  replaced); exit when done.
- **Its traffic still goes through the firewall.** A package manager reaches its mirrors
  only if they are in the allowlist, and an entry added for that is open to the agent too.
  Or copy the package in with `pandora cp` and install the file.
- **The change lasts until the container is recreated** (`up` after a change, or `down`).

## Docker inside Pandora

By default the agent container can't run containers. To let the agent use your app running
in Docker, run containers itself with `nested_containers`, or use Docker:
[how-to/docker-in-docker.md](docker-in-docker.md); what each way hands over:
[explanation/docker-in-docker.md](../explanation/docker-in-docker.md).
