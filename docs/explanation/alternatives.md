# Alternatives

Projects that run coding agents in a sandbox, or that solve parts of the same problem. This
page is **incomplete**: it holds what came up while designing Pandora, where each piece of
research answered a specific question (git protection, lifecycle commands, workspace paths,
getting secrets into the sandbox). It is not yet a full comparison.

## At a glance

| Project | Isolation | Network | Repo access | Notes |
|---|---|---|---|---|
| **Pandora** | Docker containers (rootful Docker Engine, Linux) | separate firewall container; nftables allowlist by IP, hostname check on 80/443 | own clone in a volume; git remote helper | Claude Code, Codex, agy, Copilot CLI, Kimi Code, opencode, pi and Qwen Code, so far |
| [Docker Sandboxes](https://docs.docker.com/ai/sandboxes/) (`sbx`) | microVM | egress proxy, hostname allowlist, credential injection | direct (read-write mount) or clone mode (read-only mount + own clone) | several agents; `sbx policy log` shows blocked requests |
| [Claude Code devcontainer](https://code.claude.com/docs/en/devcontainer) | dev container | iptables in the agent's container, loaded with `sudo` at start | read-write mount | reference setup for Claude Code |
| [Dev containers](https://containers.dev/) (VS Code, devcontainers CLI, Codespaces) | container | none by default | read-write mount at `/workspaces/<name>` | a dev environment spec, not an agent sandbox |
| [sandbox-runtime](https://github.com/anthropics/sandbox-runtime) (Anthropic) | OS sandbox: bubblewrap (Linux), Seatbelt (macOS) | proxy with domain allowlist | working dir, with write denies on `.git/config`, `.git/hooks` | no container |
| [container-use](https://container-use.com/) (Dagger) | containers | not researched | a copy of a git worktree at `/workdir` | secrets by reference (`env://`, `file://`, `op://`, `vault://`) |
| [Conductor](https://docs.conductor.build/) | not researched | not researched | one workspace per task | setup script per repo copies or links `.env` files |
| Claude Code [worktrees](https://code.claude.com/docs/en/worktrees) | none (a git worktree) | none | git worktree | `.worktreeinclude` copies ignored files into each worktree |
| Cloud agents: [Codex](https://developers.openai.com/codex/cloud/environments), [Cursor](https://cursor.com/docs/cloud-agent/setup), [Copilot](https://docs.github.com/en/copilot/how-tos/use-copilot-agents/coding-agent/customize-the-agent-environment) | hosted VM or container | provider-managed | a clone in the cloud | secrets as env vars; setup scripts |

## Findings by topic

### Network isolation

- **Claude Code devcontainer**: `init-firewall.sh` builds iptables and ipset rules at
  container start: GitHub ranges from `api.github.com/meta`, allowed domains resolved once,
  Docker's DNS rules kept. The container holds `NET_ADMIN` and `NET_RAW`; the agent's user
  may run the script through `sudo`. Pandora keeps its approach (IP sets, verified ruleset),
  moves the rules out of the agent's container, and fills the sets from its own resolver
  instead of resolving once ([firewall.md](firewall.md)).
- **Transparent hostname relays** (sandwall, agent-sandbox, E2B, Vercel Sandbox, Cilium
  `serverNames`): the firewall redirects TCP 80/443 to a relay that reads the TLS server
  name or HTTP Host without decrypting. Pandora's relay (HAProxy) works the same way, and,
  as agent-sandbox's, dials the name itself rather than the address the agent chose. As
  sandwall does, it rejects QUIC to resolved addresses and drops HTTPS/SVCB records, so
  clients send no Encrypted Client Hello. Their common gaps, Pandora's too: domain
  fronting, shared-content names. Comparison and choices:
  [hostname-filtering.md](hostname-filtering.md).
- **sbx**: a hostname-filtering egress proxy in front of a microVM. API keys stay on the host
  and the proxy adds them to outgoing requests, so the agent holds only a placeholder. Its
  resolver answers only names an allow rule matches.
- **sandbox-runtime**: a proxy with a domain allowlist, no container.
- **Cilium** (`toFQDNs`) and **OpenWrt** (dnsmasq `nftset`): the resolver's answers for an
  allowed domain become allowed addresses, so a CDN's rotation needs no refresh.

### Git protection

- **sbx clone mode**: the host repo mounted read-only at `/run/sandbox/source` (untracked
  files and `.env` included: readable by the agent); the agent's clone lives on the VM's
  disk. The host gets a `sandbox-<name>` remote whose `uploadpack` runs inside the VM, so
  host git only speaks the pack protocol. Fetching fails while the sandbox is stopped; `sbx
  rm` deletes the clone. Clone mode is refused from a linked worktree. Pandora's clone mode
  follows the same idea, without the read-only mount and with fetching from a stopped
  agent ([git.md](git.md)).
- **sbx direct mode, sandbox-runtime, nax, AI-Wrapper, squads-cli**: protect paths in a
  shared tree, each with documented gaps: [shared-tree.md](shared-tree.md).

### Workspace path in the container

| Tool | Path | Host mount? |
|---|---|---|
| sbx, direct mode | same absolute path as on the host | yes |
| sbx, without a mount | `/home/agent/workspace` | no |
| Dev containers / Codespaces | `/workspaces/<name>` (the common template) | yes |
| Claude Code devcontainer | `/workspace` | yes |
| container-use | `/workdir` | no (copy) |
| Gitpod / Ona | `/workspace/<repo>`, later `/workspaces/` | no (clone) |
| Cursor cloud agents | `/workspace` or `/agent/repos/` | no (clone) |

Tools that mount the host tree keep the host path; tools working on their own copy use a
fixed neutral path. Pandora uses `/workspaces/<name>`.

### Several repos for one agent

Cloud agents and sandboxes that take several repos clone each under one root, and most
let one repo lead (its setup, its start dir). Pandora does the same: the repo you run it in
lists the others, each cloned under `/workspaces`. Table and placement:
[multi-repo.md](../how-to/multi-repo.md#alternatives-solutions).

### Lifecycle commands

- **docker compose**: `up` creates, starts or recreates on a config change (a config-hash
  label); `down` removes containers, volumes only with `-v`; `start`/`stop`/`restart` keep
  them, and `restart` ignores config changes.
- **devcontainers CLI**: `up` reuses a running container, starts a stopped one, never
  recreates on a config change. VS Code doesn't rebuild on a config change either.
- **sbx**: `run AGENT` creates the sandbox if needed; `stop` keeps it, `rm` removes it with
  its clone; `exec`, `cp`, `ls`.
- **distrobox, toolbx**: create, enter, stop, rm; `enter` starts what is stopped.
- **Podman pods**: an infra container owns the shared network namespace, as Pandora's
  firewall does.

### Lifecycle hooks

| Tool | Hooks |
|---|---|
| docker compose | `post_start` and `pre_stop`: commands exec'd in the service container on the starts and stops compose makes; a failure fails the command |
| Docker | none; images do first-run work in their `ENTRYPOINT` by checking state (postgres runs `/docker-entrypoint-initdb.d/` only when its data dir is empty) |
| Dev containers | `onCreateCommand`, `updateContentCommand`, `postCreateCommand` on the first create; `postStartCommand` each start; `postAttachCommand` each attach; `initializeCommand` on the host |
| Gitpod | `before` each start, `init` on a fresh clone only, `command` |
| Coder | scripts on start, on stop, or on a cron schedule |
| container-use | `install_commands` after the source is copied in |
| Cloud agents | Codex: a setup script, and a maintenance script for a resumed container; Cursor (`.cursor/environment.json`): `install` after the clone at each build, required to be idempotent, and `start` at each agent start |

Most dev containers' create hooks run the repo's own setup script (`bin/setup`,
`script/setup`). Pandora's clone outlives the container, so it takes compose's
`post_start` alone and leaves first-run checks to that script
([dev-env.md](../how-to/dev-env.md#lifecycle-commands)).

### Secrets and ignored files

| Tool | How env values and ignored files get in |
|---|---|
| Claude Code worktrees | `.worktreeinclude` (gitignore syntax) copies ignored files into each worktree |
| Conductor | a setup script per repo (`cp "$CONDUCTOR_ROOT_PATH/.env" .env`) |
| sbx | `-e`, `--env-file`; API keys injected by the proxy; `sbx cp` for files |
| container-use | secret references resolved at run time; setup commands in a committed config |
| Dev containers | `containerEnv`/`remoteEnv` (`${localEnv:VAR}`), `--env-file`, `postCreateCommand` |
| Cloud agents | per-repo or per-user secret stores as env vars; setup scripts |

Pandora passes Docker's own `--mount`, `-e` and `--env-file` through, and `pandora cp` for
one-off files ([dev-env.md](../how-to/dev-env.md)).

## Ports: seeing the agent's running app

| Tool | How you reach the agent's server | Default |
|---|---|---|
| Pandora | `ports`, forwarded through the firewall to loopback, during a session | off; `127.0.0.1` |
| sbx | `-p`, `sbx ports publish` | off; `127.0.0.1` |
| Dev containers | `appPort` (published), `forwardPorts` (VS Code's tunnel), VS Code auto-forward | auto-forward on |
| container-use | ports the agent asks for, through a Dagger tunnel | every host address |
| Cursor cloud agents | every listening port, to your `localhost` | on |
| Copilot cloud sandbox | a forwarded port, at a private URL behind GitHub sign-in | off |
| Claude Desktop | previews in its own pane, own cookies | SSH forwarding off |
| Codex cloud, Claude Code on the web, Jules | none: the work comes back as a branch | n/a |

What opening the agent's server hands over, and the alternative of running its branch
yourself: [dev-server.md](dev-server.md).

## Not yet researched

Known only by name, or not yet researched:
openmoat, nax, AI-Wrapper and squads-cli beyond their git protection; Ona (formerly Gitpod)
beyond its workspace path.
