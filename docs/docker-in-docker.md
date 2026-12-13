# Docker for the agent's work

Your app runs in Docker, and the agent needs to see it run. The agent container can't run
Docker itself: Pandora drops all its capabilities and keeps Docker's default seccomp
profile, which blocks the namespaces a container runtime needs. That leaves three ways,
safest first.

## Quick ref

| Way | The agent can | What it hands over |
|---|---|---|
| [Run the app on your Docker](#run-the-app-on-your-docker) | reach the app's published ports | nothing more: the sandbox stays whole |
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

## Docker inside the agent container

Pandora has no option for it. A daemon in the agent's own container would need either:

- **`--privileged`**, for a rootful daemon: root on the host, and, since the agent shares the
  firewall's network namespace, the power to remove the firewall's rules;
- **seccomp, AppArmor and `/proc` masks turned off**, for a rootless daemon or Podman (Docker's
  [rootless docs](https://docs.docker.com/engine/security/rootless/tips/)): no host
  capability, but the agent then creates user namespaces and reaches kernel code that
  container escapes have used.

## How other tools do it

- **Docker Sandboxes** (`sbx`): each sandbox is a microVM with its own Docker daemon.
- **Dev containers**: the `docker-in-docker` feature runs the container `--privileged`;
  `docker-outside-of-docker` mounts the host's socket.
- **Sysbox** and Coder's **envbox**: a container runtime that runs Docker inside an
  unprivileged container, installed on the host as root.
