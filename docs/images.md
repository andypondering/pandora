# Images

| Image | Built from | When |
|---|---|---|
| `pandora:0.1.0` (also `pandora:0.1.0-debian`, `pandora:0.1`), `pandora:0.1.0-arch` (also `pandora:0.1-arch`) | base Dockerfiles shipped with Pandora | when this release's tag is missing |
| `pandora-fw:0.1.0` | the firewall Dockerfile shipped with Pandora | when missing |
| `pandora-<key>` | your project's `.pandora/Dockerfile` | every `up` and `build` (Docker's cache decides what rebuilds) |
| `pandora-<key>-uid` | the project image, with `agent` at your UID/GID | with the project image, when your IDs are not 1000:1000 |

All are built locally; there is no registry yet. Teammates build their own. The tags above
are Pandora 0.1.0's: see [Versions](#versions).

## Quick ref: Common tasks

| Want | Do |
|---|---|
| your Dockerfile changes applied | `pandora up` (builds, then asks to recreate) |
| a new agent release | `pandora build --no-cache`, then `pandora up` |
| a fresh base image | `docker image rm pandora:0.1.0-debian` (or `pandora:0.1.0-arch`), then `pandora up` |
| a fresh firewall image | `pandora down` (Docker won't remove an image a container uses), `docker image rm pandora-fw:0.1.0`, then `pandora up` |
| a newer Pandora's breaking release | edit `FROM` in `.pandora/Dockerfile` to the tag `pandora up` names, then `pandora up` |
| old releases' images gone | `docker image rm` their `pandora:<version>…` and `pandora-fw:<version>` tags |

Pandora builds a missing base or firewall image without `--pull`. To get the distro's
latest packages, pull the upstream image first (`docker pull debian:13-slim`, `docker pull
archlinux:base`).

An existing image is never rebuilt; each Pandora release builds its own (see
[Versions](#versions)).

## Base images

One Dockerfile per variant, chosen by tag:

- **`pandora:0.1`**: Debian 13 (slim), the default. Also tagged `pandora:0.1-debian`.
- **`pandora:0.1-arch`**: Arch Linux. Rolling: each build gets the packages current then.

Each holds common tools (bash, git, curl, jq, less, vim, nano, man pages, dnsutils/bind,
iproute2, unzip, gnupg, openssh-client, poppler for PDFs, socat), user `agent` (UID/GID
1000, home `/home/agent`), `/workspaces` and `/var/lib/pandora/outbox` (the agent's pushes
to `origin`) owned by `agent`, `pandora-install`, every shipped agent's and extension's
`install.sh`, and `pandora-origin`, the agent's git transport to your repo during a
`pandora` session.
There is no `sudo`, and no program keeps a setuid or setgid bit: the agent container runs
with no capabilities and `no-new-privileges`, so nothing in it could raise privileges. The
missing setuid bits matter with `nested_containers`, which drops `no-new-privileges`: there a
setuid program would make the agent root on the host, so `up` refuses an image with one
([docker-in-docker.md](docker-in-docker.md#containers-inside-the-agent-container)). The images stay `USER root`, so project build
steps install as root; containers run as `agent`. For system packages, see
[dev-env.md](dev-env.md#system-packages-and-root).

`pandora init` writes `FROM pandora:0.1`, the Debian image of this Pandora release. To use
Arch, edit the `FROM` line of `.pandora/Dockerfile` to `pandora:0.1-arch`; it may also name
your own image built `FROM pandora:0.1`.

## The project image

`.pandora/Dockerfile` is the team's, committed, written once by `pandora init`:

```dockerfile
FROM pandora:0.1

# Agents: uncomment an agent's line to install it, then run `pandora up`.
# RUN pandora-install agy:latest
RUN pandora-install claude:latest
# RUN pandora-install codex:latest
# RUN pandora-install copilot:latest
# RUN pandora-install kimi:latest
# RUN pandora-install opencode:latest
# RUN pandora-install pi:latest
# RUN pandora-install qwen:latest

# Extensions: uncomment a line to install it, then run `pandora up`.
# RUN pandora-install podman

# Project build steps
RUN apt-get update && apt-get install -y --no-install-recommends python3 nodejs \
  && rm -rf /var/lib/apt/lists/*
```

- The build context is `.pandora/`, read from your main worktree (with `-W`, the current
  one).
- Pandora passes no build args: the Dockerfile says everything.
- **Build steps run without the firewall**, with the build's network. Review changes to this
  file ([security.md](security.md#review-pandora-changes)).
- Put tools the project always needs here, not in a running container: anything installed
  by hand outside the volumes is lost when the container is recreated.

### Extensions

An extension is a shipped install step for something other than an agent, switched on the
same way: uncomment its line in `.pandora/Dockerfile`, then run `pandora up`.
`pandora-install` records it in the image, as it does agents.

| Extension | Installs | For |
|---|---|---|
| `podman` | rootless Podman, a `docker` command, Compose; the distro's packages, no version | `nested_containers` ([docker-in-docker.md](docker-in-docker.md)) |

## The `-uid` image

The base images create `agent` as 1000:1000. When your host user has other IDs, Pandora
builds `pandora-<key>-uid` on top of the project image, with `agent` moved to your UID/GID,
the way dev containers' `updateRemoteUserUID` does. Then files the agent writes in a
read-write mount are yours, your `0600` files are readable through a read-only mount, and
`pandora cp` into the container keeps files editable by the agent.

It follows dev containers' rules:

- another user in the image already has your UID: no change;
- another group has your GID: `agent` keeps its GID;
- you are root: no change.

The committed Dockerfile holds nothing machine-specific; the `-uid` image is built on each
machine.

## Versions

Pandora's images carry Pandora's version, and every release tags its own, changed or not:

- `pandora:<version>[-<variant>]`, e.g. `pandora:0.1.0-arch`: this release's build.
- `pandora:<compatible>[-<variant>]`, the tag your `FROM` names: `0.Y` while Pandora is 0.x
  (`pandora:0.1`), the major version from 1.0 (`pandora:1`). Pandora moves it to each
  release's build.
- `pandora-fw:<version>`: the firewall, used by Pandora only.

Each release also publishes the base images to GHCR (`ghcr.io/andypondering/pandora`) and
[Docker Hub](https://hub.docker.com/r/andypondering/pandora). The firewall image uses
`ghcr.io/andypondering/pandora-fw` and `andypondering/pandora-fw` on Docker Hub. Pandora
still builds a local image when it is missing; pulling the published images automatically is
a separate choice.

After an update, `pandora up` builds the release's images once; Docker's layer cache makes
an unchanged Dockerfile's rebuild quick. Pandora is alpha: a 0.x minor release (0.1 to 0.2)
may change the base image incompatibly. `pandora up` then refuses the old `FROM` and names
the tag to write.

## Gotcha: provenance and image IDs

`up` decides whether the agent container changed by comparing image IDs. With BuildKit on
the containerd image store (Docker 29's default), the default provenance attestation holds
the build time, so an unchanged rebuild would get a new ID. Pandora builds with
`--provenance=false`. If you build a Pandora image yourself with plain `docker build`, the
next `up` sees a new image and asks to recreate.
