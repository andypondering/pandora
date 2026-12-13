# opencode

opencode, the open source coding agent, run by Pandora as `pandora opencode`. It works with
many model providers, local and hosted: you choose yours and allow its domains. What is the
same for every agent: [agents.md](../agents.md).

## Enabling opencode

Uncomment its line in `.pandora/Dockerfile` (`pandora init` already did if your machine
config's `init.agents` names `opencode`), then run `pandora up`:

```dockerfile
RUN pandora-install-agent opencode:latest
```

| Line | Installs |
|---|---|
| `pandora-install-agent opencode:latest` | the latest release |
| `pandora-install-agent opencode:2.5.1` | that release |
| `pandora-install-agent opencode` | the latest release |

The install takes the release's tarball from GitHub and checks the tarball's sha256 against
the release's `SHA256SUMS`, and that list's sha256 against the digest GitHub's release API
gives. opencode publishes no signature, so there is none to check. opencode's own installer
fetches the same build from npm, unchecked. The binary goes to `/usr/local/bin/opencode`,
root-owned and outside `$HOME`, so neither the agent nor a home volume can replace it. The
install picks the glibc or musl build to match the image.

## Choosing a provider

Pandora allows no model provider, opencode's own included: allow your provider's domains
in the `[opencode]` table of your machine config or the project's local file. They join the
allowlist while opencode is installed in the project's image. The config files
`pandora init` writes list these, commented out, in `[opencode]`'s `firewall.allowlist`:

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

The firewall serves the whole agent container: an entry here is open to every agent in it,
not only to opencode.

Then `pandora firewall reload`, and sign in: `/connect` in opencode, or
`pandora opencode auth login`. GitHub Copilot and ChatGPT sign in with a device code: open
the link on your host and enter the code. An API key can also come from the project's env
(`OPENROUTER_API_KEY`, `ANTHROPIC_API_KEY`, ...): see
[the background service](#the-background-service).

You sign in once **per project**: opencode keeps sign-ins and sessions in its database,
`~/.local/share/opencode/opencode.db`, in the project's volume
`pandora-<key>-opencode-data`, which survives `stop`, `down` and recreates, but not `down -v`.

The firewall always allows `models.opencode.ai`, where opencode refreshes its model list
(it ships one, used when the refresh fails). opencode sends no telemetry unless you
configure an endpoint.

### Ollama on your host

opencode looks for Ollama at `127.0.0.1:11434`: in Pandora, that is the agent's own
container. Point it at your host instead:

1. On the host, have Ollama listen on the address `host-gateway` stands for, by default
   `172.17.0.1` ([firewall.md](../firewall.md#the-host-host-gateway)):
   `OLLAMA_HOST=172.17.0.1:11434`.
2. Allow the host's port, as above: `host-gateway:11434`
   ([firewall.md](../firewall.md#the-host-host-gateway)).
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

To get the prompts back, in your machine config or the project's local file:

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

In your machine config (every project) or the project's local file, in the `[opencode]`
table; the config files `pandora init` writes hold this example, commented out under
`[opencode]`: uncomment it and replace `/path/to/opencode`.

```toml
[opencode]
mounts = ["type=bind,src=/path/to/opencode,dst=/mnt/opencode,readonly"]
links = [
  "/mnt/opencode/opencode.jsonc:~/.config/opencode/opencode.jsonc",
  "/mnt/opencode/AGENTS.md:~/.config/opencode/AGENTS.md",
]
```

Then `pandora up`. Your files become opencode's global config, the lowest of its layers: a
project's own `opencode.jsonc` overrides it key by key. `~/.config/opencode` is the project's
volume `pandora-<key>-opencode-config`, so what opencode adds there beside your links stays.
The general rules (mount the folder, link single files, adding later):
[agents.md](../agents.md#your-agent-settings).

- **Not `/etc/opencode`**: that is opencode's system config, which overrides every project's
  own config.
- `args` in `[opencode]` adds flags before your own on every `pandora opencode`, so before a
  subcommand too: use opencode's global flags there (`args = ["--log-level", "warn"]`).

## The background service

opencode starts one background server per user, shared by every opencode run; in Pandora it
runs in the agent container, started by the first `pandora opencode`, and keeps that run's
environment. After changing the project's env (an API key, a proxy), stop it so the next run
starts a fresh one:

```sh
pandora opencode service stop
```

## Updating opencode

**Self-update is not supported.** Updates come by rebuilding the image; why:
[self-update.md](../self-update.md). Pandora sets `OPENCODE_DISABLE_AUTOUPDATE=1`, which
turns opencode's update check off.

**To update opencode**, rebuild an `opencode:latest` line, or change the pinned version on it:

```sh
pandora exec opencode --version  # the version in the container
pandora build --no-cache         # for latest; a changed pin needs no --no-cache
pandora up                       # asks to recreate the agent container
```

`--no-cache` is needed because Docker caches the install line as written: the same line
never reinstalls. Recreating keeps the volumes: sign-in and sessions stay. Builds run without
the firewall, so GitHub needs no allowlist entry. The build asks GitHub's API for the
release, which allows 60 unauthenticated requests an hour per address; past that, the build
fails with `GitHub's API refused (HTTP 403)`: build again later.
