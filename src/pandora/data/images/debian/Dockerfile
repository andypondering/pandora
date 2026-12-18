# ghcr.io/andypondering/pandora:<version>-debian, also bare (the default): the Debian base image.
# Built with the package's data/ dir as context (data/.dockerignore picks what goes in).
# Stays USER root: project Dockerfiles install as root; containers run `-u agent`.
# NOTE: keep in step with ../*/Dockerfile.
FROM debian:13-slim

# slim images drop man pages; keep them for man-db
RUN sed -i '\#/usr/share/man#d' /etc/dpkg/dpkg.cfg.d/docker

# poppler-utils: lets agents read and work with PDFs. tzdata: a TZ set in the environment works.
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash \
    ca-certificates \
    curl \
    dnsutils \
    git \
    gnupg \
    iproute2 \
    jq \
    less \
    man-db \
    nano \
    openssh-client \
    poppler-utils \
    procps \
    socat \
    tzdata \
    unzip \
    vim \
  && rm -rf /var/lib/apt/lists/*

# /var/lib/pandora/outbox: the outboxes of the agent's pushes to origin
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

# pandora-origin: the agent's way to origin; pandora-install: runs a shipped agent's or
# extension's install.sh from /opt/pandora
COPY --chmod=755 bin/pandora-install bin/pandora-origin /usr/local/bin/
COPY agents/ /opt/pandora/agents/
COPY extensions/ /opt/pandora/extensions/
