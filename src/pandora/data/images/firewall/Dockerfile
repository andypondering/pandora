# Pandora's firewall image `pandora-fw:1`: owns the agent's network namespace and its rules.
# Nothing here comes from a project. Pandora copies the ruleset in before the first start;
# the entrypoint loads it at every start, runs dnsmasq (the agent's resolver), HAProxy (the
# hostname relay) and the blocked-packet log reader.
# Built with this dir as context.
# debian:13-slim, as pandora:1: Docker stores the shared base layer once, and nft (whose
# `-j` output firewall.py checks) stays at one version for the Debian release.
FROM debian:13-slim
RUN apt-get update && apt-get install -y --no-install-recommends nftables tcpdump dnsmasq-base haproxy \
  && rm -rf /var/lib/apt/lists/* && mkdir -p /etc/pandora /var/log/pandora
COPY --chmod=755 pandora-firewall /usr/local/bin/
ENTRYPOINT ["pandora-firewall"]
