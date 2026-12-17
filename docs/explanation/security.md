# Security model

Pandora runs a coding agent with its permission prompts turned off ("YOLO"). This page
covers what that risks, how Pandora contains it, what it leaves to you, and what it does not
protect against.

## The problem

An agent that never asks before acting can, through a bad prompt, a poisoned dependency or
a page it reads (prompt injection):

- send your code, secrets or credentials to any server it can reach;
- change files and settings on your machine that you later run or trust.

Running the agent in a container with an egress firewall is the usual answer. The common
setup puts the firewall rules, the agent and your checkout in **one** container: the
container gets `NET_ADMIN`, a startup script run with `sudo` loads iptables rules, and the
project directory is bind-mounted read-write. That setup has three holes:

1. **The agent can widen its own firewall.** The firewall script is in the agent's
   container, can be run with `sudo`, and the netns holds the rules the agent's container
   can change with `NET_ADMIN`. Any input the script reads from the workspace (an allowlist
   file, the current directory) is the agent's to forge.
2. **The agent can rewrite the container's own config.** `.devcontainer/` lives in the
   mounted checkout. The agent adds a host mount, `--privileged` or a capability, and your
   next rebuild applies it on the host.
3. **The agent can plant code that host git runs.** Git on the host runs what a repo's
   config and hooks say: `core.fsmonitor`, `core.hooksPath`, hooks, filters,
   `core.sshCommand`. With `.git/` writable, the next `git status` you run on the host runs
   the agent's code. Protecting `.git/config` and `.git/hooks` read-only is not enough: see
   [shared-tree.md](shared-tree.md) for the 16 holes found in that approach.

## The rule Pandora follows

**The host and the firewall never trust anything the agent can write.**

