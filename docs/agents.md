# Agents

Pandora ships agent definitions; each installed one becomes a command (`pandora agy`).
Supported so far: **agy**, Google's Antigravity CLI.

## Enabling an agent

Agents are installed at build time, in the project's committed `.pandora/Dockerfile`.
`pandora init` writes one commented block per known agent, uncommented for those in your
machine config's `agents`:

```dockerfile
FROM pandora:1

# Agents: uncomment to install.
ARG PANDORA_AGENT_AGY_VERSION=latest
RUN pandora-install-agent agy "$PANDORA_AGENT_AGY_VERSION"

# Project build steps
```

To add an agent later, uncomment its two lines and run `pandora up`. Projects with the same
lines share Docker's cached layers.

`pandora-install-agent` records each installed agent in the image; Pandora reads that list
to know which agent commands to allow, which volumes to mount and which domains to allow.

## Signing in

The first run of an agent in a project asks you to sign in, as it would on your host. Its
sign-in and sessions are stored in per-project volumes, so they survive `stop`, `down` and
recreates, but not `down -v`.

You sign in once **per project**: agents keep session data by directory, and per-project
volumes keep one project's sessions out of another's container.

## Permission prompts

Pandora runs agents with their skip-permissions flag (agy: `--dangerously-skip-permissions`):
that is its point. To get the prompts back, in your machine config or the project's local
file:

```toml
[agy]
skip_permissions = false
```

It applies from the next agent run.

## Updates

Pandora turns agents' self-update off (agy: `AGY_CLI_DISABLE_AUTO_UPDATE=true`): the
updater's hosts are not in the allowlist, and the agent is updated by rebuilding the image.

To update, rebuild:

```sh
pandora build --no-cache    # reinstalls every layer, the agent at its latest release
pandora up                  # sees the new image and asks to recreate the agent container
```

`--no-cache` is needed because the install layer reads `latest`, which Docker caches as-is.
To pin a version instead, set the `ARG` in `.pandora/Dockerfile`, if the agent supports it.

### Turning agy's self-update back on

Your env comes after the agent definition's, so it wins. In your machine config or local
file:

```toml
env = ["AGY_CLI_DISABLE_AUTO_UPDATE=false"]

[firewall]
allowlist = [
    "antigravity-cli-auto-updater-974169037036.us-central1.run.app",
    "storage.googleapis.com",
]
```

agy is installed root-owned at `/usr/local/bin/agy`, and the agent runs as user `agent`.
Whether agy's updater can replace it is untested.

## agy notes

- **Install**: as Google's installer does (release manifest, sha512 check), without its
  shell rc edits, to `/usr/local/bin/agy`: outside `$HOME`, so neither the agent nor a home
  volume can replace it.
- **No pinning**: agy's manifest names only the latest release. A pinned version fails to
  build once agy has released a newer one (at the first build not served from Docker's
  cache); set it to `latest` or the new version.
- **Firewall**: agy's runtime domains are allowed automatically: `cloudcode-pa.googleapis.com`
  (its service and its telemetry; telemetry can't be blocked on its own),
  `oauth2.googleapis.com` and `www.googleapis.com` (Google sign-in).
- **Volumes**: `pandora-<key>-agy-config` at `~/.gemini` (settings, sessions) and
  `pandora-<key>-agy-auth` at `~/.config/antigravity`, where sign-in is stored when no keyring
  is available, as in the container.

## How a definition is built

Definitions are data, in `src/pandora/data/agents/<name>/`:

| File | Holds |
|---|---|
| `agent.toml` | `command`, the `skip_permissions` flag, `[env]`, `[volumes]` (name -> path in the container) |
| `install.sh` | run as root at image build with the version: `install.sh <version\|latest>` |
| `allowlist` | runtime domains, one per line; read on the host, never in the image |
| `config-env.toml`, `config-firewall.toml`, `config-section.toml` | optional commented snippets `init` adds to the generated config files |

Adding an agent to Pandora means adding such a directory; the CLI needs no change.
