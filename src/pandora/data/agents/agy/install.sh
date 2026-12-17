#!/bin/bash
# Install agy as /usr/local/bin/agy, run as root at image build: install.sh <version>, where
# an empty version or `latest` means the manifest's current release.
# As Google's install.sh does (release manifest, sha512 check), minus `agy install`'s rc edits;
# outside $HOME, so neither the agent nor a home volume can replace it.
# The manifest names only the latest release: a version it has moved past fails.
# Also creates agent.toml's volume mount points, owned by agent (a new volume copies them).
# NOTE: root-owned on purpose: agy's self-updater needs /usr/local/bin writable, so it
# skips; agy updates only by a rebuild.
# NOTE: no pinning: agy publishes no per-version manifest or checksum, so a pinned version
# breaks the build at the first cache miss after a new release (docs/reference/agents/agy.md).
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
install -d -o agent -g agent /home/agent/.gemini /home/agent/.config /home/agent/.config/antigravity
