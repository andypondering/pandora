# Report: protecting git in a shared working tree

This report covers a design Pandora does **not** use: mounting your checkout read-write into
the agent's container and protecting the paths host git reads with read-only mounts. It
was designed in full before any code was written; its 16 holes led to clone mode instead
([git.md](git.md)). It is published because the approach is common, and the holes apply to
any tool that shares a working tree with an agent.

## Threat

Host git runs code from a repo's config and hooks: `core.fsmonitor` (on every `git status`),
`core.hooksPath` and the hooks dir, filter, diff and merge drivers, `core.sshCommand`,
`core.alternateRefsCommand`, includes (`include.path`, `includeIf.*.path`). An agent that can
write any of these, directly or by redirecting git to a dir it controls, gets code execution
on the host the next time you run git in the project.

## Findings

Tested with git on temporary repos, and with Docker:

1. **`commondir` redirect.** Writing `.git/commondir` into a plain repo makes host git read the
   config and hooks of the dir it names. Read-only `config` and `hooks` don't stop it.
2. **Gitlink redirect.** A linked worktree's `.git` file (`gitdir: <path>`) lies in the
   writable tree. Rewriting it makes host git in that worktree use an agent-made git dir.
   Submodule `.git` files and `.git/worktrees/*/{gitdir,commondir}` work the same way.
3. **No placeholder for a missing `commondir`.** An empty file, an empty dir and a symlink to
   `/dev/null` all make git fail (`fatal: failed to read .git/commondir`). A path that must
   stay absent can't be protected by mounting something over it.
4. **Renaming `.git`.** With only `config` and `hooks` mounted, the agent can `mv .git .git-x`
   and build a fresh `.git` with its own hooks. Bind-mounting `.git` onto itself makes the
   rename fail (`Device or resource busy`).
5. **An empty `config.worktree` is valid**, so it can get a placeholder, like `hooks`.

## The design

- Mount the main worktree read-write; linked worktrees must live under it.
- At every start, scan the tree for git dirs by reading the filesystem only (never running
  git in the project, whose config the agent may have written; never following symlinked
  dirs).
- Mount every protected path read-only over itself, and pin each git dir with a self-bind so
  it can't be renamed. Objects, refs, the index, `HEAD` and logs stay writable, so the agent
  can commit, branch and rebase.
- At stop, scan again and warn about anything new or changed.

### The `commondir` rule

`$GIT_DIR/commondir` names the dir git takes shared parts from (`config`, `hooks`,
`objects`, `refs/heads`, `info`). Git checks for it in every git dir, but writes it in one
place only: `<gitdir>/worktrees/<id>/commondir`, made by `git worktree add`, always `../..`.
So a scan can be exact:

- a `commondir` is legitimate only at `*/worktrees/<id>/commondir`, resolving two levels up;
- a linked worktree's `.git` file must point at `<gitdir>/worktrees/<id>`, whose `gitdir`
  points back at that `.git` file.

Anything else was planted.

## The holes

Status: **closed** (the design blocks it), **warned** (only the stop scan can report it),
**inherent** (no fix in a shared tree).

