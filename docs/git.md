# Git: clone mode

The agent works in its own git clone, in a Docker volume. Your repo is never mounted into
the container. You send work in with `git push pandora` and take the agent's work back with
`git fetch pandora`, as with any remote.

## Quick ref: Common tasks

**Take the agent's work.**

```sh
git fetch pandora                    # the agent's branches, as pandora/*
git log -p main..pandora/main        # review
git merge pandora/main               # or cherry-pick, rebase, ...
git pull pandora feature-x           # fetch and merge one branch
```

**Send updates.**

```sh
git push pandora                     # all branches and tags, into the agent's origin/*
git push pandora main                # one branch: origin/main in the clone
```

A push acts like the agent running `git fetch origin`: its `git status` shows it is behind,
and it merges or rebases when it chooses. A push never touches the agent's own branches or
working tree.

**Untracked files.** Only commits travel. Commit in the clone and fetch, or copy files with
`pandora cp` ([dev-env.md](dev-env.md)). A file copied out is agent-written: review it.

**Worktrees.** Your worktrees can live anywhere: Pandora finds the main worktree from any of
them, and all share one clone and one `pandora` remote.

## Why the agent gets its own clone

Git on your host runs whatever a repo's config and hooks tell it to: `core.fsmonitor` (on
every `git status`), `core.hooksPath` and hooks, filter and diff drivers,
`core.sshCommand`, includes. If the agent can write anything host git reads, the next git
command you run on the host runs the agent's code, outside every sandbox.

Mounting your checkout and making `.git/config` and `.git/hooks` read-only does not close
this: git also follows `commondir` files, gitlink `.git` files, worktree and submodule git
dirs, renamed directories, symlinks and config-named paths. That design has 16 known
holes, three of which can only be detected after the fact:
[shared-tree.md](shared-tree.md).

## Pandora's design

### The clone

- A Docker volume per project, `pandora-<key>-repo`, mounted at `/workspaces`; the clone is
  at `/workspaces/<your repo's dir name>`. The agent may add its own worktrees beside it
  under `/workspaces/`; they persist with the volume.
- Your repo is not mounted, not even read-only: untracked files such as `.env` stay out of
  the agent's reach, and so do your uncommitted edits.
- The clone survives `pandora down`, rebuilds and recreates. Only `pandora down -v` (or
  `docker volume rm`) removes it.

### The `pandora` remote

On the first `pandora up`, Pandora adds a remote to your repo:

```ini
[remote "pandora"]
	url = pandora::<key>
	fetch = +refs/heads/*:refs/remotes/pandora/*
	push = +refs/heads/*:refs/remotes/origin/*
	push = +refs/tags/*:refs/tags/*
```

For a `pandora::` URL, git runs `git-remote-pandora` from your `PATH` (git's remote-helper
protocol). The helper runs `git-upload-pack` (fetch) or `git-receive-pack` (push) **inside
a container**, on the clone, and connects it to your git over stdin and stdout:

- with `docker exec` in the agent container while it runs;
- otherwise in a throwaway container from the project image, on the clone's volume, with
  `--network none` and no capabilities. Fetching works with the agent stopped.

Host git only speaks the pack protocol: it never opens the clone, reads its config or runs
its hooks. A push's hooks run in the container.

The helper checks the URL: its key must be the key of the repo git runs it in, and the
container or volume it finds must carry that project's label. A `.gitmodules` file can name
any URL, so the helper never acts on another project's clone.

### Transports rejected

| Transport | Why not |
|---|---|
| A path or `file://` URL to the clone | The clone would be a host dir. A push runs `git-receive-pack` on the host, in the agent's repo, with its hooks: code execution on the host. A fetch has host git parse agent-written config and objects. |
| A git server in the container (`git daemon`, ssh, http) | An unauthenticated port other local users and containers can reach; a firewall change for inbound traffic; the agent controls the server. |
| Git's `ext::` transport | Off by default: enabling it lets any URL, including a submodule's, run commands. |
| `remote.<name>.uploadpack` / `receivepack` | Works without a helper, but puts a shell command and a container name in your repo's config. |

The helper needs no host files, no ports and no firewall change. Access goes through the
Docker socket, which only you (and root) can use.

### What the clone holds

The clone looks as if the agent had run `git clone` of your repo, with your repo as its
`origin`:

| The agent has | From your repo |
|---|---|
| `origin/*`, one per branch | your local branches |
| `origin/HEAD` and one checked-out branch tracking it | your main worktree's current branch |
| all tags | all tags |
| nothing of | your remote-tracking refs, stash, notes, reflogs, config, hooks, untracked and ignored files |

- A detached `HEAD` in your main worktree gives a detached checkout and no `origin/HEAD`.
- A repo with no commits is refused: commit first.
- The clone's `origin` URL is a placeholder: the agent cannot fetch from your repo, and it
  has no GitHub remote. Work leaves only through you.

## Gotchas

- **History carries secrets.** Every branch reaches the agent with its whole history: a
  `.env` committed once and deleted since is in the clone, as it would be on GitHub.
- **Removing the volume loses unfetched commits** (and files set up inside the clone).
  `pandora down -v` asks first. Fetch before you remove it.
- **Moving or renaming your repo** gives it a new project key, so a new, empty clone and new
  containers. Fetch the agent's work before moving it. The old volumes stay until you remove
  them (`docker volume ls --filter label=pandora.project=<old path>`).
- **An existing remote named `pandora`** with another URL is refused: rename or remove it.
- **`git-remote-pandora` must be on your `PATH`**, or Pandora refuses to add the remote.
- **The agent cannot `git fetch origin`**: its `origin/*` moves only when you push.

### Submodules

Submodules are not seeded: the clone has `.gitmodules`, and the agent can run
`git submodule update` over the network if the firewall allows the submodules' URLs.

Git refuses unknown URL schemes in the commands a submodule update runs, so a submodule
with a `pandora::` URL fails by default. To allow it in one repo:

```sh
git config protocol.pandora.allow always
```

Set it per repo, not globally: with it on, any repo's `.gitmodules` can name a `pandora::`
URL, and a submodule update fetches from one of your Pandora clones. The helper's key check
keeps it to the current repo's own clone.

## Alternatives' solutions

Full comparison of the projects surveyed: [alternatives.md](alternatives.md).

| Tool | Approach |
|---|---|
| Docker Sandboxes (`sbx`), direct mode | Read-write mount of the working tree, `.git/` included. The docs advise checking `.git/hooks` by hand. |
| Docker Sandboxes (`sbx`), clone mode | The host repo mounted read-only; the agent works in its own clone in the VM. The host gets a `sandbox-<name>` remote whose `uploadpack` runs inside the VM. |
| Anthropic `sandbox-runtime` | Write denies on `.git/hooks` and `.git/config`. On Linux, `config.worktree` and `info/attributes` stay writable. |
| nax, AI-Wrapper, squads-cli | Read-only mounts or write denies on more git paths, checks of redirect files before host git runs, hardened host git calls. Each documents residual gaps. |
