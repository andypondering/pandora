# Docker for the agent's work

Your app runs in Docker, and the agent needs to see it run. By default the agent container
can't run containers itself: Pandora drops all its capabilities and keeps Docker's default
seccomp profile, which blocks the namespaces a container runtime needs. There are four ways,
safest first.

## Quick ref

| Way | The agent can | What it hands over |
|---|---|---|
| [Run the app on your Docker](#run-the-app-on-your-docker) | reach the app's published ports | nothing more: the sandbox stays whole |
| [Containers inside the agent container](#containers-inside-the-agent-container) | run, build and compose containers with rootless Podman, behind the firewall | more of the host's kernel: user namespaces, mounts |
| [A separate daemon's socket](#a-separate-daemons-socket) | run containers on that daemon | that daemon and its user; its containers' traffic skips the firewall |
| [The host's Docker socket](#the-hosts-docker-socket) | run containers on your host | root on your host: the sandbox is gone |

## Run the app on your Docker

You run the app, from the agent's commits; the agent reaches it over the network.

1. **Publish the ports** the agent needs, in your Compose file or `docker run -p`. Bound to
   `127.0.0.1` they are out of the agent's reach; bound to all addresses they are on your
   network too. Docker's bridge address (`172.17.0.1` on a default install) is reachable from
   the agent and from nowhere else:

   ```yaml
   ports: ["172.17.0.1:8000:8000"]
   ```

2. **Allowlist the port** on Docker's name for your host ([firewall.md](firewall.md)):

   ```toml
   firewall.allowlist = ["host-gateway:8000"]
   ```

   The agent then connects to `http://host.docker.internal:8000`.

3. **Run the agent's commits** from a worktree beside your checkout:

   ```sh
   git fetch pandora
   git worktree add --detach ../myproject-agent pandora/feature
   cd ../myproject-agent && docker compose up --build -d
   ```

   After the agent commits again: `git fetch pandora`, `git checkout --detach
   pandora/feature`, and `docker compose up --build -d` once more.

The agent can't start, rebuild or restart the app. Say so in its instructions (`CLAUDE.md`,
`AGENTS.md`), for example: "The app runs outside your sandbox at
`http://host.docker.internal:8000`. To see a change, commit it and ask the user to restart
the app." What you run from the agent's commits runs with your rights: review them first, as
for any code you run ([security.md](security.md)).

## Containers inside the agent container

The agent runs its own containers with rootless Podman, in its own container. Turn it on in
two places, then run `pandora up`:

```toml
# .pandora/config.toml, or your user or local file
nested_containers = true
```

```dockerfile
# .pandora/Dockerfile: uncomment the extension's line
RUN pandora-install podman
```

The agent then has `podman`, a `docker` command that runs Podman, and Compose:

```sh
podman run --rm docker.io/library/alpine echo hi
podman build -t app .
podman system service -t 0 &   # Compose talks to this API; once per container start
podman compose up              # or: docker compose up
```

- **Its containers are behind the firewall**: they share the agent's network, so they reach
  what the agent reaches. Pulling an image needs the registry's domains in the allowlist, for
  Docker Hub: `registry-1.docker.io`, `auth.docker.io`, `production.cloudfront.docker.com`.
  Podman also lists Google's DNS servers in its containers, since the agent's resolver is a
  local address: the firewall blocks those queries, and `pandora logs firewall` shows them.
  Lookups go through the firewall's resolver as the agent's do.
- **Paths are the agent's**: `-v ./src:/app` mounts the agent's clone.
- **Images and containers live in a volume**, `pandora-<key>-containers`: they survive a
  recreate of the agent container; `down -v` removes them with the project's other volumes.
- `up` refuses the key when the project image lacks the extension, or holds a setuid or
  setgid program (below).

Know what it hands over. The agent container gets `SETUID` and `SETGID` (for `newuidmap`,
which maps the agent's 65536 sub-IDs), loses `no-new-privileges`, and runs with a seccomp
profile that adds namespace and mount calls to Docker's default. The base images keep no
setuid program, so nothing in the container uses the lost `no-new-privileges`, and `up`
keeps it so: it refuses an image with a setuid or setgid program, or a file with the
`cap_setuid` or `cap_setgid` capability other than `/usr/bin/newuidmap` and
`/usr/bin/newgidmap`, and names them. Such a program, `sudo` for one, would run as user ID 0, which is the host's root, and
the unmasked `/proc/sys` (below) lets that user take over the host. Remove them in `.pandora/Dockerfile`:
`RUN chmod ug-s <path>`, or `setcap -r <path>`. The check covers the image only: `mounts`
and volumes come without `nosuid`, so mount no host dir that holds such a program, even
`readonly`. The firewall's
rules stay out of reach: what the agent gains, it gains inside namespaces it creates. The
cost is the kernel:

- **User namespaces open kernel code to the agent.** Inside one, the agent has every
  capability over that namespace's objects, and reaches kernel code that unprivileged users
  otherwise can't. Exploits for container escapes and local root often start there.
  [CVE-2024-1086](https://nvd.nist.gov/vuln/detail/CVE-2024-1086), an `nf_tables` bug
  exploited in the wild, needs exactly this
  ([exploit notes](https://github.com/Notselwyn/CVE-2024-1086)); Docker's default seccomp
  profile blocks it, this key's profile does not. Ubuntu restricts unprivileged user
  namespaces for this reason
  ([Ubuntu's post](https://ubuntu.com/blog/ubuntu-23-10-restricted-unprivileged-user-namespaces)).
  Keep your host's kernel up to date.
- **Docker's masks on `/proc` and `/sys` are off** (`systempaths=unconfined`, which nested
  container networks need): the files Docker hides keep only the kernel's own permissions.
  The agent can read `/proc/interrupts`, `/proc/keys` (the keys it may view), `/proc/asound`,
  `/proc/scsi`, and parts of `/sys/firmware` and `/sys/devices/virtual/powercap`: they
  describe the host's hardware and firmware. `/proc/kcore` and `/proc/timer_list` stay root's,
  and writing any of them needs root on the host.
- **The seccomp profile is narrower than none**: `io_uring`, `keyctl`, `bpf` and
  `perf_event_open` stay blocked, as in Docker's default.

Nested containers' users are host UIDs. Docker doesn't remap the agent container's users, so
the agent's sub-IDs, 100000 to 165535, are the same numbers on the host. Most distributions
give that range to the first user they create (`/etc/subuid`), often you. Files a nested
container writes to an `rw` bind mount (`mounts`) get those owners: your own rootless
containers see them as theirs, and removing them may take `podman unshare` or root.

Turn it on for projects whose work needs containers, on hosts you keep patched.

## A separate daemon's socket

The agent drives a Docker daemon of its own: a rootless daemon under a dedicated user, or a
daemon in a VM or on another machine. Mount its socket in your machine config or local file:

```toml
mounts = ["type=bind,src=/run/docker-agent/docker.sock,dst=/var/run/docker.sock"]
```

The agent container also needs a `docker` client (install it in `.pandora/Dockerfile`) and
permission on the socket. Know what it gives the agent:

- **Whatever that daemon can do**: a rootless daemon has the rights of the user it runs as,
  so run it as a dedicated user, never as yours; a daemon in a VM has that VM.
- **Containers it starts bypass Pandora's firewall**: their traffic leaves from that daemon,
  not through the agent's network.
- **Paths are that daemon's**: `docker run -v ./src:/app` names a path on its host, where the
  agent's clone is not. `docker build` works, since the client sends the build context;
  bind mounts of the agent's code don't.

## The host's Docker socket

```toml
mounts = ["type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock"]
```

- **Access to the socket is root on the Docker host**: the agent can start a privileged
  container or mount any host path, escaping the container and clone mode's protection.
- **Containers started through it run beside Pandora's, not inside it**: they bypass the
  firewall.
- **`docker run -v` paths resolve on the Docker host**, not in the Pandora container.
- The agent container needs a `docker` client and permission on the socket, as above.

Use it only when the agent's work needs Docker and you accept that the sandbox is gone.

## A rootful daemon inside the agent container

Pandora has no option for it: a rootful Docker daemon needs `--privileged`, which is root on
the host and, since the agent shares the firewall's network namespace, the power to remove
the firewall's rules. Rootless Podman above does the agent's work without it.

## How other tools do it

- **Docker Sandboxes** (`sbx`): each sandbox is a microVM with its own Docker daemon.
- **Dev containers**: the `docker-in-docker` feature runs the container `--privileged`;
  `docker-outside-of-docker` mounts the host's socket.
- **Sysbox** and Coder's **envbox**: a container runtime that runs Docker inside an
  unprivileged container, installed on the host as root.
