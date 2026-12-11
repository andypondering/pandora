# agy

Google's Antigravity CLI, run by Pandora as `pandora agy`. What is the same for every
agent: [agents.md](../agents.md).

## Enabling agy

Uncomment its line in `.pandora/Dockerfile` (`pandora init` already did if your machine
config's `init.agents` names `agy`), then run `pandora up`:

```dockerfile
RUN pandora-install-agent agy:latest
```

| Line | Installs |
|---|---|
| `pandora-install-agent agy:latest` | the latest release |
| `pandora-install-agent agy` | the latest release |
| `pandora-install-agent agy:1.5.27` | that release, only while it is the latest |

**No pinning**: agy's manifest names only the latest release. Use `agy:latest`. A version
works only while it is the latest: it fails to build once agy has released a newer one (at
the first build not served from Docker's cache).

The install does what Google's installer does (release manifest, sha512 check), without its
shell rc edits, to `/usr/local/bin/agy`: outside `$HOME`, so neither the agent nor a home
volume can replace it.

## Signing in

```sh
pandora agy
```

The first run in a project asks you to sign in, as on your host. You sign in once **per
project**: agy's settings and sessions live in the project's volume
`pandora-<key>-agy-config` at `~/.gemini`, and its sign-in in `pandora-<key>-agy-auth` at
`~/.config/antigravity` (where agy stores it when no keyring is available, as in the
container). Both survive `stop`, `down` and recreates, but not `down -v`.

The firewall allows agy's runtime domains automatically: `cloudcode-pa.googleapis.com` (its
service and its telemetry; telemetry can't be blocked on its own), `oauth2.googleapis.com`
and `www.googleapis.com` (Google sign-in).

## Permission prompts

Pandora runs agy with `--dangerously-skip-permissions`. To get the prompts back, in your
machine config or the project's local file:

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

In your machine config (every project) or the project's local file, in the `[agy]` table;
the config files `pandora init` writes hold this example, commented out under `[agy]`:
uncomment it and replace `/path/to/agy`.

```toml
[agy]
mounts = ["type=bind,src=/path/to/agy,dst=/mnt/agy,readonly"]
links = ["/mnt/agy/AGENTS.md:~/.gemini/AGENTS.md"]
args = ["--settings", "/mnt/agy/settings.json"]
```

Then `pandora up`. It creates the container with the mount and makes the link: in the
agent container, `~/.gemini/AGENTS.md` points at `/mnt/agy/AGENTS.md`, which is your host's
`/path/to/agy/AGENTS.md`. `links` is shorthand for a short `ln -s` script `up` runs;
[config.md](../config.md#links) shows it. agy's `mounts` and `links` are merged into the
top-level keys while agy is installed in the project's image; its `args` go before your own
on every `pandora agy`.

**`settings.json` goes through `--settings`, not a link.** agy saves its settings (`/config`
changes, the folders you trust) to `~/.gemini/antigravity-cli/settings.json` by writing a
new file over it, which would replace a link with a copy and cut it off from your file.
With `--settings`, agy keeps its own file, saved in its volume, and applies yours on top at
every run without ever writing it. Each key in your file replaces agy's whole value for
that key (a `statusLine` of yours replaces agy's, not merged). A missing file or bad JSON
stops agy with an error. Running `agy` by hand inside the container skips your settings.

- **Mount the folder, not each file.** A single-file mount keeps the file it saw at start: an
  editor that saves by writing a new file and renaming it leaves the container on the old
  content. Through a folder mount, edits on your host show up at once.
- **Link files into `~/.gemini`, not over it.** agy writes sessions and logs in
  `~/.gemini/antigravity-cli/`. A link path that is a real directory is refused.
- **`readonly`**: agy can't change your host files; edit them on your host. Drop `readonly`
  and agy can write them.
- A link added later only needs `pandora up`; a new mount needs `up` to recreate the agent
  container (it asks).

## Updating agy

**Self-update is off, and not supported.** Pandora sets `AGY_CLI_DISABLE_AUTO_UPDATE=true`.
Setting it back to `false` changes nothing: agy's updater first checks that it can write to
the folder its binary is in, finds `/usr/local/bin` owned by root, logs "Directory
/usr/local/bin is not fully accessible ... skipping update" and stops. `agy update` fails
the same way. Why updates come only by rebuilding: [self-update.md](../self-update.md).

**To update agy**, rebuild:

```sh
pandora exec agy --version  # the version in the container
pandora build --no-cache    # installs agy's latest release
pandora up                  # asks to recreate the agent container
```

`--no-cache` is needed because Docker caches the install line as written: the same line
never reinstalls. agy can't be pinned (above), so a rebuild always gets its latest release.
Recreating keeps the volumes: sign-in and sessions stay. Builds run without the firewall,
so the release host and `storage.googleapis.com` need no allowlist entry.
