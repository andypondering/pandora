# Configuration

Four TOML files, read in this order. Each takes every key; a setting in a later file wins,
and lists from every file are combined ([Merging](#merging)):

| File | Who writes it |
|---|---|
| system: `/etc/pandora/config.toml` | the host's admin; optional, never written by Pandora |
| user: `~/.config/pandora/config.toml` | you, for every project |
| project: `.pandora/config.toml`, committed | your team (and, through commits you merge, the agent) |
| local: `.pandora/config.local.toml`, gitignored | you, for this project |

`pandora config` prints the merged result, each setting with the file it came from
([cli.md](cli.md#inspecting)).

## Quick reference

| Key | Type | Default | Merge |
|---|---|---|---|
| `firewall.allowlist` | string[] | `[]` | unioned |
| `firewall.denylist` | string[] | `[]` | unioned; final |
| `firewall.check_hostnames` | bool | `true` | last file wins |
| `firewall.private_dns` | string[] | `[]` | unioned |
| `mounts` | string[] | `[]` | appended |
| `symlinks` | string[] | `[]` | appended; a link path's last entry wins |
| `repos` | string[] | `[]` | appended |
| `dest` | string | the repo's dir name | last file wins |
| `env` | string[] | `[]` | appended; a name's last value wins |
| `env_file` | path[] | `[]` | appended |
| `nested_containers` | bool | `false` | last file wins |
| `ports` | string[] | `[]` | appended; a host address and port's last entry wins |
| `post_start` | string[] | `[]` | appended |
| `images.build` | bool | `false` | last file wins |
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
| `<agent>.args` | string[] | `[]` | appended |
| `<agent>.mounts` | string[] | `[]` | appended, after the same file's `mounts` |
| `<agent>.symlinks` | string[] | `[]` | appended, after the same file's `symlinks` |
| `<agent>.firewall.allowlist` | string[] | `[]` | unioned with `firewall.allowlist` |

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
  ([below](#try-a-config-change-in-a-worktree)).
- Unknown keys are refused, naming the file. A key works from the Pandora version that
  added it: a team on mixed versions adds a new key once everyone has that version.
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

## Merging

- **Allowlists, denylists and `firewall.private_dns`** are each unioned. A denylist entry from any file takes that
  entry out of the result, an agent's own domains included. Nothing allows a denied entry
  again: remove it from the file that denies it.
- **`mounts`, `env`, `env_file`** are passed to Docker in file order (system, user,
  project, local). For env, Docker keeps a name's last value, so local wins. A mount target
  given twice is Docker's error.
- **`symlinks`** are made in file order: for a link path given twice, the last one wins.
- **`repos`** from every file apply, in file order; two entries for one clone are refused.
- **`git.*`, `log.*`, `session.*`, `images.build`, `firewall.check_hostnames`,
  `nested_containers` and `<agent>.skip_permissions`**: the last file that sets one wins.
- **`<agent>.args`, `<agent>.mounts`, `<agent>.symlinks`** from every file apply, in file
  order. Within a file, an installed agent's `mounts` and `symlinks` come after the file's
  top-level ones: a later file's link wins over an earlier file's, table or not.

## Keys

### `firewall.allowlist`

`string[]`, default `[]`; unioned across files.

Domain names, IP addresses and ranges the agent may reach, added to Pandora's (empty) base
list and each installed agent's own. An agent's table takes its own `firewall.allowlist`
([Agent settings](#agent-settings)). See [firewall.md](../explanation/firewall.md).

A range is written as a network: `203.0.113.0/24`, `2001:db8::/32`. One with host bits set
(`203.0.113.7/24`) is an error that names the network it means. `0.0.0.0/0` and `::/0`
allow every address, your host and LAN included. Private and local addresses (a LAN host,
a model server on your host) are allowed like any other
([firewall.md](../explanation/firewall.md#the-allowlist)); to keep a wide range off your LAN, deny its
private part (`firewall.denylist = ["192.168.0.0/16"]`).

`host-gateway` is your Docker host; the agent reaches it as `host.docker.internal`, a name
the lists refuse: write `host-gateway` ([firewall.md](../explanation/firewall.md#the-host-host-gateway)).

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
([firewall.md](../explanation/firewall.md#quick-ref-common-tasks)). On ports other than 80 and 443, or
with `firewall.check_hostnames = false`, the firewall allows addresses, not names: a denied
domain stays reachable there through any address it shares with an allowed one
([firewall.md](../explanation/firewall.md#limits)).

### `firewall.check_hostnames`

`bool`, default `true`; the last file that sets it wins.

Whether the firewall checks the name in the agent's web traffic to allowlisted domains: the
TLS server name on port 443, the HTTP `Host` on port 80 must be an allowlisted domain. With
`false`, an allowlisted domain's addresses are open to every site they serve
([firewall.md](../explanation/firewall.md#hostnames-the-relay)). Turn it off for tools that send TLS
without a server name, or other traffic on those ports.

```toml
firewall.check_hostnames = false
```

### `firewall.private_dns`

`string[]`, default `[]`; unioned across files.

Domains whose DNS may answer with private addresses: your company's internal names, a
registry on your LAN. The firewall's resolver drops any other answer that holds a private,
loopback, link-local or CG-NAT address (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`,
`100.64.0.0/10`, `169.254.0.0/16`, `127.0.0.0/8`, IPv6 `fe80::/10`, `fd00::/8`), so an
allowlisted domain's DNS can't open your LAN, your Docker host or a cloud VM's metadata
service ([firewall.md](../explanation/firewall.md#limits)). An entry covers its subdomains. It allows
nothing by itself: the domain must also be allowlisted.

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

### `env_file`

`path[]`, default `[]`; appended across files.

Files passed to `docker create --env-file`. Pandora never parses them. The format is
Docker's, not dotenv's: `KEY=VAL` lines, values taken literally (no quotes stripped, no
`export`, no multi-line values), `#` comments, a bare `KEY` for the host's value.

```toml
env_file = ["~/.config/pandora/myproject.env"]
```

### `mounts`

`string[]`, default `[]`; appended across files.

Docker `--mount` strings (`type=bind,src=...,dst=...`, not `-v`'s `src:dst`), passed as
written. For a bind mount, Pandora expands `~` and
`$VAR` in the source and resolves a relative source as a [path](#quick-reference); Docker
checks the rest. A missing source is Docker's error (`--mount` never creates it).

```toml
mounts = [
    "type=bind,src=~/.config/myproject,dst=/opt/config,readonly",
    "type=volume,src=myproject-cache,dst=/home/agent/.cache",
]
```

Docker's default is read-write: write `readonly` unless the agent must write the host path.
Mount outside the clone (`/opt/...`, not `/workspaces/...`): see [dev-env.md](../how-to/dev-env.md).

### `symlinks`

`string[]`, default `[]`; appended across files, a link path's last entry wins.

Symlinks to make in the agent container, `"target:link"`: put a mounted file or dir where
the agent or your project looks for it. Both paths are in the container, absolute or
`~/...` (`~` is `/home/agent`). For an agent's own files, use its table: see
[agents.md](../how-to/agents.md#your-agent-settings).

```toml
mounts = ["type=bind,src=~/.config/tool,dst=/mnt/tool,readonly"]
symlinks = ["/mnt/tool/config.toml:~/.config/tool/config.toml"]
```

`symlinks` is syntactic sugar. At every `up`, after the containers run, Pandora runs this as
`agent` in the agent container, with each entry's target and link as arguments, in file
order:

```bash
set -e
while [ $# -gt 0 ]; do
    if [ -d "$2" ] && [ ! -L "$2" ]; then
        echo "$2 is a directory: remove it, or link elsewhere" >&2
        exit 1
    fi
    mkdir -p "$(dirname "$2")"
    ln -sfn "$1" "$2"
    shift 2
done
```

- A file or link at the link path is replaced; a real directory is refused, never deleted.
- The target can be a file or a dir, and need not exist: a missing mount leaves a dangling
  link, and whatever reads it fails loudly.
- Missing parent dirs are made, owned by `agent`.
- A link in a volume (the clone, an agent's config dir) lasts until removed; one elsewhere
  lasts until the container is recreated, and the same `up` remakes it.
- A link removed from the config stays in the container: `pandora exec rm <link>`.

A `:` inside a path is not supported. You may skip `symlinks` for custom behaviour.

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
outside the firewall. Read [dev-server.md](../explanation/dev-server.md) before listing one, and check a
project file's `ports` as you would its code.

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
profile. Read [docker-in-docker.md](../explanation/docker-in-docker.md#containers-inside-the-agent-container)
for what it costs before you turn it on.

```toml
nested_containers = true
```

### `images.build`

`bool`, default `false`; the last file that sets it wins.

For working on Pandora's own images. When this release's base or firewall image is missing,
`up` and `build` build it from the Dockerfiles shipped with Pandora instead of pulling it
from the registry, under the same names, and checks no digest
([images.md](images.md#building-the-images-yourself)). With `false`, `up` pulls again over a
local build: it lacks the release's digest ([images.md](images.md#pinned-digests)).

```toml
images.build = true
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

Mount the directory, not the file: a single-file mount keeps the file it saw at create, and
editors that save by replacing the file never reach the running container. Signing and push
recipes: [git.md](../explanation/git.md#signing-and-pushing).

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
- The firewall gets `max_size`/`max_file` when it is created; a change waits for the next
  create (`up --recreate`, or another change that recreates it). `"-1"` gives it Docker's
  `json-file` driver without a size limit: the `local` driver can't be unlimited.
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
(after the same file's) while the agent is installed in the project's image: a user config can hold
every agent's files and domains without applying them where the agent isn't installed. One
firewall serves the agent container, so an agent's allowlist opens its entries to every
agent in it; `firewall.denylist` still takes entries out of it. An agent's table takes no
other `firewall` key. agy uses `args` to pass your own `settings.json`:
[agents/agy.md](agents/agy.md#your-agy-settings). Each agent's page has its own example.

## When a change takes effect

Config is read at `up`. The agent command and `start` use the containers as they are,
reading only `post_start`.

| Change | Applied by |
|---|---|
| allowlist (an agent's too), denylist, `firewall.check_hostnames`, `firewall.private_dns` | `fw reload`: the running firewall applies them, the agent keeps running; or `up`: asks to recreate the firewall and agent |
| `mounts` (an agent's too), `env`, `env_file` (including an env file's contents, or the host value of a bare `KEY`), `nested_containers` | `up`: asks to recreate the agent |
| `symlinks` (an agent's too) | `up` makes them, in the running container; no recreate |
| `post_start` | the next start Pandora makes: `up --recreate` or `restart` to run it now |
| `repos` | `up` clones a new entry; no recreate. A removed entry's clone stays until `down -v` |
| `dest` | `up` refuses until `pandora repair` moves the clone ([cli.md](cli.md#moving-or-renaming-the-repo)) |
| `.pandora/Dockerfile` | `up`: rebuilds, then asks to recreate the agent |
| `git.*`, or your host git identity | `up` rewrites the gitconfig; a running agent container sees it at once |
| `skip_permissions`, `args`, `session.*`, `ports` | the next agent run (`pandora AGENT`, `pandora exec`) |
| `images.build` | the next `up` or `build` that finds this release's base or firewall image missing |
| `log.*` | the next line written to the activity log; a new `log.dir` starts a new log, the old one stays where it was; the firewall's live log at its next create |

Recreating is cheap: the clone and the agents' sign-ins live in volumes. To see what `up`
would compare against, Pandora keeps each container's create arguments in its state dir
(`~/.local/state/pandora/<key>/agent.json`, `firewall.json`); `fw reload` updates
`firewall.json`. Env file contents and host env values are never written there; only their
hash is kept, in a container label.

## Try a config change in a worktree

```sh
cd ../myproject-fw-test              # a linked worktree, on the branch with the change
pandora -W up                        # containers from this worktree's .pandora/
pandora -W claude                    # -W on each command that reads config
cd ../myproject && pandora up        # back: the main worktree's config
```

`-W` (`--worktree`) reads every `.pandora/` file from the worktree you run Pandora in, and
resolves relative paths in them from it, `log.dir` included. The project stays the same:
one set of containers, one clone, the same sign-ins. Its local file is that worktree's:
copy yours there if you need it. `init -W` writes missing files into its `.pandora/`; a
missing clone is seeded from its checked-out branch. On the main worktree `-W` changes
nothing.

Containers created with `-W` carry the label `pandora.worktree=<path>`, shown by `up`,
`ls` and `config`. A command whose config differs from the containers' says so and
suggests the other form:

- `pandora AGENT` and `fw reload` ask whether to go on (`--force` before the command
  answers yes: `pandora -W --force claude`);
- `up` adds the hint to its change question: the label is part of the change;
- `build` and `config` say it in a line.

Use it to test a change to the allowlist or the `Dockerfile` on a branch, yours or the
agent's, before merging it: [security.md](../explanation/security.md#review-pandora-changes).
