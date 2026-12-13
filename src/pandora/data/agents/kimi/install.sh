#!/bin/bash
# Install Kimi Code as /usr/local/bin/kimi; run as root at image build: install.sh <version>,
# where <version> is X.Y.Z, or empty or `latest` (npm's latest tag). From the release's
# tarball on GitHub (one Node single-executable binary), its sha256 the digest GitHub's
# release API gives for it. Moonshot publishes no signature to check.
# Also installs ripgrep and fd from the distro (apt or pacman): kimi would otherwise download
# them at runtime. Creates agent.toml's volume mount point, owned by agent (a new volume
# copies it).
# NOTE: root-owned on purpose: kimi updates only by a rebuild (`latest`) or a new pinned version.
set -euo pipefail
WANT=${1:-latest}
API=https://api.github.com/repos/MoonshotAI/kimi-code/releases
NPM=https://registry.npmjs.org/@moonshot-ai%2fkimi-code
die() {
  echo "kimi: $*" >&2
  exit 1
}

case "$(uname -m)" in
x86_64 | amd64) target=linux-x64 ;;
aarch64 | arm64) target=linux-arm64 ;;
*) die "unsupported architecture $(uname -m)" ;;
esac
# NOTE: the binary is a glibc build; kimi ships no musl one
! ldd --version 2>&1 | grep -qi musl || die "musl is not supported"
pkg=kimi-code-$target.tar.gz

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
get() { curl -fsSL -o "$2" "$1"; } # NOTE: the docker tests' fake curl expects this shape
# release <url> <file>: prints the HTTP status, which tells a missing release from a refusal
release() { curl -sSL -o "$2" "$1" -w '%{http_code}'; } # NOTE: as get, for the fake curl
check() { echo "$1  $2" | sha256sum -c --quiet >/dev/null 2>&1; }

# WARN: the repo also releases its desktop app and daily canaries, so GitHub's
# `releases/latest` may not be the CLI's: npm's latest tag names it
if [ "$WANT" = latest ]; then
  get "$NPM/latest" "$tmp/npm.json" || die "cannot reach npm's registry for the latest version"
  WANT=$(jq -r .version "$tmp/npm.json")
fi
[[ $WANT =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.]+)?$ ]] || die "bad version '$WANT'"
# the tag is @moonshot-ai/kimi-code@<version>, encoded for the URL path
status=$(release "$API/tags/%40moonshot-ai%2Fkimi-code%40$WANT" "$tmp/release.json") ||
  die "cannot reach GitHub's API"
case $status in
200) ;;
404) die "no release $WANT" ;;
403 | 429) die "GitHub's API refused (HTTP $status), likely its rate limit of 60 calls an hour" \
  "per IP: try again later" ;;
*) die "GitHub's API answered HTTP $status for $WANT" ;;
esac
asset=$(jq -c --arg n "$pkg" '.assets[] | select(.name == $n)' "$tmp/release.json")
[ -n "$asset" ] || die "no $target build of $WANT"
digest=$(jq -r '.digest // empty' <<<"$asset")
[[ $digest =~ ^sha256:[0-9a-f]{64}$ ]] || die "no checksum for $WANT"

echo "kimi: installing $WANT ($target)" >&2
get "$(jq -r .browser_download_url <<<"$asset")" "$tmp/kimi.tar.gz" || die "download failed"
check "${digest#sha256:}" "$tmp/kimi.tar.gz" || die "checksum mismatch for $WANT"
tar -xzf "$tmp/kimi.tar.gz" -C "$tmp" --no-same-owner kimi || die "no kimi in $pkg"
# a smoke test; HOME keeps its state out of the image
out=$(HOME=$tmp KIMI_DISABLE_TELEMETRY=1 "$tmp/kimi" --version 2>&1) ||
  die "the $WANT binary does not run: $out"
[ "$out" = "$WANT" ] || die "binary is not $WANT: $out"

# NOTE: kimi finds them on PATH (Debian's fd is fdfind; kimi looks for both)
if command -v apt-get >/dev/null; then
  apt-get update -qq && apt-get install -y -qq --no-install-recommends ripgrep fd-find >/dev/null &&
    rm -rf /var/lib/apt/lists/*
elif command -v pacman >/dev/null; then
  pacman -Syu --noconfirm --needed ripgrep fd >/dev/null && pacman -Scc --noconfirm >/dev/null
else
  die "no apt-get or pacman to install ripgrep and fd; install them in .pandora/Dockerfile first"
fi || die "cannot install ripgrep and fd"

# a second install (a pin after `latest`) replaces the first
install -m 755 -o root -g root "$tmp/kimi" /usr/local/bin/kimi

install -d -o agent -g agent /home/agent/.kimi-code
