# Images

Base and firewall images come from GHCR (`ghcr.io/andypondering`), the project images are
built on your machine:

| Image | From | When |
|---|---|---|
| `ghcr.io/andypondering/pandora:0.2` (Debian, also `:0.2-debian`), `ghcr.io/andypondering/pandora:0.2-arch` | pulled, as this release's `:0.2.0-debian` or `:0.2.0-arch` | when missing or not at the release's [pinned digest](#pinned-digests) |
| `ghcr.io/andypondering/pandora-fw:0.2.0` | pulled | when missing or not at the release's [pinned digest](#pinned-digests) |
| `pandora-<key>` | your project's `.pandora/Dockerfile` | every `up` and `build` (Docker's cache decides what rebuilds) |
| `pandora-<key>-uid` | the project image, with `agent` at your UID/GID | with the project image, when your IDs are not 1000:1000 |

The tags above are Pandora 0.2.0's: see [Versions](#versions). The same images are on
[Docker Hub](https://hub.docker.com/r/andypondering/pandora) as `andypondering/pandora` and
`andypondering/pandora-fw`; Pandora pulls from GHCR, which has no anonymous pull limit
(Docker Hub's is per IP address).

## Quick ref: Common tasks

| Want | Do |
|---|---|
| your Dockerfile changes applied | `pandora up` (builds, then asks to recreate) |
| a new agent release | `pandora build --no-cache`, then `pandora up` |
| the base or firewall image again | `pandora down` (Docker won't remove an image a container uses), `docker image rm` it, then `pandora up` pulls it |
| a newer base image after a Pandora upgrade | edit `FROM` in `.pandora/Dockerfile` to the tag `pandora init` writes now (`pandora up` names it when the old base no longer fits), then `pandora up` |
| old releases' images gone | `docker image rm` their `ghcr.io/andypondering/pandora:<version>…` and `ghcr.io/andypondering/pandora-fw:<version>` tags |
| Pandora's own images changed and built | [Building the images yourself](#building-the-images-yourself) |

A release's images are fixed: distro updates arrive with the next Pandora release, as new
images. A pull that fails (offline, the registry's limit) stops `up` with Docker's error.

## Base images

One Dockerfile per variant, chosen by tag:

- **`ghcr.io/andypondering/pandora:0.2`**: Debian 13 (slim), the default. Also tagged
  `:0.2-debian`.
- **`ghcr.io/andypondering/pandora:0.2-arch`**: Arch Linux, with the packages current when
  the release was built.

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
([docker-in-docker.md](../explanation/docker-in-docker.md#containers-inside-the-agent-container)). The images stay `USER root`, so project build
steps install as root; containers run as `agent`. For system packages, see
[dev-env.md](../how-to/dev-env.md#system-packages-and-root).

`pandora init` writes `FROM ghcr.io/andypondering/pandora:0.2`, the Debian image of this
Pandora release. To use Arch, edit the `FROM` line of `.pandora/Dockerfile` to
`ghcr.io/andypondering/pandora:0.2-arch`; it may also name your own image built
`FROM ghcr.io/andypondering/pandora:0.2`.

## The project image

`.pandora/Dockerfile` is the team's, committed, written once by `pandora init`:

```dockerfile
FROM ghcr.io/andypondering/pandora:0.2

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
  file ([security.md](../explanation/security.md#review-pandora-changes)).
- Put tools the project always needs here, not in a running container: anything installed
  by hand outside the volumes is lost when the container is recreated.

### Extensions

An extension is a shipped install step for something other than an agent, switched on the
same way: uncomment its line in `.pandora/Dockerfile`, then run `pandora up`.
`pandora-install` records it in the image, as it does agents.

| Extension | Installs | For |
|---|---|---|
| `podman` | rootless Podman, a `docker` command, Compose; the distro's packages, no version | `nested_containers` ([docker-in-docker.md](../explanation/docker-in-docker.md)) |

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

Pandora's images carry Pandora's version, and every release publishes its own, changed or
not (`ghcr.io/andypondering/` left out below):

- `pandora:<version>[-<variant>]`, e.g. `pandora:0.2.0-arch`: this release's image. Pandora
  pulls this one.
- `pandora:<compatible>[-<variant>]`, the tag your `FROM` names: `0.Y` while Pandora is 0.x
  (`pandora:0.2`), the major version from 1.0 (`pandora:1`). Pandora points it at the
  release's image it pulled.
- `pandora-fw:<version>`: the firewall, used by Pandora only.

Your `FROM` names a version, never `:latest`, and an upgrade of Pandora leaves it alone, as
an upgrade of Docker leaves your `FROM` alone. With this release's compatible tag (the one
`pandora init` writes), `pandora up` pulls each new release's image once, so patch releases
arrive without an edit. With an older release's tag, `pandora up` keeps building on that
image (pulled by its tag when missing) and says nothing; edit `FROM` to the newer tag when
you want its updates.

What Pandora needs from a base image (user `agent`, its directories, `pandora-origin`,
`pandora-install`) is its contract, a number in the image's label
`io.github.andypondering.pandora.base-contract` (images without the label: contract 1).
Each Pandora release runs a range of contracts; the number only changes when that list
changes incompatibly. `pandora up` refuses a base outside the range and names the tag to
write, or asks for a newer Pandora when the base is newer than it.

### Pinned digests

A release's package holds the digest of each image the release pushed, so a tag that later
points elsewhere on the registry changes nothing. Pandora pulls by digest
(`pandora-fw@sha256:…`, Docker checks it) and gives the image its tag. It pulls again when
the local image under the tag, or the tag your `FROM` names, doesn't hold that digest. Pandora
run from a source checkout has no digests and uses the tags.

Releases attest their images. To check one yourself:

```sh
gh attestation verify oci://ghcr.io/andypondering/pandora-fw:0.2.0 -R andypondering/pandora
```

### Building the images yourself

For work on Pandora's own image Dockerfiles: set
[`images.build = true`](config.md#imagesbuild) in your user config. A missing base or
firewall image is then built from the Dockerfiles shipped with Pandora (the `data/images/`
dirs of the package), under the same names, instead of pulled, and Pandora checks no
digest. Remove an image to rebuild it:

```sh
pandora down
docker image rm ghcr.io/andypondering/pandora:0.2.0-debian ghcr.io/andypondering/pandora-fw:0.2.0
pandora up
```

The build doesn't pull the distro's image: to get its latest packages, pull it first
(`docker pull debian:13-slim`, `docker pull archlinux:base`).

## Gotcha: provenance and image IDs

`up` decides whether the agent container changed by comparing image IDs. With BuildKit on
the containerd image store (Docker 29's default), the default provenance attestation holds
the build time, so an unchanged rebuild would get a new ID. Pandora builds with
`--provenance=false`. If you build a Pandora image yourself with plain `docker build`, the
next `up` sees a new image and asks to recreate.
