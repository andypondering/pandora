# codex

OpenAI's Codex CLI, run by Pandora as `pandora codex`. What is the same for every agent:
[agents.md](../agents.md).

## Enabling codex

Uncomment its line in `.pandora/Dockerfile` (`pandora init` already did if your machine
config's `init.agents` names `codex`), then run `pandora up`:

```dockerfile
RUN pandora-install-agent codex:latest
```

| Line | Installs |
|---|---|
| `pandora-install-agent codex:latest` | the latest release |
| `pandora-install-agent codex:0.177.3` | that release; older releases stay available |
| `pandora-install-agent codex` | the latest release |

The install takes the release's package from GitHub, as OpenAI's installer does, and checks
it the same way: the package's sha256 against the release's `codex-package_SHA256SUMS`, and
that list's sha256 against the digest GitHub's release API gives. It skips the installer's
per-user install: the package goes to `/usr/local/lib/codex`, linked as
`/usr/local/bin/codex`, root-owned and outside `$HOME`, so neither the agent nor a home
volume can replace it. The builds are static (musl), so any base image runs them.

The release packages also carry a cosign signature, which Pandora does not check yet: it
would need `cosign` in the image. OpenAI's installer doesn't check it either.

## Signing in

```sh
pandora codex
```

The first run in a project asks you to sign in. You sign in once **per project**: codex's
sign-in (`auth.json`), sessions and settings live in the project's volume
`pandora-<key>-codex-config` at `~/.codex`, which survives `stop`, `down` and recreates, but
not `down -v`.

**Choose "Sign in with Device Code"**, or run `pandora codex login --device-auth`. Device
code sign-in is in beta: first enable it in your ChatGPT security settings (a workspace
admin enables it for a workspace). The default browser sign-in doesn't work in Pandora: it
sends your browser back to `localhost:1455`, a port inside the agent's container that your
host's browser can't reach.

Other ways in:

- **Copy a sign-in from your host**: `pandora cp ~/.codex/auth.json :/home/agent/.codex/auth.json`.
  It holds your tokens: treat it as a password.
- **An API key**: `OPENAI_API_KEY` (or `CODEX_API_KEY`) in the project's env, or
  `pandora codex login --with-api-key`, which reads the key from stdin.

The firewall allows codex's runtime domains automatically: `chatgpt.com` (models, with a
ChatGPT sign-in), `auth.openai.com` (sign-in and token refresh) and `api.openai.com` (an API
key's requests). Its metrics host `ab.chatgpt.com` and the TUI's optional pet sprites on
`persistent.oaistatic.com` stay blocked and show up in `pandora blocked`.

## Permission prompts

Pandora runs codex with `--dangerously-bypass-approvals-and-sandbox`: no approval prompts
and no codex sandbox. The container is the sandbox; codex's own (bubblewrap, which needs user
namespaces) can't run in it anyway.

To get the prompts back, in your machine config or the project's local file:

```toml
[codex]
skip_permissions = false
```

It applies from the next run. codex then uses its own defaults, sandbox included, which may
fail in the container: pass `--sandbox danger-full-access` too (`args`, below) to keep the
prompts without the sandbox.

## Your codex settings

Keep your files in a folder on your host:

```
/path/to/codex
└── AGENTS.md        # codex's global instructions
```

In your machine config (every project) or the project's local file, in the `[codex]`
table; the config files `pandora init` writes hold this example, commented out under
`[codex]`: uncomment it and replace `/path/to/codex`.

```toml
[codex]
mounts = ["type=bind,src=/path/to/codex,dst=/mnt/codex,readonly"]
links = ["/mnt/codex/AGENTS.md:~/.codex/AGENTS.md"]
```

Then `pandora up`. It creates the container with the mount and makes the link: in the
agent container, `~/.codex/AGENTS.md` points at `/mnt/codex/AGENTS.md`, which is your host's
`/path/to/codex/AGENTS.md`. The general rules (mount the folder, link single files, adding
later): [agents.md](../agents.md#your-agent-settings).

- **`config.toml`** can be linked too (`"/mnt/codex/config.toml:~/.codex/config.toml"`), but
  codex saves to it (`codex features`, some choices in the TUI). It saves through the link,
  writing a new file next to your host file: through a `readonly` mount that save fails with
  an error (your file and the link stay); through a writable mount codex rewrites your host
  file, with mode 600. Otherwise keep `config.toml` in the volume and pass single settings
  with `args`: `args = ["-c", "model_reasoning_effort=high"]`.
- `args` in `[codex]` adds flags before your own on every `pandora codex`.

## Updating codex

**Self-update is off, and not supported.** Pandora's image writes `/etc/codex/config.toml`,
codex's system-wide defaults:

```toml
check_for_update_on_startup = false

[analytics]
enabled = false
```

The first stops codex's startup check for a newer release (on GitHub, blocked unless your
allowlist has it), and with it the banner for an update only a rebuild can install. The
second turns off codex's usage metrics, which the firewall blocks anyway. Both are the lowest layer of codex's config: your own `config.toml` overrides
them. Why updates come only by rebuilding: [self-update.md](../self-update.md).

**To update codex**, rebuild a `codex:latest` line, or change the pinned version on it:

```sh
pandora exec codex --version  # the version in the container
pandora build --no-cache      # for latest; a changed pin needs no --no-cache
pandora up                    # asks to recreate the agent container
```

`--no-cache` is needed because Docker caches the install line as written: the same line
never reinstalls. Recreating keeps the volume: sign-in and sessions stay. Builds run without
the firewall, so GitHub needs no allowlist entry. The build asks GitHub's API for the
release, which allows 60 unauthenticated requests an hour per address.
