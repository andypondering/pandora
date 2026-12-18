# qwen

Alibaba's Qwen Code, run by Pandora as `pandora qwen`. Tasks the same for every agent
(other repos, an instruction for working in a clone):
[how-to/agents.md](../../how-to/agents.md).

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

Requires a glibc-based image (qwen ships no musl build).

## Signing in

```sh
pandora qwen
```

The first run in a project asks how to sign in (`/auth` changes it later). You sign in once
**per project**: qwen's sign-in, sessions and settings live in a project volume at
`~/.qwen`, which survives `stop`, `down` and recreates, but not `down -v`.

Neither an env subscription token nor `[qwen] auth = "shared"` is supported: qwen opens
`~/.qwen/subscription_credentials.json` without following symlinks (`O_NOFOLLOW`) at the
root of `~/.qwen` and writes provider state into `~/.qwen/settings.json`.
For multi-project or unattended container use, pass an API key in
[`env`](../config.md#env) ([below](#an-api-key-or-another-endpoint)), or override
`/home/agent/.qwen` with a shared named volume in `[qwen] mounts`
([how-to/agents.md](../../how-to/agents.md#sign-in-to-an-agent)). That keeps
`subscription_credentials.json`, its lock file and `settings.json` together; a crash
mid-refresh can delete `subscription_credentials.json` for every container sharing the
volume, `QWEN_RUNTIME_DIR` can separate sessions and logs if desired, and cross-project
trust-boundary and `/workspaces/<dest>` caveats apply ([`mounts`](../config.md#mounts)).

The firewall allows the Qwen account sign-in automatically: `auth.qwen.ai` and
`chat.qwen.ai`, and the account's API, `api.qwen.ai`. Qwen's usage statistics stay blocked,
and Pandora sets `QWEN_USAGE_STATISTICS_ENABLED=0`; its update check is blocked by the
firewall alone. Pandora also sets `QWEN_CODE_MODELS_DEV_REFRESH=off`, which turns off the
daily model catalog refresh: qwen uses the catalog it ships.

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

A bare name takes your shell's value. A key in env is readable by the agent, which can use
it from anywhere the firewall allows until you revoke it ([`env`](../config.md#env)): use
one made for this use.
Each plan's region has its own host: the plan's docs name it. `/auth` in qwen asks for a key
and its region instead, saved in the volume.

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

Then `pandora up`. Pandora's base images leave `/etc/qwen-code` empty for this
[link](../config.md#symlinks). qwen's `mounts` and `symlinks` are merged into the
top-level keys while qwen is installed in the project's image.

**`settings.json` goes to `/etc/qwen-code/system-defaults.json`, not `~/.qwen`.** qwen saves
what you pick in `/auth`, `/model` and `/settings` to `~/.qwen/settings.json`, which would
write your host file through the link, or fail on a `readonly` mount. Its system defaults
file is the lowest of its layers and qwen never writes it: qwen's own `~/.qwen/settings.json`,
in the project's volume, and a project's `.qwen/settings.json` override it key by key.

- **A folder of its own, never your host's `~/.qwen`.** That holds your host's sign-in,
  which a mount hands the agent even read-only, and settings that name commands your host's
  qwen runs, such as MCP servers: through a writable mount, the agent could plant its own
  ([`mounts`](../config.md#mounts)).
- **Mount the folder, not each file**
  ([why](../../how-to/agents.md#use-your-own-agent-settings)).
- **Link files into `~/.qwen`, not over it.** qwen writes sessions and logs there. A link
  path that is a real directory is refused.
- **Not `/etc/qwen-code/settings.json`**: that is qwen's system settings file, which
  overrides every project's own settings.
- `/memory` adds to `~/.qwen/QWEN.md`: with a `readonly` mount, edit it on your host.
- When a new link or mount takes effect: [config.md](../config.md#when-a-change-takes-effect).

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

**Self-update is not supported.** Updates come by rebuilding the image
([why](../../explanation/agents.md#why-agents-update-only-by-a-rebuild)). `qwen update`
fails because the install is root-owned.

**To update qwen**, rebuild a `qwen:latest` line, or change the pinned version on it:

```sh
pandora exec qwen --version  # the version in the container
pandora build --no-cache     # for latest; a changed pin needs no --no-cache
pandora up                   # asks to recreate the agent container
```

Builds run without the firewall, so GitHub needs no allowlist entry. `--no-cache`, what a
rebuild keeps, and GitHub's limit on builds: [agents.md](../../how-to/agents.md#update-an-agent).
