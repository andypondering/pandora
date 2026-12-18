# Coding-agent sandboxes compared

Tools that isolate coding agents differ along five main axes: how the sandbox boundary is
enforced, how egress is filtered, how the repository enters and leaves the sandbox, how
secrets and ignored files are passed in, and how running dev servers are exposed.

## At a glance

| Project | Isolation | Network | Repo access | Notes |
|---|---|---|---|---|
| **Pandora** | Docker containers (rootful Docker Engine, Linux) | separate firewall container; nftables allowlist by IP, hostname check on 80/443 | own clone in a volume; git remote helper | Claude Code, Codex, agy, Copilot CLI, Kimi Code, opencode, pi and Qwen Code |
| [Docker Sandboxes](https://docs.docker.com/ai/sandboxes/) (`sbx`) | microVM, own Docker daemon inside; macOS, Windows, Linux (KVM) | egress proxy, hostname allowlist, credential injection | direct (read-write mount) or clone mode (read-only mount + own clone) | several agents; `sbx policy log` shows blocked requests |
| [Claude Code devcontainer](https://code.claude.com/docs/en/devcontainer) | dev container | iptables in the agent's container, loaded with `sudo` at start | read-write mount | reference setup for Claude Code |
| [Dev containers](https://containers.dev/) (VS Code, devcontainers CLI, Codespaces) | container | none by default | read-write mount at `/workspaces/<name>` | a dev environment spec, not an agent sandbox |
| [sandbox-runtime](https://github.com/anthropics/sandbox-runtime) (Anthropic) | OS sandbox around one host process: bubblewrap (Linux), Seatbelt (macOS), Windows in alpha | proxy with domain allowlist | working dir, with write denies on `.git/config`, `.git/hooks` | no container; a beta research preview |
| [container-use](https://github.com/dagger/container-use) (Dagger) | containers; the agent runs on the host and calls it as an MCP server | none documented | a copy of a git worktree at `/workdir`, one git branch per environment | secrets by reference (`env://`, `file://`, `op://`, `vault://`); archived |
| Claude Code [worktrees](https://code.claude.com/docs/en/worktrees) | none (a git worktree) | none | git worktree | `.worktreeinclude` copies ignored files into each worktree |
| Cloud agents: [Codex](https://developers.openai.com/codex/cloud/environments), [Cursor](https://cursor.com/docs/cloud-agent/setup), [Copilot](https://docs.github.com/en/copilot/how-tos/use-copilot-agents/coding-agent/customize-the-agent-environment) | hosted VM or container | provider-managed | a clone in the cloud | secrets as env vars; setup scripts |

## Features compared

| Feature | Pandora | sbx | sandbox-runtime | container-use | Dev containers |
|---|---|---|---|---|---|
| Egress allowlist the agent can't change | separate firewall container | host-side proxy | host-side proxy | none | none by default; Claude Code's: in the agent's container, loaded with `sudo` |
| Blocked requests shown by name | `pandora logs`: blocked lookups, connections the relay refused | `sbx policy log` | violations by domain | - | - |
| Allow a domain from the CLI | no: edit the config, then `pandora fw reload` | `sbx policy allow network` | through `--control-fd`, from a program | - | - |
| Agent's own clone, host repo not mounted | yes | clone mode, with a read-only mount of the host repo | no | a copy and a branch | no |
| The agent's ports on your host | `ports`, during a session | `-p`, `sbx port publish` | binding off by default (`allowLocalBinding`) | ports on commands and services | `forwardPorts`, `appPort` |
| Containers inside the sandbox | `nested_containers`: rootless Podman | a private Docker daemon in the VM | n/a | services beside the environment | a Docker-in-Docker feature, `dockerComposeFile` |
| Sign in once for every project | opt-in: `env` token, `<agent>.auth = "shared"`, or shared named volume via `mounts` | `sbx secret`, global | the host's sign-in | the host's sign-in | per dev container |
| Credentials the agent can't read | no: env values are readable | proxy injection | `credentials.*`: masking, SigV4 signing | references resolved at run time, scrubbed from logs | no |
| Hosts | Linux, rootful Docker Engine | macOS, Windows, Linux (KVM) | macOS, Linux, Windows (alpha) | macOS, Linux | all |
| Resource limits | none | `--cpus`, `--memory` | - | - | `hostRequirements` (minimums), `runArgs` |
| Detach and reattach a session | no | `-d`, `sbx attach` | - | the agent runs on the host | n/a |
| Throwaway run | `pandora down -v` afterwards | `sbx run --rm` | inherent | `delete` | `--remove-existing-container` |
| Several sandboxes per repo | `--instance NAME` | `sbx run --name` | inherent | multiple environments | named volumes/configs per repo |
| Image refresh | `pandora build --no-cache` | `--pull`, templates | n/a | base image | `--build-no-cache`, `upgrade` |
| Shell completion | no | yes | no | yes | no |
| Reviewing the agent's work | plain git (`git fetch pandora`) | git remote `sandbox-<name>` | n/a | `diff`, `log`, `merge`, `apply`, `checkout` | n/a |

## Findings by topic

### Network isolation

- **Claude Code devcontainer**: `init-firewall.sh` loads `iptables` and `ipset` rules at
  container start using GitHub ranges from `api.github.com/meta`, one-time domain
  resolution, and Docker's DNS rules. The container keeps `NET_ADMIN` and `NET_RAW`, and
  the agent's user can invoke the script with `sudo`. Pandora separates the ruleset into
  its own firewall container and populates IP sets dynamically from its resolver
  ([firewall.md](firewall.md)).
- **Transparent hostname relays** (`sandwall`, `agent-sandbox`, E2B, Vercel Sandbox, Cilium
  `serverNames`): redirect TCP 80/443 to a relay that checks TLS `SNI` or HTTP `Host`
  without decrypting. Pandora's HAProxy relay dials the inspected hostname itself (like
  `agent-sandbox`), rejects QUIC to resolved addresses, and strips `HTTPS`/`SVCB` records
  to prevent Encrypted Client Hello (like `sandwall`), sharing the standard limits of
  domain fronting and shared-content hosts ([hostname-filtering.md](hostname-filtering.md)).
- **`sbx`**: places a hostname-filtering egress proxy in front of a microVM, injecting API
  keys on the host so the sandbox holds only placeholders. It denies TCP by default, turns
  UDP off, answers only allowlisted DNS queries, and offers a `balanced` domain preset plus
  organization policy overrides.
- **`sandbox-runtime`**: enforces a domain allowlist through host-side HTTP and SOCKS5
  proxies around an OS-sandboxed process.
- **Cilium (`toFQDNs`) and OpenWrt (`dnsmasq` `nftset`)**: populate allowed IP sets from
  DNS answers so CDN rotation does not break active sessions.

### Git protection

- **`sbx` clone mode**: mounts the host repository read-only at `/run/sandbox/source`
  (making untracked files and `.env` readable to the agent) while giving the agent its own
  clone inside the VM and a `sandbox-<name>` remote on the host. Fetching fails when the
  sandbox is stopped, `sbx rm` removes the clone, and linked worktrees are rejected.
  Pandora's clone mode omits the read-only host mount and supports fetching while the agent
  is stopped ([git.md](git.md)).
- **Shared-tree sandboxes** (`sbx` direct mode, `sandbox-runtime`, and related wrappers):
  keep the host checkout mounted read-write and try to lock down `.git` paths, leaving
  structural gaps covered in [shared-tree.md](shared-tree.md).

### Workspace path in the container

| Tool | Path | Host mount? |
|---|---|---|
| `sbx`, direct mode | same absolute path as on the host | yes |
| `sbx`, without a mount | `/home/agent/workspace` | no |
| Dev containers / Codespaces | `/workspaces/<name>` | yes |
| Claude Code devcontainer | `/workspace` | yes |
| `container-use` | `/workdir` | no (copy) |
| Gitpod / Ona | `/workspace/<repo>`, `/workspaces/` | no (clone) |
| Cursor cloud agents | `/workspace` or `/agent/repos/` | no (clone) |

Tools that mount the host tree generally preserve the host path; tools operating on an
isolated copy or clone use a fixed neutral path. Pandora uses `/workspaces/<name>`.

### Several repos for one agent

Sandboxes and cloud agents that support multi-repo tasks—including Claude Code (`--add-dir`
and cloud), Codex cloud, Docker Sandboxes (`PATH:TARGET`), Gitpod/Ona, Coder, and Cursor
cloud—typically clone each repository side by side under a common root and designate one
primary repository to supply configuration and the starting directory. Single-repo
environments such as Codespaces omit multi-repo workspaces. Pandora follows the primary-repo
umbrella model ([multi-repo.md](multi-repo.md)).

### Lifecycle commands

- **`docker compose`**: `up` creates, starts, or recreates on config changes; `down`
  removes containers (and volumes with `-v`); `start`/`stop`/`restart` keep them without
  recreating on config changes.
- **devcontainers CLI**: `up` reuses a running container or starts a stopped one without
  recreating on config changes; `stop` and `down` are unimplemented in the CLI.
- **`sbx`**: `run AGENT` creates as needed; `stop` preserves state; `rm` removes the
  sandbox and clone; provides `exec`, `cp`, and `ls`.
- **`distrobox` / `toolbx`**: `create`, `enter` (starts if stopped), `stop`, `rm`.
- **Podman pods**: an infra container holds the shared network namespace, similar to
  Pandora's firewall container.

### Lifecycle hooks

| Tool | Hooks |
|---|---|
| `docker compose` | `post_start` and `pre_stop`: run inside the service container on Compose starts and stops |
| Docker | none; images run first-boot checks inside `ENTRYPOINT` |
| Dev containers | `onCreateCommand`, `updateContentCommand`, `postCreateCommand`, `postStartCommand`, `postAttachCommand`, and host-side `initializeCommand` |
| Gitpod | `before` each start, `init` on a fresh clone, `command` |
| Coder | scripts on start, stop, or cron schedule |
| `container-use` | `install_commands` after copying source |
| `sbx` | `lifecycle.initialize` in `sbxenv.yaml` (experimental): host commands run after user approval |
| Cloud agents | Codex: setup script and resume maintenance script; Cursor (`.cursor/environment.json`): idempotent `install` at build and `start` per agent start |

Because Pandora's clone outlives container recreates, it provides `post_start` and leaves
one-time initialization checks to project setup scripts
([dev-env.md](../how-to/dev-env.md#lifecycle-commands)). It omits host hooks so committed
repo config cannot execute commands on the host.

### Secrets and ignored files

| Tool | How env values and ignored files get in |
|---|---|
| Claude Code worktrees | `.worktreeinclude` (gitignore syntax) copies ignored files into each worktree |
| [Conductor](https://www.conductor.build/docs) | per-repo setup scripts copy or link files such as `.env` from the root checkout |
| `sbx` | `-e`, `--env-file`; proxy-injected API keys; global `sbx secret set` (`op://` or command output); `sbx cp` |
| `sandbox-runtime` | host environment; `credentials.*` masks values or signs requests (SigV4) |
| `container-use` | secret references resolved at run time; setup commands in committed config |
| Dev containers | `containerEnv`/`remoteEnv` (`${localEnv:VAR}`), `--env-file`, `postCreateCommand` |
| Cloud agents | per-repo or per-user secret stores exposed as env vars; setup scripts |

Pandora passes Docker's `--mount`, `-e`, and `--env-file` options through and provides
`pandora cp` for one-off files ([dev-env.md](../how-to/dev-env.md)).

### Credentials the agent can't read

Pandora does not inject credentials at the network boundary: any token passed via `env` or
`env_file` sits inside the container, where the agent can read and exfiltrate it
([security.md](security.md#what-pandora-does-not-protect-against)). By contrast, `sbx`'s
TLS-terminating proxy keeps API keys on the host and injects them into outgoing requests so
the agent sees only placeholders—a stronger secret model at the cost of TLS termination
and a sandbox-trusted certificate authority.

## Ports: seeing the agent's running app

| Tool | How you reach the agent's server | Default |
|---|---|---|
| Pandora | `ports`, forwarded through the firewall to loopback during a session | off; `127.0.0.1` |
| `sbx` | `-p`, `sbx port publish` | off; `127.0.0.1` |
| Dev containers | `appPort` (published), `forwardPorts` (VS Code tunnel), VS Code auto-forward | auto-forward on |
| `container-use` | ports requested by the agent through a Dagger tunnel | every host address |
| Cursor cloud agents | every listening port forwarded to `localhost` | on |
| [Copilot cloud sandbox](https://docs.github.com/en/copilot/how-tos/cloud-and-local-sandboxes/inspecting-and-testing-copilots-work-in-a-cloud-sandbox) | forwarded port at a private URL behind GitHub sign-in | off |
| GitHub Codespaces | forwarded ports on separate origins | private |
| [E2B](https://docs.e2b.dev/network/restrict-public-access.md) | sandbox access | private |
| `sandbox-runtime` | local port binding (`allowLocalBinding`), set only by user or admin | off |
| [Claude Desktop](https://code.claude.com/docs/en/desktop.md) | previews in its own pane with isolated cookies | SSH forwarding off |
| [Codex cloud](https://developers.openai.com/codex/app/worktrees.md), [Claude Code on the web](https://code.claude.com/docs/en/claude-code-on-the-web.md), Jules | none; work returns as a branch | n/a |

Most cloud sandboxes deliver work as a branch or pull request that you check out and run in
your own local stack (such as Codex's "Handoff to Local" or Conductor's
[Spotlight testing](https://www.conductor.build/docs/reference/scripts/spotlight-testing)),
avoiding browser exposure to unreviewed agent code and port or database collisions across
parallel sandboxes. Opening an agent's live server in your browser lets unreviewed code
execute in your browser's origin and network context; see [dev-server.md](dev-server.md) for
the security trade-offs and port-forwarding mechanics.
