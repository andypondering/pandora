# qwen

Alibaba's Qwen Code, run by Pandora as `pandora qwen`. What is the same for every agent:
[agents.md](../../how-to/agents.md).

## Enabling qwen

Uncomment its line in `.pandora/Dockerfile`, then run `pandora up`:

```dockerfile
RUN pandora-install qwen:latest
```

| Line | Installs |
|---|---|
| `pandora-install qwen:latest` | the latest release |
| `pandora-install qwen:0.29.10` | that release |
| `pandora-install qwen` | the latest release |

The install takes the release's standalone tarball from GitHub, which bundles its own Node,
and checks the tarball's sha256 against the release's `SHA256SUMS`, and that list's sha256
against the digest GitHub's release API gives. Qwen publishes no signature there, so there
is none to check. The tarball goes to `/usr/local/lib/qwen-code`, run as
`/usr/local/bin/qwen`, root-owned and outside `$HOME`, so neither the agent nor a home
volume can replace it. glibc images only: qwen ships no musl build.

## Signing in

```sh
pandora qwen
```

The first run in a project asks how to sign in (`/auth` changes it later). You sign in once
**per project**: qwen's sign-in, sessions and settings live in the project's volume
`pandora-<key>-qwen-config` at `~/.qwen`, which survives `stop`, `down` and recreates, but
not `down -v`.

The firewall allows the Qwen account sign-in automatically: `auth.qwen.ai` and
`chat.qwen.ai`, and the account's API, `api.qwen.ai`. Qwen's usage statistics and update
check stay blocked: Pandora sets `QWEN_USAGE_STATISTICS_ENABLED=0` and
`QWEN_CODE_MODELS_DEV_REFRESH=off` (the daily model catalog refresh; qwen uses the one it
ships).

### An API key or another endpoint

With an API key instead, allow its host in the `[qwen]` table of your user config or the
project's local file, and pass the key as env:

| API | env | allow |
|---|---|---|
| Alibaba Cloud Model Studio, Coding Plan | `BAILIAN_CODING_PLAN_API_KEY`, `OPENAI_BASE_URL=https://coding-intl.dashscope.aliyuncs.com/v1` | `coding-intl.dashscope.aliyuncs.com` |
| any OpenAI-compatible API | `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_MODEL` | its host |

```toml
env = ["OPENAI_API_KEY", "OPENAI_BASE_URL=https://openrouter.ai/api/v1"]

[qwen]
firewall.allowlist = ["openrouter.ai"]
```

A bare name takes your shell's value ([`env`](../config.md#env)). The env is set for the
whole agent container, so every agent in it sees it. Each plan's region has its own host:
the plan's docs name it. `/auth` in qwen asks for a key and its region instead, saved in
the volume.

## Permission prompts

Pandora runs qwen with `--yolo`: it approves every tool call. qwen takes `--yolo` only on
the bare command: before a subcommand, it reads both as a prompt (`qwen --yolo mcp list`
asks the model "mcp list"), so Pandora passes it to the bare command only:
`pandora qwen` and `pandora qwen -p "..."` get it; `pandora qwen mcp list` doesn't.
Pandora also sets `QWEN_CODE_SUPPRESS_YOLO_WARNING=1`, which silences the warning that
`-p` with `--yolo` runs without a sandbox: the container is the sandbox.

To get the prompts back, in your user config or the project's local file:

```toml
[qwen]
skip_permissions = false
```

It applies from the next run.

## Your qwen settings

Keep your files in a folder on your host:

```
/path/to/qwen
├── settings.json    # your qwen settings
└── QWEN.md          # qwen's global instructions
```

In your user config (every project) or the project's local file, in the `[qwen]` table;
replace `/path/to/qwen`.

```toml
[qwen]
mounts = ["type=bind,src=/path/to/qwen,dst=/mnt/qwen,readonly"]
symlinks = [
  "/mnt/qwen/settings.json:/etc/qwen-code/system-defaults.json",
  "/mnt/qwen/QWEN.md:~/.qwen/QWEN.md",
]
```

Then `pandora up`. Pandora's image leaves `/etc/qwen-code` empty for this link. The general rules (mount the folder, link single files, adding later):
[agents.md](../../how-to/agents.md#your-agent-settings).

**`settings.json` goes to `/etc/qwen-code/system-defaults.json`, not `~/.qwen`.** qwen saves
what you pick in `/auth`, `/model` and `/settings` to `~/.qwen/settings.json`, which would
write your host file through the link, or fail on a `readonly` mount. Its system defaults
file is the lowest of its layers and qwen never writes it: qwen's own `~/.qwen/settings.json`,
in the project's volume, and a project's `.qwen/settings.json` override it key by key.

- **Not `/etc/qwen-code/settings.json`**: that is qwen's system settings file, which
  overrides every project's own settings.
- `/memory` adds to `~/.qwen/QWEN.md`: with a `readonly` mount, edit it on your host.

### Recommended settings

```json
{
  "general": { "enableAutoUpdate": false }
}
```

- **`general.enableAutoUpdate: false`**: qwen updates in Pandora only by a rebuild. qwen has
  no env switch for it; its update check fails behind the firewall anyway, and an update
  could not replace the root-owned install ([below](#updating-qwen)).

## Updating qwen

**Self-update is not supported.** Updates come by rebuilding the image; why:
[self-update.md](../../explanation/self-update.md). `qwen update` fails: it needs to write the folder above
its install, `/usr/local/lib`, which is root's (it says "Another update is already in
progress": its lock file can't be made there).

**To update qwen**, rebuild a `qwen:latest` line, or change the pinned version on it:

```sh
pandora exec qwen --version  # the version in the container
pandora build --no-cache     # for latest; a changed pin needs no --no-cache
pandora up                   # asks to recreate the agent container
```

`--no-cache` is needed because Docker caches the install line as written: the same line
never reinstalls. Recreating keeps the volume: sign-in and sessions stay. Builds run without
the firewall, so GitHub needs no allowlist entry. The build asks GitHub's API for the
release, which allows 60 unauthenticated requests an hour per address; past that, the build
fails with `GitHub's API refused (HTTP 403)`: build again later.
