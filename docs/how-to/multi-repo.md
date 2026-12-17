# Several repos in one project

One agent can work on several git repos at once: `backend` and `frontend` that change
together, a library and its app. The repo you run Pandora in, the **primary**, lists the
others in its `repos` key. Each repo gets its own clone under `/workspaces`, in the same
container, behind the same firewall, with the same agent sign-ins.

## Quick ref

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

## Where clones go

An entry is `"HOST_PATH[:DEST]"`, as Docker's `-v` ([config.md](../reference/config.md#repos)).
The primary is at `/workspaces/<its dir name>`, or at its [`dest`](../reference/config.md#dest).

- A repo **inside the primary's folder** keeps its path inside the primary's clone:
  `frontend` -> `/workspaces/shop/frontend`.
- **Any other repo** goes to `/workspaces/<its dir name>`: `../libs/shared` ->
  `/workspaces/shared`.
- **`DEST`** puts it elsewhere under `/workspaces`: `"../libs/shared:libs/shared"` ->
  `/workspaces/libs/shared`. For a fixed path outside `/workspaces`, add a link:
  `symlinks = ["/workspaces/backend:/opt/app"]`.

A linked worktree or a subdir names its repo: the clone is of the repo's main worktree, and
seeded from its `HEAD`. Two repos at one path are refused, naming both: give one a `DEST`.
Pandora refuses a bad entry before it creates anything.

## Git in each repo

Each clone works as a single-repo project's does ([git.md](../explanation/git.md)): a fresh clone of its
repo, its own `origin`, its own branches. Branches and pull requests stay per repo:
Pandora has no cross-repo branch policy.

- **Your side**: in each other repo, Pandora adds the remote `pandora-<primary's dir>`
  (`pandora-frontend`), so a repo can also be a project of its own, with its own `pandora`
  remote, or be listed by two projects.
- **The agent's side**: `git pull` and `git push` in `/workspaces/backend` reach
  `~/src/backend`, during a session, as in the primary's clone.
- **Adding a repo** to `repos` takes effect at the next `pandora up`: it seeds the new clone,
  without recreating the containers.
- **Removing a repo** from `repos` leaves its clone in the volume; Pandora stops serving it.
  `pandora exec rm -rf /workspaces/<dest>` removes it, `pandora down -v` removes them all.

## Where the agent starts

In the primary's clone. Its settings, hooks and instructions load from there; the other
clones are reachable by path. How each agent picks up another repo's own instructions and
settings differs: [agents.md](agents.md#other-repos-in-the-project). In short:

- a thin parent's `CLAUDE.md` or `AGENTS.md` reaches every agent, as the start dir's;
- a child repo's hooks, MCP servers and settings load only when the agent starts in it,
  or (Claude) moves there with `/cd`.

`pandora exec` and `pandora cp` start there too: `pandora cp :backend/out.csv .` in a thin
parent, `pandora cp :../backend/out.csv .` beside siblings.

## Gotchas

- **Children the parent doesn't ignore** show as untracked in the parent's clone, as on
  your host. Pandora adds nothing to `.gitignore`.
- **A repo at a submodule path** acts as that submodule, checked out: the parent's
  `git status` shows it modified (` M frontend`) unless its `HEAD` is the commit the parent
  records.
- **Two repos listing each other** are two separate projects: run Pandora in one, and that
  one owns the container, the clones and the sign-ins. Pandora doesn't merge them.
- **Every repo's whole history** reaches the agent, as the primary's does. `repos` in the
  project file is reviewed as code: a merged change to it hands the agent another repo
  ([security.md](../explanation/security.md#review-pandora-changes)).

## Your parent folder is not a git repo

TL;DR: make it one.

```sh
cd ~/src/shop
git init && printf 'frontend/\nbackend/\n' > .gitignore
git add .gitignore && git commit -m "Workspace for frontend and backend"
pandora init                          # then list them: repos = ["frontend", "backend"]
```

Why Pandora needs the parent to be a git repo:

- **Files reach the agent only through a clone.** Pandora never mounts your folders, so a
  shared `CLAUDE.md` or `.claude/` in a plain folder has no way in.
- **The project is a repo.** Its identity (container names, volumes, sign-ins), its
  `.pandora/` config, the agent's git identity, its `origin` and its pushes back all run
  on a git repo.
- **Your edits to shared files travel as commits**, with history, in both directions.

To keep the parent plain, make one of the repos the primary instead and list the others
beside it (the second layout above). Shared instructions then live in that repo.

## Alternatives' solutions

How other tools put several repos in front of one agent, from their docs, GitHub issues,
Hacker News and the Cursor forum. Most clone each repo under one root and let one repo
lead:

| Tool | Model | Placement | Override | Primary repo |
|---|---|---|---|---|
| Claude Code (`--add-dir`, cloud) | umbrella | runner: `<owner>-<repo>` siblings | - | first repo / start dir |
| Codex cloud | umbrella | not documented | - | "Make primary" |
| Docker sandboxes (sbx) | umbrella | `PATH:TARGET` | yes | first path; only it can be cloned |
| Gitpod / Ona | umbrella | `/workspace(s)/<name>` | `checkoutLocation` | `mainConfiguration` |
| Coder (git-clone module) | umbrella | `$HOME/<name>` | `folder_name` | - |
| Devin | umbrella | `~/repos/<name>`, one machine | name "must be unique" | - |
| Amp | umbrella | primary + `../repos/` | - | runs only its setup |
| Cursor (cloud) | umbrella, up to 300 repos | not documented | - | first folder |
| aider, Codespaces | one repo | - | - | - |

Not supported: read-only reference repos (opencode's `references`, sbx's `:ro`), and
repos that aren't on your host (a URL pinned to a commit).
