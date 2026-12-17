# copilot

GitHub's Copilot CLI, run by Pandora as `pandora copilot`. It needs a Copilot plan; with
Copilot from an organization, its admin must not have turned the CLI off. What is the same
for every agent: [agents.md](../../how-to/agents.md).

## Enabling copilot

Uncomment its line in `.pandora/Dockerfile`, then run `pandora up`:

```dockerfile
RUN pandora-install copilot:latest
```

| Line | Installs |
|---|---|
| `pandora-install copilot:latest` | the latest release |
| `pandora-install copilot:1.0.125` | that release |
| `pandora-install copilot` | the latest release |

Prereleases have no channel: `copilot:prerelease` fails the build. Pin a prerelease's
version (`copilot:1.0.126-3`) to get one.

The install takes the release's tarball from GitHub, as GitHub's installer does, and checks
it the same way: the tarball's sha256 against the release's `SHA256SUMS.txt`. It also checks
that list's sha256 against the digest GitHub's release API gives. Copilot publishes no
signature, so there is none to check. The binary goes to `/usr/local/bin/copilot`,
root-owned and outside `$HOME`, so neither the agent nor a home volume can replace it. The
install picks the glibc or musl build to match the image.

The binary carries its program as a package, which it unpacks on first run. Pandora unpacks
it at build instead, into `/usr/local/lib/copilot/pkg`, root-owned, and points copilot at it
(`COPILOT_CLI_DIST_DIR`). The agent can't edit the code it runs, and a new container doesn't
start by unpacking 360 MB. The cost is image size: copilot adds about 610 MB.

## Signing in

```sh
pandora copilot
```

The first run in a project asks you to sign in: type `/login`, or run
`pandora copilot login`. Copilot uses a device code in the container: open
`github.com/login/device` on your host and enter the code.

The container has no keyring, so Copilot then asks whether to store the token as plain
text in `~/.copilot/`. Say yes: that folder is the project's volume, and the only place the
sign-in can survive. To skip the question, set `storeTokenPlaintext` in your settings
([below](#your-copilot-settings)).

You sign in once **per project**: copilot's sign-in, sessions, trusted folders and settings
live in the project's volume `pandora-<key>-copilot-config` at `~/.copilot`, which survives
`stop`, `down` and recreates, but not `down -v`.

Other ways in, both taking a fine-grained personal access token with the "Copilot Requests"
permission, or a token from the GitHub CLI (`gh auth token`):

- **The project's env**: `COPILOT_GITHUB_TOKEN` (or `GH_TOKEN`, `GITHUB_TOKEN`; the first
  set wins). It overrides a stored sign-in.
- **`pandora copilot login --with-token`**, which reads the token from stdin.

Classic tokens (`ghp_`) are refused. Whichever token it is, the agent can read it: give it
one you would give any code running in the container.

The firewall allows copilot's runtime domains automatically, from GitHub's
[Copilot allowlist](https://docs.github.com/en/copilot/reference/copilot-allowlist-reference):

- `github.com`: sign-in, and `api.github.com` for your account and Copilot's token;
- `api.githubcopilot.com` and `api.individual.githubcopilot.com`,
  `api.business.githubcopilot.com` and `api.enterprise.githubcopilot.com`: the models and
  the built-in GitHub MCP server, by plan.

A domain covers its subdomains, so `github.com` opens all of GitHub to the agent: with a
token that can push, the agent can push to any repository the token reaches, gists
included. Copilot's telemetry hosts `telemetry.*.githubcopilot.com` and
`copilot-telemetry.githubusercontent.com` stay blocked and show up in `pandora logs`.
Pandora also sets `COPILOT_TELEMETRY_DISABLED=true`, which turns off its sign-in telemetry.
One telemetry host, `collector.github.com`, is under `github.com`; to block it, in your user
config:

```toml
firewall.denylist = ["collector.github.com"]
```

## Permission prompts

Pandora runs copilot with `--yolo` (the same as `--allow-all`): tools, paths and URLs need
no approval. Copilot takes it before every subcommand. Organization policy still applies:
rules an admin set to "ask" or "deny" still prompt or deny, and an admin can disable
`--yolo` altogether.

**Copilot still asks once per project whether to trust the folder.** Answer "Yes, and
remember this folder for future sessions": the answer is kept in the project's volume.
Copilot's `COPILOT_ALLOW_ALL=true` would skip the question, but it also approves every tool,
so `skip_permissions = false` could no longer turn the prompts back on. Pandora doesn't set
it.

To get the prompts back, in your user config or the project's local file:

```toml
[copilot]
skip_permissions = false
```

It applies from the next run.

## Your copilot settings

Keep your files in a folder on your host:

```
/path/to/copilot
├── settings.json             # your copilot settings
└── copilot-instructions.md   # copilot's personal instructions
```

In your user config (every project) or the project's local file, in the `[copilot]`
table; replace `/path/to/copilot`.

```toml
[copilot]
mounts = ["type=bind,src=/path/to/copilot,dst=/mnt/copilot"]
symlinks = [
  "/mnt/copilot/settings.json:~/.copilot/settings.json",
  "/mnt/copilot/copilot-instructions.md:~/.copilot/copilot-instructions.md",
]
```

Then `pandora up`. `~/.copilot` is the project's volume, so what copilot adds there beside
your links stays. The general rules (mount the folder, link single files, adding later):
[agents.md](../../how-to/agents.md#your-agent-settings).

- **Copilot saves its settings through the link.** `copilot config`, `/model` and
  `/settings` write `settings.json`. With the mount above, they rewrite your host file. With
  a `readonly` mount, they fail with "Permission denied". Copilot has no system settings
  file to link instead.
- **`config.json`** beside it is copilot's own state (sign-in, trusted folders, plugins):
  don't link one in.
- `args` in `[copilot]` adds flags before your own on every `pandora copilot`, so before a
  subcommand too: use copilot's global flags there (`args = ["--no-color"]`).

### Recommended settings

```json
{
  "storeTokenPlaintext": true
}
```

- **`storeTokenPlaintext`**: stores the sign-in as plain text in `~/.copilot/` without
  asking. With no keyring, that is the only place it can go (above).

## Updating copilot

**Self-update is not supported.** Updates come by rebuilding the image; why:
[self-update.md](../../explanation/self-update.md). Pandora sets `COPILOT_AUTO_UPDATE=false`, which turns
off copilot's update downloads and plugin updates. It also makes copilot ignore newer
versions left in its download cache.

`copilot update` can't change the version that runs: copilot runs the package unpacked at
build, whatever its cache holds.

**To update copilot**, rebuild a `copilot:latest` line, or change the pinned version on it:

```sh
pandora exec copilot --version  # the version in the container
pandora build --no-cache        # for latest; a changed pin needs no --no-cache
pandora up                      # asks to recreate the agent container
```

`--no-cache` is needed because Docker caches the install line as written: the same line
never reinstalls. Recreating keeps the volume: sign-in and sessions stay. Builds run without
the firewall, so GitHub needs no allowlist entry. The build asks GitHub's API for the
release, which allows 60 unauthenticated requests an hour per address; past that, the build
fails with `GitHub's API refused (HTTP 403)`: build again later.
