#!/bin/bash
# Install GitHub Copilot CLI as /usr/local/bin/copilot; run as root at image build:
# install.sh <version>, where <version> is X.Y.Z, or empty or `latest` (the latest release).
# From the release's tarball on GitHub, its sha256 from SHA256SUMS.txt, whose own sha256 is
# the digest GitHub's release API gives (as opencode). Copilot publishes no signature to check.
# The binary unpacks its bundled package on first run; this unpacks it here instead, into
# /usr/local/lib/copilot/pkg, which agent.toml's COPILOT_CLI_DIST_DIR runs.
# Also creates agent.toml's volume mount point, owned by agent.
# NOTE: root-owned on purpose: copilot updates only by a rebuild (`latest`) or a new pinned version.
set -euo pipefail
WANT=${1:-latest}
API=https://api.github.com/repos/github/copilot-cli/releases
DL=https://github.com/github/copilot-cli/releases/download
SUMS=SHA256SUMS.txt
PKG=/usr/local/lib/copilot/pkg
die() {
  echo "copilot: $*" >&2
  exit 1
}

case "$(uname -m)" in
x86_64 | amd64) arch=x64 ;;
aarch64 | arm64) arch=arm64 ;;
*) die "unsupported architecture $(uname -m)" ;;
esac
# pick the build by libc, as opencode's installer does (copilot's own takes glibc only)
target=linux-$arch
! ldd --version 2>&1 | grep -qi musl || target=linuxmusl-$arch
pkg=copilot-$target.tar.gz

case "$WANT" in
latest) meta=$API/latest ;;
*)
  [[ $WANT =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.]+)?$ ]] || die "bad version '$WANT'"
  meta=$API/tags/v$WANT
  ;;
esac

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
get() { curl -fsSL -o "$2" "$1"; } # NOTE: the docker tests' fake curl expects this shape
# release <url> <file>: prints the HTTP status, which tells a missing release from a refusal
release() { curl -sSL -o "$2" "$1" -w '%{http_code}'; } # NOTE: as get, for the fake curl
check() { echo "$1  $2" | sha256sum -c --quiet >/dev/null 2>&1; }

status=$(release "$meta" "$tmp/release.json") || die "cannot reach GitHub's API"
case $status in
200) ;;
404) die "no release $WANT" ;;
403 | 429) die "GitHub's API refused (HTTP $status), likely its rate limit of 60 calls an hour" \
  "per IP: try again later" ;;
*) die "GitHub's API answered HTTP $status for $WANT" ;;
esac
tag=$(jq -r .tag_name "$tmp/release.json")
[[ $tag =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.]+)?$ ]] || die "release $tag is not a version"
version=${tag#v}
[ "$WANT" = latest ] || [ "$version" = "$WANT" ] || die "release is not $WANT"
digest=$(jq -r --arg n "$SUMS" '.assets[] | select(.name == $n) | .digest // empty' \
  "$tmp/release.json")
[[ $digest =~ ^sha256:[0-9a-f]{64}$ ]] || die "no checksum list for $version"

get "$DL/$tag/$SUMS" "$tmp/sums" || die "cannot fetch the $version checksum list"
check "${digest#sha256:}" "$tmp/sums" || die "checksum mismatch for the $version checksum list"
sha256=$(awk -v n="$pkg" '$2 == n { print $1 }' "$tmp/sums")
[ -n "$sha256" ] || die "no $target build of $version"

echo "copilot: installing $version ($target)" >&2
get "$DL/$tag/$pkg" "$tmp/copilot.tar.gz" || die "download failed"
check "$sha256" "$tmp/copilot.tar.gz" || die "checksum mismatch for $version"
tar -xzf "$tmp/copilot.tar.gz" -C "$tmp" --no-same-owner copilot || die "no copilot in $pkg"

# The first launch unpacks the bundled package into COPILOT_CACHE_HOME (documented), then
# prints the version: a smoke test too. HOME keeps its logs out of the image.
out=$(HOME=$tmp COPILOT_CACHE_HOME=$tmp/cache COPILOT_AUTO_UPDATE=false \
  "$tmp/copilot" --version 2>&1) || die "the $version binary does not run: $out"
[[ $out == *" $version"* ]] || die "binary is not $version: $out"
unpacked=("$tmp"/cache/pkg/*/"$version")
[ -f "${unpacked[0]}/index.js" ] || die "no unpacked package for $version"

# a second install (a pin after `latest`) replaces the first
rm -rf "$PKG"
install -d /usr/local/lib/copilot
mv "${unpacked[0]}" "$PKG"
chmod -R a+rX,go-w "$PKG"
chown -R root:root "$PKG"
install -m 755 "$tmp/copilot" /usr/local/bin/copilot

install -d -o agent -g agent /home/agent/.copilot
