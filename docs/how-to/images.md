# Images

Tasks for the base, firewall and project images. What each image holds, its tags and
versions: [reference/images.md](../reference/images.md).

## Apply a Dockerfile change

Edit `.pandora/Dockerfile`, then run `pandora up`: it builds the project image (Docker's
cache decides what rebuilds), then asks to recreate the containers
([how-to/config.md](config.md#apply-a-config-change)).

A new agent release needs `pandora build --no-cache` first
([how-to/agents.md](agents.md#update-an-agent)).

## Docker commands on Pandora's images

Pandora uses Docker under the hood: docker operations on the images work as expected.
`docker image rm ghcr.io/andypondering/pandora:<version>` removes that image, etc.

## Verify an image's attestation

```sh
gh attestation verify oci://ghcr.io/andypondering/pandora-fw:0.2.0 -R andypondering/pandora
```

## Build Pandora's images yourself

For work on Pandora's own image Dockerfiles: set
[`images.build = true`](../reference/config.md#imagesbuild) in your user config. A missing
base or firewall image is then built from the Dockerfiles shipped with Pandora (the
`data/images/` dirs of the package), under the same names, instead of pulled, and Pandora
checks no digest. Remove an image to rebuild it:

```sh
pandora down
docker image rm ghcr.io/andypondering/pandora:0.2.0-debian ghcr.io/andypondering/pandora-fw:0.2.0
pandora up
```

The build doesn't pull the distro's image: to get its latest packages, pull it first
(`docker pull debian:13-slim`, `docker pull archlinux:base`).

A Pandora image built with plain `docker build` instead can get a new image ID on an
unchanged rebuild, and the next `up` asks to recreate ([provenance](../reference/images.md#gotcha-provenance-and-image-ids)).
