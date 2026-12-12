#!/bin/bash
# Install Codex in /usr/local/lib/codex, linked as /usr/local/bin/codex; run as root at image
# build: install.sh <version>, where <version> is X.Y.Z, or empty or `latest` (the latest release).
# As OpenAI's install.sh does (the release's package from GitHub, its sha256 from
# codex-package_SHA256SUMS, whose own sha256 is the digest GitHub's release API gives), minus
# its per-user install in ~/.codex and ~/.local.
# Also writes /etc/codex/config.toml (update check and analytics off; codex's lowest config
# layer, so a user's config.toml overrides it) and creates agent.toml's volume mount point.
# NOTE: root-owned on purpose: codex updates only by a rebuild (`latest`) or a new pinned version.
# TODO: check the package's cosign signature.
set -euo pipefail
WANT=${1:-latest}
API=https://api.github.com/repos/openai/codex/releases
DL=https://github.com/openai/codex/releases/download
DEST=/usr/local/lib/codex
SUMS=codex-package_SHA256SUMS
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
check() { echo "$1  $2" | sha256sum -c --quiet >/dev/null 2>&1; }

get "$meta" "$tmp/release.json" || die "no release $WANT"
tag=$(jq -r .tag_name "$tmp/release.json")
version=${tag#rust-v}
[ "$WANT" = latest ] || [ "$version" = "$WANT" ] || die "release is not $WANT"
digest=$(jq -r --arg n "$SUMS" '.assets[] | select(.name == $n) | .digest // empty' \
  "$tmp/release.json")
[[ $digest =~ ^sha256:[0-9a-f]{64}$ ]] || die "no checksum list for $version"

get "$DL/$tag/$SUMS" "$tmp/sums" || die "cannot fetch the $version checksum list"
check "${digest#sha256:}" "$tmp/sums" || die "checksum mismatch for the $version checksum list"
sha256=$(awk -v n="$pkg" '$2 == n { print $1 }' "$tmp/sums")
[ -n "$sha256" ] || die "no $target build of $version"

echo "codex: installing $version ($target)" >&2
get "$DL/$tag/$pkg" "$tmp/pkg.tar.gz" || die "download failed"
check "$sha256" "$tmp/pkg.tar.gz" || die "checksum mismatch for $version"
mkdir "$tmp/pkg"
tar -xzf "$tmp/pkg.tar.gz" -C "$tmp/pkg" --no-same-owner
[ "$(jq -r .version "$tmp/pkg/codex-package.json")" = "$version" ] ||
  die "package is not $version"

# a second install (a pin after `latest`) replaces the first
rm -rf "$DEST"
mv "$tmp/pkg" "$DEST"
chmod 755 "$DEST"
ln -sfn ../lib/codex/bin/codex /usr/local/bin/codex # codex finds its package by its real path

install -d /etc/codex
cat >/etc/codex/config.toml <<'EOF'
# Pandora's defaults for codex; your ~/.codex/config.toml overrides them.
check_for_update_on_startup = false

[analytics]
enabled = false
EOF
install -d -o agent -g agent /home/agent/.codex
