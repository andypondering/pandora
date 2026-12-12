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
| `pandora-install-agent codex:0.177.3` | that release, from 0.155.0 (the first signed one) |
| `pandora-install-agent codex` | the latest release |

The install takes the release's package from GitHub, as OpenAI's installer does, and checks
it the same way: the package's sha256 against the release's `codex-package_SHA256SUMS`, and
that list's sha256 against the digest GitHub's release API gives. It skips the installer's
per-user install: the package goes to `/usr/local/lib/codex`, linked as
`/usr/local/bin/codex`, root-owned and outside `$HOME`, so neither the agent nor a home
volume can replace it. The builds are static (musl), so any base image runs them.

The install also checks the package's cosign signature, which OpenAI's installer doesn't: it
must come from codex's release workflow (`.github/workflows/rust-release.yml`) for that
release's tag. Releases before 0.155.0 carry no signature, so the build refuses them. `cosign`
is needed only for the check: if the image has none, the install adds the distro's package
(apt or pacman) and removes it in the same step, so the image gains nothing. On another
distro, install `cosign` in `.pandora/Dockerfile` before the install line.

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
`persistent.oaistatic.com` stay blocked and show up in `pandora logs`.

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
├── config.toml      # your codex settings
└── AGENTS.md        # codex's global instructions
```

In your machine config (every project) or the project's local file, in the `[codex]`
table; the config files `pandora init` writes hold this example, commented out under
`[codex]`: uncomment it and replace `/path/to/codex`.

```toml
[codex]
mounts = ["type=bind,src=/path/to/codex,dst=/mnt/codex,readonly"]
links = [
  "/mnt/codex/config.toml:/etc/codex/config.toml",
  "/mnt/codex/AGENTS.md:~/.codex/AGENTS.md",
]
```

Then `pandora up`. It creates the container with the mount and makes the links: your
`config.toml` is codex's system config, `/etc/codex/config.toml`, and `~/.codex/AGENTS.md`
points at your `AGENTS.md`. Pandora's image leaves `/etc/codex` empty for this link. The
general rules (mount the folder, link single files, adding later):
[agents.md](../agents.md#your-agent-settings).

- **Why the system config, not a link at `~/.codex/config.toml`**: codex saves to its user
  config (`codex features`, some choices in the TUI), and saves through a link: a `readonly`
  mount makes the save fail, a writable one has codex rewrite your host file. It never
  writes its system config, so your file stays as you wrote it.
- **codex's saves still work**: they go to `~/.codex/config.toml` in the project's volume,
  which overrides your file key by key. Clear a key there to get yours back.
- `args` in `[codex]` adds flags before your own on every `pandora codex`:
  `args = ["-c", "model_reasoning_effort=high"]`.

### Recommended settings

```toml
check_for_update_on_startup = false

[analytics]
enabled = false
```

- **`check_for_update_on_startup = false`**: codex updates in Pandora only by a rebuild
  (below). Its startup check asks GitHub for a newer release: blocked by the firewall unless
  your allowlist has GitHub, and if it gets through, it shows a banner for an update codex
  can't install in Pandora.
- **`enabled = false` under `[analytics]`**: turns off codex's usage metrics. They go to
  `ab.chatgpt.com`, which the firewall blocks: each try is noise in `pandora logs`. Allowing
  that host instead sends OpenAI usage data from the container.

## Updating codex

**Self-update is not supported.** Updates come by rebuilding the image; why:
[self-update.md](../self-update.md). Turn codex's update check off (above): it can only
announce updates.

**To update codex**, rebuild a `codex:latest` line, or change the pinned version on it:

```sh
pandora exec codex --version  # the version in the container
pandora build --no-cache      # for latest; a changed pin needs no --no-cache
pandora up                    # asks to recreate the agent container
```

`--no-cache` is needed because Docker caches the install line as written: the same line
never reinstalls. Recreating keeps the volume: sign-in and sessions stay. Builds run without
the firewall, so GitHub needs no allowlist entry. The build asks GitHub's API for the
release, which allows 60 unauthenticated requests an hour per address; past that, the build
fails with `GitHub's API refused (HTTP 403)`: build again later.
