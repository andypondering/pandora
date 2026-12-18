# Architecture

How Pandora's parts fit together, for anyone working on its code; how to run the tests:
README's [Development](README.md#development). What users see and set (commands, config
keys, threats) lives in `docs/`.

Pandora is a Python CLI on the host that drives the `docker` CLI (`docker.py`: every docker
call goes through it). It never trusts anything the agent can write: that boundary shapes
the modules below ([security.md](docs/explanation/security.md#how-pandora-holds-the-line)).

## Modules

| Path | Holds |
|---|---|
| `pandora`, `git-remote-pandora` | sh wrappers that run the Python package from the checkout |
| `install.sh` | the release installer ([Installation](README.md#installation)), a release asset |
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
| `src/pandora/agents.py`, `data/agents/` | agent definitions, as data ([below](#agent-and-extension-definitions)) |
| `src/pandora/data/extensions/` | extensions' `install.sh` ([images.md](docs/reference/images.md#extensions)) |
| `src/pandora/data/` | Dockerfiles, the firewall's entrypoint, config templates |
| `src/pandora/data/seccomp/nested.json`, `tools/seccomp_nested.py` | the agent's seccomp profile with `nested_containers`: Docker's default plus the namespace and mount calls; regenerated from a pinned upstream commit |

Paths in the rest of this page are relative to `src/pandora/`.

## Two containers, one network namespace

| Container | Name | Image | Made by |
|---|---|---|---|
| firewall | `pandora-<key>-fw` | `pandora-fw`, Pandora's own (`data/images/firewall/`) | `firewall.create_argv`, `firewall.start` |
| agent | `pandora-<key>` | the project's run image ([below](#config-and-image-layers)) | `containers.agent_create_argv` |

- The firewall owns the network namespace, on Docker's default bridge, and is the only
  container with `NET_ADMIN`. The agent joins it (`--network container:<firewall>`) with
  `--cap-drop ALL` and `no-new-privileges`; agents run in it by `docker exec`.
- `firewall.py` turns the composed allowlist into the nftables ruleset, dnsmasq's config,
  and the hostname relay's config (HAProxy); the entrypoint `data/images/firewall/pandora-firewall`
  loads them at every container start and exits if loading fails.
- After each start, Pandora verifies what the firewall loaded (`firewall.check_loaded`) and
  stops or removes it on a mismatch, so no agent joins an unchecked namespace. A failed
  `up` removes the containers it created in that run (volumes stay).
- Docker joins the namespace by container ID: a new firewall means a new agent container
  (`containers.plan`). `pandora fw reload` (`firewall.reload`) swaps the files inside a
  running firewall, so the agent keeps its namespace.
- User-facing firewall design and limits: [firewall.md](docs/explanation/firewall.md#pandoras-design).

## Clone, remote helper, session socket, outbox

The agent works in its own clones in a volume; the user's repo is never mounted
([git.md](docs/explanation/git.md)). Three paths connect them:

| Path | Code | Runs |
|---|---|---|
| user's `git fetch/push pandora` | `git-remote-pandora` -> `remote.py` | git's remote-helper protocol (`connect` only); then execs `git-upload-pack` or `git-receive-pack` on the clone in the running agent container, else in a throwaway container with no network (`clone.transport`) |
| agent's `git fetch origin` | `data/bin/pandora-origin upload-pack` -> `session.py` | during `pandora AGENT` or `pandora exec`: a unix socket in the state dir's `origin/`, mounted read-only at `/run/pandora/`; Pandora runs `upload-pack` on the user's repo |
| agent's `git push origin` | outbox `/var/lib/pandora/outbox/<dest>.git` -> its `post-receive` hook -> `pandora-origin published` -> `session.py` | Pandora runs the user's `git fetch` of that repo's remote |

- `clone.py` adds the host remote (`add_remote`), creates the outboxes (`ensure_outbox`, at
  every `up`: a recreated container has none) and seeds new clones (`seed`).
- Every git command on the host goes through `HOST_GIT` (`__init__.py`): hooks and
  fsmonitor off. Host git never opens a clone; it only speaks the pack protocol.
- The helper takes the project from the repo git runs it in, never from the URL alone
  (`clone.check_key`, `clone.resolve_address`): a `.gitmodules` file can name any URL.

## Config and image layers

- `config.py` reads four files on the host and merges them in order: system, user, project
  (`.pandora/config.toml`), local (`.pandora/config.local.toml`)
  ([config.md](docs/reference/config.md#files)).
- Project files and the project image's build context come from the main worktree, never
  from the clone: an agent's config change reaches Pandora only through commits the user
  merges. `-W` takes them from the current worktree instead (`Project.config_root`),
  recorded in the `pandora.worktree` label and checked on subsequent runs (`containers.check_worktree`).
- The agent's git identity is resolved by host git and written to the state dir's
  `gitconfig`, bind-mounted read-only (`config.write_gitconfig`).

| Image | Built from | Code |
|---|---|---|
| base, `ghcr.io/andypondering/pandora:<version>-debian` or `-arch` | `data/images/debian/`, `data/images/arch/`, context `data/` (see `data/.dockerignore`) | `images.ensure_base`: pulled at the digest in `data/images/digests.json`; built under `images.build` |
| project, `pandora-<key>` | the project's `.pandora/Dockerfile`, `FROM` a base | `images.build_project`; template `data/project/Dockerfile` |
| `-uid`, `pandora-<key>-uid` | `data/images/uid.Dockerfile` on stdin, on the project image | `images.build_uid_image`, only when the host user is neither root nor 1000:1000 |
| firewall, `ghcr.io/andypondering/pandora-fw:<version>` | `data/images/firewall/` | `images.ensure_firewall`, as the base |

- Agent and helper throwaway containers run `images.run_image`: the `-uid` image when one
  was built. A base from another release runs when its `base-contract` label is in
  `images.BASE_CONTRACTS`. Pandora passes no build args to the project image.
- Tags, digests and `-uid` rules: [images.md](docs/reference/images.md).

## Names, labels and state

`project.py` derives every name from the project key, `<dir>-<12 hex>`: the sanitized main
worktree directory name and the first 12 hex digits of the SHA-256 of its path. The
directory name is a human hint; the hash identifies the project.

| Thing | Name |
|---|---|
| containers | `pandora-<key>`, `pandora-<key>-fw` |
| images | `pandora-<key>`, `pandora-<key>-uid` |
| volumes | `pandora-<key>-repo` (clones), `pandora-<key>-<agent>-<what>` (`agent.toml` `[volumes]`), `pandora-auth-<agent>` (shared auth, `<agent>.auth = "shared"`), `pandora-<key>-containers` (`nested_containers`) |
| host remotes | `pandora` (`pandora::<key>`); for a repo in another project's `repos`, `pandora-<that project's dir>` (`pandora::<key>/<dest>`) |
| state dir | `$XDG_STATE_HOME/pandora/<key>/`, default `~/.local/state/pandora/<key>/`, mode `0700` |
| logs | `<log.dir>/<key>/` (default: the state dir): `activity.log`, `firewall.log` (`activity.py`) |

- Names are for convenience; the `pandora.project=<main worktree path>` label decides.
  Containers, volumes (`docker.check_owner`), and state-dir `repos.json` (`clone.check_owner`)
  must match this project's path, turning a key collision into a refusal rather than a mix-up.
- Other labels (`docker.py`, `firewall.py`): `pandora.role`, `pandora.config-hash`,
  `pandora.worktree`, `pandora.check-hostnames`, `pandora.auth` (on shared auth volumes,
  without `pandora.project` so `down -v` and `move` leave them).
- The state dir holds `gitconfig`, session sockets (`origin/`), firewall files,
  `repos.json`, and last create argvs (`firewall.json`, `agent.json`) for `up` diffing.
- Moving the repo changes the key: `move.py` migrates volumes, images, state and log
  dirs, and remotes to the new key.

## Agent and extension definitions

An agent is defined as data in `data/agents/<name>/` (`agents.py` owns the schema and
loader): `agent.toml` (command, skip-permissions rules, env, volumes, optional `[auth]`),
`install.sh` (run as root during image build), and `allowlist` (runtime domains read on
the host).

- Base images carry every `install.sh` in `/opt/pandora/agents/` and
  `data/bin/pandora-install`. A project's `RUN pandora-install <name>[:<version>]` runs
  the agent's script and records the name in `/etc/pandora/agents`.
- Pandora reads `/etc/pandora/agents` from the built image (`images.installed_agents`) and
  applies its host-side definition (command, volumes, env, domains, config table) without
  needing CLI changes per agent ([agents.md](docs/explanation/agents.md#agents-are-part-of-the-project-image)).
- Extensions follow the same pattern from `data/extensions/<name>/install.sh`, recorded in
  `/etc/pandora/extensions`.
