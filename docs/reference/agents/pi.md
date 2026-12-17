# pi

pi, Earendil's minimal coding agent, run by Pandora as `pandora pi`. It works with many
model providers, by API key or by signing in with a plan you pay for: you choose yours and
allow its domains. What is the same for every agent: [agents.md](../../how-to/agents.md).

## Enabling pi

Uncomment its line in `.pandora/Dockerfile`, then run `pandora up`:

```dockerfile
RUN pandora-install pi:latest
```

| Line | Installs |
|---|---|
| `pandora-install pi:latest` | the latest release |
| `pandora-install pi:1.10.0` | that release |
| `pandora-install pi` | the latest release |

The install takes the release's tarball from GitHub and checks the tarball's sha256 against
the release's `SHA256SUMS`, and that list's sha256 against the digest GitHub's release API
gives. pi publishes no signature, so there is none to check. The tarball holds one binary
that needs no Node.js, and the files it reads beside it. They go to `/usr/local/lib/pi`,
linked from `/usr/local/bin/pi`, root-owned and outside `$HOME`, so neither the agent nor a
home volume can replace them. pi's own installer takes the npm package instead, which needs
Node.js. There is no build for musl, so the install fails on an Alpine-based image. pi adds
about 130 MB to the image.

## Choosing a provider

Pandora allows no model provider: allow your provider's domains in the `[pi]` table of your
user config or the project's local file. They join the allowlist while pi is installed in
the project's image:

| Provider | Allow |
|---|---|
| Anthropic (API key) | `api.anthropic.com` |
| Anthropic (Claude sign-in) | `claude.ai`, `platform.claude.com`, `api.anthropic.com` |
| OpenAI (ChatGPT or Codex sign-in, or API key) | `chatgpt.com`, `auth.openai.com`, `api.openai.com` |
| GitHub Copilot | `github.com`, `api.githubcopilot.com`, `api.individual.githubcopilot.com` (or `api.business.`, `api.enterprise.`) |
| Google Gemini (API key) | `generativelanguage.googleapis.com` |
| OpenRouter | `openrouter.ai` |
| xAI (SuperGrok sign-in or API key) | `auth.x.ai`, `api.x.ai` |
| Kimi Code | `auth.kimi.com`, `api.kimi.com` |
| OpenCode Go and Zen | `opencode.ai` |
| DeepSeek, Z.ai (GLM), Moonshot, Mistral, Groq | `api.deepseek.com`, `api.z.ai`, `api.moonshot.ai`, `api.mistral.ai`, `api.groq.com` |

```toml
[pi]
firewall.allowlist = ["openrouter.ai"]
```

The firewall serves the whole agent container: an entry here is open to every agent in it,
not only to pi. pi's full provider list: its
[providers](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/providers.md)
and [subscriptions](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/subscriptions.md)
docs.

Then `pandora firewall reload`, and sign in: `/login` in pi. A sign-in in the browser
redirects to pi's own port, which your host's browser can't reach: when the page fails to
load, paste the URL from the browser's address bar into pi. Other providers show a code to
enter on their site. An API key can also come from the project's env (`ANTHROPIC_API_KEY`,
`OPENROUTER_API_KEY`, ...); pi's providers doc lists the names.

You sign in once **per project**: pi keeps sign-ins (`auth.json`), settings and sessions in
`~/.pi/agent`, the project's volume `pandora-<key>-pi-config`, which survives `stop`, `down`
and recreates, but not `down -v`.

The firewall always allows `pi.dev`, where pi refreshes its model list (it ships one, used
when the refresh fails). pi sends no telemetry.

## Permission prompts

pi has none: it runs every tool call without asking, so Pandora passes it no flag, and
`skip_permissions = false` changes nothing for pi.

**pi asks once per project whether to trust it**, when the repo has pi files that run code
or change pi's behavior: `.pi/settings.json`, `.pi/mcp.json`, `.pi/extensions`, `.pi/skills`
and the like, or `.agents/skills`. Trusting loads them, extensions included. The answer is
kept in the project's volume (`trust.json`); `/trust` changes it. Pandora keeps the
question: pi's `--approve` would load a repo's extensions without it. To skip it in every
project, add `--approve` to `args` ([below](#your-pi-settings)), with its catch. `AGENTS.md`
and `CLAUDE.md` load either way.

## Your pi settings

Keep your files in a folder on your host:

```
/path/to/pi
├── settings.json   # your pi settings
└── AGENTS.md       # pi's global instructions
```

In your user config (every project) or the project's local file, in the `[pi]` table;
replace `/path/to/pi`.

```toml
[pi]
mounts = ["type=bind,src=/path/to/pi,dst=/mnt/pi"]
symlinks = [
  "/mnt/pi/settings.json:~/.pi/agent/settings.json",
  "/mnt/pi/AGENTS.md:~/.pi/agent/AGENTS.md",
]
```

Then `pandora up`. `~/.pi/agent` is the project's volume, so what pi adds there beside your
links stays. A project's own `.pi/settings.json` overrides yours key by key, once the project
is trusted. The general rules (mount the folder, link single files, adding later):
[agents.md](../../how-to/agents.md#your-agent-settings).

- **pi saves its settings through the link.** `/settings`, `/model` and `pi config` write
  `settings.json`. With the mount above, they rewrite your host file. With a `readonly`
  mount, they fail.
- **`auth.json`** beside it holds your sign-ins and keys: don't link one in.
- `args` in `[pi]` adds flags before your own on every `pandora pi`. pi takes a subcommand
  only as its first word: with any `args`, `pandora pi install ...` sends "install ..." to
  the model as a prompt. Run subcommands as `pandora exec pi install ...` then.

## Updating pi

**Self-update is not supported.** Updates come by rebuilding the image; why:
[self-update.md](../../explanation/self-update.md). Pandora sets `PI_SKIP_VERSION_CHECK=1`, which turns
pi's check for a new version off. `pi update` refuses this install ("cannot self-update");
`pi update --extensions` still updates your pi packages.

**To update pi**, rebuild a `pi:latest` line, or change the pinned version on it:

```sh
pandora exec pi --version  # the version in the container
pandora build --no-cache   # for latest; a changed pin needs no --no-cache
pandora up                 # asks to recreate the agent container
```

`--no-cache` is needed because Docker caches the install line as written: the same line
never reinstalls. Recreating keeps the volume: sign-in and sessions stay. Builds run without
the firewall, so GitHub needs no allowlist entry. The build asks GitHub's API for the
release, which allows 60 unauthenticated requests an hour per address; past that, the build
fails with `GitHub's API refused (HTTP 403)`: build again later.
