#!/bin/bash
# Install opencode as /usr/local/bin/opencode; run as root at image build: install.sh <version>,
# where <version> is X.Y.Z, or empty or `latest` (the latest release).
# From the release's tarball on GitHub, its sha256 from SHA256SUMS, whose own sha256 is the
# digest GitHub's release API gives (as codex). opencode publishes no signature to check.
# NOTE: opencode's installer takes the same build from npm; GitHub keeps one source with codex.
# Also creates agent.toml's volume mount points, agent-owned with their parents.
# NOTE: root-owned on purpose: opencode updates only by a rebuild (`latest`) or a new pinned version.
set -euo pipefail
WANT=${1:-latest}
API=https://api.github.com/repos/anomalyco/opencode/releases
DL=https://github.com/anomalyco/opencode/releases/download
SUMS=SHA256SUMS
die() {
  echo "opencode: $*" >&2
  exit 1
}

case "$(uname -m)" in
x86_64 | amd64) target=linux-x64 ;;
aarch64 | arm64) target=linux-arm64 ;;
*) die "unsupported architecture $(uname -m)" ;;
esac
# NOTE: the musl build is dynamic (needs musl's loader): pick by libc, as opencode's installer
! ldd --version 2>&1 | grep -qi musl || target=$target-musl
pkg=opencode-$target.tar.gz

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
# WARN: the repo also releases other tools (process-daemon-v*, cli-rs-v*): only v<semver> is opencode
[[ $tag =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.]+)?$ ]] || die "latest release $tag is not opencode's"
version=${tag#v}
[ "$WANT" = latest ] || [ "$version" = "$WANT" ] || die "release is not $WANT"
digest=$(jq -r --arg n "$SUMS" '.assets[] | select(.name == $n) | .digest // empty' \
  "$tmp/release.json")
[[ $digest =~ ^sha256:[0-9a-f]{64}$ ]] || die "no checksum list for $version"

get "$DL/$tag/$SUMS" "$tmp/sums" || die "cannot fetch the $version checksum list"
check "${digest#sha256:}" "$tmp/sums" || die "checksum mismatch for the $version checksum list"
sha256=$(awk -v n="$pkg" '$2 == n { print $1 }' "$tmp/sums")
[ -n "$sha256" ] || die "no $target build of $version"

echo "opencode: installing $version ($target)" >&2
get "$DL/$tag/$pkg" "$tmp/opencode.tar.gz" || die "download failed"
check "$sha256" "$tmp/opencode.tar.gz" || die "checksum mismatch for $version"
tar -xzf "$tmp/opencode.tar.gz" -C "$tmp" --no-same-owner opencode || die "no opencode in $pkg"

# a second install (a pin after `latest`) replaces the first
install -m 755 "$tmp/opencode" /usr/local/bin/opencode

h=/home/agent
install -d -o agent -g agent $h/.config $h/.config/opencode $h/.local $h/.local/share \
  $h/.local/share/opencode $h/.local/state $h/.local/state/opencode
