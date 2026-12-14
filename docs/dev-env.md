# The agent's dev environment

The clone holds only commits. Files your project needs to run but doesn't commit
(`.env.local`, `config/local.yml`, credentials) are missing, and so are env values you set
in your shell. This page shows how to get them in, and what each way costs.

Pandora assumes nothing about where your values come from or which files your project
reads. It passes Docker's own options through: env (`-e`, `--env-file`), mounts (`--mount`)
and copies (`docker cp`).

## Two levels, as for your own checkout

1. **Team-shared agent config, committed**: a `.env.agent` or `config/agent.yml` the project
   reads. It arrives with the seeded commits like any file.
2. **Personal values, not committed**: set up inside the clone (below). The clone persists in
   its volume, and ignored files never travel back through git.

## Env values

In your user config or `.pandora/config.local.toml` ([config.md](config.md)):

```toml
env = ["DATABASE_URL=postgres://localhost/dev", "OPENAI_API_KEY"]  # bare KEY: your shell's value
env_file = ["~/.config/pandora/myproject.env"]
```

Or for one agent run only:

```sh
pandora exec -e OPENAI_API_KEY --env-file ./scratch.env claude
```

Gotchas:

- Env from config is fixed when the agent container is created: `pandora up` shows the
  change and asks to recreate. Per-run env (`pandora exec -e`) needs no recreate.
- `--env-file` is Docker's format, not dotenv's: no quotes stripped, no `export`, no
  multi-line values.
- Env values are stored in the container's config on the Docker host (`docker inspect`).

## Files: mount outside the clone, link from inside

Mount a host dir **outside** the clone, then point the path your project expects at it with
a symlink in the clone, which `up` makes ([`symlinks`](config.md#symlinks)):

```toml
# .pandora/config.local.toml
mounts = ["type=bind,src=~/.config/myproject,dst=/opt/config,readonly"]
symlinks = ["/opt/config/local.yml:/workspaces/myproject/config/local.yml"]
```

The symlink is an ordinary file in the clone: it lives in the volume, survives restarts and
rebuilds, and git can replace or remove it; the next `up` makes it again. To make it once by
hand instead: `pandora exec ln -s /opt/config/local.yml config/local.yml`.

Why not mount straight into the clone (`dst=/workspaces/myproject/config/local.yml`):

- missing parent dirs are created root-owned in the clone's volume, and stay; the agent can't
  write in them;
- an empty root-owned placeholder file stays at the mount path in the volume;
- a mounted path can't be renamed over or removed (`Device or resource busy`), so a
  `git checkout` or `rebase` that touches it fails.

Pandora doesn't refuse such mounts; it is your call.

More gotchas:

- **A single-file mount follows the inode.** An editor that saves by writing a new file and
  renaming it leaves the container on the old content until the container restarts. Mount
  the dir instead.
- **A missing mount leaves a dangling symlink**: the project fails to read it, loudly.
- **A read-write mount** lets the agent write that host path as your user. A read-write mount
  of something the host runs (`.envrc`, git hooks, your repo itself) undoes clone mode's
  protection. Prefer `readonly`.
- **Mounts are fixed at create**: changing them means `pandora up` and a recreate.

## One-off copies

```sh
pandora cp ./fixtures/big.json :fixtures/big.json
pandora cp :report.html ./report.html
```

A copy is not a sync. A file copied out was written by the agent: review it before you open
or run it. For the agent's code, prefer commits: `git fetch pandora` ([git.md](git.md)).

## A shared scratch dir

For notes, scripts and outputs you pass back and forth often, mount a dir read-write and
link it into the clone. Both sides see the same files at once, with no copying:

```toml
# .pandora/config.local.toml
mounts = ["type=bind,src=scratchpad,dst=/mnt/scratchpad"]
symlinks = ["/mnt/scratchpad:/workspaces/myproject/scratchpad"]
```

`src` resolves from your main worktree. Create the dir before `up` and add `/scratchpad/`
to `.gitignore`, so it stays out of both your repo and the agent's clone.

The security rules are the same as for `pandora cp`: anything the agent wrote there needs
your review before you run or open it. The one difference is that the agent can still change a file
after you've read it. So copy out what you mean to run, review the copy, and run that.
Don't point host tools at the dir (git, editors, a host-side agent).

## Setting things up by hand

```sh
pandora exec bash                    # a shell as agent, in the clone
```

Files under `/workspaces` (the clone's volume) and in the agents' volumes persist. The rest
of the container's filesystem lasts until the container is recreated (`up` after a change,
or `down`). Tools the project always needs belong in `.pandora/Dockerfile`
([images.md](images.md)).

Tools that install per user need no root: `pip install --user`, `uv tool install`,
`npm install -g --prefix ~/.local`, `cargo install`, `go install`, etc.
They still need their registry's domains in the allowlist.

## System packages and root

The agent container has no `sudo`, no capabilities and `no-new-privileges` (for
`nested_containers`, see [docker-in-docker.md](docker-in-docker.md)), so neither the
agent nor anything it runs can become a privileged root. A system package or a change under
`/etc` is yours to make, in one of two ways.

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
no allowlist entry. The change survives recreation and reaches your team through git;
recreating keeps the volumes (the clone and the agent's sign-in).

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

## Credentials

Whatever the agent can read can leave through an allowlisted domain
([security.md](security.md)). Give it dev-only, narrowly scoped tokens, never your personal
ones.

## Docker inside Pandora

By default the agent container can't run containers. To let the agent use your app running
in Docker, run containers itself with `nested_containers`, or use Docker, and what each way
hands over: [docker-in-docker.md](docker-in-docker.md).
