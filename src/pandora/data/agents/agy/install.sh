#!/bin/bash
# Installs agy as /usr/local/bin/agy; run as root at image build: install.sh [<version>], where
# empty or `latest` means the manifest's current release.
# NOTE: root-owned outside $HOME on purpose: neither the agent nor a home volume can replace
# it, and agy's self-updater, needing /usr/local/bin writable, skips; agy updates only by a
# rebuild.
# As Google's install.sh does (release manifest, sha512 check). Not that script itself: it
# runs `agy install`, which stages in root's home and edits shell rc files.
# NOTE: no pinning: agy publishes no per-version manifest or checksum, only the latest
# release's, so a version the manifest has moved past fails: a pinned version breaks the
# build at the first cache miss after a new release (docs/reference/agents/agy.md).
set -euo pipefail
WANT=${1:-latest}
BASE=https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests
case "$(uname -m)" in
x86_64 | amd64) arch=amd64 ;;
aarch64 | arm64) arch=arm64 ;;
*)
  echo "agy: unsupported architecture $(uname -m)" >&2
  exit 1
  ;;
esac

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
manifest=$(curl -fsSL "$BASE/linux_$arch.json")
key() { # NOTE: the manifest is flat JSON; Google's script parses it with the same sed
  printf '%s\n' "$manifest" | sed -n 's/.*"'"$1"'"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p'
}
version=$(key version) url=$(key url) sha512=$(key sha512)
[ -n "$url" ] && [ -n "$sha512" ] || {
  echo "agy: malformed manifest" >&2
  exit 1
}
if [ "$WANT" != latest ] && [ "$WANT" != "$version" ]; then
  echo "agy: wanted $WANT, the manifest has $version; build again" >&2
  exit 1
fi

curl -fsSL "$url" -o "$tmp/agy.tar.gz"
echo "$sha512  $tmp/agy.tar.gz" | sha512sum -c --quiet
tar -xzf "$tmp/agy.tar.gz" -C "$tmp" antigravity
install -m 755 "$tmp/antigravity" /usr/local/bin/agy
# agent.toml's volume mount points: a new volume copies their owner
install -d -o agent -g agent /home/agent/.gemini /home/agent/.config /home/agent/.config/antigravity
