# Commands

```
pandora [-W] [--force] AGENT [ARGS...]
pandora [-W] exec [DOCKER EXEC OPTIONS] COMMAND [ARGS...]
pandora [-W] [--force] COMMAND [OPTIONS]
```

Every command works on the project of the current directory: the git repo it is in, from
any of its worktrees.

Global options, before the command:

- `-W`, `--worktree`: read `.pandora/` from the current worktree instead of the main one
  ([config.md](config.md#try-a-config-change-in-a-worktree)). Commands that read no
  config ignore it.
- `--force` (or `--yes`, `-y`): answer yes to Pandora's questions (below). For `up` and
  `down` it is the same as their own `--force`, which also takes `-f`.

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
| `logs [-f] [-n N] [firewall\|pandora]` | the firewall's log (blocked lookups, packets and connections, reloads) and Pandora's activity log, merged; one of them by name |
| `fw logs [-f] [-n N]` | `logs firewall` |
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
([config.md](config.md#agent-settings)), then yours. Several sessions can run side by
side. The agent's exit code is Pandora's; 125 when Pandora itself fails before or around
it ([Output and errors](#output-and-errors)).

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
Everything worth keeping lives in volumes, which `down` keeps unless given `-v`.
Pandora's Docker objects and its state dir are named by the project's key,
`<dir>-<12 hex>`: your repo's dir name, plus a hash of its path. If two repos' keys ever
collide, Pandora refuses the second, naming the first; moving either repo changes its key.


| Volume | Holds |
|---|---|
| `pandora-<key>-repo` | the clone, at `/workspaces/<name>` |
| `pandora-<key>-<agent>-<what>` | an agent's sign-in, settings and sessions |
| `pandora-<key>-containers` | with `nested_containers`: the agent's own images and containers |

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
4. Adds the `pandora` remote to your repo (and each repo's remote, for `repos`), makes the
   agent's outboxes if missing, and seeds each new clone, parents before the clones inside
   them ([git.md](../explanation/git.md)).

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
- `restart` is `stop`, then `start`. Like compose's `restart`, it ignores config changes and
  keeps the addresses the firewall's resolver allowed: use `up` or `up --recreate`.

### Moving or renaming the repo

Pandora names a project's containers, volumes, images and state after its repo's path.
As git has `git worktree move` and `git worktree repair`, Pandora has two ways:

```sh
pandora move ~/src/store              # moves the repo and its Pandora project
mv ~/code/shop ~/src/store            # or move it yourself,
cd ~/src/store && pandora repair      # then carry the project over
```

Until `repair`, `up` in the moved repo refuses, naming it.

`move NEW` moves the repo's main worktree to `NEW`, then runs `git worktree repair` for its
linked worktrees. It refuses an existing `NEW`, a parent dir that doesn't exist, and a move
to another filesystem (a rename, as git's). If carrying the project fails after the repo
moved, run `pandora repair` in the new place.

`repair` copies the volumes to the new path's names, then removes the old ones. It also
re-tags the images (or builds them, as `up` does, when the old ones are gone), moves the state and log dirs, and points the `pandora` remotes of this
repo and of its `repos` at the new path. It finds the old path from this repo's `pandora`
remote; give it as `pandora repair OLD` if that remote is gone. After your own `mv`, linked
worktrees are git's: `git worktree repair`.

Both need the containers gone first: `pandora down` before the move, or `--force` removes
them (the volumes stay). A failure before the old volumes are removed leaves the old project as it was.

A renamed repo's clone moves to `/workspaces/<new name>`. Agents keep their sessions by the
path they ran in, so they don't find the ones they kept at the old path. Move those files
your own way, or keep the old path: set [`dest`](config.md#dest) to the old name and run
`pandora repair` again. `repair` also moves the clone after any change to `dest`; both print where the clone moved.

Another project that lists this repo in its `repos` still names the old path: fix its
config. Linked worktrees the agent made inside a moved clone still point at the old path:
`pandora exec git worktree repair <their paths>`.

### `firewall reload`

`pandora firewall reload` (or `fw reload`) applies the allowlist, denylist,
`firewall.check_hostnames` and `firewall.private_dns` to the running firewall, which keeps its network namespace: the
agent container and its sessions keep running. It says what changed, or that nothing did.
A stopped or missing firewall, or one made from an older firewall image, is refused: run
`pandora up`. Details: [firewall.md](../explanation/firewall.md#reloading).

After a reboot the containers are stopped (no restart policy): `start`, `up` or the agent
command brings them back.

### Questions and `--force`

Pandora asks before it recreates changed containers (`up`) or removes volumes (`down -v`).
`pandora AGENT` and `fw reload` ask before running with config from another worktree than
the containers' (with `-W` while they came from the main worktree, or the reverse); they
name the form that matches, such as `pandora -W claude`. Questions are `[y/N]` on the
terminal. Without a terminal, Pandora refuses and names the fix, `--force`: before the
command for those two (`pandora --force claude`), since words after an agent's name are
the agent's.

Like `docker stop` and `compose down`, Pandora doesn't ask before it stops the agent
container: running agent sessions end with it. Agents keep their session history in their
volumes ([agents.md](../how-to/agents.md)).

## Building

```sh
pandora build                        # the project image (and its -uid image)
pandora build --no-cache             # every layer again: how a new agent version arrives
pandora up                           # then apply it: up sees the new image and asks
```

## Inspecting

```sh
pandora config                       # project, containers, image, agents, allowlist, mounts, env
pandora ps                           # docker ps of the project's containers
pandora ps -a --format '{{.Names}} {{.Status}}'
pandora top                          # processes in the agent container (running sessions)
pandora logs -f                      # follow both logs, each line prefixed with its source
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
image won't install. The output is for reading, not a stable format: scripts should not
parse it.

```
claude: skip_permissions = true (default)
git.name: Me (agent) (local)
git.email: from host git
allowlist (base, agents', config's):
  api.anthropic.com
  github.com (project)
```

`ls` lists projects as `docker compose ls` does, by the labels on their containers:

```
NAME                 STATUS              DIRECTORY
myproject            running(2)          /home/me/code/myproject
old                  volumes(3)          /home/me/code/old
```

- NAME is the main worktree's directory name. DIRECTORY, the main worktree's path, tells
  projects with the same name apart; `-q` prints only it.
- STATUS counts the containers in each state; a running project has two (firewall and
  agent).
- `-a` adds stopped projects, and projects taken `down` without `-v`: their volumes, the
  clone's included, are still there (`volumes(N)`). Remove those from the project's dir
  with `pandora down -v`.
- A project whose containers were created with `-W` shows `(config from <worktree>)` after
  its DIRECTORY.
- `--format json` prints one JSON array of `Name`, `Status`, `Directory`, `Worktree` (the
  `-W` worktree, or empty).
- A moved repo shows its old path until `pandora repair` ([Moving or renaming the
  repo](#moving-or-renaming-the-repo)). A deleted one's objects carry the label
  `pandora.project=<path>` for `docker ... --filter label=...`.

### The activity log

`pandora logs` shows the firewall's log and the activity log merged by time, as `docker
compose logs` shows services: each line starts `firewall |` or `pandora  |`. With `-f`, lines
come as they are written. With the firewall stopped or gone, it shows the firewall's log so
far (saved to the host when Pandora removed it: [firewall.md](../explanation/firewall.md)).

Pandora records what the agent and Pandora did in `activity.log`, by default in the
project's state dir (`~/.local/state/pandora/<project-key>/`), one line each, times in UTC:

```
2026-12-12 14:02:11 up: create firewall
2026-12-12 14:02:15 claude: session started
2026-12-12 14:10:40 agent fetch [proj]: served
2026-12-12 14:31:02 agent push [proj]: fetched pandora: refs/remotes/pandora/fix 0000…..3f2a…
2026-12-12 14:31:02 git fetch pandora [proj]: started
2026-12-12 15:20:09 claude: session ended (exit 0)
```

- `[proj]`: the clone, by its path under `/workspaces`: one per repo
  ([config.md](config.md#repos)).
- `agent fetch`: the agent fetched from your repo; `agent push`: it pushed, and Pandora's
  `git fetch pandora` (`pandora-<dir>` in another repo) updated these refs (or failed, with
  git's error).
- `git fetch pandora`, `git push pandora`: any fetch or push through a Pandora remote,
  yours or Pandora's; git prints the outcome, the log only its start.
- `up`, `down`, `start`, `stop`, `fw reload`, and `<agent>` for the containers it starts:
  each line the command printed. `<agent>: session ...`: a `pandora AGENT` run.
- `build`: its start and its outcome (the image built, or the error).
- `exec: session ...`: a `pandora exec` run, its command line as given; a run of an agent's
  command is logged as the agent's (`<agent>: session ...`).
- `cp`: the command line as given, at its start; docker prints the outcome.
- Control characters (in ref names, git's errors) are escaped as `\n`, `\x1b`, ...; the
  firewall's lines too (its relay logs the server name the agent sent).
- No container mounts the state dir: the agent can't write the log. It rotates as
  Docker's `local` log driver; [config.md](config.md#logdir-logmax_size-logmax_file) moves
  and sizes it.

## Docker's commands

`exec`, `cp`, `top` and `ps` are Docker's commands with the project's container filled in.
Every other word goes to Docker as-is, and Docker's exit code is Pandora's; 125 when
Pandora itself fails first. `exec` does more than pass through, on purpose: see below.

```sh
pandora exec bash                    # a shell in the clone, as agent
pandora exec -w /tmp bash            # your options come after Pandora's: docker keeps yours
pandora exec git log --oneline
pandora exec -e DEBUG=1 claude       # an agent's command: its flags and config args too
pandora cp ./notes.md :notes.md     # copy in, to /workspaces/myproject/notes.md
pandora cp :out.csv .                # copy out
pandora cp :/tmp/out.log .           # an absolute path, anywhere in the container
```

### `exec`

`pandora exec` is `docker exec`, with Docker's options and meaning (the container must be
running), and three additions, so that `pandora AGENT` is only a shortcut for it:

- it adds `-i`, `-t` (when stdin is a terminal), `-u agent` and `-w <clone>`, before your
  options, so Docker keeps yours. For a root shell, see
  [dev-env.md](../how-to/dev-env.md#system-packages-and-root);
- Pandora stays in the foreground and serves the clone's `origin` while the command runs,
  as for an agent: `git pull` in a `pandora exec bash` shell works ([git.md](../explanation/git.md)), and
  opens `ports` ([dev-server.md](../explanation/dev-server.md)).
  It forwards `SIGINT`, `SIGTERM` and `SIGHUP` to the `docker exec`;
- when COMMAND is an installed agent's command, the agent's skip-permissions flag and
  `args` from your config go before your ARGS, as with `pandora AGENT`. An agent not
  installed in the image runs as any command would.

`pandora AGENT` adds what `exec` leaves out: the worktree question, starting what's
missing, and refusing an agent the project image lacks.

### `cp`, `top`, `ps`

- `cp`: `:PATH` names a path in the agent container; a relative one is in the clone, where
  `exec` starts (Docker's own would be from `/`). A copy in adds `-a`, so the files keep your
  ownership, which is `agent`'s ([images.md](images.md#the--uid-image)); without it they would
  be root's and the agent could not edit them.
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
