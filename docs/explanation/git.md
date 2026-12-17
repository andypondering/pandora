# Git: clone mode

The agent works in its own git clone, in a Docker volume. Your repo is never mounted into
the container. You send work in with `git push pandora` and take the agent's work back with
`git fetch pandora`, as with any remote. While `pandora AGENT` (or `pandora exec`) runs,
the agent's own `git fetch`, `git pull` and `git push` against `origin` reach your repo
too.

## Quick ref: Common tasks

**Take the agent's work.**

```sh
git fetch pandora                    # the agent's branches, as pandora/*
git log -p main..pandora/main        # review
git merge pandora/main               # or cherry-pick, rebase, ...
git pull pandora feature-x           # fetch and merge one branch
```

**Sign the agent's work**, after review, on your host: the agent holds no key by default.

```sh
git rebase -S main                   # on your branch of the agent's work: signs each commit
git merge -S pandora/main            # or sign only the merge commit
```

**Send updates.**

```sh
git push pandora                     # all branches and tags, into the agent's origin/*
git push pandora main                # one branch: origin/main in the clone
```

A push acts like the agent running `git fetch origin`: its `git status` shows it is behind,
and it merges or rebases when it chooses. A push never touches the agent's own branches or
working tree. It works whether or not the agent is running.

**Ask the agent, during a session.** "Pull my latest" and "push your branch" work as in any
clone: the agent's `git pull` fetches your branches and tags, and its `git push` lands in
your `pandora/*` without a fetch on your side. Outside a session, the agent's `origin`
answers that you must `git push pandora`.

**Untracked files.** Only commits travel. Commit in the clone and fetch, or copy files with
`pandora cp` ([dev-env.md](../how-to/dev-env.md)). A file copied out is agent-written: review it.

