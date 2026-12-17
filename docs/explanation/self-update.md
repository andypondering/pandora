# Report: why agents don't update themselves

Pandora turns off each agent's self-update: agents are updated by rebuilding the image
([agents.md](../how-to/agents.md#updates)), never from inside the container. This report gives the
security reasons. They apply to any sandbox that runs an agent without permission prompts,
and most agent installers and dev containers turn self-update on.

## Threat

An agent running without permission prompts can be steered by anything it reads: a README, a
web page, a dependency's docs. A sandbox limits what such an agent can do by what it keeps
out of the agent's reach. Self-update needs two things a sandbox would otherwise withhold:

- **A binary the agent can write.** Updaters replace the agent's program in place, or install
  a new copy to a user-writable folder (Claude Code: `~/.local/bin`) that must come first on
  `PATH`.
- **The release host on the allowlist.** Images are built without the egress firewall;
  updates would run behind it. Claude Code needs `downloads.claude.ai`; agy needs its release
  manifest host and `storage.googleapis.com`; Codex, Copilot and pi need GitHub; Kimi Code needs `code.kimi.com`; opencode needs `opencode.ai` and npm's registry; Qwen Code needs
  npm's registry and its release host, GitHub or Alibaba Cloud's object storage.

## Security holes

1. **The agent could plant commands.** A folder on `PATH` that the agent can write shadows
   every command name, not only the agent's. Anything that runs a command by name in the
   container, the sandbox's own tooling or your shell, then runs the agent's version. In
   Pandora that would include the `git-upload-pack` that `git fetch` on your host talks to
   ([git.md](git.md)), so host git would parse a stream of the agent's choosing; and, since
   `/usr/local/bin` comes first in root's `PATH` too, `apt-get` in a root shell. Calling
   every tool by its full path would protect the sandbox's own calls, not yours.
2. **The download host may be an exfiltration channel.** agy's releases come from
   `storage.googleapis.com`, which is Google Cloud Storage for anyone: allowlisted, it lets
   the agent upload your code to any bucket. Claude Code's `downloads.claude.ai` serves only
   Anthropic's files, so it adds little beyond `api.anthropic.com`, which the agent needs
   anyway.
3. **What runs would no longer be what you reviewed.** Once the agent can replace its own
   program, every later session runs whatever the last one left there. A pinned version, an
   image your team reviewed and a check that the container matches its image all describe
   the image; a self-update changes the container behind them, out of their sight.

## What self-update would not open

- **A foothold.** The agent already runs any code as its user, and can already leave code
  that every later session runs: its config folder (`~/.claude`, `~/.gemini`, `~/.codex`, `~/.copilot`, `~/.kimi-code`, `~/.config/opencode`, `~/.pi/agent`, `~/.qwen`), kept across
  sessions for sign-in, holds settings with hooks, MCP servers, plugins and instruction files
  that load at each start. The holes above are about commands and network, not persistence.
- **A weaker download check, for Claude Code.** Its updater verifies each release manifest
  against a key built into the binary and refuses releases from before signing was enforced:
  no weaker than a verified install at build time.

## How Pandora keeps updates off

Each agent's binary is installed root-owned under `/usr/local` (Codex's package in
`/usr/local/lib/codex`, linked from `/usr/local/bin`; Qwen Code's in
`/usr/local/lib/qwen-code`), the agent runs as an unprivileged
user, and no user-writable folder is on `PATH`. Where an agent has an env switch, its
definition turns the updater off as well. Tested in December 2026:

1. **agy skips a binary it can't write.** Its updater checks that it can write the folder its
   binary is in, logs "Directory /usr/local/bin is not fully accessible ... skipping update"
   and stops; `agy update` fails the same way. `AGY_CLI_DISABLE_AUTO_UPDATE=true` keeps it
   from trying.
2. **Claude Code installs a second copy unless stopped.** `claude update` leaves the
   root-owned binary alone, installs the new release under the user's home and reports
   success, while `claude` still runs the old version. The copy does nothing, but it takes
   about 400 MB and the message is false.
3. **Claude Code needs both its switches.** `DISABLE_AUTOUPDATER=1` stops only the background
   updater; `claude update` still runs, as its docs say. `DISABLE_UPDATES=1` stops both:
   `claude update` prints "Updates are disabled by your administrator" and writes nothing.
   Pandora sets both.
4. **Codex has a config switch, no env one.** Its startup check looks for a newer release
   and offers an update by the way it was installed; for an install it doesn't recognize, as
   Pandora's, it offers none it can run. Pandora leaves Codex's config to you and recommends
   `check_for_update_on_startup = false` ([agents/codex.md](../reference/agents/codex.md#recommended-settings);
   read in Codex's source, 0.177.3).
5. **opencode has an env switch.** `OPENCODE_DISABLE_AUTOUPDATE=1` skips its update check
   (read in opencode's source, 2.5.1); Pandora sets it.
6. **Copilot runs the newest copy it finds.** Its binary unpacks its program into a
   writable cache, and with updates on it runs the newest version in any of its package
   folders (`~/.cache/copilot`, `~/.copilot`). A root-owned binary alone doesn't hold its
   version. `COPILOT_AUTO_UPDATE=false` stops the downloads and makes it run its own
   version; Pandora sets it, and runs the copy unpacked at build
   (`COPILOT_CLI_DIST_DIR`; read in Copilot's launcher, 1.0.125).
7. **Qwen Code fails to update, with a misleading message.** Its updater replaces its whole
   install folder, and takes a lock in the folder above it: `/usr/local/lib`, root's. So
   `qwen update` finds an update and fails with "Another update is already in progress"
   (tested with 0.29.9). With that folder writable, the same update succeeds and adds a
   `PATH` block to `~/.bashrc`. It has a config switch, no env one: Pandora recommends
   `general.enableAutoUpdate: false` ([agents/qwen.md](../reference/agents/qwen.md#recommended-settings)).
8. **pi can't update its own binary.** `pi update` refuses an install it didn't make ("cannot
   self-update"). `PI_SKIP_VERSION_CHECK=1` turns its new-version notice off; Pandora sets it
   (pi 1.10.0).
9. **Kimi Code can't reach its update host.** `kimi upgrade` fails with "failed to check for
   updates: fetch failed": `code.kimi.com` is not allowed (kimi 2.9.1). It has a config
   switch, no env one: Pandora recommends `[upgrade] auto_install = false`
   ([agents/kimi.md](../reference/agents/kimi.md#recommended-settings)).

The gain self-update would bring is skipping a rebuild. To update, rebuild
([agents.md](../how-to/agents.md#updates)).

## Alternatives' solutions

Full comparison of the projects surveyed: [alternatives.md](alternatives.md).

| Tool | Approach |
|---|---|
| Claude Code's dev container feature (`ghcr.io/anthropics/devcontainer-features/claude-code`) | Installs the latest Claude Code, which then updates itself. Pinning means an npm install in the Dockerfile plus `DISABLE_AUTOUPDATER=1`. |
| Claude Code's reference dev container | npm install into a user-owned prefix; its firewall allows `registry.npmjs.org`, so updates can reach npm. |
| Codex's installer | Installs as the user, into `~/.codex/packages/standalone` linked from `~/.local/bin/codex`; its update prompt reruns the installer. |
| agy's installer | Installs as the user, to `~/.local/bin/agy`; updates itself in the background unless `AGY_CLI_DISABLE_AUTO_UPDATE=true`. |

## Sources

[Claude Code setup](https://code.claude.com/docs/en/setup),
[Claude Code in a dev container](https://code.claude.com/docs/en/devcontainer),
[Claude Code network config](https://code.claude.com/docs/en/network-config),
[Claude Code's reference firewall](https://github.com/anthropics/claude-code/blob/main/.devcontainer/init-firewall.sh),
[agy install script](https://antigravity.google/cli/install.sh),
[Codex install script](https://github.com/openai/codex/blob/main/scripts/install/install.sh).
