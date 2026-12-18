# The firewall

The firewall is the agent's network-side way out
([security.md](security.md#the-agents-environment-and-its-ways-out)). The agent container
has no network of its own: it shares the network namespace of a separate firewall
container. The firewall runs a resolver that answers allowlisted domains only, packet
rules that allow loopback and resolved or allowlisted addresses and reject the rest, and a
hostname relay on ports 80 and 443 so a CDN address shared with other sites opens only the
allowlisted domains.

Allowing a domain, reading the log and reaching your host: [how-to/firewall.md](../how-to/firewall.md).

## Why a separate firewall container

An egress firewall the agent can change protects nothing. If the rules live in the agent's
container, that container needs `NET_ADMIN` to load them, and any path to root (a `sudo`-able
script, a setuid binary, a script reading input from the workspace) lets the agent rewrite
them. Root with `NET_RAW` can also bypass packet filtering with raw packets.

## Pandora's design

### Two containers, one network namespace

- Each project has its own firewall container, running on Docker's default bridge from
  Pandora's firewall image with `NET_ADMIN` and `NET_BIND_SERVICE`. Nothing in it comes
  from your project.
- The agent container joins that network namespace with all capabilities dropped
  (`--cap-drop ALL`) and `--security-opt no-new-privileges`. With no `NET_ADMIN` it cannot
  change a rule; with no `NET_RAW` it cannot send raw packets; with `no-new-privileges` and
  no `sudo` in the base images, nothing in it can raise privileges. With
  `nested_containers`, it gets `SETUID` and `SETGID` instead of `no-new-privileges`, and
  user namespaces: capabilities in a namespace it makes apply to that namespace's own
  network, never to the firewall's ([docker-in-docker.md](docker-in-docker.md)).

### The ruleset

The firewall drops all outbound, inbound and forwarded traffic by default:

- **Loopback and established connections** are accepted, including forwarded dev-server
  traffic arriving on loopback ([dev-server.md](dev-server.md#how-forwarding-works)).
- **DNS (port 53)** is accepted only from the firewall's own resolver to the upstream
  nameservers. Because the agent never runs as root, it can only query the firewall's
  resolver.
- **Denylist entries** are logged (`packet: denied`) and rejected before any allowlist rule,
  so a denied address stays rejected even inside an allowed range or in an allowed domain's
  DNS answer.
- **Allowlist addresses, ranges and `host-gateway`** are accepted on every port, or on the
  listed ports only, with new connections logged (`packet: allowed`).
- **Resolved addresses** from the firewall's resolver are accepted. With the hostname check
  enabled (the default), TCP on ports 80 and 443 to resolved addresses goes through the
  hostname relay (which logs `relay: allowed` and `relay: blocked`), and UDP port 443
  (QUIC) to resolved addresses is rejected so clients fall back to TCP.
- **Everything else** is logged (`packet: blocked`) and rejected immediately
  (`admin-prohibited`), so tools fail fast instead of timing out.

### The allowlist

The firewall's allowlist is the union of:

1. Pandora's base allowlist: empty;
2. each installed agent's own domains (its page under
   [reference/agents/](../reference/agents/));
3. your config files' `firewall.allowlist` entries (`system`, `user`, `project`, `local`: see
   [config.md](../reference/config.md)), and each installed agent's `firewall.allowlist` in its table
   (`[opencode]`: [config.md](../reference/config.md#agent-settings)),

less every `firewall.denylist` entry from any of the config files. A denied entry wins
over every allowlist, whatever the file; nothing allows it again.

Entries are domain names, IP addresses or ranges (`203.0.113.0/24`, `2001:db8::/32`), or
`host-gateway`, your Docker host. An allowed address, range or `host-gateway` may name a
port, TCP and UDP: `192.168.1.50:11434`, `[fd00::1]:443`, `10.0.0.0/8:22`,
`host-gateway:11434`; without one, every port is open.
Addresses and ranges go into the ruleset as is, private and local ones too: what you list
is reachable, whatever its range, and `0.0.0.0/0` includes your host and LAN. Nothing
unlisted is: your host, LAN and other containers stay out of reach until you allowlist
them. A domain's DNS answer with such an address is dropped, unless you list the domain in
[`firewall.private_dns`](../reference/config.md#firewallprivate_dns).

A domain **covers its subdomains**, in both lists: `github.com` allowed also allows
`api.github.com` and `gist.github.com`; `github.com` denied takes all of them out. A denied
subdomain of an allowed domain gets no answer from the resolver: with `github.com` allowed
and `gist.github.com` denied, `github.com` and `www.github.com` still resolve. A denied
range covers the addresses and ranges inside it, and a denied address or range is rejected
whatever allows it: with `203.0.113.0/24` allowed and `203.0.113.5` denied, the rest of the
range stays reachable.

### The host: `host-gateway`

Docker writes your host's address for `host.docker.internal` (`host-gateway`) to the
firewall's `/etc/hosts`, which the agent's container shares. Docker picks the address: the
default bridge's (`172.17.0.1`), or your daemon's `host-gateway-ips` setting (Podman:
`host_containers_internal_ip`). At every start the firewall adds that address to the host
rules when `host-gateway` is allowlisted, and refuses to start if `host-gateway` is
allowlisted without a `host.docker.internal` entry.

Both words are Docker's: `host-gateway` stands for the host's address, and
`host.docker.internal` is the name Docker documents for it (Docker Desktop and Podman
answer it too). `localhost` is the agent's own container. A denied `host-gateway` takes
out every `host-gateway` entry.

### Domains: the firewall is the resolver

Pandora never resolves the allowlist on the host. The firewall's resolver is the agent's
only nameserver:

- a name under an allowlisted domain goes to the upstream nameservers Docker gave the
  firewall; the resolver adds each answered address to the allowed set before answering and
  logs a `dns: allowed` line. Whatever address a CDN hands out is the one allowed, so
  rotation breaks nothing;
- an answer holding a private, loopback, link-local or CG-NAT address is dropped whole: the
  agent gets no address, none is allowed, and the log records a DNS-rebind warning
  (`dns: warn`). Domains in [`firewall.private_dns`](../reference/config.md#firewallprivate_dns)
  are exempt: their DNS opens any private address it answers with;
- any other name gets NXDOMAIN locally, the log records a `dns: blocked` line, and no DNS
  query leaves the firewall.

Added addresses stay for the firewall's lifetime.

### Hostnames: the relay

An address the resolver answered may serve many sites, such as a CDN or GitHub Pages. With
`firewall.check_hostnames` on (the default), the agent's TCP connections to a resolved
address on port 80 or 443 go through a hostname relay in the firewall:

- on 443 it reads the TLS server name (SNI) from the client's first message, on 80 the
  HTTP `Host` header. TLS passes through undecrypted, so there is no certificate authority
  for the agent to trust;
- the name must be an allowlisted domain or a subdomain of one. Any other name, or none, is
  refused (TLS connections reset; HTTP requests get 403);
- the relay resolves the name through the firewall's resolver and connects to that address,
  never to the address the agent chose. A denied subdomain gets no answer from the
  resolver, so the relay refuses it too.

The resolver drops HTTPS and SVCB records from every answer because they carry keys for
Encrypted Client Hello, which hides the server name; without them, clients send the server
name in clear.

The check covers ports 80 and 443 to resolved addresses. Other ports, and the addresses and
ranges you list, stay filtered by address. Turning `firewall.check_hostnames` off filters
all ports by resolved IP address instead.

For the general problem and why a resolver and relay are used over explicit or
TLS-terminating proxies, see [hostname-filtering.md](hostname-filtering.md).

### Loading and checking

1. At **every** start, the firewall refuses a network namespace that already has rules
   loaded, saves the upstream nameservers Docker provided, points DNS at its own resolver,
   starts the resolver and relay, and loads the ruleset atomically. A stopped container's
   namespace loses its rules, so a plain `docker start` reloads them too.
2. Pandora then verifies the loaded ruleset (only Pandora's rules, default-drop chains,
   upstream DNS sets, and the hostname-check redirect when configured). Any mismatch stops
   the firewall, and no agent starts.

Pandora checks the ruleset when the firewall starts. Only the firewall holds `NET_ADMIN`,
so only the firewall or a root shell from `pandora exec --privileged`
([dev-env.md](../how-to/dev-env.md#one-off-a-privileged-root-shell)) can change rules after
startup.

### Reloading

`pandora fw reload` applies a changed allowlist, denylist, `firewall.check_hostnames` or
`firewall.private_dns` without recreating the containers, so the agent keeps its running
sessions:

1. The firewall validates the new ruleset, resolver config and relay config before changing
   anything; a failure leaves the running firewall unchanged and reports the error.
2. It restarts the resolver, replaces the ruleset atomically (the resolved sets start empty),
   and hands over relay ports cleanly to a reloaded relay. Lookups fail briefly during the
   swap.

**Open connections stay open**: established connections remain accepted and the relay
finishes active connections (closing idle ones after an hour). Removing an entry stops new
connections to it; open ones continue until they close. To cut every connection, recreate
the firewall with `pandora up --recreate` (which recreates the agent container too).

An agent process that cached an address from before the reload may be refused until it
looks the name up again, because the resolved sets start empty.

### The firewall's log

The firewall records UTC-timestamped lines for allowed and blocked DNS lookups (`dns:`),
allowed and refused relay connections (`relay:`), allowed new non-relayed connections plus
denied and blocked packets (`packet:`), and each start and reload (`firewall:`). Repeated
DNS lookups with the same verdict and name within 2 seconds are collapsed into one line (a
single lookup asks for several record types in a row). The log rotates according to
`log.max_size` and `log.max_file`
([config.md](../reference/config.md#logdir-logmax_size-logmax_file)). Before Pandora
removes the firewall (`pandora down` or `pandora up --recreate`), it saves the container's
log to `firewall.log` beside the activity log so `pandora logs firewall` still shows it
afterward. Removing the firewall directly with `docker rm` loses unsaved entries. Reading
the log: [how-to/firewall.md](../how-to/firewall.md#see-what-the-firewall-blocked).

### Failing closed

If the resolver, relay or packet log reader exits, or a reload fails after
validation, the firewall container stops and the agent's network namespace keeps only
loopback: no network, rather than an unfiltered one. A restarted firewall does not
reconnect a running agent; `pandora start`, `pandora up` or running an agent restarts the
agent container too.

## Limits of the firewall

These are the firewall's own; the security limits (exfiltration and DNS tunnelling to
allowed domains, shared content, domain fronting, build steps without the firewall) are in
[security.md](security.md#what-pandora-does-not-protect-against).

- **What the hostname check breaks**: TLS without a server name, traffic other than HTTP
  and TLS on ports 80 and 443, and QUIC-only clients to allowlisted domains. Turning the
  check off lets them through
  ([how-to/firewall.md](../how-to/firewall.md#turn-the-hostname-check-off)).
- **Other ports go by address**: an allowed domain's addresses are open on every port, and
  only 80 and 443 are checked by name: on any other port, a domain on a shared address opens
  the other sites there, as on every port with the hostname check off. An address or range
  you list is open on every port too, unless its entry names a port.
- **Resolved addresses stay open**: an address an allowed domain resolved to stays open
  until the firewall reloads or restarts, even after the domain moves to another address.
  On shared hosting, a new tenant of that address is then reachable on the same terms as
  the domain.
- **The denylist removes entries, not addresses**: on ports other than 80 and 443, or with
  the hostname check off, a denied domain stays reachable through any address it shares
  with an allowed domain (a shared CDN), such as a denied subdomain served from its allowed
  parent's addresses. A denied address or range, by contrast, is rejected whatever resolves
  to it.
- **Upstream nameservers change only at a start**: if the host's DNS changes (a VPN, another
  network), run `pandora restart`.
