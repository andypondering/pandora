# Git: take the agent's work, send yours

The agent works in its own clone; your repo reaches it through the `pandora` remote. How
and why it works this way: [explanation/git.md](../explanation/git.md).

## Take the agent's work

```sh
git fetch pandora                    # the agent's branches, as pandora/*
git log -p main..pandora/main        # review
git merge pandora/main               # or cherry-pick, rebase, ...
git pull pandora feature-x           # fetch and merge one branch
```

Review the agent's branches as a pull request from an untrusted contributor before you run
or merge them: its commits can carry code your tools run (hooks via `core.hooksPath` or
symlinks into the tree, Makefiles, package scripts, `.envrc`).

- `pandora/*` mirrors the agent's local branches, under the agent's own names. A push from
  the agent only triggers your fetch: what you get is the agent's branches, whatever it
  pushed.
- Only commits travel. For an untracked file, have the agent commit it, or copy it out with
  `pandora cp` ([dev-env.md](dev-env.md)). A file copied out is agent-written: review it
  before you run or apply it.

## Sign the agent's work

The agent holds no key by default. Sign on your host, after review:

```sh
git rebase -S main                   # on your branch of the agent's work: signs each commit
git merge -S pandora/main            # or sign only the merge commit
```

## Send your updates

```sh
git push pandora                     # all branches and tags, into the agent's origin/*
git push pandora main                # one branch: origin/main in the clone
```

A push acts like the agent running `git fetch origin`: its `git status` shows it is behind,
and it merges or rebases when it chooses. A push never touches the agent's own branches or
working tree. It works whether or not the agent is running.

## Let the agent pull and push during a session

While `pandora AGENT` (or `pandora exec`) runs, "pull my latest" and "push your branch"
work as in any clone: the agent's `git pull` fetches your branches and tags, and its
`git push` lands in your `pandora/*` without a fetch on your side.

- Outside a session, the agent's fetch fails and names `git push pandora`; its push waits
  in the container, and you get the branch with your next `git fetch pandora`.
- The agent can't `git pull` a branch only it pushed: your repo has no such branch, so its
  `origin/*` never gets it back.
