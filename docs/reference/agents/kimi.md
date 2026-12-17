# kimi

Moonshot AI's Kimi Code, run by Pandora as `pandora kimi`. What is the same for every agent:
[agents.md](../../how-to/agents.md).

## Enabling kimi

Uncomment its line in `.pandora/Dockerfile`, then run `pandora up`:

```dockerfile
RUN pandora-install kimi:latest
```

| Line | Installs |
|---|---|
| `pandora-install kimi:latest` | the latest release |
| `pandora-install kimi:2.10.0` | that release |
| `pandora-install kimi` | the latest release |

The install takes the release's tarball from GitHub, one binary with its own Node built in,
and checks its sha256 against the digest GitHub's release API gives. Moonshot publishes no
signature, so there is none to check. The latest release is the version npm's registry
tags `latest`: the GitHub repo also releases kimi's desktop app and daily canaries. The
binary goes to `/usr/local/bin/kimi`, root-owned and outside `$HOME`, so neither the agent
nor a home volume can replace it. glibc images only: kimi ships no musl build.

The install also adds the distro's `ripgrep` and `fd` (Debian: `fd-find`), which kimi's
search and file completion use: otherwise kimi downloads its own at runtime, from a host the
firewall blocks.

## Signing in

```sh
pandora kimi
```

The first run in a project asks you to `/login`: a Kimi account by device code, or a Kimi
Platform API key. `pandora kimi login` runs the same device-code sign-in without the UI. You
sign in once **per project**: kimi's sign-in, config, sessions and logs live in the project's
volume `pandora-<key>-kimi-config` at `~/.kimi-code`, which survives `stop`, `down` and
recreates, but not `down -v`.

The firewall allows the Kimi account sign-in automatically, for both of its regions:
`auth.kimi.com` and `auth.kimi.ai`, and the account's API, `api.kimi.com` and `api.kimi.ai`.
Kimi's telemetry and update check stay blocked: Pandora sets `KIMI_DISABLE_TELEMETRY=1`.

### An API key or another endpoint

With an API key instead, allow its host in the `[kimi]` table of your user config or the
project's local file. A key entered in `/login` is saved in the volume; a key passed as env
works for one model, which kimi adds for the run without saving it:

| API | env | allow |
|---|---|---|
| Kimi Platform | key in `/login` | `api.moonshot.ai` |
| any OpenAI-compatible API | `KIMI_MODEL_NAME`, `KIMI_MODEL_API_KEY`, `KIMI_MODEL_PROVIDER_TYPE=openai`, `KIMI_MODEL_BASE_URL` | its host |

```toml
env = [
  "KIMI_MODEL_API_KEY",
  "KIMI_MODEL_NAME=deepseek/deepseek-chat",
  "KIMI_MODEL_PROVIDER_TYPE=openai",
  "KIMI_MODEL_BASE_URL=https://openrouter.ai/api/v1",
]

[kimi]
firewall.allowlist = ["openrouter.ai"]
```

A bare name takes your shell's value ([`env`](../config.md#env)). The env is set for the
whole agent container, so every agent in it sees it. kimi reads no other key from env:
`KIMI_API_KEY` or `OPENAI_API_KEY` in env does nothing. Other providers go in
`~/.kimi-code/config.toml` (kimi's docs: "Providers and models").

## Permission prompts

Pandora runs kimi with `--auto` (Never Ask): it approves every tool call. `--yolo` would
still ask before risky actions.

kimi refuses `--auto` beside a prompt ("Cannot combine --prompt with --auto"), and a prompt
run never asks anyway, so `pandora kimi -p "..."` (or `--prompt`, `--prompt=...`, `-p...`)
runs without it. This holds for a `-p` in `args` of `[kimi]` too. A `-p` bundled with other
short flags, such as `-cp "..."`, is not seen: kimi then fails with that error. Write
`-c -p "..."` instead.

To get the prompts back, in your user config or the project's local file:

```toml
[kimi]
skip_permissions = false
```

It applies from the next run.

## Your kimi settings

Keep your files in a folder on your host:

```
/path/to/kimi
├── tui.toml    # your kimi UI and update settings
└── AGENTS.md   # kimi's global instructions
```

In your user config (every project) or the project's local file, in the `[kimi]` table;
replace `/path/to/kimi`.

```toml
[kimi]
mounts = ["type=bind,src=/path/to/kimi,dst=/mnt/kimi"]
symlinks = [
  "/mnt/kimi/tui.toml:~/.kimi-code/tui.toml",
  "/mnt/kimi/AGENTS.md:~/.kimi-code/AGENTS.md",
]
```

Then `pandora up`. `~/.kimi-code` is the project's volume, so what kimi adds there beside
your links stays. The general rules (mount the folder, link single files, adding later):
[agents.md](../../how-to/agents.md#your-agent-settings).

- **kimi saves its UI settings through the link.** `/config`, `/theme` and `/editor` write
  `tui.toml`. With the mount above, they rewrite your host file. With a `readonly` mount,
  they fail.
- **`config.toml` stays in the volume**: `/login` writes its providers and models there.
  Linked in, it would carry one project's sign-in to every project.

### Recommended settings

In `tui.toml`:

```toml
[upgrade]
auto_install = false
```

- **`auto_install = false`**: kimi updates in Pandora only by a rebuild. kimi has no env
  switch for it; its update check fails behind the firewall anyway, and an update could not
  replace the root-owned binary ([below](#updating-kimi)).

## Updating kimi

**Self-update is not supported.** Updates come by rebuilding the image; why:
[self-update.md](../../explanation/self-update.md). `kimi upgrade` fails with "failed to check for updates:
fetch failed": its update host, `code.kimi.com`, is not allowed.

**To update kimi**, rebuild a `kimi:latest` line, or change the pinned version on it:

```sh
pandora exec kimi --version  # the version in the container
pandora build --no-cache     # for latest; a changed pin needs no --no-cache
pandora up                   # asks to recreate the agent container
```

`--no-cache` is needed because Docker caches the install line as written: the same line
never reinstalls. Recreating keeps the volume: sign-in and sessions stay. Builds run without
the firewall, so GitHub and npm need no allowlist entry. The build asks GitHub's API for the
release, which allows 60 unauthenticated requests an hour per address; past that, the build
fails with `GitHub's API refused (HTTP 403)`: build again later.
