# ghcr.io/andypondering/pandora:<version>-arch, the Arch base image: as ../debian/Dockerfile, on Arch Linux.
# Arch is rolling: each build gets the packages current at the time.
# NOTE: keep in step with ../debian/Dockerfile.
FROM archlinux:base

# archlinux:base's pacman.conf skips man pages (NoExtract); keep them for man-db.
# Parallel downloads stall in Docker (pacman: "Operation too slow"): 3, not 5.
RUN sed -i -e '/^NoExtract.*usr\/share\/man/d' \
    -e 's/^ParallelDownloads.*/ParallelDownloads = 3/' /etc/pacman.conf

# Debian's packages by their Arch names (dnsutils: bind; openssh-client: openssh;
# poppler-utils: poppler). tzdata: a TZ set in the environment works.
RUN pacman -Syu --noconfirm --needed \
    bash \
    bind \
    ca-certificates \
    curl \
    git \
    gnupg \
    iproute2 \
    jq \
    less \
    man-db \
    nano \
    openssh \
    poppler \
    procps-ng \
    socat \
    tzdata \
    unzip \
    vim \
  && pacman -Scc --noconfirm

RUN groupadd -g 1000 agent && useradd -m -u 1000 -g agent -s /bin/bash agent \
  && install -d -o agent -g agent /workspaces \
  && install -d -o agent -g agent /var/lib/pandora/outbox \
  && install -d /etc/pandora && touch /etc/pandora/agents /etc/pandora/extensions

# No setuid or setgid programs: nested_containers runs the agent without no-new-privileges
# (docs/explanation/security.md); the podman extension keeps it so.
RUN find / -xdev -type f -perm /6000 -exec chmod ug-s {} +

ENV SHELL=/bin/bash EDITOR=vim VISUAL=vim

# what Pandora needs from this image; images.CONTRACT_LABEL says when to bump it
LABEL io.github.andypondering.pandora.base-contract=1

COPY --chmod=755 bin/pandora-install bin/pandora-origin /usr/local/bin/
COPY agents/ /opt/pandora/agents/
COPY extensions/ /opt/pandora/extensions/
