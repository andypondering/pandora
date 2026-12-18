#!/bin/bash
# Installs pi in /usr/local/lib/pi, linked as /usr/local/bin/pi; run as root at image build:
# install.sh [<version>], where <version> is X.Y.Z, or empty or `latest`.
# NOTE: root-owned on purpose: pi updates only by a rebuild (`latest`) or a new pinned version.
# From the release's tarball on GitHub, its sha256 from SHA256SUMS, whose own sha256 is the
# digest GitHub's release API gives (as opencode). pi publishes no signature to check.
# Not pi's installer: it takes the npm package, which needs Node; the release binary doesn't.
set -euo pipefail
WANT=${1:-latest}
API=https://api.github.com/repos/earendil-works/pi/releases
DL=https://github.com/earendil-works/pi/releases/download
SUMS=SHA256SUMS
LIB=/usr/local/lib/pi
die() {
  echo "pi: $*" >&2
  exit 1
}

case "$(uname -m)" in
x86_64 | amd64) target=linux-x64 ;;
aarch64 | arm64) target=linux-arm64 ;;
*) die "unsupported architecture $(uname -m)" ;;
esac
! ldd --version 2>&1 | grep -qi musl || die "no build for musl-based images"
pkg=pi-$target.tar.gz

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

echo "pi: installing $version ($target)" >&2
get "$DL/$tag/$pkg" "$tmp/pi.tar.gz" || die "download failed"
check "$sha256" "$tmp/pi.tar.gz" || die "checksum mismatch for $version"
tar -xzf "$tmp/pi.tar.gz" -C "$tmp" --no-same-owner pi || die "no pi in $pkg"
# a smoke test; HOME keeps its state out of the image
out=$(HOME=$tmp PI_OFFLINE=1 "$tmp/pi/pi" --version 2>&1) || die "the $version binary does not run: $out"
[ "$out" = "$version" ] || die "binary is not $version: $out"

# a second install (a pin after `latest`) replaces the first
rm -rf "$LIB"
install -d "${LIB%/*}"
# the whole dir: the binary reads files beside its real path
mv "$tmp/pi" "$LIB"
chmod -R a+rX,go-w "$LIB"
chown -R root:root "$LIB"
ln -sfn "$LIB/pi" /usr/local/bin/pi

# agent.toml's volume mount point, agent-owned with its parent, and
# /home/agent/.pandora-auth/pi for `[pi] auth = "shared"`
install -d -o agent -g agent /home/agent/.pi /home/agent/.pi/agent /home/agent/.pandora-auth /home/agent/.pandora-auth/pi
