# pandora's firewall image `pandora-fw:1`: owns the agent's network namespace and its rules.
# pandora loads the ruleset from the host (`docker exec nft -f -`); nothing here comes from a
# project. The main process logs the ruleset's rejected packets (nflog group 1, firewall.py's
# LOG_GROUP): if it dies, the container stops and the agent loses its network (fails closed).
# No build context (Dockerfile on stdin).
# debian:13-slim, as pandora:1: Docker stores the shared base layer once, and nft (whose
# `-j` output firewall.py checks) stays at one version for the Debian release.
FROM debian:13-slim
RUN apt-get update && apt-get install -y --no-install-recommends nftables tcpdump \
  && rm -rf /var/lib/apt/lists/* && mkdir -p /var/log/pandora
# -Z root: Debian's tcpdump drops to its own user by default, which needs SETUID/SETGID (dropped)
CMD ["sh", "-c", "exec tcpdump -Z root -i nflog:1 -n -l -tttt > /var/log/pandora/blocked.log"]
