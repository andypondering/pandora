#!/bin/sh
# Pandora installer: `curl -fsSL <release>/install.sh | sh` (README, Installation).
# Downloads a release wheel, checks it against the release's SHA256SUMS, unpacks it to
# ${XDG_DATA_HOME:-~/.local/share}/pandora/<version> and links `pandora` and
# `git-remote-pandora` into ${XDG_BIN_HOME:-~/.local/bin}. Other versions are removed.
# Flags: --version V (default: the latest release). PANDORA_DOWNLOAD_URL: release base URL.
# Everything runs from `main` on the last line, so a cut-off download runs nothing.

set -eu

die() {
    printf 'install.sh: %s\n' "$*" >&2
    exit 1
}

usage() {
    cat <<'EOF'
Usage: install.sh [--version VERSION]

Install Pandora from its GitHub release to ~/.local/share/pandora (XDG_DATA_HOME) and link
pandora and git-remote-pandora into ~/.local/bin (XDG_BIN_HOME). Run it again to upgrade.

  --version VERSION  install this release, not the latest
  -h, --help         show this help
EOF
}

need() {
    command -v "$1" >/dev/null 2>&1 || die "$1 not found: install it and run again"
}

# Single-quotes $1 for a shell script.
quote() {
    printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
}

# Absolute path of the python3 on PATH, if it is 3.11 or newer.
find_python() {
    command -v python3 >/dev/null 2>&1 || die "python3 not found: Pandora needs Python 3.11 or newer"
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null ||
        die "Pandora needs Python 3.11 or newer; python3 on PATH is older"
    python3 -c 'import sys; print(sys.executable)'
}

# Stops on a pandora or git-remote-pandora in $1 that isn't a link into $2.
check_ours() {
    for name in pandora git-remote-pandora; do
        file="$1/$name"
        [ -e "$file" ] || [ -L "$file" ] || continue
        case "$(readlink "$file" || true)" in
            "$2"/*) ;;
            *) die "$file was not installed by this script: remove it and run again" ;;
        esac
    done
}

# Prints "<sha256> <wheel name>" from a SHA256SUMS file.
find_wheel() {
    # Names may carry a directory or sha256sum's binary-mode `*`: compare the base name.
    awk '{ n = $2; sub(/^\*/, "", n); sub(/^.*\//, "", n) }
        n ~ /^pandora_agentbox-.*-py3-none-any\.whl$/ { print $1, n; exit }' "$1"
}

# Unpacks wheel $2 into $3 with python $1, keeping exec bits (as pip does; zipfile -e drops them).
unpack() {
    "$1" - "$2" "$3" <<'EOF'
import os, sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as zf:
    for info in zf.infolist():
        path = zf.extract(info, sys.argv[2])
        if info.external_attr >> 16 & 0o111:
            os.chmod(path, 0o755)
EOF
}

# Writes the wrapper $1 that runs python module $2 from lib dir $3 with interpreter $4.
write_wrapper() {
    cat >"$1" <<EOF
#!/bin/sh
export PYTHONPATH=$(quote "$3")\${PYTHONPATH:+:\$PYTHONPATH}
exec $(quote "$4") -m $2 "\$@"
EOF
    chmod 755 "$1"
}

main() {
    version=""
    while [ $# -gt 0 ]; do
        case "$1" in
            --version) [ $# -ge 2 ] || die "--version needs a value"; version="${2#v}"; shift ;;
            --version=*) version="${1#--version=}"; version="${version#v}" ;;
            -h | --help) usage; return 0 ;;
            *) usage >&2; die "unknown argument: $1" ;;
        esac
        shift
    done

    need curl
    need sha256sum
    python="$(find_python)"
    base="${PANDORA_DOWNLOAD_URL:-https://github.com/andypondering/pandora/releases}"
    data="${XDG_DATA_HOME:-$HOME/.local/share}/pandora"
    bin="${XDG_BIN_HOME:-$HOME/.local/bin}"
    check_ours "$bin" "$data"

    mkdir -p "$data"
    tmp="$(mktemp -d "$data/.install.XXXXXX")" # in $data: the final mv is a rename
    trap 'rm -rf "$tmp"' EXIT

    if [ -n "$version" ]; then
        sums_url="$base/download/v$version/SHA256SUMS"
    else
        sums_url="$base/latest/download/SHA256SUMS"
    fi
    curl -fsSL "$sums_url" -o "$tmp/SHA256SUMS" ||
        die "no release ${version:-latest} found: $sums_url"
    set -- $(find_wheel "$tmp/SHA256SUMS")
    [ $# -eq 2 ] || die "no Pandora wheel listed in $sums_url"
    sum="$1" wheel="$2"
    version="${wheel#pandora_agentbox-}"
    version="${version%%-*}"

    curl -fsSL "$base/download/v$version/$wheel" -o "$tmp/$wheel" ||
        die "download failed: $base/download/v$version/$wheel"
    [ "$(sha256sum "$tmp/$wheel" | cut -d' ' -f1)" = "$sum" ] ||
        die "checksum mismatch for $wheel: nothing installed"

    target="$data/$version"
    unpack "$python" "$tmp/$wheel" "$tmp/v/lib"
    mkdir -p "$tmp/v/bin"
    write_wrapper "$tmp/v/bin/pandora" pandora "$target/lib" "$python"
    write_wrapper "$tmp/v/bin/git-remote-pandora" pandora.remote "$target/lib" "$python"
    rm -rf "$target"
    mv "$tmp/v" "$target"

    mkdir -p "$bin"
    ln -sfn "$target/bin/pandora" "$bin/pandora"
    ln -sfn "$target/bin/git-remote-pandora" "$bin/git-remote-pandora"
    for dir in "$data"/*; do
        [ "$dir" = "$target" ] || rm -rf "$dir"
    done

    echo "Installed Pandora $version: $bin/pandora"
    case ":$PATH:" in
        *":$bin:"*) ;;
        *) printf '%s is not on your PATH; add this line to your shell profile:\n  export PATH="%s:$PATH"\n' "$bin" "$bin" ;;
    esac
}

main "$@"
