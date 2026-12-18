# Docker for the agent's work

Your app runs in Docker, and the agent needs to see it run. By default the agent container
can't run containers. This page sets up each way to change that. What each way hands over,
and how to choose between them:
[explanation/docker-in-docker.md](../explanation/docker-in-docker.md).

## Run the app on your Docker

You run the app, from the agent's commits; the agent reaches it over the network.

1. **Publish the ports** the agent needs, on Docker's bridge address (`172.17.0.1` on a
   default install), in your Compose file or `docker run -p`:

   ```yaml
   ports: ["172.17.0.1:8000:8000"]
   ```

   Where to publish sets who else reaches the port:
   [how-to/firewall.md](firewall.md#reach-a-server-on-your-host).

2. **Allowlist the port**, then run `pandora fw reload`:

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

4. **Tell the agent** in its instructions (`CLAUDE.md`, `AGENTS.md`), since it can't start,
   rebuild or restart the app itself, for example: "The app runs outside your sandbox at
   `http://host.docker.internal:8000`. To see a change, commit it and ask the user to
   restart the app."

What you run from the agent's commits runs with your rights: review them before you run
them ([security.md](../explanation/security.md#review-the-agents-commits)).

## Let the agent run containers

The agent runs its own containers with rootless Podman, in its own container
([`nested_containers`](../reference/config.md#nested_containers) is a loosening: read its
warning first).

1. **Turn it on** in two places:

   ```toml
   # .pandora/config.toml
   nested_containers = true
   ```

   ```dockerfile
   # .pandora/Dockerfile: uncomment the extension's line
   RUN pandora-install podman
   ```

   `up` refuses the key when the project image lacks the extension, or holds a setuid or
   setgid program, or a file with the `cap_setuid` or `cap_setgid` capability other than
   `/usr/bin/newuidmap` and `/usr/bin/newgidmap`; it names them. Remove them in
   `.pandora/Dockerfile`: `RUN chmod ug-s <path>`, or `RUN setcap -r <path>`.

2. **Allowlist the registry** the agent pulls from. For Docker Hub:

   ```toml
   firewall.allowlist = ["registry-1.docker.io", "auth.docker.io", "production.cloudfront.docker.com"]
   ```

3. Run `pandora up`. The agent then has `podman`, a `docker` command that runs Podman, and
   Compose:

   ```sh
   podman run --rm docker.io/library/alpine echo hi
   podman build -t app .
   podman system service -t 0 &   # Compose talks to this API; once per container start
   podman compose up              # or: docker compose up
   ```

Its containers share the agent's network, so they reach what the agent reaches. Podman
also lists Google's DNS servers in its containers: the firewall blocks those queries, and
`pandora logs firewall` shows them; lookups still go through the firewall's resolver.

`-v ./src:/app` mounts from the agent's clone. Images and containers live in a project
volume: they survive a recreate of the agent container, and `down -v` removes them with the
project's other volumes.

## Give the agent a separate daemon

The agent drives a Docker daemon of its own: a rootless daemon under a dedicated user,
never yours, or a daemon in a VM or on another machine.

1. **Mount its socket**, a loosening
   ([`mounts`](../reference/config.md#mounts)):

   ```toml
   mounts = ["type=bind,src=/run/docker-agent/docker.sock,dst=/var/run/docker.sock"]
   ```

2. **Install a `docker` client** in `.pandora/Dockerfile`, and give the agent
   permission on the socket.

3. Run `pandora up`.

Bind mounts of the agent's code don't work on that daemon; `docker build` does
([why](../explanation/docker-in-docker.md#a-separate-daemons-socket)).

## Give the agent your host's Docker socket

The sandbox is gone: read the warning at [`mounts`](../reference/config.md#mounts) first.

```toml
mounts = ["type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock"]
```

The agent container needs a `docker` client and permission on the socket, as for a separate
daemon. `docker run -v` paths resolve on your host, not in the agent container.
