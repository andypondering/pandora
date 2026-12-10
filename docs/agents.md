# Agents

Pandora ships agent definitions; each installed one becomes a command (`pandora claude`).
Supported so far: **claude**, Anthropic's Claude Code, and **agy**, Google's Antigravity
CLI.

## Enabling an agent

Agents are installed at build time, in the project's committed `.pandora/Dockerfile`.
`pandora init` writes one line per known agent, uncommented for those in your machine
config's `agents`. **The line is the switch**: uncommented, the agent is installed;
commented, it isn't.

```dockerfile
FROM pandora:1

# Agents: uncomment an agent's line to install it, then run `pandora up`.
# RUN pandora-install-agent agy:latest
RUN pandora-install-agent claude:latest

# Project build steps
```

To add an agent later, uncomment its line and run `pandora up`. Projects with the same
lines share Docker's cached layers.

The argument is `<name>[:<version>]`, as Docker's `image:tag`:

| Line | Installs |
|---|---|
| `pandora-install-agent claude:latest` | the latest release |
| `pandora-install-agent claude:2.1.332` | that version, for an agent that can pin (claude; not agy) |
| `pandora-install-agent claude:stable` | a release channel the agent names (claude: `stable`) |
| `pandora-install-agent claude` | what the agent's installer picks with no version (claude, agy: the latest release) |

An unknown agent name, or a `:` with no version after it (`claude:`), fails the build.

`pandora-install-agent` records each installed agent in the image; Pandora reads that list
to know which agent commands to allow, which volumes to mount and which domains to allow.

## Signing in

The first run of an agent in a project asks you to sign in, as it would on your host. Its
sign-in and sessions are stored in per-project volumes, so they survive `stop`, `down` and
recreates, but not `down -v`.

You sign in once **per project**: agents keep session data by directory, and per-project
volumes keep one project's sessions out of another's container.

## Permission prompts

Pandora runs agents with their skip-permissions flag: that is its point.

| Agent | Skip args |
|---|---|
| claude | `--dangerously-skip-permissions --settings '{"skipDangerousModePermissionPrompt":true}'` (the setting skips the warning claude shows before it obeys the flag) |
| agy | `--dangerously-skip-permissions` |

To get the prompts back, in your machine config or the project's local file:

```toml
claude.skip_permissions = false
```

It applies from the next agent run.

## Your agent settings

Bring your own agent files: mount them, then link each one where the agent looks for it,
or pass it with an agent flag. The config files `pandora init` writes hold an example for
each agent, commented out: uncomment it and replace the `/path/to/...`.

### claude

Keep your files in a folder on your host:

```
/path/to/claude
├── CLAUDE.md        # claude's global instructions
└── settings.json    # claude's user settings
```

In your machine config (every project) or the project's local file:

```toml
mounts = ["type=bind,src=/path/to/claude,dst=/mnt/claude,readonly"]
links = [
  "/mnt/claude/CLAUDE.md:~/.claude/CLAUDE.md",
  "/mnt/claude/settings.json:~/.claude/settings.json",
]
```

