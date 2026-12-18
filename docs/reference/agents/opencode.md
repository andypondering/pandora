# opencode

opencode, the open source coding agent, run by Pandora as `pandora opencode`. It works with
many model providers, local and hosted: you choose yours and allow its domains. Tasks the
same for every agent (other repos, an instruction for working in a clone):
[how-to/agents.md](../../how-to/agents.md).

## Enabling opencode

Uncomment its line in `.pandora/Dockerfile`, then run `pandora up`:

```dockerfile
RUN pandora-install opencode:latest
```

| Line | Installs |
|---|---|
| `pandora-install opencode:latest` | the latest release |
| `pandora-install opencode:2.5.1` | that release |
| `pandora-install opencode` | the latest release |

## Choosing a provider

Pandora allows no model provider, opencode's own included: allow your provider's domains
in the `[opencode]` table of your user config or the project's local file. They join the
allowlist while opencode is installed in the project's image:

| Provider | Allow |
|---|---|
| Ollama on your Docker host | `host-gateway:11434` (and a `baseURL`: [below](#ollama-on-your-host)) |
| OpenCode Go, Zen and free models | `opencode.ai` |
| GitHub Copilot | `github.com`, `api.github.com`, `api.githubcopilot.com` |
| Anthropic (API key) | `api.anthropic.com` |
| OpenAI (ChatGPT sign-in or API key) | `chatgpt.com`, `auth.openai.com`, `api.openai.com` |
| OpenRouter | `openrouter.ai` |
| Google AI Studio (Gemini API key) | `generativelanguage.googleapis.com` |
| DeepSeek, Z.ai (GLM), Moonshot (Kimi) | `api.deepseek.com`, `api.z.ai`, `api.moonshot.ai` |

```toml
[opencode]
firewall.allowlist = ["openrouter.ai"]
```

For GitHub Copilot, `github.com` opens all of GitHub ([copilot.md](copilot.md#signing-in)).

Then `pandora fw reload`, and sign in: `/connect` in opencode, or
`pandora opencode auth login`. GitHub Copilot and ChatGPT sign in with a device code: open
the link on your host and enter the code. An API key can also come from
[`env`](../config.md#env), in your user config or the project's local file
(`OPENROUTER_API_KEY`, `ANTHROPIC_API_KEY`, ...): the agent can use it from anywhere the
firewall allows until you revoke it. After a change, restart
[the background service](#the-background-service).

You sign in once **per project**: opencode keeps sign-ins and sessions in
`~/.local/share/opencode/opencode.db` inside a project volume, which survives `stop`,
`down` and recreates, but not `down -v`.

To sign in once across projects via [`env`](../config.md#env) in your user config
(`~/.config/pandora/config.toml`), pass `COPILOT_GITHUB_TOKEN` for GitHub Copilot
([copilot.md](copilot.md#signing-in)) or `CLAUDE_CODE_OAUTH_TOKEN` via Claude Code for the
Claude Agent provider ([claude.md](claude.md#signing-in)). A saved `/connect` sign-in
overrides env; after changing env, stop [the background service](#the-background-service).

`[opencode] auth = "shared"` is not supported: opencode stores sign-ins and every project's
sessions together in `~/.local/share/opencode/opencode.db` (with its refresh lock in
`~/.local/state/opencode/locks`), so credentials cannot be shared without sharing sessions
across projects.

To share a saved `/connect` sign-in (such as ChatGPT) across projects, override **only**
`/home/agent/.local/share/opencode` (`opencode.db`) with a shared named volume in
`[opencode] mounts` ([how-to/agents.md](../../how-to/agents.md#sign-in-to-an-agent)). Do
**not** share `/home/agent/.local/state/opencode`: it holds `service.json` (the background
server's PID and loopback port), so sharing it across containers breaks another container's
connection to its own service. Sharing `data` alone drops the cross-container refresh lock
in `~/.local/state/opencode/locks` (opencode detects concurrent database updates, though a
losing container can fail that request) and can hit SQLite `SQLITE_BUSY` under concurrent
containers, alongside the `/workspaces/<dest>` and trust-boundary caveats
([`mounts`](../config.md#mounts)).

The firewall always allows `models.opencode.ai`, where opencode refreshes its model list
(it ships one, used when the refresh fails). opencode sends no telemetry unless you
configure an endpoint.

### Ollama on your host

opencode looks for Ollama at `127.0.0.1:11434`: in Pandora, that is the agent's own
container. Point it at your host instead:

1. On the host, have Ollama listen on the address `host-gateway` stands for, by default
   `172.17.0.1` ([how-to/firewall.md](../../how-to/firewall.md#reach-a-server-on-your-host)):
   `OLLAMA_HOST=172.17.0.1:11434`.
2. Allow the host's port, as above: `host-gateway:11434`
   ([how-to/firewall.md](../../how-to/firewall.md#reach-a-server-on-your-host)).
3. In your `opencode.jsonc` ([below](#your-opencode-settings)), or the project's own:

   ```jsonc
   {
     "providers": {
       "ollama": { "settings": { "baseURL": "http://host.docker.internal:11434/v1" } },
     },
   }
   ```

opencode then lists Ollama's models as `ollama/<model>`.

## Permission prompts

Pandora runs opencode with `--auto`: it approves everything your rules don't deny. opencode
takes `--auto` only on the bare command and on `opencode run`, and refuses it before any
other subcommand, so Pandora passes it in those two places only: `pandora opencode` and
`pandora opencode run "..."` get it; `pandora opencode auth login`, `models` and `mini`
(which has no such flag) don't.

To get the prompts back, in your user config or the project's local file:

```toml
[opencode]
skip_permissions = false
```

It applies from the next run. Your own `permissions` rules apply either way: a `deny` stays
a deny under `--auto`.

## Your opencode settings

Keep your files in a folder on your host:

```
/path/to/opencode
├── opencode.jsonc   # your opencode settings
└── AGENTS.md        # opencode's global instructions
```

In your user config (every project) or the project's local file, in the `[opencode]`
table; replace `/path/to/opencode`.

```toml
[opencode]
mounts = ["type=bind,src=/path/to/opencode,dst=/mnt/opencode,readonly"]
symlinks = [
  "/mnt/opencode/opencode.jsonc:~/.config/opencode/opencode.jsonc",
  "/mnt/opencode/AGENTS.md:~/.config/opencode/AGENTS.md",
]
```

Then `pandora up`. Your files become opencode's global config, the lowest of its layers: a
project's own `opencode.jsonc` overrides it key by key. `~/.config/opencode` is a project
volume, so what opencode adds there beside your [links](../config.md#symlinks) stays.
opencode's `mounts` and `symlinks` are merged into the top-level keys while opencode is
installed in the project's image.

- **A folder of its own, never your host's `~/.config/opencode`.** Its config names commands
  your host's opencode runs, such as MCP servers and plugins: through a writable mount, the
  agent could plant its own ([`mounts`](../config.md#mounts)).
- **Mount the folder, not each file**
  ([why](../../how-to/agents.md#use-your-own-agent-settings)).
- **Link files into `~/.config/opencode`, not over it.** opencode adds its own files there. A
  link path that is a real directory is refused.
- **Not `/etc/opencode`**: that is opencode's system config, which overrides every project's
  own config.
- `args` in `[opencode]` adds flags before your own on every `pandora opencode`, so before a
  subcommand too: use opencode's global flags there (`args = ["--log-level", "warn"]`).
- When a new link or mount takes effect: [config.md](../config.md#when-a-change-takes-effect).

## The background service

opencode starts one background server per user, shared by every opencode run; in Pandora it
runs in the agent container, started by the first `pandora opencode`, and keeps that run's
environment. After changing the project's env (an API key, a proxy), stop it so the next run
starts a fresh one:

```sh
pandora opencode service stop
```

## Updating opencode

**Self-update is not supported.** Updates come by rebuilding the image
([why](../../explanation/agents.md#why-agents-update-only-by-a-rebuild)). Pandora disables
opencode's update check (`OPENCODE_DISABLE_AUTOUPDATE=1`).

**To update opencode**, rebuild an `opencode:latest` line, or change the pinned version on it:

```sh
pandora exec opencode --version  # the version in the container
pandora build --no-cache         # for latest; a changed pin needs no --no-cache
pandora up                       # asks to recreate the agent container
```

Builds run without the firewall, so GitHub needs no allowlist entry. `--no-cache`, what a
rebuild keeps, and GitHub's limit on builds: [agents.md](../../how-to/agents.md#update-an-agent).
