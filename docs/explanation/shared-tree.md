# Protecting git in a shared working tree

A common way to sandbox a coding agent mounts the user's checkout read-write into the
container and protects the files host git reads with read-only mounts. Hardening that
shared tree requires an exact filesystem scan, self-pinned directories and runtime checks,
and even then structural gaps remain. Isolating the agent in its own clone removes the
entire failure class, which is why Pandora uses clone mode ([git.md](git.md)).

## Why `.git` gives an agent host code execution

Host git runs code configured inside a repository: `core.fsmonitor` (invoked on every
`git status`), `core.hooksPath` and `.git/hooks`, filter, diff and merge drivers,
`core.sshCommand`, `core.alternateRefsCommand`, and included config files (`include.path`,
`includeIf.*.path`). If an agent can modify any of those paths—or redirect host git to a
git directory it controls—the next git command run on the host executes the agent's code
outside the sandbox.

## Why read-only `.git/config` and `.git/hooks` fail

Mounting `.git/config` and `.git/hooks` read-only leaves multiple bypasses in git's
directory resolution and in Linux bind-mount behaviour:

- **`commondir` redirects and missing files.** Writing `.git/commondir` in a normal
  repository makes host git read shared `config` and `hooks` from the directory it names.
  Read-only mounts on the original `config` and `hooks` do not stop it. Worse, a missing
  `commondir` cannot be blocked with an empty placeholder mount: an empty file, an empty
  directory or a symlink to `/dev/null` all make git fail (`fatal: failed to read
  .git/commondir`). By contrast, an empty `config.worktree` is valid and can take a
  placeholder, as `hooks` can.
- **Gitlink and worktree redirects.** A linked worktree's `.git` file (`gitdir: <path>`)
  sits in the writable working tree. Rewriting it points host git in that worktree at an
  agent-controlled git directory. Submodule `.git` files, `.git/modules/**`, nested
  repositories and `.git/worktrees/*/{gitdir,commondir}` expose the same redirect surface.
- **Directory renames.** When only inner paths like `config` and `hooks` are mounted
  read-only, the agent can run `mv .git .git-x` and create a fresh `.git` with its own
  hooks. Self-bind-mounting `.git` over itself causes `EBUSY` on rename, yet renaming an
  unpinned parent directory above a protected path (such as `hooks/` above
  `hooks/commit.sh`, or `.git/worktrees/`) bypasses inner mounts unless every directory
  between the worktree root and each protected path is pinned too.
- **Symlinks and config-named paths.** Bind mounts follow symlinks: only a real file or
  directory can be mounted read-only, never a link. A symlink inside a writable directory
  (such as `.git/hooks -> ../githooks` inside writable `.git/`) cannot be frozen by
  mounting over it and must be refused; a symlink inside a read-only directory stays fixed,
  so its in-project target must be protected instead. Config settings that point into the
  writable tree—`core.hooksPath` (such as `.husky/`), `include.path` and
  `core.fsmonitor`—and scripts sourced by hooks also require protection. Finding them
  cannot invoke host git inside the untrusted tree, because host git would read the very
  config being audited.

## Structural gaps that remain

Even a sandbox that scans the filesystem without git, pins every ancestor directory,
validates symlinks and pre-creates empty `hooks` and `config.worktree` placeholders still
faces four structural limits in a shared tree:

1. **Paths created during the session.** Because a missing `.git/commondir` cannot be
   pre-mounted, and an agent can run `git init` in a subdirectory or `git worktree add` to
   create new redirect files, new traps can appear mid-session. A sandbox can only warn or
   delete them after the sandboxed command or container stops, leaving a live window if
   host git runs while the agent is active.
2. **The sandbox wrapper's own host git calls.** If the tool running the sandbox calls
   `git rev-parse --git-common-dir` on the host, a planted `commondir` can mislead the tool
   itself into treating an attacker-chosen directory as the main worktree. Repo discovery
   has to avoid git, and any host git command run by the tool must disable hooks and
   monitors (`core.fsmonitor=false`, `core.hooksPath=/dev/null`).
3. **Configurable mount lists fight bind-mount semantics.** Letting users open `.husky/`
   or restrict writes to `src/` with gitignore-style patterns creates edge cases: mounts
   always follow symlinks while gitignore does not; mounts take no globs and expand only
   paths present at start time; excluding children leaves parent directories writable and
   renamable; and a rule list committed in the repo can be changed by the agent's own
   commits once reviewed or merged.
4. **Tracked files remain writable by design.** Files the agent is meant to edit—such as
   `.gitattributes`, `.gitmodules`, build scripts, `.envrc` and CI config—still steer git
   and host tools when checked out or run.

## How sandboxes handle it

Tools that share a working tree take varying levels of mitigation, while clone-based
sandboxes avoid the shared-tree surface altogether:

- **Direct mount with manual review**: [Docker Sandboxes](https://docs.docker.com/ai/sandboxes/workflows/git/)
  direct mode mounts the checkout read-write, `.git/` included, and leaves checking
  `.git/hooks` to the user.
- **Targeted write denies**: [Anthropic `sandbox-runtime`](https://github.com/anthropics/sandbox-runtime)
  denies writes to `.git/config` and `.git/hooks`, which leaves secondary paths such as
  `config.worktree` and `commondir` exposed on Linux.
- **Hardened mounts and post-run checks**: scanning submodules and worktrees, pinning
  directories, validating `commondir` and cleaning planted redirects after each command
  closes most paths, at the cost of a concurrent window and strict symlink refusals.
- **Clone isolation**: Pandora's clone mode ([git.md](git.md)) and Docker Sandboxes' clone
  mode give the agent a separate clone and keep the host repository unmounted. Host git
  never opens anything the agent can write, exchanging commits only over git's pack
  protocol; Pandora also disables `core.fsmonitor` and `core.hooksPath` on its own host
  git calls as defence in depth.

Clone isolation trades away automatic visibility of uncommitted edits and untracked files
in the host checkout, which must be copied or pushed explicitly. Tracked changes still
arrive as commits and still need review as untrusted code before you run or merge them
([security.md](security.md#the-line-pandora-holds)). For a broader comparison of sandbox
designs, see [alternatives.md](alternatives.md).
