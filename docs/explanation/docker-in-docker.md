# Docker for the agent's work

Your app runs in Docker, and the agent needs to see it run. By default the agent container
can't run containers itself: Pandora drops all its capabilities and keeps Docker's default
seccomp profile, which blocks the namespaces a container runtime needs. There are four ways
around that. This page covers what each opens and, for containers inside the agent
container, what still holds. Setting each one up:
[how-to/docker-in-docker.md](../how-to/docker-in-docker.md).

## Four ways to give the agent Docker, compared

From the smallest blast radius to the largest; convenience runs the other way:

| Way | The agent can | Starts and rebuilds the app itself | What it hands over |
|---|---|---|---|
| [Run the app on your Docker](#run-the-app-on-your-docker) | reach the app's published ports | no | nothing more: the sandbox stays whole |
| [Containers inside the agent container](#containers-inside-the-agent-container) | run, build and compose containers with rootless Podman, behind the firewall | yes | more of the host's kernel: user namespaces, mounts |
| [A separate daemon's socket](#a-separate-daemons-socket) | run containers on that daemon | yes | that daemon and its user; its containers' traffic skips the firewall |
| [The host's Docker socket](#the-hosts-docker-socket) | run containers on your host | yes | root on your host: the sandbox is gone |

## Run the app on your Docker

You run the app from the agent's commits; the agent reaches its published ports through the
firewall, as [a server on your host](../how-to/firewall.md#reach-a-server-on-your-host).
Published on Docker's bridge address, a port is reachable from containers on Docker's
bridge, the agent's included, and not from your LAN.

The agent can't start, rebuild or restart the app: each change waits for you. In return the
container keeps its full wall, and what runs on your host is code you reviewed first, as
for any of the agent's commits ([security.md](security.md#review-the-agents-commits)).

## Containers inside the agent container

The agent runs its own containers with rootless Podman, inside the agent container
([`nested_containers`](../reference/config.md#nested_containers)). Its containers share the
agent's network, so the firewall's allowlist applies to them, and their lookups go through
the firewall's resolver as the agent's do. Podman also lists Google's DNS servers in its
containers, since the agent's resolver is a local address: the firewall blocks those
queries. Paths are the agent's: a bind mount names a path in the agent's clone. Podman's
storage lives in a volume, since its overlay can't stack on the container's own.

### What nested containers hand over

The agent container gets `SETUID` and `SETGID` (for `newuidmap`, which maps the agent's
65536 sub-IDs), loses `no-new-privileges`, and runs with a seccomp profile that adds
namespace and mount calls to Docker's default. It also gets `/dev/net/tun`, which Podman's
network (pasta) needs. The cost is the kernel:

- **User namespaces open kernel code to the agent.** Inside one, the agent has every
  capability over that namespace's objects, and reaches kernel code that unprivileged users
  otherwise can't. Exploits for container escapes and local root often start there.
  [CVE-2024-1086](https://nvd.nist.gov/vuln/detail/CVE-2024-1086), an `nf_tables` bug
  exploited in the wild, needs exactly this
  ([exploit notes](https://github.com/Notselwyn/CVE-2024-1086)); Docker's default seccomp
  profile blocks it, this key's profile does not. Ubuntu restricts unprivileged user
  namespaces for this reason
  ([Ubuntu's post](https://ubuntu.com/blog/ubuntu-23-10-restricted-unprivileged-user-namespaces)).
- **Docker's masks on `/proc` and `/sys` are off** so nested container networks can run:
  the files Docker hides keep only the kernel's own permissions.
  The agent can read `/proc/interrupts`, `/proc/keys` (the keys it may view), `/proc/asound`,
  `/proc/scsi`, and parts of `/sys/firmware` and `/sys/devices/virtual/powercap`: they
  describe the host's hardware and firmware. `/proc/kcore` and `/proc/timer_list` stay root's,
  and writing any of them needs root on the host.
- **Nested containers' users are host UIDs.** Docker doesn't remap the agent container's
  users, so the agent's sub-IDs, 100000 to 165535, are the same numbers on the host. Most
  distributions give that range to the first user they create (`/etc/subuid`), often you.
  Files a nested container writes to a read-write bind mount (`mounts`) get those owners:
  your own rootless containers see them as theirs, and removing them may take
  `podman unshare` or root.

The warning, and what to keep patched: [`nested_containers`](../reference/config.md#nested_containers).

### What still holds with nested containers

What the agent gains, it gains inside namespaces it creates:

- **The firewall's rules stay out of reach.** The firewall's network namespace belongs to
  the host's user namespace, so capabilities in a namespace the agent creates give it no
  `NET_ADMIN` there. Every nested process runs as the agent's user or one of its sub-IDs,
  never as root on the host, and meets the same rules as the agent.
- **No program raises the agent to root.** Its sub-IDs are fixed at 100000 to 165535, never
  0, in a root-owned `/etc/subuid`. Only `newuidmap` and `newgidmap` carry file
  capabilities, and the container's bounding set (`SETUID`, `SETGID`) clips any other. The
  base images keep no setuid program, and `up` refuses a project image that has one, or a
  file with `cap_setuid` or `cap_setgid` other than the two mappers: such a program, `sudo`
  for one, would run as user ID 0, which is the host's root, and the unmasked `/proc/sys`
  lets that user take over the host. The check covers the image only: `mounts` and volumes
  come without `nosuid` ([`mounts`](../reference/config.md#mounts)).
- **Read-only mounts stay read-only**: mounts the agent container inherits stay locked
  inside its namespaces.
- **The seccomp profile is narrower than none**: `io_uring`, `keyctl`, `bpf`,
  `perf_event_open` and `userfaultfd` stay blocked, as in Docker's default.

## A separate daemon's socket

The agent drives a Docker daemon of its own: a rootless daemon under a dedicated user, or a
daemon in a VM or on another machine. It gets:

- **Whatever that daemon can do**: a rootless daemon has the rights of the user it runs as,
  so a dedicated user, never yours; a daemon in a VM has that VM.
- **Containers outside the firewall**: their traffic leaves from that daemon, not through
  the agent's network.
- **That daemon's paths**: `docker run -v ./src:/app` names a path on the daemon's host,
  where the agent's clone is not. `docker build` works, since the client sends the build
  context; bind mounts of the agent's code don't.

The warning: [`mounts`](../reference/config.md#mounts).

## The host's Docker socket

- **Access to the socket is root on the Docker host**: the agent can start a privileged
  container or mount any host path, escaping the container and clone mode's protection.
- **Containers started through it run beside Pandora's, not inside it**: they bypass the
  firewall.
- **`docker run -v` paths resolve on the Docker host**, not in the agent container.

The warning: [`mounts`](../reference/config.md#mounts).

## A rootful daemon inside the agent container

Pandora has no option for it: a rootful Docker daemon needs `--privileged`, which is root on
the host and, since the agent shares the firewall's network namespace, the power to remove
the firewall's rules. Rootless Podman does the agent's work without it.
