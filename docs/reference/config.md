# Configuration

Four TOML files, read in this order ([Merging](#merging)):

| File | Who writes it |
|---|---|
| system: `/etc/pandora/config.toml` | the host's admin; optional, never written by Pandora |
| user: `~/.config/pandora/config.toml` | you, for every project |
| project: `.pandora/config.toml`, committed | your team (and, through commits you merge, the agent) |
| local: `.pandora/config.local.toml`, gitignored | you, for this project |

`pandora config` prints the merged result, each setting with the file it came from;
`--format toml` as a config file spells it, `--format json` for scripts
([cli.md](cli.md#inspecting)). Applying a change, and trying one in a worktree:
[how-to/config.md](../how-to/config.md).

## Quick reference

`pandora config --defaults` prints the same defaults, in any directory; copy into a file
only the keys you change.

| Key | Type | Default | Merge |
|---|---|---|---|
| `firewall.allowlist` | string[] | `[]` | unioned |
| `firewall.denylist` | string[] | `[]` | unioned; final |
| `firewall.check_hostnames` | bool | `true` | last file wins |
| `firewall.private_dns` | string[] | `[]` | unioned |
| `mounts` | string[] | `[]` | appended; a container destination's last entry wins |
| `symlinks` | string[] | `[]` | appended; a link path's last entry wins |
| `repos` | string[] | `[]` | appended |
| `dest` | string | the repo's dir name | last file wins |
| `instance` | string | none (default instance) | last file wins |
| `env` | string[] | `[]` | appended; a name's last value wins |
| `env_file` | path[] | `[]` | appended |
| `nested_containers` | bool | `false` | last file wins |
| `ports` | string[] | `[]` | appended; a host address and port's last entry wins |
| `post_start` | string[] | `[]` | appended |
| `images.build` | bool | `false` | last file wins |
| `images.dockerfile` | path | `.pandora/Dockerfile` in the main worktree | last file wins |
| `git.name` | string | host git's `user.name` | last file wins |
| `git.email` | string | host git's `user.email` | last file wins |
| `log.dir` | path | Pandora's state dir | last file wins |
| `log.max_size` | size | `"20m"` | last file wins |
| `log.max_file` | int | `5` | last file wins |
| `session.request_timeout` | int | `10` | last file wins |
| `session.max_connections` | int | `32` | last file wins |
| `session.git_push_fetch_timeout` | int | `10` | last file wins |
| `session.stop_grace_period` | int | `2` | last file wins |
| `<agent>.skip_permissions` | bool | `true` | last file wins |
| `<agent>.auth` | string | `"project"` | last file wins |
| `<agent>.args` | string[] | `[]` | appended |
| `<agent>.mounts` | string[] | `[]` | appended, after the same file's `mounts`; last destination wins |
| `<agent>.symlinks` | string[] | `[]` | appended, after the same file's `symlinks` |
| `<agent>.firewall.allowlist` | string[] | `[]` | unioned with `firewall.allowlist` |
| `instances.<name>.<key>` | table | `{}` | merged after base layers for instance `<name>` |

Types:

- **path**: a string; `~`, `$VAR` and `${VAR}` expand (an unset variable is an error).
  A relative path resolves:
  - in the system and user configs, from the file's dir (`env_file = ["agent.env"]` is
    `~/.config/pandora/agent.env`);
  - in the project and local files, from the repo's main worktree, not from `.pandora/`
    (with `-W`, from the current worktree).

  `mounts` bind sources and `repos` host paths are paths too.
- **size**: a string, Docker's syntax: a number with `k`, `m` or `g` (`"20m"`; no unit:
  bytes); more than 0, or `"-1"` for unlimited.
- **`<agent>`**: the agent's table, `[claude]`, `[codex]`: see [Agent settings](#agent-settings).

Merge:

- **last file wins**: a later file's value replaces an earlier one's.
- **appended**: every file's entries apply, in file order (system, user, project, local).
- **unioned**: as appended, duplicates dropped.
- **final**: no file can allow a denied entry again.

## Files

`pandora init` writes, when missing: the user config (a header naming the four files, and
`log.dir`), the project config (the header and an empty `firewall.allowlist` with a GitHub
example), `.pandora/Dockerfile`, and `.pandora/.gitignore`, which lists the local file. It
writes no system or local file: create them when you need them. This page is the
reference; the generated files don't repeat it.

- The system config's dir is `$PANDORA_SYSTEM_CONFIG_DIR`, else `/etc/pandora`.
- The user config's dir is `$PANDORA_CONFIG_DIR`, else `$XDG_CONFIG_HOME/pandora` (when
  absolute), else `~/.config/pandora`.
- Pandora reads `.pandora/` from your **main worktree**, whichever worktree you run it in,
  never from the agent's clone. With `-W`, it reads the current worktree's instead
  ([how-to/config.md](../how-to/config.md#try-a-config-change-in-a-worktree)). `-W` is a
  flag, never automatic: config from the worktree you run in would let an agent's branch,
  checked out to test, apply its allowlist and `Dockerfile` unmerged.
- Every command that reads the config checks each file: an unknown key or a malformed
  entry is refused, naming the file. A key works from the Pandora version that added it: a
  team on mixed versions adds a new key once everyone has that version.
- Top-level keys are written in full, as TOML dotted keys: `firewall.allowlist = [...]`.
  Each agent's settings go in its own table, `[claude]`, after them: a key below a header
  belongs to that table, so keep agent tables at the end of a file. One file can't use
  both `[claude]` and `claude.args = ...`.

### Project and local files

Put in the project file what every teammate needs, and in your local file what is yours:
your mounts, host env values, git identity. The project file is reviewed as code: the
agent can change it through commits you merge, and so can a teammate
([security.md](../explanation/security.md)).

The local file sits next to the project, as `settings.local.json` sits next to Claude Code's
`settings.json`. `pandora init` lists it in `.pandora/.gitignore`, so it isn't committed by
accident; whether to commit it is yours.

### The system file

Defaults for every user on the host, such as a shared denylist or an internal registry's
allowlist entry. Any user's files override it: it is not a policy the user can't change.

### Editor support

Pandora's releases include a JSON schema of these files:
`https://github.com/andypondering/pandora/releases/latest/download/config.schema.json`.
Editors that use Taplo (VS Code's Even Better TOML) or Tombi find it through a `#:schema`
line at the top of a file. The files `pandora init` writes and the `pandora config
--format toml` output start with one; add it to a file you wrote yourself:

```toml
#:schema https://github.com/andypondering/pandora/releases/latest/download/config.schema.json
```

The schema checks key names and types; Pandora checks the entries' values when it reads
the file.

## Merging

A later file's setting wins; lists from every file are combined:

- **Allowlists, denylists and `firewall.private_dns`** are each unioned. A denylist entry from any file takes that
  entry out of the result, an agent's own domains included. Nothing allows a denied entry
  again: remove it from the file that denies it.
- **`mounts`, `env`, `env_file`** are passed to Docker in file order (system, user,
  project, local). For `mounts`, if two entries name the same normalized container
  destination (`dst`, `destination`, or `target`), the last entry wins across files,
  `<agent>.mounts`, and `[instances.<name>]` overrides. For `env`, Docker keeps a name's
  last value, so local wins.
- **`symlinks`** are made in file order: for a link path given twice, the last one wins.
- **`repos`** from every file apply, in file order; two entries for one clone are refused.
- **`git.*`, `log.*`, `session.*`, `images.build`, `images.dockerfile`, `instance`, `firewall.check_hostnames`,
  `nested_containers` and `<agent>.skip_permissions`**: the last file that sets one wins.
- **`<agent>.args`, `<agent>.mounts`, `<agent>.symlinks`** from every file apply, in file
  order. Within a file, an installed agent's `mounts` and `symlinks` come after the file's
  top-level ones: a later file's link wins over an earlier file's, table or not.
- **`[instances.<name>]`** overrides for the selected instance merge in file order after all
  base layers (`system`, `user`, `project`, `local`, then each file's `[instances.<name>]`).
  `firewall.denylist` remains final across every layer, base and instance alike.

## Keys

### `firewall.allowlist`

`string[]`, default `[]`; unioned across files.

Domain names, IP addresses and ranges the agent may reach, added to Pandora's (empty) base
list and each installed agent's own. An agent's table takes its own `firewall.allowlist`
([Agent settings](#agent-settings)). See [firewall.md](../explanation/firewall.md).

A range is written as a network: `203.0.113.0/24`, `2001:db8::/32`. One with host bits set
(`203.0.113.7/24`) is an error that names the network it means. `0.0.0.0/0` and `::/0`
allow every address on every port, your host and LAN included, checked by address only:
the allowlist's domains then limit nothing. Private and local addresses (a LAN host,
a model server on your host) are allowed like any other
([firewall.md](../explanation/firewall.md#the-allowlist)); to keep a wide range off your LAN, deny its
private part (`firewall.denylist = ["192.168.0.0/16"]`).

`host-gateway` is your Docker host; the agent reaches it as `host.docker.internal`, a name
the lists refuse: write `host-gateway` ([firewall.md](../explanation/firewall.md#the-host-host-gateway)).
Without a port, it opens every port on your host that listens on Docker's bridge address
or on all addresses; name the server's port to open only that one
([how-to/firewall.md](../how-to/firewall.md#reach-a-server-on-your-host)).

An address, range or `host-gateway` may name a port, so only that port (TCP and UDP) opens:
`192.168.1.50:11434`, `10.0.0.0/8:22`, `host-gateway:11434`. An IPv6 one goes in brackets:
`[fd00::1]:443`, `[2001:db8::/32]:443`. Domains take no port.

```toml
firewall.allowlist = [
    "github.com",
    "api.github.com",
    "codeload.github.com",
    "objects.githubusercontent.com",
    "raw.githubusercontent.com",
    "registry.npmjs.org",
]
```

### `firewall.denylist`

`string[]`, default `[]`; unioned across files, and final.

Entries taken out of the allowlist: from your config files' allowlists, and from installed
agents' own. Use it to drop an entry you don't want, such as one in the project file. Same
form as the allowlist, without ports, and a domain covers its subdomains here too:
`example.com` takes out `example.com`, `api.example.com` and the rest. A denied subdomain
of an allowed domain gets no DNS answer, while the rest of that domain stays allowed:
`github.com` allowed and `docs.github.com` denied still allows `github.com` and
`www.github.com`. A denied address or range is rejected by the firewall on every port, even
inside an allowed range or when an allowed domain resolves to it. A domain entry that
matches nothing is ignored. `pandora config` lists it.

```toml
# .pandora/config.local.toml
firewall.denylist = ["registry.npmjs.org"]
```

Taking out an agent's own domain breaks that agent. `pandora logs firewall` shows its
rejected connections by address and port, not domain
([firewall.md](../how-to/firewall.md#see-what-the-firewall-blocked)). On ports other than 80 and 443, or
with `firewall.check_hostnames = false`, the firewall allows addresses, not names: a denied
domain stays reachable there through any address it shares with an allowed one
([firewall.md](../explanation/firewall.md#limits-of-the-firewall)).

### `firewall.check_hostnames`

`bool`, default `true`; the last file that sets it wins.

Whether the firewall checks the name in the agent's web traffic to allowlisted domains: the
TLS server name on port 443, the HTTP `Host` on port 80 must be an allowlisted domain. With
`false`, an allowlisted domain's addresses are open to every site they serve
([firewall.md](../explanation/firewall.md#hostnames-the-relay)). Turn it off for tools that send TLS
without a server name, or other traffic on those ports.

Off is a loosening: on ports 80 and 443 the firewall then allows addresses, not names, so
an allowlisted domain's addresses, once looked up, open every other site they serve
([security.md](../explanation/security.md#what-pandora-does-not-protect-against)).

```toml
firewall.check_hostnames = false
```

### `firewall.private_dns`

`string[]`, default `[]`; unioned across files.

Domains whose DNS may answer with private addresses: your company's internal names, a
registry on your LAN. The firewall's resolver drops any other answer that holds a private,
loopback, link-local or CG-NAT address (such as `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`,
`100.64.0.0/10`, `169.254.0.0/16`, `127.0.0.0/8`, IPv6 `fe80::/10`, `fd00::/8`), so an
allowlisted domain's DNS can't open your LAN, your Docker host or a cloud VM's metadata
service ([firewall.md](../explanation/firewall.md#domains-the-firewall-is-the-resolver)). An entry covers its subdomains. It allows
nothing by itself: the domain must also be allowlisted.

An entry lets that domain's DNS open any private address it answers with: a LAN host, your
Docker host, a cloud VM's metadata service. A domain anyone can point anywhere
(`nip.io`-style wildcard DNS, dynamic DNS) opens all of them.

```toml
firewall.allowlist = ["git.corp.example.com"]
firewall.private_dns = ["corp.example.com"]
```

### `env`

`string[]`, default `[]`; appended across files, a name's last value wins.

Docker's `-e` forms: `KEY=VAL`, or a bare `KEY` for the value in the environment you run
`pandora` in. `KEY` must be a valid variable name (letters, digits, `_`; not starting with a
digit).

```toml
env = ["NODE_ENV=development", "OPENAI_API_KEY"]
```

When a `KEY=VAL` changes, `up` names its key only (`- KEY=***`, `+ KEY=***`), on the terminal
and in the activity log.

A token in `env` or `env_file` sits in the agent's env: the agent can read it and do what
it allows, through any domain the firewall allows, and once sent out it works from anywhere
until it expires or you revoke it. Pandora doesn't keep credentials out of the agent's
reach ([security.md](../explanation/security.md#what-pandora-does-not-protect-against)).
Hand over dev tokens scoped to the agent's task, such as a fine-grained token for one repo
([how-to/git.md](../how-to/git.md#a-token-for-your-git-host)).

### `env_file`

`path[]`, default `[]`; appended across files.

Files passed to `docker create --env-file`. Pandora never parses them. The format is
Docker's, not dotenv's: `KEY=VAL` lines, values taken literally (no quotes stripped, no
`export`, no multi-line values), `#` comments, a bare `KEY` for the host's value.

```toml
env_file = ["~/.config/pandora/myproject.env"]
```

A token in an env file is handed over as one in `env` is: see [`env`](#env).

### `mounts`

`string[]`, default `[]`; appended across files, a container destination's last entry wins.

Docker `--mount` strings (`type=bind,src=...,dst=...`, not `-v`'s `src:dst`), passed as
written. For a bind mount, Pandora expands `~` and
`$VAR` in the source and resolves a relative source as a [path](#quick-reference); Docker
checks the rest. A missing source is Docker's error (`--mount` never creates it).

- **Deduplication by destination:** If two entries name the same normalized container
  destination (`dst`, `destination`, or `target`), the last entry wins across files,
  `<agent>.mounts`, and `[instances.<name>]` overrides, so `.pandora/config.local.toml` or
  `[instances.<name>]` can override a mount set in user config.
- **Overriding an agent's default volume:** A mount targeting an agent's default config or
  data path (such as `/home/agent/.gemini` or `/home/agent/.claude`) replaces Pandora's
  per-project volume at that path. Write the container destination in full (`/home/agent/...`;
  `~` is not expanded in `dst`). Pandora's own mounts (`/workspaces`,
  `/home/agent/.gitconfig`, `/run/pandora`, `/home/agent/.local/share/containers`, and
  `/home/agent/.pandora-auth/<agent>`) cannot be overridden.
- **Volume lifecycle:** `pandora down -v` and `pandora move` leave user-named Docker
  volumes intact (manage them with plain Docker volume commands). Switching to or from an
  override leaves the old project volume untouched without migrating data.

```toml
mounts = [
    "type=bind,src=~/.config/myproject,dst=/opt/config,readonly",
    "type=volume,src=myproject-cache,dst=/home/agent/.cache",
]
```

Mount outside the clone (`/opt/...`, not `/workspaces/...`): [why](../explanation/dev-env.md#why-mounts-sit-outside-the-clone), [how](../how-to/dev-env.md#give-the-agent-an-ignored-file).

What you mount, even `readonly`, the agent can read and send out through an allowed domain
([security.md](../explanation/security.md#choose-what-you-hand-the-agent)). Some mounts hand
over more:

- **Read-write**, Docker's default: the agent writes that host path, as your user, and a
  script, config or hook there is code you may later run unreviewed. Write `readonly`
  unless the agent must write the host path.
- **A host agent's settings dir** (`~/.claude`, `~/.codex`): the agent reads your sign-ins
  there; read-write, it also changes the settings and hooks your agent runs with on your
  host. Mount a folder of its own instead
  ([how-to/agents.md](../how-to/agents.md#use-your-own-agent-settings)).
- **A shared named volume at an agent's config dir**: keeps your host's agent dir separate,
  but merges participating projects into one trust boundary (hooks, MCP servers, plugins,
  extensions, instructions, sessions, trusted folders, and writable sign-ins). Concurrent
  containers can race on token refresh or config and database writes depending on the agent
  CLI. Two projects with the same directory name — or two named instances of the same repo —
  both clone under `/workspaces/<dest>` and collide on per-path sessions and folder trust
  unless each sets a distinct [`dest`](#dest); conflicting per-project
  [`symlinks`](#symlinks) inside the mounted directory also overwrite or dangle across
  projects.
- **The host's Docker socket**: root on the host; the sandbox is gone
  ([docker-in-docker.md](../explanation/docker-in-docker.md#the-hosts-docker-socket)).
- **A separate daemon's socket**: whatever that daemon can do, and its containers run
  without the firewall
  ([docker-in-docker.md](../explanation/docker-in-docker.md#a-separate-daemons-socket)).
- **A signing key**: the agent signs anything with it, and can copy it out through an
  allowed domain and use it until you revoke it. Register it as a signing-only key
  ([how-to/git.md](../how-to/git.md#a-key-only-for-the-agent)).
- **Your SSH agent's socket**: while it is mounted, the agent signs as you and logs in as
  you to any SSH server the firewall allows; with `github.com` allowed, it pushes to every
  repo your key can push to.
- **Your gpg-agent's extra socket**: while it is mounted, the agent signs and decrypts with
  any key in your gpg-agent.

### `symlinks`

`string[]`, default `[]`; appended across files, a link path's last entry wins.

Symlinks to make in the agent container, `"target:link"`: put a mounted file or dir where
the agent or your project looks for it. Both paths are in the container, absolute or
`~/...` (`~` is `/home/agent`). For an agent's own files, use its table: see
[agents.md](../how-to/agents.md#use-your-own-agent-settings).

```toml
mounts = ["type=bind,src=~/.config/tool,dst=/mnt/tool,readonly"]
symlinks = ["/mnt/tool/config.toml:~/.config/tool/config.toml"]
```

At every `up`, after the containers run, Pandora creates each link as `agent` in file
order:

- a file or existing symlink at the link path is replaced; a real directory is refused,
  never deleted;
- the target can be a file or a directory and need not exist yet (a missing mount leaves a
  dangling link, and whatever reads it fails loudly);
- missing parent directories are created, owned by `agent`;
- a link in a volume (the clone, an agent's config dir) lasts until removed; one elsewhere
  lasts until the container is recreated, and `up` remakes it;
- a link removed from config stays in the container until you remove it
  (`pandora exec rm <link>`).

A `:` inside a path is not supported.

### `ports`

`string[]`, default `[]`; appended across files, a host address and port's last entry wins.

Ports of the agent's container to open on your host while a session (`pandora AGENT`,
`pandora exec`) runs, in Docker's `-p` syntax, TCP only: `PORT`, `HOST:CONTAINER`,
`IP:HOST:CONTAINER` (`[::1]:HOST:CONTAINER` for IPv6). Without an IP, the host side listens
on `127.0.0.1`, not on every address as Docker's `-p` does.

```toml
ports = ["5173", "8080:80"]
```

Off by default, and a loosening: the page you open runs the agent's code in your browser,
outside the firewall. It can send anything anywhere, call servers on your host and LAN, and
read your other `localhost` apps' cookies; a bind wider than loopback lets anyone who
reaches your host connect. Read
[dev-server.md](../explanation/dev-server.md#what-opening-the-agents-server-hands-over)
before listing one, and check a project file's `ports` as you would its code.

### `post_start`

`string[]`, default `[]`; appended across files.

Shell lines to run in the agent container after each start Pandora makes: `up` creating
or starting the agent, `start`, `restart`, and the agent command starting stopped
containers. Not the firewall container's. They run in order, as compose's `post_start`
hooks do: `bash -c` as user `agent`, in the primary clone, with the container's env, after
the clones are seeded and the `symlinks` made. Their output shows as they run.

```toml
post_start = ["[ -d node_modules ] || npm ci", "uv sync"]
```

The first line that exits non-zero ends the rest and fails the command
(`post_start failed (exit N): LINE`); the containers keep running. The agent command then
doesn't start the agent: fix the line, or drop it from the file that sets it
(`pandora config` names it).

They don't run on a plain `docker start`, or when `up` finds the agent already running.
Pandora doesn't track whether a line ran before: a line that is only needed once checks
for itself ([dev-env.md](../how-to/dev-env.md#lifecycle-commands)). A line that needs the network
needs its registry's domains in the allowlist.

### `repos`

`string[]`, default `[]`; appended across files.

Other git repos the agent works on in this project, each cloned beside or inside this one
under `/workspaces` ([multi-repo.md](../how-to/multi-repo.md)). An entry is `"HOST_PATH[:DEST]"`, as
Docker's `-v`:

```toml
repos = [
    "frontend",                         # inside this repo: /workspaces/<this repo>/frontend
    "../backend",                       # elsewhere: /workspaces/backend
    "~/src/shared:libs/shared",         # DEST given: /workspaces/libs/shared
]
```

The agent gets that repo's every branch and tag, with its whole history, as it gets this
one's.

- `HOST_PATH`: a dir in a git repo, a [path](#quick-reference). A linked worktree means
  its repo's main worktree.
- `DEST`, the clone's path under `/workspaces`, defaults to: the repo's path inside this
  repo when it is inside it, else its dir name. An absolute `DEST`, `.`, or one leaving
  `/workspaces` (`..`), is refused: for a fixed path, add a link
  (`symlinks = ["/workspaces/backend:/opt/app"]`).
- Refused before anything is created: a path that isn't in a git repo, this repo itself,
  one repo listed twice, and two repos with the same `DEST`.

A `:` inside a path is not supported.

### `dest`

`string`, default this repo's dir name; the last file that sets it wins.

Where this repo's clone is, under `/workspaces`: `dest = "app"` clones it at
`/workspaces/app`. `repos` entries inside this repo are placed under it. Agents keep
sessions by the path they ran in, so a clone kept at the old path after a rename keeps
them. Refused as a `repos` `DEST` is: absolute, `.`, or leaving `/workspaces`.

### `nested_containers`

`bool`, default `false`; the last file that sets it wins.

Lets the agent run its own containers with rootless Podman inside the agent container. Its
containers share the agent's network, so the firewall's allowlist applies to them. It needs
the podman extension in the project image: uncomment `RUN pandora-install podman` in
`.pandora/Dockerfile` ([images.md](images.md#extensions)); without it, `up` refuses. `up`
also refuses an image with a setuid or setgid program. This
hands the agent more of the host's kernel: user namespaces, mounts, and a wider seccomp
profile: a kernel bug reachable from a user namespace is a way out to the host, so keep
its kernel patched. `mounts` come without `nosuid`: mount no host dir that holds a setuid
program, even `readonly`. Read
[docker-in-docker.md](../explanation/docker-in-docker.md#containers-inside-the-agent-container)
for what it costs before you turn it on.

```toml
nested_containers = true
```

### `images.build`

`bool`, default `false`; the last file that sets it wins.

For working on Pandora's own images. When this release's base or firewall image is missing,
`up` and `build` build it from the Dockerfiles shipped with Pandora instead of pulling it
from the registry, under the same names, and checks no digest
([images.md](../how-to/images.md#build-pandoras-images-yourself)). With `false`, `up` pulls again over a
local build: it lacks the release's digest ([images.md](images.md#pinned-digests)).

```toml
images.build = true
```

### `images.dockerfile`

`path`, default `.pandora/Dockerfile` (in the main worktree, or the current worktree with
`-W`); the last file that sets it wins.

Dockerfile built for the project image (`pandora build` and `pandora up`). Relative paths
resolve from each file's base directory, as for [`env_file`](#env_file), while the Docker
build context stays `.pandora/` when that directory exists. Useful inside
`[instances.<name>]` when each named instance installs its own agent or tools.

```toml
[instances.codex]
images.dockerfile = ".pandora/Dockerfile.codex"
```

### `instance`

`string`, default unset (the default instance); the last file that sets it wins.

Selects a named instance when neither `--instance` nor `PANDORA_INSTANCE` is set, such as in
a linked worktree's `.pandora/config.local.toml` used with `-W`. Names must be 1–32
characters matching `[a-z0-9][a-z0-9_-]*` (no `.`). Not allowed inside `[instances.<name>]`.

```toml
instance = "codex"
```

### `git.name`, `git.email`

`string`, non-empty, default your `user.name` and `user.email` as host git resolves them in
the project (repo config, `includeIf`, global); the last file that sets one wins.

The agent's commit identity. Pandora refuses to start without one. Override it, for example
to mark the agent's commits:

```toml
git.name = "Your Name (agent)"
git.email = "you@example.com"
```

Pandora writes only these two values to a gitconfig in its state dir, mounted read-only at
`/home/agent/.gitconfig`. Nothing else of your git config reaches the container.

For more git config in the container (`merge.conflictstyle`, signing, a credential helper),
keep a file of your own and link it to `~/.config/git/config`, which git reads besides
`~/.gitconfig`:

```toml
mounts = ["type=bind,src=~/.config/pandora/agent-git,dst=/opt/agent-git,readonly"]
symlinks = ["/opt/agent-git/config:~/.config/git/config"]
```

Mount the directory, not the file ([why](../how-to/agents.md#use-your-own-agent-settings)).
Signing and push
recipes: [how-to/git.md](../how-to/git.md#sign-or-push-from-the-container).

### `log.dir`, `log.max_size`, `log.max_file`

`log.dir`: `path`, non-empty, default Pandora's state dir (`$XDG_STATE_HOME/pandora`,
else `~/.local/state/pandora`). `log.max_size`: `size`, default `"20m"`. `log.max_file`:
`int`, at least 1, default `5`. The last file that sets one wins.

The project's activity log, shown by `pandora logs` ([cli.md](cli.md#the-activity-log)), is
`<log.dir>/<project-key>/activity.log`; the firewall's saved log is `firewall.log` beside it.
Both rotate as Docker's `local` log driver, with its defaults, and the firewall's live log is
that driver with the same values:

```toml
log.dir = "~/logs/pandora"
log.max_size = "20m"         # per file; "-1": unlimited, no rotation
log.max_file = 5             # files kept, the current one included
```

- `pandora init` writes `log.dir` to a new user config set to Pandora's state dir as it
  resolves then, so the path is in plain sight and stays put if `$XDG_STATE_HOME` changes
  later. A user config without it uses the state dir of the moment.
- A relative `log.dir` in a project file keeps each clone's logs inside it (gitignore that
  dir).
- Each project gets its own `<project-key>` dir, so projects can share one `log.dir`.
  Pandora keeps that dir `0700` and its files `0600`.
- The firewall gets `max_size`/`max_file` when created (`up --recreate` applies a
  change); `"-1"` keeps the firewall's log unrotated without a size limit.
- The agent can't write the log unless `log.dir` is inside one of your `mounts`: keep it out.

### `session.request_timeout`, `session.max_connections`, `session.git_push_fetch_timeout`, `session.stop_grace_period`

Limits of the socket a `pandora AGENT` session serves the agent's `origin` on
([git.md](../explanation/git.md#the-agents-origin)): all `int`, at least 1; the last file that sets one wins.

```toml
session.request_timeout = 10        # seconds a connection gets to send its request line
session.max_connections = 32        # connections served at once (fetches, push signals)
session.git_push_fetch_timeout = 10 # seconds a running fetch of a push gets at session end
session.stop_grace_period = 2       # seconds from SIGTERM to SIGKILL at session end
```

Each fetch holds a connection while it runs. At the limit, a new connection waits until one
ends, so the agent can't tie up your session with idle connections. Raise it if the agent
fetches many repos at once.

When the session ends, its connections and the agent's running fetches stop at once. A
`git fetch pandora` of the agent's last push gets `git_push_fetch_timeout` to finish, and
Pandora says it is waiting; past it, the activity log says so, and the push waits in the
outbox for your own `git fetch pandora`. Raise it if the agent commits large files. Each stopped git process,
with what it started, gets SIGTERM, then SIGKILL after `stop_grace_period`.

### Agent settings

Keys in the agent's table, `[claude]`, after every top-level key:

| Key | Type, default | |
|---|---|---|
| `skip_permissions` | bool, `true` | run with the agent's skip-permissions flag; the last file that sets it wins |
| `auth` | string, `"project"` | `"project"` (per-project) or `"shared"` (shared across projects, where supported); the last file that sets it wins |
| `args` | string[], `[]` | flags put before each run's own |
| `mounts` | string[], `[]` | as [`mounts`](#mounts) |
| `symlinks` | string[], `[]` | as [`symlinks`](#symlinks) |
| `firewall.allowlist` | string[], `[]` | as [`firewall.allowlist`](#firewallallowlist) |

```toml
[claude]
skip_permissions = false
args = ["--model", "opus"]
mounts = ["type=bind,src=/path/to/claude,dst=/mnt/claude,readonly"]
symlinks = ["/mnt/claude/CLAUDE.md:~/.claude/CLAUDE.md"]
firewall.allowlist = ["example.com"]
```

An agent's `mounts`, `symlinks` and `firewall.allowlist` are merged into the top-level keys
(after the same file's) while the agent is installed in the project's image. So a user
config can hold every agent's files and domains, and a project that installs only codex
gets no claude mount and opens no claude domain. One
firewall serves the agent container, so an agent's allowlist opens its entries to every
agent in it; `firewall.denylist` still takes entries out of it. An agent's table takes no
other `firewall` key. agy uses `args` to pass your own `settings.json`:
[agents/agy.md](agents/agy.md#your-agy-settings). Each agent's page has its own example.

`<agent>.auth = "shared"` is off by default and a loosening: it shares the agent's sign-in
volume (`pandora-auth-<agent>`) across every project that sets it, instead of keeping each
project's sign-in in its own volume. Only agents with a separable sign-in store accept
`"shared"` (others refuse it and point to their reference page).

- **What it hands over**: any project with `"shared"` — and any other agent installed in that
  project's container ([security.md](../explanation/security.md#choose-what-you-hand-the-agent))
  — can replace the shared sign-in with an attacker's account, sending another project's
  prompts and code to that account over its allowed API host, or delete the sign-in for
  every project.
- **Concurrent sessions**: running several containers against one shared store depends on
  the agent CLI's own locking and can race on token refresh.
- **Lifecycle**: `pandora down -v` and `pandora move` leave `pandora-auth-<agent>` intact;
  manage or remove it with plain Docker volume commands. Switching between `"project"` and
  `"shared"` does not migrate credentials: sign in once in the new mode.

### Instance overrides (`[instances.<name>]`)

Overrides applied only when instance `<name>` is selected (`--instance <name>`,
`PANDORA_INSTANCE=<name>`, or `instance = "<name>"`). `<name>` follows the same rule as
[`instance`](#instance).

An `[instances.<name>]` table accepts any top-level key, subtable (`firewall.*`, `images.*`,
`git.*`, `log.*`, `session.*`) or agent table (`[instances.<name>.claude]`) except `instance`
and `instances`. Pandora validates every `[instances.<name>]` table whenever it reads a
config file, even when another instance is active.

```toml
[instances.codex]
images.dockerfile = ".pandora/Dockerfile.codex"
firewall.allowlist = ["api.openai.com"]
env = ["OPENAI_API_KEY"]

[instances.codex.codex]
args = ["--model", "o3"]
```

For an active instance, Pandora merges the four base layers first (`system`, `user`,
`project`, `local`), then each file's `[instances.<name>]` table in the same file order.
Scalar settings win over base layers regardless of which file set the base layer; lists
append (`mounts` deduplicates by normalized container destination, last entry wins) and
allowlists union, while `firewall.denylist` across all layers remains final.

## When a change takes effect

Config is read at `up`. The agent command and `start` use the containers as they are:
`start` reads only `post_start`, and an agent run reads `skip_permissions`, `args`,
`session.*` and `ports`.

| Change | Applied by |
|---|---|
| allowlist (an agent's too), denylist, `firewall.check_hostnames`, `firewall.private_dns` | `fw reload`: the running firewall applies them, the agent keeps running; or `up`: asks to recreate the firewall and agent |
| `mounts` (an agent's too), `<agent>.auth`, `env`, `env_file` (including an env file's contents, or the host value of a bare `KEY`), `nested_containers` | `up`: asks to recreate the agent |
| `symlinks` (an agent's too) | `up` makes them, in the running container; no recreate |
| `post_start` | the next start Pandora makes: `up --recreate` or `restart` to run it now |
| `repos` | `up` clones a new entry; no recreate. A removed entry's clone stays until `down -v` |
| `dest` | `up` refuses until `pandora repair` moves the clone ([how-to/git.md](../how-to/git.md#move-or-rename-the-repo)) |
| `.pandora/Dockerfile` (or `images.dockerfile`) | `up`: rebuilds, then asks to recreate the agent |
| `git.*`, or your host git identity | `up` rewrites the gitconfig; a running agent container sees it at once |
| `skip_permissions`, `args`, `session.*`, `ports` | the next agent run (`pandora AGENT`, `pandora exec`) |
| `images.build` | the next `up` or `build` that finds this release's base or firewall image missing |
| `log.*` | the next line written to the activity log; a new `log.dir` starts a new log, the old one stays where it was; the firewall's live log at its next create |

Recreating is cheap: the clone and the agents' sign-ins live in volumes.
