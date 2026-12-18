# The agent's dev environment

The agent's clone holds only commits. Files your project needs to run but doesn't commit
(`.env.local`, `config/local.yml`, credentials) are missing from it, and so are env values
you set in your shell. Tasks for getting them in: [how-to/dev-env.md](../how-to/dev-env.md).

## Two levels, as for your own checkout

1. **Team-shared agent config, committed**: a `.env.agent` or `config/agent.yml` the project
   reads. It arrives with the seeded commits like any file.
2. **Personal values, not committed**: set up inside the clone, from your user config or
   the project's local file. The clone persists in its volume, and ignored files never
   travel back through git.

Pandora assumes nothing about where your values come from or which files your project
reads. It passes Docker's own options through: env (`-e`, `--env-file`), mounts (`--mount`)
and copies (`docker cp`). What other tools do instead:
[alternatives.md](alternatives.md#secrets-and-ignored-files).

## Why mounts sit outside the clone

A mount straight into the clone (`dst=/workspaces/myproject/config/local.yml`) leaves marks
in the clone's volume:

- missing parent dirs are created root-owned in the volume, and stay; the agent can't write
  in them;
- an empty root-owned placeholder file stays at the mount path in the volume;
- a mounted path can't be renamed over or removed (`Device or resource busy`), so a
  `git checkout` or `rebase` that touches it fails.

A mount outside the clone (`/opt/...`) plus a symlink in the clone has none of these. The
symlink is an ordinary file in the clone: it lives in the volume, survives restarts and
rebuilds, and git can replace or remove it; the next `up` makes it again
([`symlinks`](../reference/config.md#symlinks)).

Pandora doesn't refuse a mount into the clone; it is your call.