- Used to working in your checkout, an agent may treat `origin` as a remote git host or
  read "behind `origin/main`" as yours to fix and ask you to pull. A short clone note in
  its instruction file fixes it ([agents.md](agents.md#tell-your-agent-about-its-clone)).

## Fetch the agent's tags

A fetch from `pandora` takes no tags. Fetch one on purpose, or all of them by default:

```sh
git fetch pandora tag v2.0
git config remote.pandora.tagOpt --tags
```

Pandora's own fetch after an agent push still takes none. Git's object checks on fetch
(`fetch.fsckObjects`, which Pandora sets with the remote unless you set it) go off with
`git config fetch.fsckObjects false`.

## Work from several worktrees

Your worktrees can live anywhere: Pandora finds the main worktree from any of them, and all
share one clone and one `pandora` remote. Config comes from the main worktree;
`pandora -W` takes the current worktree's
([how-to/config.md](../how-to/config.md#try-a-config-change-in-a-worktree)).

## Work on other repos

The project's other repos ([`repos`](../reference/config.md#repos),
[multi-repo.md](multi-repo.md)) get a clone each, with the same flow. In each of them, the
remote is `pandora-<this repo's dir>`, not `pandora`, so a repo can also be a project of
its own:

```sh
cd ../backend
git fetch pandora-proj               # the agent's backend branches, as pandora-proj/*
git push pandora-proj                # your backend branches, into that clone's origin/*
```

## Submodules

Submodules are not seeded into the clone; the agent fetches them over the network if the
firewall allows their URLs. Git refuses unknown URL schemes in the commands a submodule
update runs, so a submodule with a `pandora::` URL fails by default. To allow it:

```sh
git config protocol.pandora.allow always
```

- In one repo's config, it opens that repo's submodules to its Pandora clone.
- In your global config, any repo's `.gitmodules` can name a `pandora::` URL, and a
  submodule update fetches from that repo's own Pandora clone: the helper's key check
  refuses any other.

## Sign or push from the container

Each setup hands the agent more than signing on your host; what each gives it, ranked:
[explanation/git.md](../explanation/git.md#signing-and-pushing). The git keys below go in
your own git config file for the container
([config.md](../reference/config.md#gitname-gitemail)).

### A key only for the agent

Create a key without a passphrase (nothing in the container can ask for one), register it
on your git host as a signing key, yours or a bot account's, and mount its directory
read-only ([`mounts`](../reference/config.md#mounts)):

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

### Your SSH agent

Mount its socket ([`mounts`](../reference/config.md#mounts)):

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

`user.signingkey` is your public key, as `ssh-add -L` prints it. With `github.com` on the
allowlist, the agent can also push to every repo your key can push to; installing copilot
puts `github.com` there ([copilot.md](../reference/agents/copilot.md#signing-in)). Your
socket's path changes with each login; `up` then sees a changed mount and asks to recreate
the agent.

### Your gpg-agent

Mount its extra socket (`gpgconf --list-dirs agent-extra-socket` on your host), which
gpg-agent restricts for forwarding, and link it where the container's gpg looks
([`mounts`](../reference/config.md#mounts)):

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
signed.

### A token for your git host

To push to GitHub or run `gh pr create`, hand a token over in
[`env`](../reference/config.md#env) or [`env_file`](../reference/config.md#env_file), and
tell git to use it for HTTPS:

```toml
env = ["GH_TOKEN"]
```

```ini
[credential "https://github.com"]
	helper = "!f() { echo username=x-access-token; echo \"password=$GH_TOKEN\"; }; f"
```

Or run `gh auth setup-git` in the container when your project's image has `gh`. Use a
fine-grained token for this one repo, with only the permissions the agent needs (contents
and pull requests). The agent's own `origin` stays your repo; it pushes to GitHub through a
remote it adds (such as `github` — `gh` and `glab` ignore Pandora's `origin` URL and pick
the forge remote), with `github.com` on the allowlist (installing copilot puts it there:
[copilot.md](../reference/agents/copilot.md#signing-in)).

## Move or rename the repo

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
re-tags the images (or builds them, as `up` does, when the old ones are gone), moves the
state and log dirs, and points the `pandora` remotes of this repo and of its `repos` at the
new path. It finds the old path from this repo's `pandora` remote; give it as
`pandora repair OLD` if that remote is gone. After your own `mv`, linked worktrees are
git's: `git worktree repair`.

Both need the containers gone first: `pandora down` before the move, or `--force` removes
them (the volumes stay). A failure before the old volumes are removed leaves the old
project as it was.

A renamed repo's clone moves to `/workspaces/<new name>`. Agents keep their sessions by the
path they ran in, so they don't find the ones they kept at the old path. Move those files
your own way, or keep the old path: set [`dest`](../reference/config.md#dest) to the old
name and run `pandora repair` again. `repair` also moves the clone after any change to
`dest`; both print where the clone moved.

Another project that lists this repo in its `repos` still names the old path: fix its
config. Linked worktrees the agent made inside a moved clone still point at the old path:
`pandora exec git worktree repair <their paths>`.

## Remove the clone

`pandora down -v` removes the clone's volume with the project's other volumes
([cli.md](../reference/cli.md#down)). It loses the agent's unfetched commits and files set
up inside the clone: `git fetch pandora` first. It asks first.

## When `up` refuses

- **A remote named `pandora` with another URL:** rename or remove it. (One with another
  project's `pandora::` URL means the repo moved: `pandora repair`.)
- **`git-remote-pandora` is not on your `PATH`:** install it next to `pandora`
  ([README](../../README.md#installation)).
- **A repo with no commits:** commit first.

## What reaches the agent from your repo

- Every branch reaches the agent with its whole history, including a secret committed once
  and deleted since; during a session, a commit you make reaches the agent the moment you
  make it ([limits](../explanation/security.md#what-pandora-does-not-protect-against)).
