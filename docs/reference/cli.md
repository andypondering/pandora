# Commands

```
pandora [--instance NAME] [-W] [--force] AGENT [ARGS...]
pandora [--instance NAME] [-W] exec [DOCKER EXEC OPTIONS] COMMAND [ARGS...]
pandora [--instance NAME] [-W] [--force] COMMAND [OPTIONS]
```

Every command works on the project of the current directory: the git repo it is in, from
any of its worktrees.

Global options, before the command:

- `--instance NAME`: target a named instance instead of the default one. Overrides
  `PANDORA_INSTANCE` and the config's [`instance`](config.md#instance) key. Each named
  instance gets its own clone, containers, firewall, volumes, state dir, log dir, and
  host remote (`pandora.<name>`, or `pandora-<primary>.<name>` in secondary `repos`).
  Names must be 1–32 characters matching `[a-z0-9][a-z0-9_-]*` (no `.`).
- `-W`, `--worktree`: read `.pandora/` from the current worktree instead of the main one.
  It applies config not yet merged: review that `.pandora/` first, as before a merge
  ([how-to/config.md](../how-to/config.md#try-a-config-change-in-a-worktree)). Commands
  that read no config ignore it.
- `--force` (or `--yes`, `-y`): answer yes to Pandora's questions (below). For `up`,
  `down`, `move` and `repair` it is the same as their own `--force`.

| Command | Does |
|---|---|
| `pandora AGENT [ARGS...]` | makes sure the containers run, then runs the agent in the clone: `pandora exec AGENT` |
| `init` | writes the project's and your config files when missing |
| `up [--recreate] [--force]` | builds, creates, starts or recreates the firewall and agent; seeds new clones |
| `down [-v] [--force]` | removes both containers; with `-v`, the project's volumes too |
| `move NEW [--force]` (or `mv`) | moves or renames the repo and its Pandora project |
| `repair [OLD] [--force]` | after you moved or renamed the repo: carries its Pandora project to the new path; moves the clone to the config's `dest` |
| `start` | starts the containers as they are |
| `stop` | stops the containers, keeping them |
| `restart` | `stop`, then `start` |
| `build [--no-cache]` | builds the project image |
| `config` | prints the effective config |
| `ls [-a] [-q] [--format F]` | lists the projects on this machine; `-a` adds stopped ones and leftover volumes |
| `firewall reload` (or `fw reload`) | applies the `firewall.*` settings to the running firewall; the agent keeps running |
| `logs [-f] [-n N] [--since T] [--until T] [--blocked] [--summary] [--no-log-prefix] [--format F] [firewall\|pandora]` | the firewall's log (allowed and blocked lookups, packets and connections, reloads) and Pandora's activity log, merged; one of them by name |
| `fw logs [-f] [-n N] [--since T] [--until T] [--blocked] [--summary] [--format F]` | `logs firewall` |
| `exec [OPTIONS] COMMAND` | `docker exec` in the clone, while Pandora serves its `origin`; an agent's command gets the agent's flags |
| `cp`, `top`, `ps` | Docker's own commands, aimed at the project's containers |

## Running an agent

```sh
pandora claude                       # an interactive session
pandora claude --help                # every word after the name goes to the agent
pandora exec -e DEBUG=1 claude       # docker exec's options: env for this run only
pandora exec --env-file ./run.env claude
```

Each installed agent definition is a command. Before running the agent, Pandora makes sure
the containers run, without rebuilding or checking for config changes:

- **missing** containers are created as `up` does (build, create, seed);
- **stopped** ones are started as `start` does;
- **running** ones are left alone.

Then it runs `pandora exec AGENT [ARGS...]` ([below](#exec)): it `docker exec`s the agent as
user `agent` in the clone, with its skip-permissions
flag unless you turned that off ([agents.md](../how-to/agents.md)), then its `args` from your config
([config.md](config.md#agent-settings)), then yours (placement per agent: its page).
Several sessions can run side by side. The agent's exit code is Pandora's; 125 when Pandora
itself fails before or around it ([Output and errors](#output-and-errors)).

While the agent runs, Pandora stays in the foreground as its parent and serves the agent's
`origin`: the agent can `git fetch`, `git pull` and `git push` as in any clone
([git.md](../explanation/git.md)). With [`ports`](config.md#ports) set, it also opens those ports of the
agent's container on your host ([dev-server.md](../explanation/dev-server.md)). Pandora forwards `SIGINT`,
`SIGTERM` and `SIGHUP` to the agent's `docker exec`; on a terminal, ^C goes to the agent as
a keystroke.

Applying a config change is `up`'s job: the agent command never recreates a container. An
agent not installed in the project image is refused.

For env or other `docker exec` options for one run, use `pandora exec OPTIONS AGENT`: the
shortcut passes every word after the agent's name to the agent. A Pandora command always
wins over an agent of the same name; `pandora exec` still runs that agent.

## Lifecycle

`up` and `down` create and remove; `start`, `stop` and `restart` keep the containers.
The clone, agent sign-ins and sessions, and `nested_containers` storage live in volumes,
which `down` keeps unless given `-v`. Config changes apply at `up`: `start` and the agent
command never build or recreate.

`down` (without `-v`) loses what `stop` keeps: tools you installed by hand in the agent
container, its caches, and the addresses the firewall's resolver allowed.

### `up`

1. Pulls the base and firewall images if they are missing (builds them under
   `images.build`), then builds the project image (Docker's cache decides what rebuilds)
   ([images.md](images.md)).
2. Compares each container with what it would create now: image, arguments, mounts, env,
   env files' contents, the allowlist. A changed container is shown with its changes, and
   Pandora asks before recreating it. Say no and the old containers keep running with the
   old config.
3. Creates what is missing, starts what is stopped, recreates what you approved. A new
   firewall means a new agent container too: it joins the firewall's namespace by ID.
4. Adds the `pandora` remote to your repo (and each repo's remote, for `repos`) and seeds
   each new clone, parents before the clones inside them ([git.md](../explanation/git.md)).

On failure, `up` removes the containers it created in that run; volumes always stay.

- `--recreate` (or `--force-recreate`): recreate both containers, changed or not. The new firewall starts with no
  learned addresses.
- `--force` (or `-f`, `--yes`, `-y`): answer yes to the question: recreate changed
  containers.
- `-d` (or `--detach`): no effect, for compose habits: the containers always run detached.

### `down`

Removes the agent and firewall containers. With `-v`, also every volume labelled as this
project's (the clone and the agents' volumes, also those of agents since removed). Pandora
lists them and asks first: they hold the clone's unfetched commits and the agents' sign-ins.
`--force` (or `-f`, `--yes`, `-y`) answers yes.

### `start`, `stop`, `restart`

- `start` starts the firewall (checking its ruleset), then the agent. No build, no change
  check. Missing containers are refused: run `pandora up`. An agent that kept running while
  its firewall was stopped has lost its network; `start` restarts it. After starting the
  agent, it runs `post_start` ([config.md](config.md#post_start)), as `up` and the agent
  command do when they start it.
- `stop` stops the agent, then the firewall. Missing or stopped containers are fine.
- `restart` is `stop`, then `start`. It ignores config changes and keeps the addresses the
  firewall's resolver allowed: use `up` or `up --recreate`.

### Moving or renaming the repo

`pandora move NEW`, or `mv` then `pandora repair`: [how-to/git.md](../how-to/git.md#move-or-rename-the-repo).
`move` relocates every instance of the repository (and refuses `--instance`). `repair`
repairs every instance unless `--instance NAME` selects one.

### `firewall reload`

`pandora firewall reload` (or `fw reload`) applies the allowlist, denylist,
`firewall.check_hostnames` and `firewall.private_dns` to the running firewall, which keeps its network namespace: the
agent container and its sessions keep running. It says what changed, or that nothing did.
A stopped or missing firewall, or one made from an older firewall image, is refused: run
`pandora up`. Details: [firewall.md](../explanation/firewall.md#reloading).

### Questions and `--force`

Pandora asks before it recreates changed containers (`up`) or removes volumes (`down -v`).
`pandora AGENT` and `fw reload` ask before running with config from another worktree than
the containers' (with `-W` while they came from the main worktree, or the reverse); they
name the form that matches, such as `pandora -W claude`. Questions are `[y/N]` on the
terminal. Without a terminal, Pandora refuses and names the fix, `--force`: before the
command for those two (`pandora --force claude`), since words after an agent's name are
the agent's.

Stopping or removing the agent container ends its running agent sessions; agents keep
their session history in their volumes ([agents.md](../how-to/agents.md)).

## Building

```sh
pandora build                        # the project image (and its -uid image)
pandora build --no-cache             # every layer again: how a new agent version arrives
pandora up                           # then apply it: up sees the new image and asks
```

Updating an agent, and GitHub's limit on builds: [agents.md](../how-to/agents.md#update-an-agent).

## Inspecting

```sh
pandora config                       # project, containers, image, agents, allowlist, mounts, env
pandora config --format toml         # the merged keys as TOML
pandora config --format json         # the same as JSON, for scripts
pandora config --defaults            # Pandora's default for every key (--format too)
pandora ps                           # docker ps of the project's containers
pandora ps -a --format '{{.Names}} {{.Status}}'
pandora top                          # processes in the agent container (running sessions)
pandora logs -f                      # follow both logs, each line prefixed with its source
pandora logs --since 30m --blocked   # blocked traffic and failures from the last 30 minutes
pandora logs --summary               # grouped counts of targets, git transfers and sessions
pandora logs --format json           # JSON lines for scripts
pandora logs firewall -n 20          # the firewall's last 20 lines (-n, --tail: as docker's)
pandora logs pandora                 # the activity log: what the agent and Pandora did
pandora ls                           # every project with running containers, from any dir
pandora ls -a                        # also stopped ones, and those down with volumes kept
```

`config` prints the merged config of the four files ([config.md](config.md)) and the
allowlist the firewall gets. Each setting names the file it came from, as `git config
--show-origin` does: `(user)`, `(project)`; `(default)` when no file sets it. A list entry
names every file that lists it; one with no name comes from Pandora or an agent's
definition. Before the first build it can't know the installed agents, so it shows every
agent's settings, mounts, symlinks and allowlist entries, including those of agents the
image won't install. The text is for reading, not a stable format: scripts use
`--format json`.

```
claude: skip_permissions = true (default)
git.name: Me (agent) (local)
git.email: from host git
allowlist (base, agents', config's):
  api.anthropic.com
  github.com (project)
```

`--format json` prints one indented object, without the file names: `project`,
`instance` (`null` for the default instance), `config_root`, `containers` (`agent`,
`firewall`), `image`, `volume`, `clones` (`path`, `host`), `installed_agents` (`null`
before the first build), `allowlist` (the firewall's), `files` (the four files in merge
order, `layer` and `path`; a missing one counts as empty), and `config`: every key as the
files spell it, defaults filled in, values as Pandora read them (paths absolute, `ports`
as `IP:HOST:CONTAINER`). `git.name` and `git.email` are `null` when host git supplies them.

`--format toml` prints that `config` object as a config file spells it: top-level keys
dotted (`firewall.allowlist = []`), then a table per agent. A key that is `null` in JSON
is a comment naming where its value comes from: `# git.name: host git's user.name`. TOML
output, here and with `--defaults`, starts with a `#:schema` line
([config.md](config.md#editor-support)).

`--defaults` prints Pandora's default for every key instead, every agent's table
included, in any directory: it reads no config file, so `-W`, `--instance` and
`PANDORA_INSTANCE` change nothing. `text` is one `key: value` line each, `toml` a file
you can copy keys from, `json` the `config` object's shape. A default that depends on
the project or host (`dest`, `instance`, `images.dockerfile`, `git.*`, `log.dir`) is
`null` in JSON and else names where its value comes from. Text and TOML also list what
each agent adds beside its keys (its domains, volumes, and with `auth = "shared"` its
shared sign-in), and end with what `[instances.<name>]` takes.

```toml
log.max_file = 5
# git.name: host git's user.name

[claude]
skip_permissions = true
# claude adds: domains api.anthropic.com platform.claude.com
```

`ls` lists project instances as `docker compose ls` does, by the labels on their containers:

```
NAME                 INSTANCE             STATUS              DIRECTORY
myproject            -                    running(2)          /home/me/code/myproject
myproject            codex                running(2)          /home/me/code/myproject
old                  -                    volumes(3)          /home/me/code/old
```

- NAME is the main worktree's directory name. DIRECTORY, the main worktree's path, tells
  projects with the same name apart; `-q` prints only it.
- INSTANCE is the instance name, or `-` for the default instance.
- STATUS counts the containers in each state; a running project has two (firewall and
  agent).
- `-a` adds stopped projects, and projects taken `down` without `-v`: their volumes, the
  clone's included, are still there (`volumes(N)`). Remove those from the project's dir
  with `pandora down -v` (passing `--instance NAME` for a named instance).
- A project whose containers were created with `-W` shows `(config from <worktree>)` after
  its DIRECTORY.
- `--format json` prints one JSON array of `Name`, `Instance` (`null` for default),
  `Status`, `Directory`, `Worktree` (the `-W` worktree, or empty).
- A moved repo shows its old path until `pandora repair` ([Moving or renaming the
  repo](../how-to/git.md#move-or-rename-the-repo)). A deleted repo's leftover Docker objects
  carry the label `pandora.project=<path>`.

### The activity log

`pandora logs` shows Pandora's host-persisted review log: the firewall's log (allowed and
blocked network traffic, reloads) and the host activity log merged by UTC time, as `docker
compose logs` shows services: each line starts `firewall | ` or `pandora  | `. Raw
container stdout/stderr (such as `sleep infinity` or custom `ENTRYPOINT` output) and
Docker engine diagnostics belong to `docker logs` and `docker events`, not `pandora logs`.
With the firewall stopped or gone, `pandora logs` still shows the firewall's log so far
(saved to the host when Pandora removed it:
[firewall.md](../explanation/firewall.md#the-firewalls-log)).

Flags on `pandora logs` (and `pandora fw logs`):

- `-f`, `--follow`: wait for and stream new lines as they are written.
- `-n`, `--tail N`: show only the last `N` lines (`all` for every line).
- `--since TIME`, `--until TIME`: filter entries by UTC timestamp. Accepts relative
  durations (`30s`, `42m`, `1h30m`, `2d`), Unix epoch seconds, RFC3339/RFC3339Nano, or ISO
  dates/times (local timezone when offset is omitted).
- `--blocked`: show only blocked or denied network activity, DNS-rebind warnings, and
  command/session failures.
- `--no-log-prefix`: omit the `firewall | ` and `pandora  | ` prefixes when merging both
  sources.
- `--summary`: print grouped counts of blocked/allowed hosts and addresses, git transfers,
  sessions, and errors (cannot combine with `-f` or `--format json`).
- `--format json`: emit one JSON object per line (`text` is the default).

Pandora records what the agent and Pandora did in `activity.log`, by default in the
project's state dir (`~/.local/state/pandora/<project-key>/`), one line each, times in UTC:

```
2026-12-12 14:02:11 up: create firewall
2026-12-12 14:02:15 claude: session_started
2026-12-12 14:10:40 agent_fetch: served repo=proj
2026-12-12 14:31:02 agent_push: fetched repo=proj remote=pandora ref=refs/remotes/pandora/fix old=0000 new=3f2a
2026-12-12 14:31:02 git_fetch: started repo=proj remote=pandora
2026-12-12 14:31:02 git_fetch: ended repo=proj remote=pandora exit=0
2026-12-12 15:20:09 claude: session_ended exit=0
```

- `repo=proj`: the clone, by its path under `/workspaces`: one per repo
  ([config.md](config.md#repos)).
- `agent_fetch`: the agent fetched from your repo; `agent_push`: it pushed, and Pandora's
  `git fetch pandora` (`pandora-<dir>` in another repo) updated those refs or logged the
  failure.
- `git_fetch`, `git_push`: any fetch or push through a Pandora remote, yours or Pandora's,
  recording both start and exit code or failure.
- `up`, `down`, `start`, `stop`, `fw reload`, `move`, `repair`, and `<agent>` for the
  containers it starts: progress lines, `post_start_failed`, and command errors.
  `<agent>: session_started` / `session_ended` / `session_failed`: a `pandora AGENT` run
  (agent CLI arguments are omitted).
- `build`: start, built image tag, or error.
- `exec`: a `pandora exec` run (`cmd=...` for non-agent commands; an installed agent's
  command logs under `<agent>` without arguments).
- `cp`: arguments, start, and exit code or error.
- `forward`: port-forwarding bind, error, and connection failures.
- Control characters, line separators, and invisible/bidi characters are escaped as `\n`,
  `\x1b`, `\u202e`, ...; the firewall's lines too (its relay logs the server name the
  agent sent).
- No container mounts the log: the agent can't write it. It rotates according to
  `log.max_size` and `log.max_file` ([config.md](config.md#logdir-logmax_size-logmax_file)).

## Docker's commands

`exec`, `cp`, `top` and `ps` target the project's agent container. Every other option passes
through to Docker as-is, and Docker's exit code is Pandora's (125 when Pandora itself fails
first). For any other Docker command (`docker logs`, `inspect`, `stats`), use `docker`
with the container name shown by `pandora ps`.

```sh
pandora exec bash                    # a shell in the clone, as agent
pandora exec -w /tmp bash            # your options override Pandora's defaults
pandora exec git log --oneline
pandora exec -e DEBUG=1 claude       # an agent's command: its flags and config args too
pandora cp ./notes.md :notes.md     # copy in, to /workspaces/myproject/notes.md
pandora cp :out.csv .                # copy out
pandora cp :/tmp/out.log .           # an absolute path, anywhere in the container
```

### `exec`

Runs a command inside the running agent container with `docker exec`:

- defaults to `-i`, `-t` (when stdin is a terminal), `-u agent` and the primary clone as
  working directory; your own `docker exec` options override them. `--privileged -u root`
  gives a root shell with every capability, which can change the firewall's rules since
  the agent shares the firewall's network namespace
  ([dev-env.md](../how-to/dev-env.md#one-off-a-privileged-root-shell));
- Pandora stays in the foreground and serves the clone's `origin` while the command runs,
  so `git pull` in `pandora exec bash` works ([git.md](../explanation/git.md)) and
  [`ports`](config.md#ports) open ([dev-server.md](../explanation/dev-server.md)).
  `SIGINT`, `SIGTERM` and `SIGHUP` forward to `docker exec`;
- when COMMAND is an installed agent's command, the agent's skip-permissions flag and
  `args` from your config go before your ARGS, as with `pandora AGENT`. An agent not
  installed in the image runs as any command would.

`pandora AGENT` adds what `exec` leaves out: the worktree question, starting what's
missing, and refusing an agent the project image lacks.

### `cp`, `top`, `ps`

- `cp`: `:PATH` names a path in the selected instance's agent container; a relative one is
  in the clone, where `exec` starts (Docker's own starts from `/`). Files copied in keep
  ownership as `agent` so the agent can edit them ([images.md](images.md#the--uid-image)).
- `ps` filters by the project's label; Docker's flags (`-a`, `--format`) work as usual.
- For anything else (`docker logs`, `inspect`, `stats`, ...), use `docker` with the container name
  `pandora ps` shows.

`exec`, `cp` and `top` need the agent container running: Docker's own error says so.

## Output and errors

- Errors print as `pandora: <message>` on stderr, exit code 1; 125 for the agent and
  Docker's commands (`exec`, `cp`, `top`, `ps`), as Docker's own failures, so a script
  tells them from the command's exit 1.
- Progress goes to stderr, so `config`, `ls` and `ps` output stays clean on stdout.
- Each image build prints `build <image>`, then streams `docker build`'s output to stderr:
  BuildKit's live view on a terminal, plain lines when piped. A failed build's error names
  the image; the failing step's output is above it.
- An agent's or a Docker command's exit code passes through.
