# copilot

GitHub's Copilot CLI, run by Pandora as `pandora copilot`. It needs a Copilot plan; with
Copilot from an organization, its admin must not have turned the CLI off. Tasks the same
for every agent (other repos, an instruction for working in a clone):
[how-to/agents.md](../../how-to/agents.md).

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
version (`copilot:1.0.126-3`) to get one. Copilot adds about 610 MB to the image.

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
live in a project volume at `~/.copilot`, which survives `stop`, `down` and recreates, but
not `down -v`.

Other ways in take a token:

- **In [`env`](../config.md#env)**, in your user config or the project's local file:
  `COPILOT_GITHUB_TOKEN` (or `GH_TOKEN`, `GITHUB_TOKEN`; the first set wins). Put
  `env = ["COPILOT_GITHUB_TOKEN"]` in your user config (`~/.config/pandora/config.toml`)
  to sign in once across every project. It overrides a stored sign-in.
- **`pandora copilot login --with-token`**, which reads the token from stdin.

`[copilot] auth = "shared"` is not supported: copilot stores its plain-text sign-in in
`~/.copilot/config.json` alongside trusted folders and plugins, so credentials cannot be
separated from settings without sharing `~/.copilot`. To share `/login` across projects,
override `/home/agent/.copilot` with a shared named volume in `[copilot] mounts`
([how-to/agents.md](../../how-to/agents.md#sign-in-to-an-agent)). This merges
participating projects into one trust boundary; copilot periodically rewrites `config.json`
from in-memory snapshots alongside `trustedFolders` and plugins, and clones sharing
`/workspaces/<dest>` collide on folder trust and sessions ([`mounts`](../config.md#mounts)).

The agent can read the token and use it from anywhere the firewall allows, until it expires
or you revoke it. Beyond the sign-in above, each token hands the agent more than the one
before:

- **A fine-grained personal access token with only the "Copilot Requests" permission**:
  Copilot, nothing else.
- **A token from the GitHub CLI (`gh auth token`)**: your whole GitHub access. With
  `github.com` allowed (below), the agent can push to every repository you can.

Classic tokens (`ghp_`) are refused.

The firewall allows copilot's runtime domains automatically, from GitHub's
[Copilot allowlist](https://docs.github.com/en/copilot/reference/copilot-allowlist-reference):

- `github.com`: sign-in, and `api.github.com` for your account and Copilot's token;
- `api.githubcopilot.com` and `api.individual.githubcopilot.com`,
  `api.business.githubcopilot.com` and `api.enterprise.githubcopilot.com`: the models and
  the built-in GitHub MCP server, by plan.

A domain covers its subdomains, so `github.com` opens all of GitHub to every agent in the
container ([security.md](../../explanation/security.md#choose-what-you-hand-the-agent)), not
only to copilot: with a token that can push, an agent can push to any repository the token
reaches, gists included. Copilot's telemetry hosts `telemetry.*.githubcopilot.com` and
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
Copilot's `COPILOT_ALLOW_ALL=true` skips the question, but it also approves every tool,
whatever `skip_permissions` says.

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

Then `pandora up`. `~/.copilot` is a project volume, so what copilot adds there beside
your [links](../config.md#symlinks) stays. copilot's `mounts` and `symlinks` are merged
into the top-level keys while copilot is installed in the project's image.

- **A folder of its own, never your host's `~/.copilot`.** The mount is writable so that
  copilot's saves work (below): the agent can write anything in that folder. Your host's
  `~/.copilot` holds your sign-in, which a mount hands the agent even read-only, and settings
  that name commands your host's copilot runs, such as MCP servers and plugins
  ([`mounts`](../config.md#mounts)).
- **Mount the folder, not each file**
  ([why](../../how-to/agents.md#use-your-own-agent-settings)).
- **Link files into `~/.copilot`, not over it.** copilot writes sessions there. A link path
  that is a real directory is refused.
- **Copilot saves its settings through the link.** `copilot config`, `/model` and
  `/settings` write `settings.json`. With the mount above, they rewrite your host file. With
  a `readonly` mount, they fail with "Permission denied". Copilot has no system settings
  file to link instead.
- **`config.json`** beside it is copilot's own state (sign-in, trusted folders, plugins):
  don't link one in.
- `args` in `[copilot]` adds flags before your own on every `pandora copilot`, so before a
  subcommand too: use copilot's global flags there (`args = ["--no-color"]`).
- When a new link or mount takes effect: [config.md](../config.md#when-a-change-takes-effect).

### Recommended settings

```json
{
  "storeTokenPlaintext": true
}
```

- **`storeTokenPlaintext`**: stores the sign-in as plain text in `~/.copilot/` without
  asking. With no keyring, that is the only place it can go (above).

## Updating copilot

**Self-update is not supported.** Updates come by rebuilding the image
([why](../../explanation/agents.md#why-agents-update-only-by-a-rebuild)). Pandora disables
copilot's automatic updates (`COPILOT_AUTO_UPDATE=false`), and `copilot update` does not
change the version that runs.

**To update copilot**, rebuild a `copilot:latest` line, or change the pinned version on it:

```sh
pandora exec copilot --version  # the version in the container
pandora build --no-cache        # for latest; a changed pin needs no --no-cache
pandora up                      # asks to recreate the agent container
```

Builds run without the firewall, so GitHub needs no allowlist entry. `--no-cache`, what a
rebuild keeps, and GitHub's limit on builds: [agents.md](../../how-to/agents.md#update-an-agent).