Then `pandora up`. It creates the container with the mount and makes the links: in the
agent container, `~/.claude/CLAUDE.md` points at `/mnt/claude/CLAUDE.md`, which is your
host's `/path/to/claude/CLAUDE.md`. `links` is shorthand for a short `ln -s` script `up`
runs; [config.md](config.md#links) shows it.

claude reads instructions in `~/.claude` only as `CLAUDE.md`: to share an `AGENTS.md` with
other agents, link it as `~/.claude/CLAUDE.md`.

### agy

Keep your files in a folder on your host:

```
/path/to/agy
├── AGENTS.md        # agy's global rules
└── settings.json    # agy's settings
```

In your machine config (every project) or the project's local file:

```toml
mounts = ["type=bind,src=/path/to/agy,dst=/mnt/agy,readonly"]
links = ["/mnt/agy/AGENTS.md:~/.gemini/AGENTS.md"]
agy.args = ["--settings", "/mnt/agy/settings.json"]
```

Then `pandora up`. It creates the container with the mount and makes the link: in the
agent container, `~/.gemini/AGENTS.md` points at `/mnt/agy/AGENTS.md`, which is your host's
`/path/to/agy/AGENTS.md`. `links` is shorthand for a short `ln -s` script `up` runs;
[config.md](config.md#links) shows it. `args` go before your own on every `pandora agy`.

**`settings.json` goes through `--settings`, not a link.** agy saves its settings (`/config`
changes, the folders you trust) to `~/.gemini/antigravity-cli/settings.json` by writing a
new file over it, which would replace a link with a copy and cut it off from your file.
With `--settings`, agy keeps its own file, saved in its volume, and applies yours on top at
every run without ever writing it. Each key in your file replaces agy's whole value for
that key (a `statusLine` of yours replaces agy's, not merged). A missing file or bad JSON
stops agy with an error. Running `agy` by hand inside the container skips your settings.

### For every agent

- **Mount the folder, not each file.** A single-file mount keeps the file it saw at start: an
  editor that saves by writing a new file and renaming it leaves the container on the old
  content. Through a folder mount, edits on your host show up at once.
- **Link files into the agent's own dir, not over it.** The agent writes sessions and logs
  there (`~/.claude`, `~/.gemini/antigravity-cli/`), so link single files. A link path that
  is a real directory is refused. A whole folder can be linked where nothing is yet:
  `"/mnt/tool:~/.config/tool"`.
- **`readonly`**: the agent can't change your host files; edit them on your host. Drop
  `readonly` and the agent can write those host files.
- The mount point is yours to pick; `/mnt/<name>` keeps clear of the image's own paths.
- A link added later only needs `pandora up`; a new mount needs `up` to recreate the agent
  container (it asks).

## Updates

Agents in Pandora are updated by rebuilding the project image, never by updating
themselves: an agent that can replace its own binary can also plant commands that you and
Pandora run, and the container drifts from the image you built. Each agent definition turns
the agent's self-update off where the agent has a switch for it. Why, with the tests behind
it: [self-update.md](self-update.md).

```sh
pandora build --no-cache    # reinstalls every layer, the agent at its latest release
pandora up                  # sees the new image and asks to recreate the agent container
```

`--no-cache` is needed because Docker caches the install line as written: the same line
never reinstalls. To pin a version instead, write it on the line (`claude:2.1.332`), if the
agent supports it (claude does, agy doesn't). A changed line rebuilds from that line on, as
any Dockerfile change.
Recreating keeps the volumes: sign-in and sessions stay.

## claude notes

- **Install**: the native build (no Node), as Anthropic's installer fetches it, without its
  `claude install` step, to `/usr/local/bin/claude`: outside `$HOME`, so neither the agent
  nor a home volume can replace it. Pandora checks more than Anthropic's installer does: the
  release manifest's PGP signature against Anthropic's release key (fingerprint
  `31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE`, as in Claude Code's setup docs), that the
  manifest is for the version asked, then the binary's sha256 from it.
- **Pinning works**: `claude:2.1.332` installs that release; older releases stay served.
  `claude:stable` follows Anthropic's stable channel, `claude:latest` the latest release.
- **Firewall**: claude's runtime domain is allowed automatically: `api.anthropic.com`, which
  also serves sign-in and token refresh. Claude's telemetry hosts stay blocked and show up
  in `pandora blocked`. If a sign-in ever fails, look there first: allowing
  `platform.claude.com` (named in Anthropic's docs for the sign-in's token exchange) is the
  first thing to try.
- **Volume**: `pandora-<key>-claude-config` at `~/.claude` (settings, sessions, sign-in).
  Pandora sets `CLAUDE_CONFIG_DIR=/home/agent/.claude`, so claude keeps `.claude.json`
  (your preferences, trusted folders, MCP servers) there too rather than in `~`, where a
  recreate would lose it.
- **glibc only**: the install refuses a musl-based image; Pandora's base images are Debian
  and Arch.

### Updating claude

**Self-update is off, and not supported.** Pandora sets `DISABLE_AUTOUPDATER=1` (no
background updates) and `DISABLE_UPDATES=1`: `claude update` prints "Updates are disabled by
your administrator" and changes nothing. Without the second, `claude update` would install
a copy in `~/.local` that never runs, yet report success ([self-update.md](self-update.md)).

**To update claude**, rebuild a `claude:latest` or `claude:stable` line, or change the
pinned version on it:

```sh
pandora exec claude --version  # the version in the container
pandora build --no-cache       # for latest or stable; a changed pin needs no --no-cache
pandora up                     # asks to recreate the agent container
```

Builds run without the firewall, so `downloads.claude.ai` needs no allowlist entry.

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
the same way. Making it work would cost more than it gives
([self-update.md](self-update.md)).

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
| `agent.toml` | `command`, `skip_permissions` (the args that skip its prompts), `[env]`, `[volumes]` (name -> path in the container) |
| `install.sh` | run as root at image build with the version: `install.sh <version\|latest>` |
| `allowlist` | runtime domains, one per line; read on the host, never in the image |
| `config-env.toml`, `config-firewall.toml`, `config-files.toml`, `config-section.toml` | optional commented snippets `init` adds to the generated config files (`files`: a `mounts` and `links` example for the agent's own files) |

Adding an agent to Pandora means adding such a directory; the CLI needs no change.
