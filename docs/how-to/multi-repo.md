# Several repos in one project

One agent can work on several git repos at once: `backend` and `frontend` that change
together, a library and its app. The repo you run Pandora in, the **primary**, lists the
others in its [`repos`](../reference/config.md#repos) key. Each repo gets its own clone
under `/workspaces`, in the same container, behind the same firewall, with the same agent
sign-ins. Why one project, and where the clones go:
[explanation/multi-repo.md](../explanation/multi-repo.md).

## Set up a project with several repos

**A thin parent repo** holds what the repos share (`.pandora/`, `CLAUDE.md`, `.claude/`), with
the repos inside it:

```
~/src/shop/                  # a git repo: the primary; run pandora here
|- .pandora/config.toml      # repos = ["frontend", "backend"]
|- CLAUDE.md
|- frontend/                 # a repo, usually in the parent's .gitignore
|- backend/                  # a repo
```

The agent sees `/workspaces/shop`, `/workspaces/shop/frontend`, `/workspaces/shop/backend`.

**A primary repo with siblings**: one of the repos owns the project and lists the others:

```
~/src/frontend/              # the primary; run pandora here
|- .pandora/config.toml      # repos = ["../backend"]
~/src/backend/
```

The agent sees `/workspaces/frontend` and `/workspaces/backend`.

Then:

```sh
pandora up                           # clones each new repo; says "seed /workspaces/..."
pandora config                       # lists the clones and their repos
cd ~/src/backend
git fetch pandora-frontend           # the agent's backend branches, as pandora-frontend/*
git push pandora-frontend            # your backend branches, into that clone's origin/*
```

In the primary itself, the remote stays `pandora`.

## Put a clone at another path

An entry is `"HOST_PATH[:DEST]"`, as Docker's `-v`; `DEST` puts the clone elsewhere under
`/workspaces`:

```toml
repos = ["../libs/shared:libs/shared"]    # /workspaces/libs/shared, not /workspaces/shared
```

For a fixed path outside `/workspaces`, add a link:
`symlinks = ["/workspaces/backend:/opt/app"]`. Two repos placed at one path are refused,
naming both: give one a `DEST`. Defaults and what else is refused:
[config.md](../reference/config.md#repos).

## Take the agent's work in each repo

Each clone works as a single-repo project's does ([how-to/git.md](git.md)), with its own
remote on your side:

- **Your side**: in each other repo, the remote is `pandora-<primary's dir>`
  (`pandora-frontend`), not `pandora`. Fetch, review and merge there as in the primary.
  The agent's branches are its work: review them before you run or apply them.
- **The agent's side**: `git pull` and `git push` in `/workspaces/backend` reach
  `~/src/backend` during a session, as in the primary's clone.

Branches and pull requests stay per repo: Pandora has no cross-repo branch policy.

## Add or remove a repo

- **Add**: list it in `repos`, then `pandora up`: it seeds the new clone, without
  recreating the containers.
- **Remove**: take it out of `repos`; its clone stays in the volume and Pandora stops
  serving it. `pandora exec rm -rf /workspaces/<dest>` removes it, `pandora down -v`
  removes them all.

A change to `repos` in the project file is a `.pandora/` change: review it before you
apply it ([security.md](../explanation/security.md#review-pandora-changes)).

## Where the agent starts

In the primary's clone. Its settings, hooks and instructions load from there; the other
clones are reachable by path. How each agent picks up another repo's own instructions and
settings differs: [agents.md](agents.md#work-with-other-repos-in-the-project). In short:

- a thin parent's `CLAUDE.md` or `AGENTS.md` reaches every agent, as the start dir's;
- a child repo's hooks, MCP servers and settings load only when the agent starts in it,
  or (Claude) moves there with `/cd`.

`pandora exec` and `pandora cp` start there too: `pandora cp :backend/out.csv .` in a thin
parent, `pandora cp :../backend/out.csv .` beside siblings.

## What to watch with several repos

- **A repo at a submodule path** acts as that submodule, checked out: the parent's
  `git status` shows it modified (` M frontend`) unless its `HEAD` is the commit the parent
  records.
- **Two repos listing each other** are two separate projects: run Pandora in one
  ([explanation/multi-repo.md](../explanation/multi-repo.md#why-one-project-with-a-primary)).
- **Every listed repo's whole history** reaches the agent, as the primary's does
  ([config.md](../reference/config.md#repos)).

## Your parent folder is not a git repo

Make it one:

```sh
cd ~/src/shop
git init && printf 'frontend/\nbackend/\n' > .gitignore
git add .gitignore && git commit -m "Workspace for frontend and backend"
pandora init                          # then list them: repos = ["frontend", "backend"]
```

Or keep it plain: make one of the repos the primary and list the others beside it (the
second layout above). Shared instructions then live in that repo. Why the primary must be
a repo: [explanation/multi-repo.md](../explanation/multi-repo.md#why-the-primary-is-a-git-repo).