| Thing | Who can write it | How Pandora treats it |
|---|---|---|
| Pandora's code, shipped Dockerfiles, agent definitions | your Pandora checkout | trusted |
| System config `/etc/pandora/config.toml` | root on the host | trusted |
| User config `~/.config/pandora/config.toml` | you, on the host | trusted |
| State dir `~/.local/state/pandora/<project>/` | Pandora | trusted; only its `gitconfig` and its session socket dir `origin/` are mounted, read-only; `~/.local/state/pandora/` and each project's dir are 0700 (the create arguments hold your `env` values) |
| Your repo: every worktree and `.git` | you; never mounted | trusted; Pandora only adds the `pandora` remote to its config |
| `.pandora/` in your main worktree (with `-W`, the current one) | you and your team, through git | applied as-is: your responsibility (below) |
| The agent's clone, in a Docker volume | the agent | untrusted; the host only receives git pack data from it |
| Base and firewall images on GHCR | Pandora's release workflow | trusted at the digests the release's package pins ([images.md](../reference/images.md#pinned-digests)); from a source checkout, by tag |
| The firewall container | Pandora only | trusted; the only container with `NET_ADMIN` |
| The agent container | the agent | untrusted; no capabilities, no new privileges (with `nested_containers`: see [docker-in-docker.md](docker-in-docker.md)) |

How each hole closes:

1. **A separate firewall container** owns the network namespace and its nftables rules.
   The agent container joins that namespace with `--cap-drop ALL` and
   `--security-opt no-new-privileges`: it cannot change a rule, and nothing in it can raise
   privileges (the base images have no `sudo`, and no program with a setuid or setgid bit).
   See [firewall.md](firewall.md).
   `nested_containers` trades some of this for rootless Podman: `SETUID` and `SETGID`, no
   `no-new-privileges`, user namespaces and a wider seccomp profile
   ([docker-in-docker.md](docker-in-docker.md)). The firewall's rules stay out of reach.
2. **Pandora's config is read on the host.** Pandora reads `.pandora/` from your main
   worktree, never from the agent's copy: an agent's change to it applies only after you
   merge it and run `pandora up`, or check it out and run `pandora -W up` there.
   Privileges and capabilities are never configurable, beyond `nested_containers`'s fixed
   set. See [config.md](../reference/config.md).
3. **Clone mode.** Your repo is never mounted. The agent works in its own clone, in a Docker
   volume; work comes back as commits you fetch through a git remote, and host git never
   opens the agent's repo. See [git.md](git.md).
   While `pandora AGENT` (or `pandora exec`) runs, the agent's `origin` reaches your repo
   through a socket (state dir `origin/`, mounted read-only at `/run/pandora/`). Through
   it, the agent can fetch your branches and tags, and nothing else: not your stash, other
   remotes' refs or unreachable objects. It can't write to your repo through it: a push only signals
   Pandora, which runs your `git fetch pandora`. Every commit you make on a branch is
   fetchable at once, during a session.

## Your responsibilities

Pandora's protections are structural and cost you nothing per run. What they cannot cover is
yours, by design: no approval prompt guards it, because a prompt shown at every start gets
approved without reading (as SELinux gets turned off).

### Review `.pandora/` changes

`.pandora/` holds what builds and runs the Pandora containers. Pandora applies the main
worktree's `.pandora/` as-is at every `up`. A change to it can:

- **`Dockerfile`**: run any command at build time, **without the firewall** (`RUN` steps
  have the build's network), and change what runs in the container;
- **`config.toml`**: add domains to the allowlist, giving the agent new places to send data;
  mount your host files, pass your host env values or env files into the container, giving
  it your secrets; list other repos in `repos`, handing the agent their whole history;
  change the agent's args and permissions; list `ports`, taking host ports for every
  teammate's sessions ([dev-server.md](dev-server.md)); run commands in the agent container
  at each start (`post_start`: behind the firewall, as user `agent`, as the agent itself
  could).

Changes arrive by:

- commits the agent made, which you fetch and merge;
- your other worktrees and branches, merged into the main worktree;
- a worktree you run `pandora -W` in: its `.pandora/` applies unmerged
  ([config.md](../reference/config.md#try-a-config-change-in-a-worktree)). It is a flag, never
  automatic: checking out the agent's branch to test it doesn't apply the branch's
  allowlist or `Dockerfile` unless you ask for it;
- teammates' commits;
- cloning a repo that already has `.pandora/`.

Review `.pandora/` changes as you would a CI config change from an outside contributor,
and read a cloned repo's `.pandora/` before your first `up` in it: it is a repo's code that
Pandora itself runs, with your host's reach.
If you have the agent edit Pandora's config, the result reaches you only as commits:
review them before merging.

### Review the agent's commits

Clone mode keeps the agent's config and hooks out of host git, but tracked files are code
you will run: build scripts, test config, `.gitattributes`, `.gitmodules` URLs, CI files,
`.envrc`, editor tasks. Treat the agent's branch as a pull request from an untrusted
contributor.

### Choose what you hand the agent

Whatever the agent can read can leave through an allowlisted domain. Use dev-only, scoped
credentials in its env and mounts. Your choices that weaken the sandbox, and are allowed:

| You configure | Effect |
|---|---|
| a domain in the allowlist | the agent can send data there |
| a private address or range in the allowlist, or a domain in `firewall.private_dns` | the agent reaches that host on your LAN, your Docker host or a cloud VM's metadata service |
| a read-write mount | the agent writes that host path, as your user |
| `nested_containers = true` | user namespaces and a wider seccomp profile: the agent reaches more of the host's kernel ([docker-in-docker.md](docker-in-docker.md#containers-inside-the-agent-container)) |
| a port in `ports`, opened in your browser | the agent's page runs in your browser, unreviewed: it sends anything anywhere, past the firewall, and reaches your other local services and `localhost` cookies; bound beyond `127.0.0.1`, anyone who reaches your host connects to it ([dev-server.md](dev-server.md#what-opening-the-agents-server-hands-over)) |
| a mount of the Docker socket | root on the Docker host: the sandbox is gone ([docker-in-docker.md](docker-in-docker.md#the-hosts-docker-socket)) |
| a token in `env` or `env_file` | the agent can do whatever the token allows, from anywhere its firewall allows ([git.md](git.md#signing-and-pushing)) |
| a signing key, or your SSH agent's or gpg-agent's socket, in a mount | the agent signs anything as that key; through your SSH agent, it also logs in as you to any SSH server its firewall allows ([git.md](git.md#signing-and-pushing)) |
| `git config protocol.pandora.allow always` globally | any repo's `.gitmodules` can name a Pandora clone ([git.md](git.md#submodules)) |

## What Pandora does not protect against

- **Exfiltration to allowed domains.** An allowlisted domain accepts whatever the agent
  sends. GitHub, for example, accepts a push or a gist with an attacker's token. The agent's
  own API domains are always allowed.
- **DNS tunnelling to allowed domains.** The firewall's resolver forwards queries for names
  under an allowlisted domain, so data can leave in them to that domain's nameservers.
  Queries for any other name never leave the firewall.
- **Shared addresses and content.** On ports 80 and 443 the firewall's relay checks the
  name the agent connects to, but not what the site serves: an allowed shared-content name
  (`raw.githubusercontent.com`, `github.io`) opens everyone's content there, and a CDN that
  routes by the `Host` inside TLS allows domain fronting. On other ports, or with the
  hostname check off, the firewall filters by address only: a domain on a CDN opens the
  other sites on its addresses ([firewall.md](firewall.md#limits)).
- **Build steps.** `RUN` steps in `.pandora/Dockerfile` run without the firewall.
- **History.** Every branch reaches the agent with its whole history, including a secret
  committed once and deleted since.
- **Kernel and Docker escapes.** A container is not a VM. Pandora relies on Docker's
  isolation; it supports rootful Docker Engine on Linux.

## Alternatives' solutions

| Tool | Firewall | Repo access |
|---|---|---|
| Claude Code's reference devcontainer | iptables in the agent's container (`NET_ADMIN`, `NET_RAW`), loaded by a script the agent's user may run with `sudo` | read-write mount of the checkout |
| Docker Sandboxes (`sbx`) | microVM with an egress proxy that filters by hostname and injects API credentials | direct mode: read-write mount; clone mode: read-only mount, the agent works in its own clone |
| Anthropic `sandbox-runtime` | proxy with a domain allowlist; OS sandbox (bubblewrap, Seatbelt) | the working dir, with write denies on `.git/config` and `.git/hooks` |
| Pandora | separate firewall container owning the netns; agent without capabilities | no mount; its own clone in a volume, reached through a git remote helper |

Full comparison of the projects surveyed: [alternatives.md](alternatives.md).
