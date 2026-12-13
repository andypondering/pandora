#!/bin/bash
# Install Qwen Code in /usr/local/lib/qwen-code, run as /usr/local/bin/qwen; run as root at
# image build: install.sh <version>, where <version> is X.Y.Z, or empty or `latest` (the latest
# release). From the release's standalone tarball on GitHub (Node bundled), its sha256 from
# SHA256SUMS, whose own sha256 is the digest GitHub's release API gives (as opencode). Qwen
# publishes no signature on GitHub to check.
# Also creates agent.toml's volume mount point, owned by agent (a new volume copies it), and
# /etc/qwen-code (qwen's system settings) empty, agent-owned, for the user's links (as codex).
# NOTE: agent-owned is no loss: the agent can already edit its own and the project's settings.
# NOTE: root-owned on purpose: qwen updates only by a rebuild (`latest`) or a new pinned version.
set -euo pipefail
WANT=${1:-latest}
API=https://api.github.com/repos/QwenLM/qwen-code/releases
DL=https://github.com/QwenLM/qwen-code/releases/download
SUMS=SHA256SUMS
LIB=/usr/local/lib/qwen-code
die() {
  echo "qwen: $*" >&2
  exit 1
}

case "$(uname -m)" in
x86_64 | amd64) target=linux-x64 ;;
aarch64 | arm64) target=linux-arm64 ;;
*) die "unsupported architecture $(uname -m)" ;;
esac
# NOTE: the bundled Node is a glibc build; qwen ships no musl one
! ldd --version 2>&1 | grep -qi musl || die "musl is not supported"
pkg=qwen-code-$target.tar.gz

case "$WANT" in
# WARN: the repo also releases its SDK and desktop app (sdk-typescript-v*, desktop-v*), and
# nightlies and previews, so `releases/latest` may not be qwen's: take the newest vX.Y.Z
latest) meta=$API?per_page=30 ;;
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
if [ "$WANT" = latest ]; then
  jq -e 'first(.[] | select(.tag_name | test("^v[0-9]+\\.[0-9]+\\.[0-9]+$")))' \
    "$tmp/release.json" >"$tmp/one.json" || die "no qwen release among the latest 30"
  mv "$tmp/one.json" "$tmp/release.json"
fi
tag=$(jq -r .tag_name "$tmp/release.json")
version=${tag#v}
[ "$WANT" = latest ] || [ "$version" = "$WANT" ] || die "release is not $WANT"
digest=$(jq -r --arg n "$SUMS" '.assets[] | select(.name == $n) | .digest // empty' \
  "$tmp/release.json")
[[ $digest =~ ^sha256:[0-9a-f]{64}$ ]] || die "no checksum list for $version"

get "$DL/$tag/$SUMS" "$tmp/sums" || die "cannot fetch the $version checksum list"
check "${digest#sha256:}" "$tmp/sums" || die "checksum mismatch for the $version checksum list"
sha256=$(awk -v n="$pkg" '$2 == n { print $1 }' "$tmp/sums")
[ -n "$sha256" ] || die "no $target build of $version"

echo "qwen: installing $version ($target)" >&2
get "$DL/$tag/$pkg" "$tmp/qwen.tar.gz" || die "download failed"
check "$sha256" "$tmp/qwen.tar.gz" || die "checksum mismatch for $version"
tar -xzf "$tmp/qwen.tar.gz" -C "$tmp" --no-same-owner qwen-code || die "no qwen-code in $pkg"
[ -x "$tmp/qwen-code/bin/qwen" ] || die "no bin/qwen in $pkg"

# a second install (a pin after `latest`) replaces the first
rm -rf "$LIB"
mv "$tmp/qwen-code" "$LIB"
chmod -R go-w "$LIB"
# NOTE: a wrapper, not a link: qwen's launcher finds its Node from its own path ($0)
printf '#!/bin/sh\nexec %s/bin/qwen "$@"\n' "$LIB" >/usr/local/bin/qwen
chmod 755 /usr/local/bin/qwen

install -d -o agent -g agent /home/agent/.qwen /etc/qwen-code
