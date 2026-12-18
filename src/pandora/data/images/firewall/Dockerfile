# Pandora's firewall image `ghcr.io/andypondering/pandora-fw:<version>`: owns the agent's
# network namespace and its rules; its entrypoint, pandora-firewall, runs them.
# Nothing here comes from a project. Built with this dir as context.
# debian:13-slim, not Alpine: Docker stores the base layer it shares with the Debian base
# image once, and nft (whose `-j` output firewall.py checks) stays at one version for the
# Debian release.
# Runs without NET_RAW, verified unneeded (firewall.py sets the caps).
# No probe tools: the docker tests probe from their own image.
# socat: `ports` forwarding, run by `docker exec` per connection.
FROM debian:13-slim
RUN apt-get update && apt-get install -y --no-install-recommends nftables tcpdump dnsmasq-base haproxy socat \
  && rm -rf /var/lib/apt/lists/* && mkdir -p /etc/pandora
COPY --chmod=755 pandora-firewall /usr/local/bin/
ENTRYPOINT ["pandora-firewall"]
