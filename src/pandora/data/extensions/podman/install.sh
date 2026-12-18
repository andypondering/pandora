#!/bin/bash
# Installs rootless Podman for nested_containers, with a `docker` command (podman-docker) and
# Compose; run as root at image build: install.sh (no version: the distro's packages).
# WARN: as in the base images, no program keeps a setuid or setgid bit
# (docs/explanation/security.md): newuidmap/newgidmap get file caps instead.
set -euo pipefail
die() {
  echo "podman: $*" >&2
  exit 1
}
[ -z "${1:-}" ] || die "takes no version: it installs the distro's packages"

# nftables: netavark's firewall driver, for Compose networks; its rules go in the netns
# Podman makes, never the firewall's. Arch has no partial upgrades (pacman -Sy <pkg>): -Syu
if command -v apt-get >/dev/null; then
  apt-get update -qq
  apt-get install -y -qq --no-install-recommends podman podman-docker passt netavark \
    aardvark-dns nftables uidmap libcap2-bin docker-compose >/dev/null
  rm -rf /var/lib/apt/lists/*
elif command -v pacman >/dev/null; then
  pacman -Syu --noconfirm --needed podman podman-docker passt netavark aardvark-dns \
    nftables docker-compose >/dev/null
  pacman -Scc --noconfirm >/dev/null
else
  die "no apt-get or pacman"
fi

find / -xdev -type f -perm /6000 -exec chmod ug-s {} +
setcap cap_setuid=ep /usr/bin/newuidmap  # images.ID_MAPPERS: the only paths up accepts
setcap cap_setgid=ep /usr/bin/newgidmap

# the -uid image keeps the name agent, so the ranges hold after its UID change
for f in /etc/subuid /etc/subgid; do
  grep -q '^agent:' "$f" 2>/dev/null || echo "agent:100000:65536" >>"$f"
done

# keyring off: keyctl stays blocked by the seccomp profile. Kernel overlay: no fuse in the
# container.
install -d /etc/containers/containers.conf.d
printf '[containers]\nkeyring = false\n' >/etc/containers/containers.conf.d/pandora.conf
printf '[storage]\ndriver = "overlay"\n' >/etc/containers/storage.conf
touch /etc/containers/nodocker # podman-docker's `docker` stops announcing itself

# Podman's storage: Pandora mounts a volume here, which takes this dir's owner when new
install -d -o agent -g agent /home/agent/.local /home/agent/.local/share \
  /home/agent/.local/share/containers