**Worktrees.** Your worktrees can live anywhere: Pandora finds the main worktree from any of
them, and all share one clone and one `pandora` remote. Config comes from the main
worktree; `pandora -W` takes the current worktree's
([config.md](../reference/config.md#try-a-config-change-in-a-worktree)).

**Other repos** the project lists in `repos` ([config.md](../reference/config.md#repos)) get a clone
each, with the same flow. In each of them, the remote is `pandora-<this repo's dir>`, not
`pandora`, so a repo can also be a project of its own:

```sh
cd ../backend
git fetch pandora-proj               # the agent's backend branches, as pandora-proj/*
git push pandora-proj                # your backend branches, into that clone's origin/*
```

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
	tagOpt = --no-tags
[fetch]
	fsckObjects = true
```

- `tagOpt = --no-tags`: a fetch takes the agent's branches, never its tags. A tag the agent
  made would land in your `refs/tags/` and leave with your next `git push --tags`. Fetch one
  on purpose with `git fetch pandora tag v2.0`; all of them with `git config
  remote.pandora.tagOpt --tags`. Pandora's own fetch after an agent push passes `--no-tags`
  whatever `tagOpt` says.
- `fetch.fsckObjects = true`: git checks every object a fetch brings, so an object crafted
  against git's parsers fails the fetch instead of waiting in your repo for a checkout. Git
  has no per-remote setting: it applies to your other remotes too. Pandora writes it only
  when you haven't set it; `git config fetch.fsckObjects false` turns it off.

Pandora writes these once, when it adds the remote; change them with `git config` as you
like.

For a `pandora::` URL, git runs `git-remote-pandora` from your `PATH` (git's remote-helper
protocol). The helper runs `git-upload-pack` (fetch) or `git-receive-pack` (push) **inside
a container**, on the clone, and connects it to your git over stdin and stdout:

- with `docker exec` in the agent container while it runs;
- otherwise in a throwaway container from the project image, on the clone's volume, with
  `--network none` and no capabilities. Fetching works with the agent stopped.

Host git only speaks the pack protocol: it never opens the clone, reads its config or runs
its hooks. A push's hooks run in the container.

A repo in another project's `repos` gets a remote `pandora-<that project's dir>`, URL
`pandora::<key>/<dest>` (its clone's path under `/workspaces`), with the same refspecs.

The helper checks the URL: its key must be the key of the repo git runs it in, and the
container or volume it finds must carry that project's label. A `<key>/<dest>` URL is
accepted only when that project's last `up` listed this repo at that `dest`. A
`.gitmodules` file can name any URL, so the helper never acts on another project's clone.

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
- The clone has no GitHub remote: work leaves only through you.

### The agent's `origin`

During a session, the agent's `origin` reaches your repo through Pandora:

| The agent runs | It reaches | It writes |
|---|---|---|
| `git fetch` / `git pull` | your repo, through the session's socket | its `origin/*` |
| `git push` | its outbox, a bare repo in its container; then a signal | your `pandora/*`, by your fetch |

- **The session socket.** While `pandora AGENT` (or `pandora exec`) runs, Pandora listens
  on a unix socket in its state dir, mounted read-only at `/run/pandora/` in the agent
  container. The clone's `origin` is `/pandora/origin/<name>` (`<name>`: the clone's path
  under `/workspaces`), fetched with `pandora-origin upload-pack`; `pandora-origin` (in the
  base images) connects to the newest live socket and names the clone. Pandora refuses a name it doesn't know.
  A connection gets 10 s to send that line, and at most 32 are served at once; the
  `session.*` keys change both
  ([config.md](../reference/config.md#sessionrequest_timeout-sessionmax_connections-sessiongit_push_fetch_timeout-sessionstop_grace_period)).
  When the session ends, the agent's running fetches stop, and a fetch of its last push
  gets 10 s to finish (same section).
- **Fetch.** Pandora runs `git upload-pack` on your repo for the agent, with your hooks and
  fsmonitor off. It serves only branches and tags (`uploadpack.hideRefs`), and with protocol
  v0 only: v2 would serve any object asked for by its SHA, your stash's too. The
  `uploadpack.allow*SHA1InWant` settings are pinned off, whatever your git config says.
- **Push.** A push lands in the outbox, `/var/lib/pandora/outbox/<name>.git`, in the
  container's filesystem (`up` makes it if missing). Its `post-receive` hook signals the
  session, and Pandora runs `git fetch pandora` in your repo: the same fetch you run, with
  your refspec, writing only `pandora/*`, with git's object checks on
  (`transfer.fsckObjects`): a malformed object fails the fetch. Signals that arrive during
  a fetch coalesce into one more. A failed fetch goes to the activity log (`pandora logs
  pandora`), not to your terminal, which the agent owns.
- Nothing the agent sends names a ref or a path on your host: fetch negotiation, the
  clone's name, and a signal that starts your own fetch.
- All of this is the agent's own territory: its config, its container, its outbox. Changing
  it only changes what the agent itself sees.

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
- **Commits are live.** During a session, the agent can fetch any branch or tag you commit,
  the moment you commit it, and send it anywhere its firewall allows. A secret committed by
  mistake is out before you can rewrite history. Without a session, the same commit reaches
  the agent at your next `git push pandora`.
- **Review what you merge, and merge what you reviewed.** The agent can move `pandora/*`
  between your review and your merge: merge the SHA you reviewed. Its commits can carry code
  your tools run (hooks via `core.hooksPath` or symlinks into the tree, Makefiles, package
  scripts, `.envrc`): trust them as you would any remote's, before running them.
- **The agent reaches `origin` only during a session**: outside one, its fetch fails and
  names `git push pandora`; its push lands in the outbox, and you get the branch with your
  next `git fetch pandora`.
- **Agents may ask you to pull.** Used to working in your checkout, an agent reads "behind
  `origin/main`" as yours to fix. An instruction to update its own branches at session start
  fixes it: [agent-clone.md](agent-clone.md).
- **`pandora/*` mirrors the agent's local branches**, under the agent's own names. A push
  only triggers your fetch: what you get is the agent's branches, whatever it pushed.
- **Deletes don't reach your repo**: a branch the agent deletes stays in your `pandora/*`
  until `git fetch --prune pandora`.
- **The agent can't `git pull` a branch only it pushed**: your repo has no such branch, so
  its `origin/*` never gets it back.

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

## Signing and pushing

By default the container holds no signing key and no credentials for your git hosts: the
agent's commits arrive unsigned, and its pushes reach only your repo. Sign after review
(quick ref above). Each setup below hands the agent more, and only you can weigh it against
the convenience ([security.md](security.md#choose-what-you-hand-the-agent)). The git keys go
in your own git config file ([config.md](../reference/config.md#gitname-gitemail)).

**A key only for the agent.** Create a key without a passphrase (nothing in the container can
ask for one), register it on your git host as a signing key, yours or a bot account's, and
mount its directory read-only:

```toml
mounts = ["type=bind,src=~/.config/pandora/agent-key,dst=/opt/agent-key,readonly"]
```

```ini
[gpg]
	format = ssh
[user]
	signingkey = /opt/agent-key/id_ed25519
[commit]
	gpgSign = true
```

The agent can sign anything with this key, and nothing with yours.

**Your SSH agent.**

```toml
mounts = ["type=bind,src=$SSH_AUTH_SOCK,dst=/run/ssh-agent.sock"]
env = ["SSH_AUTH_SOCK=/run/ssh-agent.sock"]
```

```ini
[gpg]
	format = ssh
[user]
	signingkey = key::ssh-ed25519 AAAA... you@example.com
[commit]
	gpgSign = true
```

`user.signingkey` is your public key, as `ssh-add -L` prints it. The agent can sign anything
as you, and log in as you to any SSH server its firewall allows: with `github.com` on the
allowlist, that is a push to every repo your key can push to. Your socket's path changes with
each login; `up` then sees a changed mount and asks to recreate the agent.

**Your gpg-agent.** Mount its extra socket (`gpgconf --list-dirs agent-extra-socket` on your
host), which gpg-agent restricts for forwarding, and link it where the container's gpg looks:

```toml
mounts = ["type=bind,src=/run/user/1000/gnupg/S.gpg-agent.extra,dst=/run/gpg-agent.sock"]
symlinks = ["/run/gpg-agent.sock:~/.gnupg/S.gpg-agent"]
```

```ini
[user]
	signingkey = <your key ID>
[commit]
	gpgSign = true
```

The container's keyring also needs your public key: `gpg --import` it in the container,
again after each recreate. gpg then warns about `~/.gnupg`'s permissions (`symlinks` makes
it 755), the extra socket's refused commands and the key's trust: harmless, the commit is
signed. The agent can sign anything as any key in your gpg-agent.

**A token for your git host** (push to GitHub, `gh pr create`). Hand it over in `env` or
`env_file`, and tell git to use it for HTTPS:

```toml
env = ["GH_TOKEN"]
```

```ini
[credential "https://github.com"]
	helper = "!f() { echo username=x-access-token; echo \"password=$GH_TOKEN\"; }; f"
```

Or run `gh auth setup-git` in the container when your project's image has `gh`. Use a
fine-grained token for this one repo, with only the permissions the agent needs (contents
and pull requests): the agent can do whatever the token allows, from anywhere its firewall
allows. The agent's own `origin` stays your repo; it pushes to GitHub through a remote it
adds.

## Alternatives' solutions

Full comparison of the projects surveyed: [alternatives.md](alternatives.md).

| Tool | Approach |
|---|---|
| Docker Sandboxes (`sbx`), direct mode | Read-write mount of the working tree, `.git/` included. The docs advise checking `.git/hooks` by hand. |
| Docker Sandboxes (`sbx`), clone mode | The host repo mounted read-only; the agent works in its own clone in the VM. The host gets a `sandbox-<name>` remote whose `uploadpack` runs inside the VM. |
| Anthropic `sandbox-runtime` | Write denies on `.git/hooks` and `.git/config`. On Linux, `config.worktree` and `info/attributes` stay writable. |
| VS Code Dev Containers | Forwards your SSH agent, gpg-agent and git credential helper by default: signing and pushing work as on the host. |
| GitHub Codespaces | Off by default: GitHub signs commits on its servers for repositories you trust; a scoped token for the repo. |
| nax, AI-Wrapper, squads-cli | Read-only mounts or write denies on more git paths, checks of redirect files before host git runs, hardened host git calls. Each documents residual gaps. |
