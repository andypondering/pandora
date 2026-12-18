# claude

Anthropic's Claude Code, run by Pandora as `pandora claude`. Tasks the same for every
agent (other repos, an instruction for working in a clone):
[how-to/agents.md](../../how-to/agents.md).

## Enabling claude

Uncomment its line in `.pandora/Dockerfile`, then run `pandora up`:

```dockerfile
RUN pandora-install claude:latest
```

| Line | Installs |
|---|---|
| `pandora-install claude:latest` | the latest release |
| `pandora-install claude:stable` | Anthropic's stable channel |
| `pandora-install claude:2.1.332` | that release; older releases stay available |
| `pandora-install claude` | the latest release |

Installs the standalone native build (no Node.js needed). Requires a glibc-based image
(musl-based images are refused; Pandora's base images use glibc).

## Signing in

```sh
pandora claude
```

The first run in a project asks you to sign in, as on your host. You sign in once **per
project**: claude's sign-in, sessions and settings live in a project volume at `~/.claude`
(including `.claude.json` for preferences, trusted folders and MCP servers), which survives
`stop`, `down` and recreates, but not `down -v`.

The firewall allows claude's runtime domains automatically: `api.anthropic.com`, which also
serves token refresh, and `platform.claude.com`, the sign-in's token exchange. Claude's
telemetry hosts stay blocked and show up in `pandora logs`. If a sign-in ever fails, look
in `pandora logs` first.

### Sign in once across projects

Pass a subscription OAuth token via [`env`](../config.md#env): run `claude setup-token` on
your host to create a 1-year token, export it as `CLAUDE_CODE_OAUTH_TOKEN`, and list the
name in `~/.config/pandora/config.toml` (or `.pandora/config.local.toml`):

```toml
env = ["CLAUDE_CODE_OAUTH_TOKEN"]
```

A bare name takes your shell's value. The token lasts one year and overrides a stored
`/login` sign-in; it does not support Remote Control or `claude.ai` connectors, and
`claude --bare` ignores it. Non-interactive runs (`pandora claude -p "..."`) work on an
empty `~/.claude` without prompting; interactive `pandora claude` skips login while still
showing the one-time theme picker, security notes, and folder-trust prompt per project.
The agent can read the token and use it from anywhere the firewall allows until it expires
or you revoke it ([`env`](../config.md#env)).

`[claude] auth = "shared"` is not supported: claude stores `.credentials.json` at the root
of `~/.claude` and replaces the file on token refresh (breaking a symlink), while
`CLAUDE_CONFIG_DIR` moves settings, hooks, plugins and sessions together.

To share a `/login` sign-in across projects (including Remote Control and `claude.ai`
connectors, which `setup-token` omits), mount a shared named volume over
`/home/agent/.claude` in `[claude] mounts`
([how-to/agents.md](../../how-to/agents.md#sign-in-to-an-agent)). This merges
participating projects into one trust boundary (`hooks`, MCP servers, plugins, `.claude.json`
and writable sign-in); claude's single-use OAuth refresh tokens can still race under
concurrent containers, `.claude.json` rewrites can contend, and identically named clones
under `/workspaces/<dest>` collide on `projects/` and folder trust
([`mounts`](../config.md#mounts)).

### An API key or another endpoint

Instead of signing in, claude can use an API key, or any Anthropic-compatible API: pass its
env, and allow its host, in your user config or the project's local file:

| API | env | allow |
|---|---|---|
| Anthropic | `ANTHROPIC_API_KEY` | nothing more: `api.anthropic.com` is allowed |
| DeepSeek | `ANTHROPIC_BASE_URL=https://api.deepseek.com/anthropic`, `ANTHROPIC_AUTH_TOKEN` | `api.deepseek.com` |

```toml
env = ["ANTHROPIC_BASE_URL=https://api.deepseek.com/anthropic", "ANTHROPIC_AUTH_TOKEN"]

[claude]
firewall.allowlist = ["api.deepseek.com"]
```

A bare name takes your shell's value. A key in env is readable by the agent, which can use
it from anywhere the firewall allows until you revoke it ([`env`](../config.md#env)): use
one made for this use. A provider's docs name its model env vars (`ANTHROPIC_MODEL` and
others), set the same way.

## Permission prompts

Pandora runs claude with `--dangerously-skip-permissions`. Before it obeys the flag, claude
shows a warning once and asks you to accept it. Your answer is saved as
`"skipDangerousModePermissionPrompt": true` in `~/.claude/settings.json`, in the project's
volume, so each project asks once.

**If you bring your own `settings.json`** (below), put that key in it: then claude never asks,
and never needs to write to your file. The same goes for a `--settings` you pass to claude:
claude keeps only the last `--settings` it is given, whole.

To get the prompts back, in your user config or the project's local file:

```toml
[claude]
skip_permissions = false
```

It applies from the next run.

## Your claude settings

Keep your files in a folder on your host:

```
/path/to/claude
├── CLAUDE.md        # claude's global instructions
└── settings.json    # claude's user settings, with "skipDangerousModePermissionPrompt": true
```

In your user config (every project) or the project's local file, in the `[claude]`
table; replace `/path/to/claude`.

```toml
[claude]
mounts = ["type=bind,src=/path/to/claude,dst=/mnt/claude,readonly"]
symlinks = [
  "/mnt/claude/CLAUDE.md:~/.claude/CLAUDE.md",
  "/mnt/claude/settings.json:~/.claude/settings.json",
]
```

Then `pandora up`. It creates the container with the mount and makes the
[links](../config.md#symlinks): in the agent container, `~/.claude/CLAUDE.md` points at
`/mnt/claude/CLAUDE.md`, which is your host's `/path/to/claude/CLAUDE.md`. claude's `mounts`
and `symlinks` are merged into the top-level keys while claude is installed in the project's
image.

- **A folder of its own, never your host's `~/.claude`.** That holds your host's sign-in,
  which a mount hands the agent even read-only, and your hooks and plugins: through a
  writable mount, the agent could plant commands your host's claude runs
  ([`mounts`](../config.md#mounts)).
- **Instructions only as `CLAUDE.md`**: claude doesn't read an `AGENTS.md` in `~/.claude`.
  To share one with other agents, link it as `~/.claude/CLAUDE.md`.
- **Mount the folder, not each file**
  ([why](../../how-to/agents.md#use-your-own-agent-settings)).
- **Link files into `~/.claude`, not over it.** claude writes sessions and logs there. A
  link path that is a real directory is refused.
- **`readonly`**: claude can't change your host files; edit them on your host. Drop
  `readonly` and claude can write them.
- `args` in `[claude]` adds flags before your own on every `pandora claude`:
  `args = ["--model", "opus"]`.
- When a new link or mount takes effect: [config.md](../config.md#when-a-change-takes-effect).

## Updating claude

**Self-update is off, and not supported.** Pandora disables updates (`claude update`
prints "Updates are disabled by your administrator"); updates come only by rebuilding
([why](../../explanation/agents.md#why-agents-update-only-by-a-rebuild)).

**To update claude**, rebuild a `claude:latest` or `claude:stable` line, or change the
pinned version on it:

```sh
pandora exec claude --version  # the version in the container
pandora build --no-cache       # for latest or stable; a changed pin needs no --no-cache
pandora up                     # asks to recreate the agent container
```

Builds run without the firewall, so `downloads.claude.ai` needs no allowlist entry.
`--no-cache` and what a rebuild keeps: [agents.md](../../how-to/agents.md#update-an-agent).
