# Git: clone mode

The agent works in its own git clone, in a Docker volume; your repo is never mounted into
the container. Git is the agent's reviewed way out: its work reaches you as commits you
review before you run or merge them. Every other way out on your side is one you open in
config ([security.md](security.md#the-agents-environment-and-its-ways-out)).

You send work in with `git push pandora` and take the agent's work back with
`git fetch pandora`, as with any remote. While `pandora AGENT` (or `pandora exec`) runs,
the agent's own `git fetch`, `git pull` and `git push` against `origin` reach your repo
too. The commands for each task: [how-to/git.md](../how-to/git.md).

## Why the agent gets its own clone

Git on your host runs whatever a repo's config and hooks tell it to: `core.fsmonitor` (on
every `git status`), `core.hooksPath` and hooks, filter and diff drivers,
`core.sshCommand`, includes. If the agent can write anything host git reads, the next git
command you run on the host runs the agent's code, outside every sandbox.

Mounting your checkout and making `.git/config` and `.git/hooks` read-only does not close
this: git also follows `commondir` files, gitlink `.git` files, worktree and submodule git
dirs, renamed directories, symlinks and config-named paths
([shared-tree.md](shared-tree.md)).

## The clone

- A Docker volume per project, `pandora-<key>-repo`, mounted at `/workspaces`; the clone is
  at `/workspaces/<your repo's dir name>` ([`dest`](../reference/config.md#dest) changes
  the name). The agent may add its own worktrees beside it under `/workspaces/`; they
  persist with the volume.
- Your repo is not mounted, not even read-only: untracked files such as `.env` stay out of
  the agent's reach, and so do your uncommitted edits.
- Pandora reads `.pandora/` from your main worktree on the host, never from the clone: a
  config change the agent commits applies only after you merge it, or when you ask for it
  with `-W` ([security.md](security.md#review-pandora-changes)).
- The clone survives `pandora down`, rebuilds and recreates. Only `pandora down -v` (or
  `docker volume rm`) removes it.

### What the clone holds

Pandora seeds each new clone so that it looks as if the agent had run
`git clone` of your repo, with your repo as its `origin`:

| The agent has | From your repo |
|---|---|
| `origin/*`, one per branch | your local branches |
| `origin/HEAD` and one checked-out branch tracking it | your main worktree's current branch (with `-W`, the current worktree's) |
| all tags | all tags |
| nothing of | your remote-tracking refs, stash, notes, reflogs, config, hooks, untracked and ignored files |

- A detached `HEAD` gives a detached checkout and no `origin/HEAD`.
- A repo with no commits is refused.
- Submodules are not seeded: the clone has `.gitmodules`, and the agent can run
  `git submodule update` over the network if the firewall allows the submodules' URLs.
- Commits reach your repo only through you; data can still leave through allowed domains
  ([limits](security.md#what-pandora-does-not-protect-against)).

### How agents see their clone

Most coding agents are built for a shared checkout, so they often treat `origin` as a
remote git host or, when `git status` says a branch is behind `origin/main`, ask you to
pull — even though in clone mode `origin` is your repo and only the agent can update its
own clone. Pandora does not refresh the clone automatically on session
start (which would move the agent's branches) or inject hidden prompts; adding a short note
in your agent's instruction file handles it
([how-to/agents.md](../how-to/agents.md#tell-your-agent-about-its-clone)).

## The `pandora` remote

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
  made would land in your `refs/tags/` and leave with your next `git push --tags`. Pandora's
  own fetch after an agent push passes `--no-tags` whatever `tagOpt` says.
- `fetch.fsckObjects = true`: git checks every object a fetch brings, so an object crafted
  against git's parsers fails the fetch instead of waiting in your repo for a checkout. Git
  has no per-remote setting: it applies to your other remotes too. Pandora writes it only
  when you haven't set it.

Pandora writes these once, when it adds the remote; change them with `git config` as you
like ([how-to/git.md](../how-to/git.md#fetch-the-agents-tags)).

A repo in another project's `repos` gets a remote `pandora-<that project's dir>`, URL
`pandora::<key>/<dest>` (its clone's path under `/workspaces`), with the same refspecs.

### The remote helper

For a `pandora::` URL, git runs `git-remote-pandora` from your `PATH` (git's remote-helper
protocol). The helper runs git transport **inside a container** on the clone and connects
it to your git over stdin and stdout:

- inside the agent container while it runs;
- otherwise in a throwaway container from the project image, on the clone's volume, with
  no network and no capabilities. Fetching works with the agent stopped.

Host git only speaks the pack protocol: it never opens the clone, reads its config or runs
its hooks. A push's hooks run in the container.

The helper verifies that the URL's project key matches the repo git ran it in, and checks
project ownership on the container or volume before serving, so a `.gitmodules` URL cannot
trick it into reaching another project's clone.

## The agent's `origin`

During a session, the agent's `origin` reaches your repo through Pandora:

| The agent runs | It reaches | It writes |
|---|---|---|
| `git fetch` / `git pull` | your repo, through a session-only socket | its `origin/*` |
| `git push` | its container outbox, triggering Pandora's fetch | your `pandora/*` |

- **Fetch.** While `pandora AGENT` (or `pandora exec`) runs, Pandora serves read-only
  fetches from your repo (with your hooks and fsmonitor off) over a session socket. It
  serves branches and tags only — never your stash, other remotes' refs or unreachable
  objects.
- **Push.** When the agent pushes to `origin`, its push lands in an in-container outbox and
  signals Pandora to run `git fetch pandora` in your repo with your refspec (writing only
  `pandora/*`, with object checks on). A failed fetch is recorded in the activity log
  (`pandora logs pandora`), not printed over the agent's terminal.
- **Limits.** Connection timeouts and concurrency limits are set by the `session.*` keys
  ([config.md](../reference/config.md#sessionrequest_timeout-sessionmax_connections-sessiongit_push_fetch_timeout-sessionstop_grace_period)).

Outside a session, nothing listens: the agent's fetch fails and prints `git push pandora`,
and any push stays in the outbox until your next `git fetch pandora`.

## The agent's git identity

The agent commits as your `user.name` and `user.email`, as host git resolves them in your
main worktree: repo config and `includeIf` work identities apply. At each `up`, Pandora
writes these two values, or the [`git.name`, `git.email`](../reference/config.md#gitname-gitemail)
override, to a gitconfig mounted read-only at `/home/agent/.gitconfig`. It rewrites the
file in place, so a running agent sees a changed identity at once.

Pandora doesn't copy your `~/.gitconfig`: it carries settings that belong to your host,
such as `commit.gpgSign` with a key the container lacks, credential helpers and host paths.
It doesn't set `GIT_AUTHOR_*` and `GIT_COMMITTER_*` either, which would override the local
identity of other repos the agent works on inside the clone.

## Signing and pushing

By default the container holds no signing key and no credentials for your git hosts: the
agent's commits arrive unsigned, and its pushes reach only your repo. You sign the work you
took, after review, on your host.

Each setup that signs or pushes from the container hands the agent more. From the least to
the most it gains:

| Setup | What the agent gains | Convenience |
|---|---|---|
| None: sign after review, on your host | nothing | you sign each branch you take |
| A key only for the agent | signs anything with that key, and nothing with yours; the key file can be copied out through an allowed domain and used after the session, until you revoke it | commits arrive signed, as the agent |
| Your gpg-agent's extra socket | signs and decrypts with any key in your gpg-agent, while the socket is mounted | commits signed as you; your public key imported after each recreate |
| Your SSH agent | signs anything as you, and logs in as you to any SSH server its firewall allows, while the socket is mounted | commits signed as you; a recreate after each login |
| A token for your git host | whatever the token allows, from anywhere its firewall allows, until the token expires or you revoke it | pushes and pull requests from the container |

A key only for the agent limits the damage best when your git host registers it as a
signing key only, so it can't push, and you can revoke it on its own. gpg-agent restricts
its extra socket for forwarding, yet the socket serves signing and decryption: that is its
purpose (`man gpg-agent`, `--extra-socket`). Only you can weigh each against the convenience
([security.md](security.md#choose-what-you-hand-the-agent)). The setups:
[how-to/git.md](../how-to/git.md#sign-or-push-from-the-container).

Pandora does not sign commits on the host or forward your host's credential helper over the
session socket: doing so would sign unreviewed commits or expose every credential the
helper holds.
