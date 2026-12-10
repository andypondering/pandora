# Agents

Pandora ships agent definitions; each installed one becomes a command (`pandora agy`).
Supported so far: **agy**, Google's Antigravity CLI.

## Enabling an agent

Agents are installed at build time, in the project's committed `.pandora/Dockerfile`.
`pandora init` writes one line per known agent, uncommented for those in your machine
config's `agents`. **The line is the switch**: uncommented, the agent is installed;
commented, it isn't.

```dockerfile
FROM pandora:1

# Agents: uncomment an agent's line to install it, then run `pandora up`.
RUN pandora-install-agent agy:latest

# Project build steps
```

To add an agent later, uncomment its line and run `pandora up`. Projects with the same
lines share Docker's cached layers.

The argument is `<name>[:<version>]`, as Docker's `image:tag`:

| Line | Installs |
|---|---|
| `pandora-install-agent agy:latest` | the latest release |
| `pandora-install-agent <name>:1.2.3` | that version, for an agent that can pin (not agy) |
| `pandora-install-agent agy` | what the agent's installer picks with no version (agy: its latest release) |

An unknown agent name, or a `:` with no version after it (`agy:`), fails the build.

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

Agents in Pandora are updated by rebuilding the project image, never by updating
themselves. Each agent definition turns the agent's self-update off where the agent has a
switch for it (agy: [below](#updating-agy)).

```sh
pandora build --no-cache    # reinstalls every layer, the agent at its latest release
pandora up                  # sees the new image and asks to recreate the agent container
```

`--no-cache` is needed because Docker caches the install line as written: the same line
never reinstalls. To pin a version instead, write it on the line (`name:version`), if the
agent supports it. A changed line rebuilds from that line on, as any Dockerfile change.
Recreating keeps the volumes: sign-in and sessions stay.

## agy notes

- **Install**: as Google's installer does (release manifest, sha512 check), without its
  shell rc edits, to `/usr/local/bin/agy`: outside `$HOME`, so neither the agent nor a home
  volume can replace it.
- **No pinning**: agy's manifest names only the latest release. Use `agy:latest`.
  A version (`agy:1.5.27`) works only while it is the latest: it fails to build once agy has
  released a newer one (at the first build not served from Docker's cache).
- **Firewall**: agy's runtime domains are allowed automatically: `cloudcode-pa.googleapis.com`
  (its service and its telemetry; telemetry can't be blocked on its own),
  `oauth2.googleapis.com` and `www.googleapis.com` (Google sign-in).
- **Volumes**: `pandora-<key>-agy-config` at `~/.gemini` (settings, sessions) and
  `pandora-<key>-agy-auth` at `~/.config/antigravity`, where sign-in is stored when no keyring
  is available, as in the container.

### Updating agy

**Self-update is off, and not supported.** Pandora sets `AGY_CLI_DISABLE_AUTO_UPDATE=true`.
Setting it back to `false` changes nothing: agy's updater first checks that it can write to
the folder its binary is in, finds `/usr/local/bin` owned by root, logs "Directory
/usr/local/bin is not fully accessible ... skipping update" and stops. `agy update` fails
the same way. Making it work would cost more than it gives:

- **The agent could plant commands.** The updater needs `/usr/local/bin` writable, and that
  folder comes before `/usr/bin` in every user's `PATH`. The agent could put its own `git` or
  `apt-get` there, run when you or Pandora call them by name: in your root shell
  (`pandora exec --privileged -u root`, [dev-env.md](dev-env.md#system-packages-and-root)),
  or as the `git-upload-pack` that `git fetch pandora` talks to.
- **Its download host is an open door.** agy's releases come from `storage.googleapis.com`,
  which is Google Cloud Storage for everyone: allowlisted, it would let the agent upload
  your code to any bucket.
- **What runs would no longer be what you built.** The build checks agy's download against
  its release's sha512; a self-update replaces it later, out of sight of `pandora up` and of
  your teammates' images.

**To update agy**, rebuild:

```sh
pandora exec agy --version  # the version in the container
pandora build --no-cache    # installs agy's latest release
pandora up                  # asks to recreate the agent container
```

agy can't be pinned (above), so a rebuild always gets its latest release. Builds run
without the firewall, so the release host and `storage.googleapis.com` need no allowlist
entry.

## How a definition is built

Definitions are data, in `src/pandora/data/agents/<name>/`:

| File | Holds |
|---|---|
| `agent.toml` | `command`, the `skip_permissions` flag, `[env]`, `[volumes]` (name -> path in the container) |
| `install.sh` | run as root at image build with the version: `install.sh <version\|latest>` |
| `allowlist` | runtime domains, one per line; read on the host, never in the image |
| `config-env.toml`, `config-firewall.toml`, `config-section.toml` | optional commented snippets `init` adds to the generated config files |

Adding an agent to Pandora means adding such a directory; the CLI needs no change.
