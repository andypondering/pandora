# Agents

Pandora ships coding agent definitions; each installed one becomes a command
(`pandora claude`). This page covers the tasks that are the same for every agent. Each
agent's own page covers it from start to finish, with its own examples:

- **[claude](../reference/agents/claude.md)**: Anthropic's Claude Code
- **[codex](../reference/agents/codex.md)**: OpenAI's Codex CLI
- **[agy](../reference/agents/agy.md)**: Google's Antigravity CLI
- **[copilot](../reference/agents/copilot.md)**: GitHub's Copilot CLI
- **[kimi](../reference/agents/kimi.md)**: Moonshot AI's Kimi Code
- **[opencode](../reference/agents/opencode.md)**: the open source coding agent, for any model provider
- **[pi](../reference/agents/pi.md)**: Earendil's minimal coding agent, for any model provider
- **[qwen](../reference/agents/qwen.md)**: Alibaba's Qwen Code

Agents installed in one project share its container: each can read the others' sign-ins
and env, and reach the others' allowed domains
([security.md](../explanation/security.md#choose-what-you-hand-the-agent),
[config.md](../reference/config.md#agent-settings)).

## Enable an agent

Agents are installed at build time, in the project's committed `.pandora/Dockerfile`.
`pandora init` writes one line per known agent, each commented. **The line is the switch**:
uncommented, the agent is installed; commented, it isn't.

```dockerfile
FROM ghcr.io/andypondering/pandora:0.2

# Agents: uncomment an agent's line to install it, then run `pandora up`.
# RUN pandora-install agy:latest
RUN pandora-install claude:latest
# RUN pandora-install codex:latest
# RUN pandora-install copilot:latest
# RUN pandora-install kimi:latest
# RUN pandora-install opencode:latest
# RUN pandora-install pi:latest
# RUN pandora-install qwen:latest

# Extensions: uncomment a line to install it, then run `pandora up`.
# RUN pandora-install podman

# Project build steps
```

To add an agent later, uncomment its line and run `pandora up`. Projects with the same
lines share Docker's cached layers.

The argument is `<name>[:<version>]`, as Docker's `image:tag`:

| Line | Installs |
|---|---|
| `pandora-install claude:latest` | the latest release |
| `pandora-install claude:2.1.332` | that version, if the agent can pin |
| `pandora-install claude:stable` | a release channel, if the agent has them |
| `pandora-install claude` | what the agent's installer picks with no version |

Which versions each agent takes: its page. An unknown name, or a `:` with no version
after it (`claude:`), fails the build. The same command installs extensions
([images.md](../reference/images.md#extensions)).

## Sign in to an agent

The first run of an agent in a project asks you to sign in, as it would on your host. By
default, its sign-in and sessions are stored in per-project volumes, so they survive `stop`,
`down` and recreates, but not `down -v`. The domains of an agent's own sign-in are allowed
automatically; a provider or API-key endpoint you pick is yours to allow, as its page lists
([opencode](../reference/agents/opencode.md#choosing-a-provider),
[pi](../reference/agents/pi.md#choosing-a-provider), and API keys for
[claude](../reference/agents/claude.md#an-api-key-or-another-endpoint),
[kimi](../reference/agents/kimi.md#an-api-key-or-another-endpoint) and
[qwen](../reference/agents/qwen.md#an-api-key-or-another-endpoint)). You
sign in once **per project** ([why](../explanation/agents.md#why-you-sign-in-once-per-project)).

To sign in once across projects instead, use an env token (where the agent supports one),
set `auth = "shared"` in the agent's table (`[codex]`, in `~/.config/pandora/config.toml`)
for agents with a separable sign-in store, or override an agent's config directory with a
shared named volume via [`mounts`](../reference/config.md#mounts). Each agent's page lists
what it supports and any CLI-specific caveats.

Where an agent offers several ways in, they hand the agent more, in this order:

| Way in | What the agent holds |
|---|---|
| a sign-in in the project (the default) | a sign-in of its own, in the project's volume |
| an API key or token in [`env`](../reference/config.md#env), scoped to the agent's use | a key it can use from anywhere the firewall allows, until it expires or you revoke it |
| `<agent>.auth = "shared"` (where supported) | one shared store across projects: any project with it enabled can overwrite or delete the sign-in for the rest |
| a shared named volume at an agent's config dir ([`mounts`](../reference/config.md#mounts)) | one shared trust boundary across participating projects: sign-ins, sessions, trusted folders, hooks, MCP servers and plugins (keeps your host's agent dir separate) |
| a copy of your host's sign-in (such as copilot's `gh auth token`) | your host's session or your whole GitHub access; revoking it signs your host out too, and copies of rotating sign-ins break on refresh |

To share an agent's config directory across projects without mounting your host's folder,
override the agent's default path in `~/.config/pandora/config.toml` (written in full as
`/home/agent/...`, without `~`; each agent's page names its path and caveats). Use distinct
volume names to separate trust tiers (such as `work-agy` and `personal-agy`):

```toml
# ~/.config/pandora/config.toml
[agy]
mounts = ["type=volume,src=shared-agy,dst=/home/agent/.gemini"]
```

To opt a single project or named instance back out, override the same `dst` in
`.pandora/config.local.toml` (or `[instances.<name>]`):

```toml
# .pandora/config.local.toml
[agy]
mounts = ["type=tmpfs,dst=/home/agent/.gemini"]
```

- Set distinct [`dest`](../reference/config.md#dest) values for projects with the same
  directory name (or named instances of the same repo) so `/workspaces/<dest>` session and
  folder-trust paths do not collide.
- Keep per-project [`symlinks`](../reference/config.md#symlinks) into the shared directory
  consistent across projects sharing that volume, or conflicting targets overwrite or dangle.
- `pandora down -v` and `pandora move` leave user-named volumes intact; manage them with
  plain Docker volume commands.

Keep keys out of git: put them in your user config or the project's local file, not in the
project's `.pandora/config.toml`.

## Turn the permission prompts back on

Pandora runs agents with their skip-permissions args (each agent's page lists them;
[why](../explanation/agents.md#why-agents-run-without-permission-prompts)). To get the
prompts back, in your user config or the project's local file:

```toml
[claude]
skip_permissions = false
```

It applies from the next agent run.

## Use your own agent settings

Bring your own agent files: mount the folder that holds them, then link each file where the
agent looks for it, or pass it with an agent flag, in the agent's own table. Each agent's
page has a full example. For claude:

```toml
[claude]
mounts = ["type=bind,src=/path/to/claude,dst=/mnt/claude,readonly"]
symlinks = ["/mnt/claude/CLAUDE.md:~/.claude/CLAUDE.md"]
```

Then `pandora up`. An agent's `mounts`, [symlinks](../reference/config.md#symlinks) and
`firewall.allowlist` are merged into the top-level keys while the agent is installed in the
project's image, so one config can hold every agent's
([config.md](../reference/config.md#agent-settings)). An agent's `args` go before your own
on every run.

- **A folder of its own, never your host agent's dir** (`~/.claude`, `~/.copilot`,
  `~/.pi/agent`). That dir may hold your host's sign-in (each agent's page says where its
  sign-in lives), which a mount hands the agent even read-only. Agent settings also hold
  hooks, MCP servers and extensions: through a writable mount of it, the agent could plant
  code your host's agent runs
  ([`mounts`](../reference/config.md#mounts)).
- **Mount the folder, not each file.** A single-file mount keeps the file it saw at start: an
  editor that saves by writing a new file and renaming it leaves the container on the old
  content. Through a folder mount, edits on your host show up at once.
- **Link files into the agent's own dir, not over it.** The agent writes sessions and logs
  there, so link single files. A link path that is a real directory is refused. A whole
  folder can be linked where nothing exists: `"/mnt/tool:~/.config/tool"`.
- **A file the agent rewrites goes through a flag, not a link.** An agent that saves a file
  by writing a new one over it replaces your link with a copy
  ([agy's `settings.json`](../reference/agents/agy.md#your-agy-settings)).
- **`readonly`**: the agent can't change your host files; edit them on your host. Without
  it, the agent can write the files in that folder.
- The mount point is yours to pick; `/mnt/<name>` keeps clear of the image's own paths.
- When a new link or mount takes effect: [config.md](../reference/config.md#when-a-change-takes-effect).

## Tell your agent about its clone

Used to working in your checkout, an agent may treat `origin` as a remote git host or read
"behind `origin/main`" as yours to fix and ask you to pull, although the clone is its own
and `origin` is your repo on the host ([why](../explanation/git.md#how-agents-see-their-clone)).
Add this to the agent's instruction file (`AGENTS.md`, `CLAUDE.md`, ...), kept on your host
and linked in as [above](#use-your-own-agent-settings):

```markdown
## Git
- This workspace is an isolated clone; `origin` is the user's repo on the host, not a remote git host.
- The user fetches your local branches for review; pushing to `origin` only triggers their fetch into `pandora/*`.
- Differences between local branches and `origin/*` are expected during review; don't treat them as errors or ask the user to pull (only you can update this clone).

## Session start (do this first, before any skill or task)
1. `git fetch origin`
2. For each local branch with an `origin/<name>` counterpart:
   - Skip it if another worktree has it checked out.
   - If it has uncommitted tracked changes or commits not on origin, stop and ask.
   - Otherwise move it to `origin/<name>` (`reset --hard` if checked out here, else `branch -f`).
   Untracked files don't count as changes.
```

- The agent updates its own branches and asks only when that would drop work: its own
  commits or uncommitted changes.
- The agent's `git fetch origin` reaches your repo only during a session
  ([explanation/git.md](../explanation/git.md#the-agents-origin)), which is when the agent
  reads its instructions.
- "Another worktree" means a worktree in the agent's clone, not one of yours.

## Work with other repos in the project

With `repos` ([multi-repo.md](multi-repo.md)), the agent starts in the primary's clone.
What each agent loads from the other clones is its own behaviour; Pandora passes nothing
extra:

| | from a repo inside the start dir | from a repo beside it |
|---|---|---|
| **claude** | its `CLAUDE.md`, `AGENTS.md` and skills once Claude reads a file there (the Read tool, not `cat`); never its settings, hooks or `.mcp.json` | with `--add-dir`: its skills, commands and subagents; its `CLAUDE.md` only with `CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD=1` |
| **codex** | nothing: instructions and `.codex/` load from the project root down to the start dir, once | nothing: `--add-dir` grants write access only |
| **agy** | nothing: `AGENTS.md` and `.agents/` load from the start dir up to its repo root | with `--add-dir`: its `.agents/` config, but agy's shell then runs in the folder that sorts first |

To work with all of a repo's own config, start the agent there: Claude's `/cd <path>` moves
the session and loads that repo's settings, hooks and MCP servers; Codex takes
`pandora codex --cd /workspaces/<dest>`. What every agent loads is the start dir's:
shared instructions belong in the primary, a thin parent's `CLAUDE.md` or `AGENTS.md`.

## Update an agent

Agents update only by rebuilding the project image
([why](../explanation/agents.md#why-agents-update-only-by-a-rebuild)):

```sh
pandora build --no-cache    # reinstalls every layer, the agent at its latest release
pandora up                  # sees the new image and asks to recreate the agent container
```

An unchanged install line needs `--no-cache` to reinstall. To pin a version instead, write
it on the line (`claude:2.1.332`), if the agent supports it; a changed line rebuilds without
`--no-cache`. Recreating keeps the volumes: sign-in and sessions stay.

codex, copilot, kimi, opencode, pi and qwen install from GitHub: the build asks GitHub's API
for the release, which allows 60 unauthenticated requests an hour per address; past that,
the build fails with `GitHub's API refused (HTTP 403)`: build again later.

For codex, kimi and qwen, also use the update setting their pages recommend: they have no
env switch Pandora could set.
