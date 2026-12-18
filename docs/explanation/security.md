# Security model

Pandora runs a coding agent with its permission prompts turned off ("YOLO"). This page
covers what that risks, the line Pandora holds, how it holds it, what it leaves to you, and
what it does not protect against.

## What an agent without prompts can do

An agent that never asks before acting can, through a bad prompt, a poisoned dependency or
a page it reads (prompt injection):

- send your code, secrets or credentials to any server it can reach;
- change files and settings on your machine that you later run or trust.

Running the agent in a container with an egress firewall is the usual answer. The common
setup puts the firewall rules, the agent and your checkout in **one** container: the
container gets `NET_ADMIN`, a startup script run with `sudo` loads iptables rules, and the
project directory is bind-mounted read-write. That setup has two holes:

1. **The agent can widen its own firewall.** The firewall script is in the agent's
   container, can be run with `sudo`, and the netns holds the rules the agent's container
   can change with `NET_ADMIN`. Any input the script reads from the workspace (an allowlist
   file, the current directory) is the agent's to forge.
2. **The agent can plant code that host git runs.** Git on the host runs what a repo's
   config and hooks say: `core.fsmonitor`, `core.hooksPath`, hooks, filters,
   `core.sshCommand`. With `.git/` writable, the next `git status` you run on the host runs
   the agent's code. Protecting `.git/config` and `.git/hooks` read-only is not enough:
   some holes remain that no practical hardening closes, such as a `commondir` file planted
   in any directory ([shared-tree.md](shared-tree.md)).

## The line Pandora holds

**The agent never, by itself, runs code on your host or reaches the network beyond the
allowlist.**

What the agent hands over (code, config, a domain it needs) is safe as long as you can
review it before it runs or applies. Taking it moves the responsibility to you, as merging
a pull request does. Pandora assesses a feature first by whether you can review what it
hands over, then by its blast radius. Where Pandora lets the agent do something by itself,
the default blast radius is controlled and the docs say so.

Your other security choices belong to your project. Pandora picks a baseline,
states what each option opens, and leaves the choice to you.

## The agent's environment and its ways out

The agent has its own environment, the container, apart from your host's, and may in general
do anything inside it. It has two ways out, each also its way to the data it needs:

- **Your side:** git by default, plus the doors you open in config. Its work reaches you
  as commits you review; your branches reach it through the same remote. Mounts, `env`,
  `env_file`, other `repos` and sign-ins bring it data; a read-write mount, `ports`, a
  token or a signing key give it access beyond the container.
- **The network side:** the firewall, which lets through only the domains and addresses on
  the allowlist.

Around both sits the container's own wall, which Pandora keeps sealed unless you trade
some of it for nested containers or a Docker socket.

So the decisions left to you are:

