# Changelog

Pandora follows [Semantic Versioning](https://semver.org/). Image tags follow the Pandora
release version; see [the image versioning guide](https://github.com/andypondering/pandora/blob/main/docs/reference/images.md#versions).

## Unreleased

- A JSON schema of the config files ships with each release; the files `pandora init`
  writes and `pandora config --format toml` start with a `#:schema` line pointing to it, so
  editors using Taplo or Tombi complete and check keys
  ([config.md](docs/reference/config.md#editor-support)).
- `pandora up` runs a base image of an older or newer Pandora release, as long as its
  contract (the image's `io.github.andypondering.pandora.base-contract` label) is one this
  release supports; a Pandora upgrade no longer requires editing `FROM` in
  `.pandora/Dockerfile` ([images.md](docs/reference/images.md#versions)).

## 0.2.0 — 2026-12-14

- **Breaking:** base and firewall images come from GHCR: `pandora init` writes
  `FROM ghcr.io/andypondering/pandora:<compatible>`, and `pandora up` pulls this release's
  images instead of building them. Edit `FROM pandora:0.1` in `.pandora/Dockerfile` as
  `pandora up` says. `images.build = true` builds them locally instead, for work on
  Pandora's images ([images.md](docs/reference/images.md#building-the-images-yourself)).
- Install script: `curl -fsSL https://github.com/andypondering/pandora/releases/latest/download/install.sh | sh`
  ([README](README.md#installation)). Releases list it in `SHA256SUMS` and attest it;
  `SHA256SUMS` names files without a directory.
- Pandora pulls its base and firewall images at the digests its release pinned, and pulls
  again over a local image without that digest; releases attest the images
  ([images.md](docs/reference/images.md#pinned-digests)).
- A session's end stops the git processes it started for the agent; a fetch of the
  agent's last push gets `session.git_push_fetch_timeout` (10 s) to finish, and
  `session.stop_grace_period` (2 s) sets SIGTERM-to-SIGKILL
  ([config.md](docs/reference/config.md#sessionrequest_timeout-sessionmax_connections-sessiongit_push_fetch_timeout-sessionstop_grace_period)).

## 0.1.0 — 2026-12-13

First alpha release.