| # | Hole | Fix | Status | What remains |
|---|---|---|---|---|
| 1 | Agent edits `.git/config` or `.git/hooks` | Read-only mounts | closed | |
| 2 | Same in submodules (`.git/modules/**`), linked worktrees (`config.worktree`), nested repos at any depth | Scan all; same mounts | closed | |
| 3 | Agent creates a missing `hooks` dir | Create it empty first, then mount it | closed | |
| 4 | Agent creates a missing `config.worktree` (read with `extensions.worktreeConfig`) | Create it empty first (valid), then mount it | closed | |
| 5 | Agent renames a git dir (`.git`, `.git/modules/<x>`, `.git/worktrees/<x>`, a nested `.git`) and builds a fresh one | Self-bind each git dir (`EBUSY` on rename) | closed | |
| 6 | Agent rewrites an existing redirect: gitlink `.git` files, `worktrees/*/{gitdir,commondir}`, an existing `commondir` | Read-only mounts on each | closed | |
| 7 | Agent creates a missing `commondir` in any git dir | Can't be blocked (finding 3); the stop scan warns | warned | Host git run while the container runs follows it |
| 8 | Agent creates a new repo (`git init sub`), or moves a protected repo's working dir and puts a new `.git` in its place | The stop scan warns about unprotected git dirs | warned | As 7, until stop |
| 9 | A read-only path is a symlink (its target may be writable another way) or the wrong type | Refuse to start | closed | |
| 10 | Config points into the writable tree: `core.hooksPath` (e.g. husky's `.husky/`), includes, a `core.fsmonitor` script | Each in-project target joins the protected list at scan time | closed | |
| 11 | The tool's own host git calls read an agent-made config | Run them with `core.fsmonitor=false`, `core.hooksPath=/dev/null` | closed | |
| 12 | Tracked files steer git or tools: `.gitattributes`, `.gitmodules` URLs, build scripts, CI config | None: review the agent's changes as an untrusted contributor's | inherent | |
| 13 | Agent-made linked worktrees (`git worktree add` in the container): their redirect files didn't exist at start | The stop scan checks them with the `commondir` rule | warned | As 7, until stop |
| 14 | A planted `.git/commondir` misleads the tool itself: `git rev-parse --git-common-dir` follows it, so the next start takes another dir as the main worktree | Find the main worktree without git (walk up to `.git`, ignore `commondir`) | open | Until then |
| 15 | A hook is a symlink into the writable tree (`.git/hooks/pre-commit -> ../../scripts/hook.sh`); the agent edits the target | Each in-project target joins the protected list, as 10 | closed | |
| 16 | Renaming a dir above a protected path: with only `hooks/commit.sh` mounted, `mv hooks hooks-old` and a new `hooks/commit.sh`; `.git/modules` and `.git/worktrees` renamed and rebuilt | Pin every dir between the worktree root and each read-only path | closed | Inferred from finding 4, not tested on its own |

`.git/info/attributes` adds nothing over the writable `.gitattributes`, and the drivers it
names must be defined in config, which is read-only (hole 12 covers both).

## Symlinks: what a mount can and cannot protect

- A bind mount follows symlinks: only a real file or dir can be made read-only, never a link.
- A link can't change only while the dir holding it is read-only.
- So a link in a writable place can't be protected and must be refused (`.git/hooks ->
  ../githooks`, whose link sits in writable `.git/`; the fix there is `core.hooksPath`). A
  link in a read-only place is fixed: protect its in-project target.
- Edge cases: link chains (a link anywhere in the chain sitting in the writable tree must be
  refused); broken hook links (an empty non-executable file at the target works, as git
  skips a hook it can't execute); scripts a hook sources (`. ./lib.sh`) can't be found by a
  scan, so the user must list them.

## A configurable list fights mount semantics

Users need to loosen protection (let the agent edit `.husky/`) or tighten it (all read-only
but `src/`). A gitignore-style list is the obvious syntax, and it brings gitignore's
expectations, which mounts don't meet:

- Git never follows symlinks when matching; mounts always do. Matching has to be done on
  paths as written, and link following added as a separate enforcement step that only ever
  adds read-only paths.
- Gitignore can't re-include a file under an excluded dir (`bar/` + `!bar/baz` leaves `baz`
  excluded). `bar/*` + `!bar/baz` works, but expands to one mount per child and leaves `bar`
  itself writable: renamable (hole 16).
- A pattern without a slash matches at any depth, but git never applies gitignore inside
  `.git`. `!hooks/`, meant for a tracked `hooks/`, would also open every `.git/hooks`.
- Docker mounts take no globs. Patterns expand at start into the paths that exist; a file
  created later is unprotected unless a parent dir is read-only.
- The list can never be read from the tree, where the agent writes. If it lives in a
  committed project config, a commit the agent wrote can turn protection off for every later
  run.

## Conclusion

Sixteen holes. Eleven are closed, but only by a scan, mounts, pins and refusals that must all
be exactly right, where one miss gives the agent code execution on the host. Three (7, 8, 13)
can only be reported after the fact, while the user may already have run host git in the
project. One (14) needs the tool to stop relying on git to find the repo. One (12) is
inherent to sharing files. And the list a user needs to adjust protection pulls against how
mounts behave.

Clone mode removes the class: the agent never has write access to anything host git opens.
What it costs is the shared working tree: anything that is not a commit is copied by hand.

One part carries over: Pandora still runs its own host git calls (finding the main worktree,
reading your git identity, adding the remote) with `core.fsmonitor=false` and
`core.hooksPath=/dev/null`, as defence in depth against the repo's own config.

## Alternatives' solutions

Full comparison of the projects surveyed: [alternatives.md](alternatives.md).

| Tool | Approach | Paths that don't exist yet |
|---|---|---|
| Docker Sandboxes (`sbx`), direct mode | Read-write mount, `.git/` included. Docs advise checking `.git/hooks` by hand, as hooks don't show in `git diff`. | Not protected. |
| Anthropic `sandbox-runtime` | Write denies on `.git/hooks` and `.git/config`. On Linux, `config.worktree` and `info/attributes` stay writable (openmoat #460, closed unmerged). | Not covered. |
| nax ([#2198](https://github.com/nathapp-io/nax/issues/2198), [PR #2203](https://github.com/nathapp-io/nax/pull/2203)) | Found the `commondir` hole. Denies writes to `commondir`, `worktrees/*/{gitdir,commondir,config.worktree}` and worktree `.git` files; runs its own git with `core.fsmonitor=false`. | A planted `commondir` is deleted after each sandboxed command; a window remains. |
| AI-Wrapper ([PR #57](https://github.com/Le0nRoy/AI-Wrapper/pull/57)) | Read-only mounts on `config`, `hooks`, `config.worktree`, `commondir`, `worktrees/`, `modules/*/{config,hooks}` and the worktree `.git` file. Bind-mounts `.git` onto itself so it can't be renamed. Refuses symlinks and wrong file types; warns when `core.hooksPath`, `core.fsmonitor` or includes point into the project. | Warned, not created: an accepted residual. |
| squads-cli ([PR #1314](https://github.com/agents-squads/squads-cli/pull/1314)) | Before its own host git runs, checks that the worktree `.git` file and `commondir` point where they should; pins `GIT_DIR`/`GIT_COMMON_DIR`; runs git with hooks, fsmonitor, `sshCommand`, external diff, textconv and filters off. | Caught by that check, for its own git calls only. |

## Sources

[sbx isolation](https://docs.docker.com/ai/sandboxes/security/isolation/),
[sbx git workflows](https://docs.docker.com/ai/sandboxes/workflows/git/),
[sandbox-runtime README](https://github.com/anthropics/sandbox-runtime/blob/main/README.md),
[openmoat #460](https://github.com/crocodile-labs/openmoat/pull/460),
[nax #2198](https://github.com/nathapp-io/nax/issues/2198),
[AI-Wrapper #57](https://github.com/Le0nRoy/AI-Wrapper/pull/57),
[squads-cli #1314](https://github.com/agents-squads/squads-cli/pull/1314).