1. what data you hand over on your side: [Choose what you hand the agent](#choose-what-you-hand-the-agent);
2. what access you grant on your side: [Loosenings](#loosenings);
3. which domains the agent reaches for data: [Your baseline](#your-baseline);
4. how tight the network is beyond that: [Your baseline](#your-baseline) and
   [Loosenings](#loosenings);
5. how sealed the container is: [Loosenings](#loosenings).

## How Pandora holds the line

**The host and the firewall never trust anything the agent can write.**

| Thing | Who can write it | How Pandora treats it |
|---|---|---|
| Pandora's code, shipped Dockerfiles, agent definitions | your Pandora install | trusted |
| System config `/etc/pandora/config.toml` | root on the host | trusted |
| User config `~/.config/pandora/config.toml` | you, on the host | trusted |
| State dir (`~/.local/state/pandora/<project>/`) | Pandora | trusted; only its `gitconfig` and session socket dir are mounted, read-only |
| Your repo: every worktree and `.git` | you; never mounted | trusted; Pandora only adds the `pandora` remote to its config |
| `.pandora/` in your main worktree (with `-W`, the current one) | you and your team, through git | trusted: what reaches it has been through your review ([below](#review-pandora-changes)) |
| The agent's clone, in a Docker volume | the agent | **untrusted**; the host only receives git pack data from it |
| The agent binaries and the tools Pandora calls in the image | root, at build | trusted; root-owned, and nothing the agent can write is on their `PATH` |
| Base and firewall images on GHCR | Pandora's release workflow | trusted at the digests the release's package pins ([images.md](../reference/images.md#pinned-digests)); from a source checkout, by tag |
| The firewall container | Pandora only | trusted; the only container with `NET_ADMIN` |
| The agent container | the agent | **untrusted**; no capabilities, no new privileges (with `nested_containers`: see [docker-in-docker.md](docker-in-docker.md)) |

How each hole closes:

1. **A separate firewall container** owns the network namespace and its nftables rules.
   The agent container joins that namespace with `--cap-drop ALL` and
   `--security-opt no-new-privileges`: it cannot change a rule, and nothing in it can raise
   privileges (the base images have no `sudo`, and no program with a setuid or setgid bit).
   If a part of the firewall dies, the agent is left with no network rather than an
   unfiltered one ([firewall.md](firewall.md#failing-closed)).
   `nested_containers` trades some of this for rootless Podman: `SETUID` and `SETGID`, no
   `no-new-privileges`, user namespaces and a wider seccomp profile
   ([docker-in-docker.md](docker-in-docker.md)). The firewall's rules stay out of reach.
2. **Clone mode.** Your repo is never mounted. The agent works in its own clone, in a Docker
   volume; work comes back as commits you fetch through a git remote, and host git never
   opens the agent's repo. See [git.md](git.md).
   While `pandora AGENT` (or `pandora exec`) runs, the agent's `origin` reaches your repo
   through a read-only session socket. Through it, the agent can fetch your branches and
   tags, and nothing else: not your stash, other remotes' refs or unreachable objects. It
   can't write to your repo through it: a push only triggers Pandora to run `git fetch
   pandora`. That fetch is safe for the same reason as yours: host git only speaks the pack
   protocol with a helper that runs git inside a container, so it never opens the clone,
   reads its config or runs its hooks; it checks every object it receives and takes only
   branches, into `refs/remotes/pandora/`.

Pandora reads its config on the host: `.pandora/` from your main worktree, never from the
agent's copy. Privileges and capabilities are never configurable, beyond
`nested_containers`'s fixed set ([config.md](../reference/config.md)).

Agents don't update themselves: an update would need a binary the agent can write, on a
`PATH` that root or Pandora's own calls use. Agents are updated by rebuilding the image
([agents.md](agents.md#why-agents-update-only-by-a-rebuild)).

Agents installed in the same instance share its container, firewall, clone, and sign-in
volumes. To isolate agents or runs from one another, run them in separate named instances
(`--instance NAME`, `[instances.<name>]`, `images.dockerfile`).

## How Pandora treats you

- **Secure by default.** The baseline is narrow; every way to loosen it exists as a config
  key, ships off, and is documented at its key with what turning it on hands over.
- **What you and your team write is trusted.** Pandora can't tell which human wrote a
  change. Once you had a real chance to review it, it is treated as trusted data.
- **No approval fatigue.** Pandora's protections are structural and cost nothing per run.
  Pandora will not nag you for the 100th permission approval when a sensible secure default
  baseline exists. Pandora keeps only the questions that stop an accident without
  second-guessing a choice, such as recreating a container that holds the agent's
  work ([cli.md](../reference/cli.md#questions-and---force)).

## Your responsibilities

### Review `.pandora/` changes

`.pandora/` holds what builds and runs the Pandora containers. Pandora applies the main
worktree's `.pandora/` as-is at every `up`: its `Dockerfile` runs any command at build
time, without the firewall ([config.md](../reference/config.md)).

Changes arrive by:

- commits the agent made, which you fetch and merge;
- your other worktrees and branches, merged into the main worktree;
- a worktree you run `pandora --worktree` in: its `.pandora/` applies unmerged
  ([how-to/config.md](../how-to/config.md#try-a-config-change-in-a-worktree)). It is a flag, never
  automatic: checking out the agent's branch to test it doesn't apply the branch's
  allowlist or `Dockerfile` unless you ask for it;
- teammates' commits;
- cloning a repo that already has `.pandora/`.

Review `.pandora/` changes as a CI config change from an untrusted contributor, before you
apply them, and read a cloned repo's `.pandora/` before your first `up` in it: it is a
repo's code that Pandora itself runs, with your host's reach.

### Review the agent's commits

Clone mode keeps the agent's config and hooks out of host git, but tracked files are code
you will run: build scripts, test config, `.gitattributes`, `.gitmodules` URLs, CI files,
`.envrc`, editor tasks. Review the agent's branch as a pull request from an untrusted
contributor before you run or merge it.

### Choose what you hand the agent

Whatever the agent can read can leave through an allowed domain. It reads:

- every branch and tag of your repo, with its whole history, and of each repo in
  [`repos`](../reference/config.md#repos);
- what you mount, even read-only ([`mounts`](../reference/config.md#mounts)), and the values in
  [`env`](../reference/config.md#env) and [`env_file`](../reference/config.md#env_file);
- the sign-ins of every agent installed in the project: agents in one project share its
  container, including any shared sign-in store enabled with
  [`<agent>.auth = "shared"`](../reference/config.md#agent-settings) or any agent config
  volume shared across projects via [`mounts`](../reference/config.md#mounts).

Use dev-only, scoped credentials.

### Your baseline

These entries set what the agent may reach. Each is documented with what it opens; none is
a loosening:

| You configure | The agent reaches |
|---|---|
| a domain in the [allowlist](../reference/config.md#firewallallowlist) | that domain, to fetch from and to send data to |
| a private address or range in the allowlist | that host on your LAN, your Docker host or a cloud VM's metadata service |
| a domain in [`firewall.private_dns`](../reference/config.md#firewallprivate_dns) | any private address that domain's DNS answers with |
| `git config protocol.pandora.allow always` | Pandora clones named in any repo's `.gitmodules` ([how-to/git.md](../how-to/git.md#submodules)) |

### Loosenings

These give the agent something it can use by itself, beyond the container or the firewall.
Each ships off; the warning is at its key.

| You configure | What it hands over |
|---|---|
| a read-write [mount](../reference/config.md#mounts) | the agent writes that host path, as your user |
| [`nested_containers`](../reference/config.md#nested_containers) | more of the host's kernel, through user namespaces and a wider seccomp profile |
| a port in [`ports`](../reference/config.md#ports), opened in your browser | the agent's page runs in your browser, unreviewed: it sends anything anywhere, past the firewall |
| a mount of the host's Docker socket | root on the host: the sandbox is gone |
| a mount of a separate daemon's socket | that daemon, whose containers run without the firewall |
| a token in [`env`](../reference/config.md#env) or [`env_file`](../reference/config.md#env_file) | whatever the token allows, from anywhere the firewall allows |
| [`<agent>.auth = "shared"`](../reference/config.md#agent-settings) | another project's agent (or another agent in that container) can replace the shared sign-in with an attacker's account to receive other projects' prompts, or delete it |
| a shared named volume overriding an agent's config dir in [`mounts`](../reference/config.md#mounts) | merges participating projects into one trust boundary: any project mounting it can plant hooks, MCP servers, plugins or instructions that run in the others, read their sessions, and replace or delete the shared sign-in |
| a signing key, or your SSH agent's or gpg-agent's socket, in a mount | signing as you; through your SSH agent, logging in as you |
| [`firewall.check_hostnames = false`](../reference/config.md#firewallcheck_hostnames) | the other sites on an allowed domain's shared addresses |

Editors and IDEs that attach to the container can forward its ports to your host by
themselves, past `ports` ([dev-server.md](dev-server.md#limits-of-port-forwarding)).

### See what the agent did

`pandora logs` shows allowed and blocked network activity (DNS lookups, relay connections,
and packet rules), git fetches and pushes, and host command/session outcomes
([cli.md](../reference/cli.md#the-activity-log)). Use `--blocked` to filter to refused
traffic and failures, `--since` / `--until` to bound a session window, `--summary` for
counts, or `--format json` for scripts. Terminal transcripts, agent-writable logs inside
the container, and `<agent>` CLI arguments are not recorded in `activity.log`.

## What Pandora does not protect against

- **Exfiltration to allowed domains.** An allowed domain accepts whatever the agent sends.
  GitHub, for example, accepts a push or a gist with an attacker's token. The agent's own
  API domains are always allowed.
- **DNS tunnelling to allowed domains.** The firewall's resolver forwards queries for names
  under an allowed domain, so data can leave in them to that domain's nameservers. Queries
  for any other name never leave the firewall.
- **Shared addresses and content.** On ports 80 and 443 the firewall checks the name the
  agent connects to, not what the site serves: an allowed shared-content name
  (`raw.githubusercontent.com`, `github.io`, a cloud storage domain) opens everyone's
  content there, and a CDN that routes by the `Host` inside TLS allows domain fronting
  (large CDNs mostly refuse the mismatch; some don't). On other ports, or with the
  hostname check off, the firewall filters by address: a domain on a CDN opens the other
  sites on its addresses, and a denied domain stays reachable through an address it shares
  with an allowed one ([firewall.md](firewall.md#limits-of-the-firewall)).
- **Allowed domains choose their addresses.** An allowed domain's DNS opens whatever public
  address it answers with; a domain in `firewall.private_dns` may also answer with private
  ones.
- **Tokens in the agent's env.** A token you pass sits in the container, where the agent
  can read it and send it out. Pandora doesn't inject credentials outside the agent's
  reach; see [alternatives.md](alternatives.md) for tools that do.
- **Build steps.** `RUN` steps in `.pandora/Dockerfile` run without the firewall.
- **History and live commits.** Every branch reaches the agent with its whole history,
  including a secret committed once and deleted since. During a session, a commit you make
  reaches the agent the moment you make it.
- **Kernel and Docker escapes.** A container is not a VM. Pandora relies on Docker's
  isolation; it supports rootful Docker Engine on Linux.
