# agy

Google's Antigravity CLI, run by Pandora as `pandora agy`. Tasks the same for every agent
(other repos, an instruction for working in a clone):
[how-to/agents.md](../../how-to/agents.md).

## Enabling agy

Uncomment its line in `.pandora/Dockerfile`, then run `pandora up`:

```dockerfile
RUN pandora-install agy:latest
```

| Line | Installs |
|---|---|
| `pandora-install agy:latest` | the latest release |
| `pandora-install agy` | the latest release |
| `pandora-install agy:1.5.27` | that release, only while it is the latest |

**No pinning**: agy's manifest names only the latest release. Use `agy:latest`. A version
works only while it is the latest: it fails to build once agy has released a newer one (at
the first build not served from Docker's cache).

## Signing in

```sh
pandora agy
```

The first run in a project asks you to sign in, as on your host. You sign in once **per
project**: agy's settings, sessions, and file-fallback Google OAuth token
(`antigravity-oauth-token-unified`) live in a project volume at `~/.gemini` (under
`~/.gemini/antigravity-cli/`), and its credential scope and plugin secrets in a project
volume at `~/.config/antigravity`. Both survive `stop`, `down` and recreates, but not
`down -v`.

`[agy] auth = "shared"` is not supported: without a keyring, agy writes its Google OAuth
token to `~/.gemini/antigravity-cli/` (next to settings and sessions) via temp-file rename
(replacing symlinks) and offers no option to relocate only the token file.

To share a Google sign-in across projects, mount a shared named volume over
`/home/agent/.gemini` in `~/.config/pandora/config.toml`
([how-to/agents.md](../../how-to/agents.md#sign-in-to-an-agent)):

```toml
[agy]
mounts = ["type=volume,src=shared-agy,dst=/home/agent/.gemini"]
```

Sharing `/home/agent/.gemini` alone shares the Google sign-in while keeping each project's
`/home/agent/.config/antigravity` separate; Google caps each account at 100 active refresh
tokens. This merges participating projects into one trust boundary and shares
`/workspaces/<dest>` session paths ([`mounts`](../config.md#mounts)).

The firewall allows agy's runtime domains automatically: `cloudcode-pa.googleapis.com` and
`daily-cloudcode-pa.googleapis.com` (its service and its telemetry; telemetry can't be
blocked on its own), `oauth2.googleapis.com` and `www.googleapis.com` (Google sign-in).

## Permission prompts

Pandora runs agy with `--dangerously-skip-permissions`. To get the prompts back, in your
user config or the project's local file:

```toml
[agy]
skip_permissions = false
```

It applies from the next run.

## Your agy settings

Keep your files in a folder on your host:

```
/path/to/agy
├── AGENTS.md        # agy's global rules
└── settings.json    # agy's settings
```

In your user config (every project) or the project's local file, in the `[agy]` table;
replace `/path/to/agy`.

```toml
[agy]
mounts = ["type=bind,src=/path/to/agy,dst=/mnt/agy,readonly"]
symlinks = ["/mnt/agy/AGENTS.md:~/.gemini/AGENTS.md"]
args = ["--settings", "/mnt/agy/settings.json"]
```

Then `pandora up`. It creates the container with the mount and makes the
[link](../config.md#symlinks): in the agent container, `~/.gemini/AGENTS.md` points at
`/mnt/agy/AGENTS.md`, which is your host's `/path/to/agy/AGENTS.md`. agy's `mounts` and
`symlinks` are merged into the top-level keys while agy is installed in the project's
image; its `args` go before your own on every `pandora agy`.

**`settings.json` goes through `--settings`, not a link.** agy saves its settings (`/config`
changes, the folders you trust) to `~/.gemini/antigravity-cli/settings.json` by writing a
new file over it, which would replace a link with a copy and cut it off from your file.
With `--settings`, agy keeps its own file, saved in its volume, and applies yours on top at
every run without ever writing it. Each key in your file replaces agy's whole value for
that key (a `statusLine` of yours replaces agy's, not merged). A missing file or bad JSON
stops agy with an error. Running `agy` by hand inside the container skips your settings.

- **A folder of its own, never your host's `~/.gemini`.** That holds settings that name
  commands your host's agy runs, such as MCP servers: through a writable mount, the agent
  could plant its own ([`mounts`](../config.md#mounts)). Without a keyring,
  `~/.gemini/antigravity-cli/` also holds your host's Google OAuth token, and
  `~/.config/antigravity` holds plugin secrets: a mount hands them to the agent even
  read-only.
- **Mount the folder, not each file**
  ([why](../../how-to/agents.md#use-your-own-agent-settings)).
- **Link files into `~/.gemini`, not over it.** agy writes sessions and logs in
  `~/.gemini/antigravity-cli/`. A link path that is a real directory is refused.
- **`readonly`**: agy can't change your host files; edit them on your host. Drop `readonly`
  and agy can write them.
- When a new link or mount takes effect: [config.md](../config.md#when-a-change-takes-effect).

## Updating agy

**Self-update is off, and not supported.** Pandora disables automatic updates and `agy
update` fails because the binary is root-owned
([why](../../explanation/agents.md#why-agents-update-only-by-a-rebuild)).

**To update agy**, rebuild:

```sh
pandora exec agy --version  # the version in the container
pandora build --no-cache    # installs agy's latest release
pandora up                  # asks to recreate the agent container
```

agy can't be pinned (above), so a rebuild always gets its latest release. Builds run
without the firewall, so the release host and `storage.googleapis.com` need no allowlist
entry. `--no-cache` and what a rebuild keeps: [agents.md](../../how-to/agents.md#update-an-agent).
