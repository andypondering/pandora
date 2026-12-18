# kimi

Moonshot AI's Kimi Code, run by Pandora as `pandora kimi`. Tasks the same for every agent
(other repos, an instruction for working in a clone):
[how-to/agents.md](../../how-to/agents.md).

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

Requires a glibc-based image (kimi ships no musl build). The install also adds the distro's
`ripgrep` and `fd` (Debian: `fd-find`) so kimi's search and file completion work without
downloading binaries at runtime.

## Signing in

```sh
pandora kimi
```

The first run in a project asks you to `/login`: a Kimi account by device code, or a Kimi
Platform API key. `pandora kimi login` runs the same device-code sign-in without the UI. You
sign in once **per project**: kimi's sign-in, config, sessions and logs live in a project
volume at `~/.kimi-code`, which survives `stop`, `down` and recreates, but not `down -v`.

The firewall allows the Kimi account sign-in automatically, for both of its regions:
`auth.kimi.com` and `auth.kimi.ai`, and the account's API, `api.kimi.com` and `api.kimi.ai`.
Kimi's telemetry stays blocked, and Pandora sets `KIMI_DISABLE_TELEMETRY=1`; its update
check is blocked by the firewall alone.

`[kimi] auth = "shared"` is not supported: kimi keeps its OAuth credentials in
`~/.kimi-code/credentials/`, keeps its refresh lock separately in `~/.kimi-code/oauth/`,
and writes `[providers."managed:kimi-code"]` into `~/.kimi-code/config.toml`.
To authenticate across projects without signing in per project, pass an API key via
`KIMI_MODEL_*` in [`env`](../config.md#env) ([below](#an-api-key-or-another-endpoint)), or
override `/home/agent/.kimi-code` with a shared named volume in `[kimi] mounts`
([how-to/agents.md](../../how-to/agents.md#sign-in-to-an-agent)). That keeps
`credentials/`, the `oauth/` lock and `config.toml` together; avoid running concurrent
writers on one session directory, and review the cross-project trust-boundary and
`/workspaces/<dest>` caveats ([`mounts`](../config.md#mounts)).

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

A bare name takes your shell's value. A key in env is readable by the agent, which can use
it from anywhere the firewall allows until you revoke it ([`env`](../config.md#env)): use
one made for this use.
kimi reads no other key from env: `KIMI_API_KEY` or `OPENAI_API_KEY` in env does nothing.
Other providers go in `~/.kimi-code/config.toml` (kimi's docs: "Providers and models").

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

Then `pandora up`. `~/.kimi-code` is a project volume, so what kimi adds there beside your
[links](../config.md#symlinks) stays. kimi's `mounts` and `symlinks` are merged into the
top-level keys while kimi is installed in the project's image.

- **A folder of its own, never your host's `~/.kimi-code`.** The mount is writable so that
  kimi's saves work (below): the agent can write anything in that folder. Your host's
  `~/.kimi-code` holds your sign-in, which a mount hands the agent even read-only, and the
  config your host's kimi loads, which a writable mount lets the agent change
  ([`mounts`](../config.md#mounts)).
- **Mount the folder, not each file**
  ([why](../../how-to/agents.md#use-your-own-agent-settings)).
- **Link files into `~/.kimi-code`, not over it.** kimi writes sessions and logs there. A
  link path that is a real directory is refused.
- **kimi saves its UI settings through the link.** `/config`, `/theme` and `/editor` write
  `tui.toml`. With the mount above, they rewrite your host file. With a `readonly` mount,
  they fail.
- **`config.toml` stays in the volume**: `/login` writes its providers and models there.
  Linked in, it would carry one project's sign-in to every project.
- When a new link or mount takes effect: [config.md](../config.md#when-a-change-takes-effect).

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

**Self-update is not supported.** Updates come by rebuilding the image
([why](../../explanation/agents.md#why-agents-update-only-by-a-rebuild)). `kimi upgrade`
fails because its update host, `code.kimi.com`, is not allowed.

**To update kimi**, rebuild a `kimi:latest` line, or change the pinned version on it:

```sh
pandora exec kimi --version  # the version in the container
pandora build --no-cache     # for latest; a changed pin needs no --no-cache
pandora up                   # asks to recreate the agent container
```

Builds run without the firewall, so GitHub and npm need no allowlist entry. `--no-cache`,
what a rebuild keeps, and GitHub's limit on builds: [agents.md](../../how-to/agents.md#update-an-agent).
