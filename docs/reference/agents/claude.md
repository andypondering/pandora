# claude

Anthropic's Claude Code, run by Pandora as `pandora claude`. What is the same for every
agent: [agents.md](../../how-to/agents.md).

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

The install is the native build (no Node), as Anthropic's installer fetches it, without its
`claude install` step, to `/usr/local/bin/claude`: outside `$HOME`, so neither the agent
nor a home volume can replace it. Pandora checks more than Anthropic's installer does: the
release manifest's PGP signature against Anthropic's release key (fingerprint
`31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE`, as in Claude Code's setup docs), that the
manifest is for the version asked, then the binary's sha256 from it. The install refuses a
musl-based image; Pandora's base images use glibc.

## Signing in

```sh
pandora claude
```

The first run in a project asks you to sign in, as on your host. You sign in once **per
project**: claude's sign-in, sessions and settings live in the project's volume
`pandora-<key>-claude-config` at `~/.claude`, which survives `stop`, `down` and recreates,
but not `down -v`. Pandora sets `CLAUDE_CONFIG_DIR=/home/agent/.claude`, so claude keeps
`.claude.json` (your preferences, trusted folders, MCP servers) in that volume too, rather
than in `~`, where a recreate would lose it.

The firewall allows claude's runtime domains automatically: `api.anthropic.com`, which also
serves token refresh, and `platform.claude.com`, the sign-in's token exchange. Claude's
telemetry hosts stay blocked and show up in `pandora logs`. If a sign-in ever fails, look
in `pandora logs` first.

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

A bare name takes your shell's value ([`env`](../config.md#env)). The env is set for the
whole agent container, so every agent in it sees it. A provider's docs name its model env
vars (`ANTHROPIC_MODEL` and others), set the same way.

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

Then `pandora up`. It creates the container with the mount and makes the links: in the
agent container, `~/.claude/CLAUDE.md` points at `/mnt/claude/CLAUDE.md`, which is your
host's `/path/to/claude/CLAUDE.md`. `symlinks` is shorthand for a short `ln -s` script `up`
runs; [config.md](../config.md#symlinks) shows it. claude's `mounts` and `symlinks` are
merged into the top-level keys while claude is installed in the project's image.

- **Instructions only as `CLAUDE.md`**: claude doesn't read an `AGENTS.md` in `~/.claude`.
  To share one with other agents, link it as `~/.claude/CLAUDE.md`.
- **Mount the folder, not each file.** A single-file mount keeps the file it saw at start: an
  editor that saves by writing a new file and renaming it leaves the container on the old
  content. Through a folder mount, edits on your host show up at once.
- **Link files into `~/.claude`, not over it.** claude writes sessions and logs there. A
  link path that is a real directory is refused.
- **`readonly`**: claude can't change your host files; edit them on your host. Drop
  `readonly` and claude can write them.
- `args` in `[claude]` adds flags before your own on every `pandora claude`:
  `args = ["--model", "opus"]`.
- A link added later only needs `pandora up`; a new mount needs `up` to recreate the agent
  container (it asks).

## Updating claude

**Self-update is off, and not supported.** Pandora sets `DISABLE_AUTOUPDATER=1` (no
background updates) and `DISABLE_UPDATES=1`: `claude update` prints "Updates are disabled by
your administrator" and changes nothing. Without the second, `claude update` would install
a copy in `~/.local` that never runs, yet report success. Why updates come only by
rebuilding: [self-update.md](../../explanation/self-update.md).

**To update claude**, rebuild a `claude:latest` or `claude:stable` line, or change the
pinned version on it:

```sh
pandora exec claude --version  # the version in the container
pandora build --no-cache       # for latest or stable; a changed pin needs no --no-cache
pandora up                     # asks to recreate the agent container
```

`--no-cache` is needed because Docker caches the install line as written: the same line
never reinstalls. Recreating keeps the volume: sign-in and sessions stay. Builds run
without the firewall, so `downloads.claude.ai` needs no allowlist entry.
