# Several repos in one project: how it works

Pandora puts several repos in front of one agent as one umbrella project: the repo you run
it in, the **primary**, lists the others in [`repos`](../reference/config.md#repos), and
each is cloned under `/workspaces` in the primary's container. The steps:
[how-to/multi-repo.md](../how-to/multi-repo.md).

## Why one project with a primary

The repos share one agent container, one firewall, one volume and the same agent
sign-ins: the agent works across them as it would on your host. The primary owns all of
that: the project's identity (container names, volumes, sign-ins), its `.pandora/`
config, and the agent's start dir. The other repos bring only their code.

A repo listed in `repos` can still be a project of its own: its remote for this project is
`pandora-<primary's dir>`, so its own `pandora` remote stays free, and two projects can
list it. Two repos listing each other are two separate projects; Pandora doesn't merge
them.

## Why the primary is a git repo

- **Files reach the agent only through a clone.** Pandora never mounts your folders, so a
  shared `CLAUDE.md` or `.claude/` in a plain folder has no way in.
- **The project is a repo.** Its identity, its `.pandora/` config, the agent's git
  identity, its `origin` and its pushes back all run on a git repo.
- **Your edits to shared files travel as commits**, with history, in both directions.

A parent folder that should stay plain gives the lead to one of the repos instead, with the
others beside it.

## Where clones go

The primary is at `/workspaces/<its dir name>`, or at its
[`dest`](../reference/config.md#dest). Each other repo:

- **inside the primary's folder** keeps its path inside the primary's clone:
  `frontend` -> `/workspaces/shop/frontend`;
- **anywhere else** goes to `/workspaces/<its dir name>`: `../libs/shared` ->
  `/workspaces/shared`;
- **with a `DEST`** goes to `/workspaces/<DEST>`.

Clones stay under `/workspaces`, in the one volume; a fixed path elsewhere is a link. Two
repos at one path are refused, not renamed. An entry naming a linked worktree or a subdir
names its repo: the clone is of the repo's main worktree, seeded from its `HEAD`. Pandora
refuses a bad entry before it creates anything ([config.md](../reference/config.md#repos)).

## Git in each repo

Each clone is a single-repo project's clone ([git.md](git.md)): a fresh clone of its repo,
its own `origin`, its own branches, and it hands over that repo's whole history
([config.md](../reference/config.md#repos)). Branches and pull requests stay per repo.

Read-only reference repos and remote-only repository URLs not present on your host are not
supported in `repos`.
