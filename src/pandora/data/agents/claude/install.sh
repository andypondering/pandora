#!/bin/bash
# Installs Claude Code as /usr/local/bin/claude; run as root at image build:
# install.sh [<version>], where <version> is X.Y.Z, `stable`, or empty or `latest`.
# NOTE: root-owned on purpose: neither `claude update` nor the agent can replace it; claude
# updates only by a rebuild (`latest`) or a new pinned version.
# As Anthropic's install.sh does (release manifest, sha256 check), plus a check of the
# manifest's PGP signature against Anthropic's release key (below; fingerprint as in Claude
# Code's setup docs). Not that script itself: its `claude install` puts claude in agent's
# writable ~/.local. Not npm: Node for claude alone, and an agent-writable binary. Not apt:
# Debian only, and release channels only.
# No managed settings (as for the skip flag's warning): they are policy the user can't
# override.
set -euo pipefail
WANT=${1:-latest}
BASE=https://downloads.claude.ai/claude-code-releases
FPR=31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE
die() {
  echo "claude: $*" >&2
  exit 1
}

case "$(uname -m)" in
x86_64 | amd64) platform=linux-x64 ;;
aarch64 | arm64) platform=linux-arm64 ;;
*) die "unsupported architecture $(uname -m)" ;;
esac
# NOTE: glibc only, as Pandora's base images; Anthropic ships -musl builds too
! ls /lib/ld-musl-* >/dev/null 2>&1 || die "musl is not supported"

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
get() { curl -fsSL -o "$2" "$1"; } # NOTE: the docker tests' fake curl expects this shape

case "$WANT" in
latest | stable)
  get "$BASE/$WANT" "$tmp/version" || die "cannot fetch the $WANT version"
  version=$(cat "$tmp/version")
  ;;
*) version=$WANT ;;
esac
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.]+)?$ ]] || die "bad version '$version'"

get "$BASE/$version/manifest.json" "$tmp/manifest.json" || die "no release $version"
get "$BASE/$version/manifest.json.sig" "$tmp/sig" || die "no signature for $version"
# VALIDSIG names the signing key's fingerprint: only Anthropic's key passes
export GNUPGHOME="$tmp/gnupg"
install -d -m 700 "$GNUPGHOME"
cat >"$tmp/key.asc" <<'KEY'
-----BEGIN PGP PUBLIC KEY BLOCK-----

mQINBGnK73ABEACnbytJXkjweYrwIr0aLEFRlH+C0nF44KxFc7gQmJ6PjSPMGZAD
dxZcaixU7zZl8WxEpVO0wLmIH8cf2zGOdyuZg1Yaugk1vHb2b8WBhAGCQJdPgB8W
XquedepEYtk56uP/gCoTjJDUZluEGBHnlnuujSJ4orxEdhSykEoAUfJZGEILPpMd
bphFt/Sn+Eb/TxM5jpKPdwnv8AShNF/1mZU1fWTQq9tRKJUakZj04gdaDFElQXak
CtTij+GT6yoYCARSHwGO+PC/Pr6q4tc+D7LRjxSBvUWDoFSmlqb/PJ1hj9D/7I2O
e4XXniAPWMR56KvxHlzOzrNQdJujbJdSkCwh1ZijkSd3y8ayW5WYUTGdRab99NUw
agzlabe/VVF6kzJ0Scn5q3PihB2Y9Bwo0CKnkYk7a7KT77EWv0Kkq+VHmOtqX3a2
hhX+b6a6ve9rzJ1qZYGj+obv/C3Sx1LzUjAfqVy7RJDf2uAoP5t2g8u/TkSpUxhM
VEjZBkSxYZhMyzQM6t8IgkUfnSrIPTHixbDWARZ4beMOBjxyPZK1nP7OOrNR3TkK
JtwLMQAabURCDnL0PjS0iwBTU4jtumBD1XSULyWuoTvMljrpQr1nV1oDyOt0OLqa
KA2McWtd9PdXhC8y2EIg7TmrTlJLfHYbdmkiCYj4J49Q8HWkN/6WE+RTUwARAQAB
tD5BbnRocm9waWMgQ2xhdWRlIENvZGUgUmVsZWFzZSBTaWduaW5nIDxzZWN1cml0
eUBhbnRocm9waWMuY29tPokCUQQTAQoAOxYhBDHd3iTd+rZ59C170rqpKf8afsrO
BQJpyu9wAhsPBQsJCAcCAiICBhUKCQgLAgQWAgMBAh4HAheAAAoJELqpKf8afsrO
l5IP/2I8X1dFy5xYczWB/coIxGjuzS/V6ByZGZZEJsbr04pmuHiFUykJqPGWGQ6q
U0YF5iEwvEkaagS5m7DzhSEf3FM3Cgafax/6d70tar9Vr1D+w6uPfxetu7u/WYJp
aolIsdh5fTrBh9zSM1Njl8FM8wG8CwZQjS33Oa7d8cwRkgdUWbt6LXgz+cTQNuBn
BgW6Ks7oZFI25dfu0ojDR+aDFJg4+4wZoyDLPvJz1SIrJ5WFGs67zsx9SfS3yZnf
XKmBe+f0dUy+GJ2nFZrXFf99+c0dPEHYO8DCeAHZizjkFrdYtUHdDU0YDYEGkLJa
bE+pgcpkHf5EvsZzHsyDbl95W/eh7pcXMbwkN+W4CBYUE9X4uHhqzWaC5yAVRWUA
1BJ9V4LjZfHPLEJt0I3TxzXiEg9/BVeaTYq9RjaxIFo9Nfk158HqJY6SA5jslBlx
Gv/No8u+xVcze2UJyGVfEIUfm92+0UAIkny3+5cuVV0ICzJxXlXj0CnLM9Lt50wE
p3suVwuBEviCbZ08eAH1Ht8gbBdSsiOkIU8CX3v/scwHHx5q0+NBL6xLrQObg13a
tRXBlKObfElkPN3lTUbUnJOW4U8uSjH8VRP+AujKWMDFe7x0zCs+iYY1mTOvbrTS
9n3CmZUmbynZ+E/QWNENpW/pDNZdWFy43PASmML5FHu4m9Sn
=oqMI
-----END PGP PUBLIC KEY BLOCK-----
KEY
gpg --batch --quiet --import "$tmp/key.asc" 2>/dev/null || die "cannot import the release key"
# captured, not piped: under pipefail, grep -q's early exit could SIGPIPE gpg
status=$(gpg --batch --status-fd 1 --verify "$tmp/sig" "$tmp/manifest.json" 2>/dev/null) || true
grep -q "^\[GNUPG:\] VALIDSIG $FPR " <<<"$status" || die "bad signature on the $version manifest"

# The signed manifest must be the one asked for, not another release's
[ "$(jq -r .version "$tmp/manifest.json")" = "$version" ] || die "manifest is not for $version"
sha256=$(jq -r --arg p "$platform" '.platforms[$p].checksum // empty' "$tmp/manifest.json")
[ -n "$sha256" ] || die "no $platform build of $version"

echo "claude: installing $version ($platform)" >&2
get "$BASE/$version/$platform/claude" "$tmp/claude" || die "download failed"
echo "$sha256  $tmp/claude" | sha256sum -c --quiet >/dev/null 2>&1 ||
  die "checksum mismatch for $version"
install -m 755 "$tmp/claude" /usr/local/bin/claude
# agent.toml's volume mount point: a new volume copies its owner
install -d -o agent -g agent /home/agent/.claude
