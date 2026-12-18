# codex

OpenAI's Codex CLI, run by Pandora as `pandora codex`. Tasks the same for every agent
(other repos, an instruction for working in a clone):
[how-to/agents.md](../../how-to/agents.md).

## Enabling codex

Uncomment its line in `.pandora/Dockerfile`, then run `pandora up`:

```dockerfile
RUN pandora-install codex:latest
```

| Line | Installs |
|---|---|
| `pandora-install codex:latest` | the latest release |
| `pandora-install codex:0.177.3` | that release, from 0.155.0 (the first signed one) |
| `pandora-install codex` | the latest release |

Builds are static (musl), so any base image runs them. Releases before `0.155.0` carry no
signature and are refused. On custom base images other than Debian or Arch, install
`cosign` in `.pandora/Dockerfile` before the `pandora-install` line.

## Signing in

```sh
pandora codex
```

The first run in a project asks you to sign in. You sign in once **per project**: codex's
sign-in (`auth.json`), sessions and settings live in a project volume at `~/.codex`, which
survives `stop`, `down` and recreates, but not `down -v`.

**Choose "Sign in with Device Code"**, or run `pandora codex login --device-auth`. Device
code sign-in is in beta: first enable it in your ChatGPT security settings (a workspace
admin enables it for a workspace). The default browser sign-in doesn't work in Pandora: it
sends your browser back to `localhost:1455`, a port inside the agent's container that your
host's browser can't reach.

Other ways in, each handing the agent more than the one before:

- **An API key**: `OPENAI_API_KEY` (or `CODEX_API_KEY`) in [`env`](../config.md#env), in
  your user config or the project's local file; or `pandora codex login --with-api-key`,
  which reads the key from stdin. The agent can use the key from anywhere the firewall
  allows until you revoke it: use a key made for this project.
- **A ChatGPT access token (Business and Enterprise)**: `CODEX_ACCESS_TOKEN` in
  [`env`](../config.md#env) (created in your ChatGPT admin settings with a finite lifetime).
  Not available for personal Plus/Pro subscriptions.
- **Shared sign-in across projects (ChatGPT Plus/Pro)**: in `~/.config/pandora/config.toml`
  (or `.pandora/config.local.toml`):

  ```toml
  [codex]
  auth = "shared"
  ```

  Then `pandora up` (recreates the agent container when changed). Pandora mounts the shared
  volume `pandora-auth-codex` and links `~/.codex/auth.json` into it while keeping each
  project's settings and sessions in its own volume. `pandora down -v` and `pandora move`
  leave `pandora-auth-codex` intact; manage it with plain Docker volume commands. Switching
  back to `auth = "project"` unlinks `~/.codex/auth.json` without migrating credentials.
  Because `auth.json` is writable, any project with `[codex] auth = "shared"` (and any
  other agent in that container) can overwrite or delete it; concurrent containers sharing
  one `auth.json` rely on Codex's own lock and can still race on token refresh
  ([config.md](../config.md#agent-settings)). To share settings, skills or sessions too,
  override `/home/agent/.codex` with a shared named volume in `[codex] mounts` instead
  ([how-to/agents.md](../../how-to/agents.md#sign-in-to-an-agent)), noting the
  cross-project trust-boundary and `/workspaces/<dest>` caveats.

Avoid copying `~/.codex/auth.json` across projects or from your host: OpenAI rotates refresh
tokens, so a refresh in one copy invalidates the other copies.

The firewall allows codex's runtime domains automatically: `chatgpt.com` (models, with a
ChatGPT sign-in), `auth.openai.com` (sign-in and token refresh) and `api.openai.com` (an API
key's requests). Its metrics host `ab.chatgpt.com` and the TUI's optional pet sprites on
`persistent.oaistatic.com` stay blocked and show up in `pandora logs`.

## Permission prompts

Pandora runs codex with `--dangerously-bypass-approvals-and-sandbox`: no approval prompts
and no codex sandbox. The container is the sandbox; codex's own (bubblewrap, which needs user
namespaces) can't run in it anyway.

To get the prompts back, in your user config or the project's local file:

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

In your user config (every project) or the project's local file, in the `[codex]`
table; replace `/path/to/codex`.

```toml
[codex]
mounts = ["type=bind,src=/path/to/codex,dst=/mnt/codex,readonly"]
symlinks = [
  "/mnt/codex/config.toml:/etc/codex/config.toml",
  "/mnt/codex/AGENTS.md:~/.codex/AGENTS.md",
]
```

Then `pandora up`. It creates the container with the mount and makes the
[links](../config.md#symlinks): your `config.toml` is codex's system config,
`/etc/codex/config.toml`, and `~/.codex/AGENTS.md` points at your `AGENTS.md`. Pandora's
base images leave `/etc/codex` empty for this link. codex's `mounts` and `symlinks` are
merged into the top-level keys while codex is installed in the project's image.

- **Why the system config, not a link at `~/.codex/config.toml`**: codex saves to its user
  config (`codex features`, some choices in the TUI), and saves through a link: a `readonly`
  mount makes the save fail, a writable one has codex rewrite your host file. It never
  writes its system config, so your file stays as you wrote it.
- **A folder of its own, never your host's `~/.codex`.** That holds your host's sign-in,
  which a mount hands the agent even read-only, and your config, which names MCP servers and
  commands your host's codex runs: through a writable mount, the agent could plant its own
  ([`mounts`](../config.md#mounts)).
- **Mount the folder, not each file**
  ([why](../../how-to/agents.md#use-your-own-agent-settings)).
- **Link files into `~/.codex`, not over it.** codex writes sessions there. A link path that
  is a real directory is refused.
- **codex's saves still work**: they go to `~/.codex/config.toml` in the project's volume,
  which overrides your file key by key. Clear a key there to get yours back.
- `args` in `[codex]` adds flags before your own on every `pandora codex`:
  `args = ["-c", "model_reasoning_effort=high"]`.
- When a new link or mount takes effect: [config.md](../config.md#when-a-change-takes-effect).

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

**Self-update is not supported.** Updates come by rebuilding the image
([why](../../explanation/agents.md#why-agents-update-only-by-a-rebuild)). Turn codex's update
check off (above): it can only announce updates.

**To update codex**, rebuild a `codex:latest` line, or change the pinned version on it:

```sh
pandora exec codex --version  # the version in the container
pandora build --no-cache      # for latest; a changed pin needs no --no-cache
pandora up                    # asks to recreate the agent container
```

Builds run without the firewall, so GitHub needs no allowlist entry. `--no-cache`, what a
rebuild keeps, and GitHub's limit on builds: [agents.md](../../how-to/agents.md#update-an-agent).
