# Changelog

Pandora follows [Semantic Versioning](https://semver.org/). Image tags follow the Pandora
release version; see [the image versioning guide](https://github.com/andypondering/pandora/blob/main/docs/images.md#versions).

## Unreleased

- **Breaking:** base and firewall images come from GHCR: `pandora init` writes
  `FROM ghcr.io/andypondering/pandora:<compatible>`, and `pandora up` pulls this release's
  images instead of building them. Edit `FROM pandora:0.1` in `.pandora/Dockerfile` as
  `pandora up` says. `images.build = true` builds them locally instead, for work on
  Pandora's images ([images.md](docs/images.md#building-the-images-yourself)).
- Install script: `curl -fsSL https://github.com/andypondering/pandora/releases/latest/download/install.sh | sh`
  ([README](README.md#installation)). Releases list it in `SHA256SUMS` and attest it;
  `SHA256SUMS` names files without a directory.

## 0.1.0 — 2026-12-13

First alpha release.
