# pi

pi, Earendil's minimal coding agent, run by Pandora as `pandora pi`. It works with many
model providers, by API key or by signing in with a plan you pay for: you choose yours and
allow its domains. Tasks the same for every agent (other repos, an instruction for working
in a clone): [how-to/agents.md](../../how-to/agents.md).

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

Requires a glibc-based image (no musl build; fails on Alpine-based images). Adds about
130 MB to the image.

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

For GitHub Copilot, `github.com` opens all of GitHub
([copilot.md](copilot.md#signing-in)). pi's full provider list: its
[providers](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/providers.md)
and
[subscriptions](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/subscriptions.md)
docs.

Then `pandora fw reload`, and sign in: `/login` in pi. A sign-in in the browser
redirects to pi's own port, which your host's browser can't reach: when the page fails to
load, paste the URL from the browser's address bar into pi. Other providers show a code to
enter on their site. An API key can also come from [`env`](../config.md#env), in your user
config or the project's local file (`ANTHROPIC_API_KEY`, `OPENROUTER_API_KEY`, ...; pi's
providers doc lists the names): the agent can use it from anywhere the firewall allows until
you revoke it.

You sign in once **per project**: pi keeps sign-ins (`auth.json`), settings and sessions in
a project volume at `~/.pi/agent`, which survives `stop`, `down` and recreates, but not
`down -v`.

### Sign in once across projects

- **Subscription tokens in [`env`](../config.md#env)** (in `~/.config/pandora/config.toml`
  or `.pandora/config.local.toml`): `ANTHROPIC_OAUTH_TOKEN` (from `claude setup-token` on
  your host; 1-year lifetime, [claude.md](claude.md#signing-in)) or
  `COPILOT_GITHUB_TOKEN` (a fine-grained PAT with "Copilot Requests",
  [copilot.md](copilot.md#signing-in)). An entry in `auth.json` takes precedence over env
  tokens, so skip `/login` in projects using env tokens. The agent can read the token and
  use it from anywhere the firewall allows until it expires or you revoke it.
- **Shared sign-in across projects** (for any provider signed in with `/login`): in
  `~/.config/pandora/config.toml` (or `.pandora/config.local.toml`):

  ```toml
  [pi]
  auth = "shared"
  ```

  Then `pandora up` (recreates the agent container when changed). Pandora mounts the shared
  volume `pandora-auth-pi` and links `~/.pi/agent/auth.json` into it while keeping each
  project's settings, trusted folders and sessions in its own volume. `pandora down -v`
  and `pandora move` leave `pandora-auth-pi` intact; manage it with plain Docker volume
  commands. Switching back to `auth = "project"` unlinks `~/.pi/agent/auth.json` without
  migrating credentials. Because `auth.json` is writable, any project with
  `[pi] auth = "shared"` (and any other agent in that container) can overwrite or delete it;
  concurrent containers sharing one `auth.json` rely on pi's own lock and can still race
  on token refresh ([config.md](../config.md#agent-settings)). To share extensions,
  sessions or trust too, override `/home/agent/.pi/agent` with a shared named volume in
  `[pi] mounts` instead ([how-to/agents.md](../../how-to/agents.md#sign-in-to-an-agent)),
  noting `trust.json` is keyed by `/workspaces/<dest>` and `PI_CODING_AGENT_SESSION_DIR`
  can separate sessions.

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

Then `pandora up`. `~/.pi/agent` is a project volume, so what pi adds there beside your
[links](../config.md#symlinks) stays. A project's own `.pi/settings.json` overrides yours
key by key, once the project is trusted. pi's `mounts` and `symlinks` are merged into the
top-level keys while pi is installed in the project's image.

- **A folder of its own, never your host's `~/.pi/agent`.** The mount is writable so that pi's
  saves work (below): the agent can write anything in that folder. Your host's `~/.pi/agent`
  holds your sign-ins (`auth.json`), which a mount hands the agent even read-only, and a
  `settings.json` that lists the packages and extensions your host's pi loads: through a
  writable mount, the agent could add its own code there ([`mounts`](../config.md#mounts)).
- **Mount the folder, not each file**
  ([why](../../how-to/agents.md#use-your-own-agent-settings)).
- **Link files into `~/.pi/agent`, not over it.** pi writes sessions there. A link path that
  is a real directory is refused.
- **pi saves its settings through the link.** `/settings`, `/model` and `pi config` write
  `settings.json`. With the mount above, they rewrite your host file. With a `readonly`
  mount, they fail.
- **`auth.json`** beside it holds your sign-ins and keys: don't link your host's file in
  (use `[pi] auth = "shared"` [above](#sign-in-once-across-projects) to share sign-ins
  across projects).
- `args` in `[pi]` adds flags before your own on every `pandora pi`. pi takes a subcommand
  only as its first word: with any `args`, `pandora pi install ...` sends "install ..." to
  the model as a prompt. Run subcommands as `pandora exec pi install ...` then.
- When a new link or mount takes effect: [config.md](../config.md#when-a-change-takes-effect).

## Updating pi

**Self-update is not supported.** Updates come by rebuilding the image
([why](../../explanation/agents.md#why-agents-update-only-by-a-rebuild)). Pandora turns off
pi's new-version check (`PI_SKIP_VERSION_CHECK=1`), and `pi update` refuses this install
(`pi update --extensions` still updates your pi packages).

**To update pi**, rebuild a `pi:latest` line, or change the pinned version on it:

```sh
pandora exec pi --version  # the version in the container
pandora build --no-cache   # for latest; a changed pin needs no --no-cache
pandora up                 # asks to recreate the agent container
```

Builds run without the firewall, so GitHub needs no allowlist entry. `--no-cache`, what a
rebuild keeps, and GitHub's limit on builds: [agents.md](../../how-to/agents.md#update-an-agent).
