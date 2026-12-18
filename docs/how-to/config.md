# Config changes

Tasks for Pandora's config files. Every key, and which change needs what:
[reference/config.md](../reference/config.md).

## Apply a config change

Edit the file, then run `pandora up`. It builds the project image, shows each changed
container's changes and asks before recreating it; say no and it keeps the old config. The
agent command and `start` use the containers as they are: they never rebuild or recreate
([When a change takes effect](../reference/config.md#when-a-change-takes-effect)).

A change to the `firewall.*` keys also applies with `pandora fw reload`, and the agent keeps
running ([how-to/firewall.md](firewall.md)).

## Try a config change in a worktree

Review the worktree's `.pandora/` before `-W up`, as before a merge: it applies before
any merge ([security.md](../explanation/security.md#review-pandora-changes)).

```sh
cd ../myproject-fw-test              # a linked worktree, on the branch with the change
pandora -W up                        # containers from this worktree's .pandora/
pandora -W claude                    # -W on each command that reads config
cd ../myproject && pandora up        # back: the main worktree's config
```

`-W` (`--worktree`) reads every `.pandora/` file from the worktree you run Pandora in, and
resolves relative paths in them from it, `log.dir` included. The project stays the same:
one set of containers, one clone, the same sign-ins. Its local file is that worktree's:
copy yours there if you need it. `init -W` writes missing files into its `.pandora/`; a
missing clone is seeded from its checked-out branch. On the main worktree `-W` changes
nothing.

Containers created with `-W` carry the label `pandora.worktree=<path>`, shown by `up`,
`ls` and `config`. A command whose config differs from the containers' says so and
suggests the other form:

- `pandora AGENT` and `fw reload` ask whether to go on (`--force` before the command
  answers yes: `pandora -W --force claude`);
- `up` adds the hint to its change question: the label is part of the change;
- `build` and `config` say it in a line.

Use it to test a change to the allowlist or the `Dockerfile` on a branch, yours or the
agent's, before merging it.
