#!/bin/bash
# Installs Codex in /usr/local/lib/codex, linked as /usr/local/bin/codex; run as root at image
# build: install.sh [<version>], where <version> is X.Y.Z, or empty or `latest`.
# NOTE: root-owned on purpose: codex updates only by a rebuild (`latest`) or a new pinned version.
# As OpenAI's install.sh does (the release's package from GitHub, its sha256 from
# codex-package_SHA256SUMS, whose own sha256 is the digest GitHub's release API gives), plus
# the package's cosign signature, made by codex's release workflow for the release's tag
# (releases from 0.155.0). Not that script itself: it installs per user, in the agent-writable
# ~/.codex and ~/.local. Not npm: the images have no Node.
set -euo pipefail
WANT=${1:-latest}
API=https://api.github.com/repos/openai/codex/releases
DL=https://github.com/openai/codex/releases/download
DEST=/usr/local/lib/codex
SUMS=codex-package_SHA256SUMS
SIGNER=https://github.com/openai/codex/.github/workflows/rust-release.yml
ISSUER=https://token.actions.githubusercontent.com
FIRST_SIGNED=0.155.0
die() {
  echo "codex: $*" >&2
  exit 1
}

case "$(uname -m)" in
x86_64 | amd64) target=x86_64-unknown-linux-musl ;;
aarch64 | arm64) target=aarch64-unknown-linux-musl ;;
*) die "unsupported architecture $(uname -m)" ;;
esac
# NOTE: static musl builds: they run on glibc and musl alike
pkg=codex-package-$target.tar.gz

case "$WANT" in
latest) meta=$API/latest ;;
*)
  [[ $WANT =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.]+)?$ ]] || die "bad version '$WANT'"
  meta=$API/tags/rust-v$WANT
  ;;
esac

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
get() { curl -fsSL -o "$2" "$1"; } # NOTE: the docker tests' fake curl expects this shape
# release <url> <file>: prints the HTTP status, which tells a missing release from a refusal
release() { curl -sSL -o "$2" "$1" -w '%{http_code}'; } # NOTE: as get, for the fake curl
check() { echo "$1  $2" | sha256sum -c --quiet >/dev/null 2>&1; }

# verify <tag> <file>: check <file>.sigstore with cosign. A cosign on PATH is used and kept;
# otherwise the distro's package is installed for the check and removed after, in the same
# image layer.
verify() {
  local own=
  command -v cosign >/dev/null || { cosign_add; own=1; }
  # NOTE: HOME and TUF_ROOT keep cosign's trust-root cache (~/.sigstore) out of the image
  HOME=$tmp TUF_ROOT=$tmp/sigstore cosign verify-blob --bundle "$2.sigstore" \
    --certificate-identity "$SIGNER@refs/tags/$1" --certificate-oidc-issuer "$ISSUER" "$2" \
    >"$tmp/cosign.log" 2>&1 || { cat "$tmp/cosign.log" >&2; return 1; }
  [ -z "$own" ] || cosign_remove || die "cannot remove cosign"
}

# Arch has no partial upgrades (pacman -Sy <pkg>): -Syu
cosign_add() {
  echo "codex: installing cosign for the signature check" >&2
  if command -v apt-get >/dev/null; then
    apt-get update -qq && apt-get install -y -qq --no-install-recommends cosign >/dev/null
  elif command -v pacman >/dev/null; then
    pacman -Syu --noconfirm --needed cosign >/dev/null
  else
    die "no apt-get or pacman to install cosign; install it in .pandora/Dockerfile first"
  fi || die "cannot install cosign"
}

cosign_remove() {
  if command -v apt-get >/dev/null; then
    apt-get purge -y -qq --auto-remove cosign >/dev/null && rm -rf /var/lib/apt/lists/*
  else
    pacman -Rns --noconfirm cosign >/dev/null && pacman -Scc --noconfirm >/dev/null
  fi
}

status=$(release "$meta" "$tmp/release.json") || die "cannot reach GitHub's API"
case $status in
200) ;;
404) die "no release $WANT" ;;
403 | 429) die "GitHub's API refused (HTTP $status), likely its rate limit of 60 calls an hour" \
  "per IP: try again later" ;;
*) die "GitHub's API answered HTTP $status for $WANT" ;;
esac
tag=$(jq -r .tag_name "$tmp/release.json")
version=${tag#rust-v}
[ "$WANT" = latest ] || [ "$version" = "$WANT" ] || die "release is not $WANT"
digest=$(jq -r --arg n "$SUMS" '.assets[] | select(.name == $n) | .digest // empty' \
  "$tmp/release.json")
[[ $digest =~ ^sha256:[0-9a-f]{64}$ ]] || die "no checksum list for $version"
jq -e --arg n "$pkg.sigstore" 'any(.assets[]; .name == $n)' "$tmp/release.json" >/dev/null ||
  die "no signature for $version (signed from $FIRST_SIGNED)"

get "$DL/$tag/$SUMS" "$tmp/sums" || die "cannot fetch the $version checksum list"
check "${digest#sha256:}" "$tmp/sums" || die "checksum mismatch for the $version checksum list"
sha256=$(awk -v n="$pkg" '$2 == n { print $1 }' "$tmp/sums")
[ -n "$sha256" ] || die "no $target build of $version"

echo "codex: installing $version ($target)" >&2
get "$DL/$tag/$pkg" "$tmp/codex-package.tar.gz" || die "download failed"
check "$sha256" "$tmp/codex-package.tar.gz" || die "checksum mismatch for $version"
get "$DL/$tag/$pkg.sigstore" "$tmp/codex-package.tar.gz.sigstore" ||
  die "cannot fetch the $version signature"
verify "$tag" "$tmp/codex-package.tar.gz" || die "signature check failed for $version"
mkdir "$tmp/pkg"
tar -xzf "$tmp/codex-package.tar.gz" -C "$tmp/pkg" --no-same-owner
[ "$(jq -r .version "$tmp/pkg/codex-package.json")" = "$version" ] ||
  die "package is not $version"

# a second install (a pin after `latest`) replaces the first
rm -rf "$DEST"
mv "$tmp/pkg" "$DEST"
chmod 755 "$DEST"
ln -sfn ../lib/codex/bin/codex /usr/local/bin/codex # codex finds its package by its real path

# agent.toml's volume mount points, /home/agent/.pandora-auth/codex for `[codex] auth = "shared"`,
# and /etc/codex (codex's system config), empty, for the user's link to their config.toml
# (docs/reference/agents/codex.md).
# NOTE: /etc/codex agent-owned is no loss: agent's own ~/.codex/config.toml overrides it anyway.
install -d -o agent -g agent /home/agent/.codex /home/agent/.pandora-auth /home/agent/.pandora-auth/codex /etc/codex
