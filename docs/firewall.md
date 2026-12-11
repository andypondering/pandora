# The firewall

The agent container has no network of its own. It joins the network namespace of a
separate firewall container. Its dnsmasq is the agent's resolver and answers allowlisted
domains only; its nftables rules allow loopback and the addresses dnsmasq answered (plus
allowlisted IP addresses and ranges), and reject the rest.

## Quick ref: Common tasks

**Allow a domain.** Add it to the team's `.pandora/config.toml` (shared) or your
`.pandora/config.local.toml` / machine config (yours only), then run `pandora up`. Pandora
shows the change and asks to recreate the firewall and agent:

```toml
firewall.allowlist = ["github.com", "api.github.com", "registry.npmjs.org"]
```

**Take out a domain someone else allowed** (a team entry, an agent's own). Add it to your
`.pandora/config.local.toml` or machine config, then run `pandora up`:

```toml
firewall.denylist = ["registry.npmjs.org"]
```

**Allow a model server on your host or LAN.** List its address and port. Your
Docker host is the default bridge's gateway, `172.17.0.1` unless your Docker config changes
it (`docker network inspect bridge`). The server must listen on that address, not only on
`127.0.0.1` (Ollama: `OLLAMA_HOST=0.0.0.0`):

```toml
firewall.allowlist = ["172.17.0.1:11434", "192.168.1.50:8000"]
```

**See what was blocked.**

```sh
pandora blocked          # the whole log
pandora blocked -n 20    # its last 20 lines
pandora blocked -f       # follow it
```

Each line is a rejected packet's destination address and port. Map an address back to a
domain with `dig -x` or your tools' error output, then allowlist the domain. A domain that
isn't allowlisted fails earlier, at its lookup: the agent's tools report that the name
couldn't be resolved, and nothing reaches the log.

**Check the effective allowlist.** `pandora config` lists it: base, agents', and your
config's entries, less the denylist, which it lists too.

## Why a separate firewall container

An egress firewall the agent can change protects nothing. If the rules live in the agent's
container, that container needs `NET_ADMIN` to load them, and any path to root (a `sudo`-able
script, a setuid binary, a script reading input from the workspace) lets the agent rewrite
them. Root with `NET_RAW` can also bypass netfilter with raw packets.

## Pandora's design

### Two containers, one network namespace

```
firewall container  pandora-<key>-fw   NET_ADMIN only; owns the netns and its rules
agent container     pandora-<key>      --network container:<firewall>, --cap-drop ALL
```

- The firewall runs on Docker's default bridge, from Pandora's own image (`pandora-fw:1`,
  Debian with `nftables`, `tcpdump` and `dnsmasq`), with `NET_ADMIN` and `NET_BIND_SERVICE`
  (dnsmasq listens on port 53). Nothing in it comes from your project.
- The agent container joins with `--network container:<firewall>`, `--cap-drop ALL` and
  `--security-opt no-new-privileges`. With no `NET_ADMIN` it cannot change a rule; with no
  `NET_RAW` it cannot send raw packets; with `no-new-privileges` and no `sudo` in the base
  images, nothing in it can raise privileges.

### The ruleset

Pandora builds one `table inet pandora` (IPv4 and IPv6 together):

- **output**, policy drop:
  - accept loopback and replies (`established,related`);
  - accept DNS (port 53, UDP and TCP) to the upstream nameservers only, and only from root
    (uid 0): that is dnsmasq; the agent never runs as root, so it can only ask dnsmasq;
  - reject the denylist's addresses and ranges (the `denied_v4` and `denied_v6` sets). It
    comes before the allowlist, so a denied address stays rejected even inside an allowed
    range or in an allowed domain's DNS answer;
  - accept the allowed addresses (the `allowed_v4` and `allowed_v6` sets: the allowlist's
    addresses and dnsmasq's answers) and ranges (`allowed_nets_v4`, `allowed_nets_v6`), on
    any port;
  - accept TCP and UDP to the allowlist's entries with a port, on that port only
    (`allowed_ports_v4`, `allowed_ports_v6`: address or range, then port);
  - log, then reject everything else (`admin-prohibited`, so the agent's tools fail fast
    instead of timing out).
- **input**, policy drop: loopback and replies only.
- **forward**, policy drop, no rules: nothing in the namespace routes.

### The allowlist

The firewall's allowlist is the union of:

1. Pandora's base allowlist: empty;
2. each installed agent's own domains (claude: `api.anthropic.com`; agy:
   `cloudcode-pa.googleapis.com`, `oauth2.googleapis.com`, `www.googleapis.com`);
3. your config files' `firewall.allowlist` entries (machine, team, local: see
   [config.md](config.md)),

less every `firewall.denylist` entry from any of the config files. A denied entry wins
over every allowlist, whatever the file; nothing allows it again.

Entries are domain names, IP addresses or ranges (`203.0.113.0/24`, `2001:db8::/32`). An
allowed address or range may name a port, TCP and UDP: `192.168.1.50:11434`,
`[fd00::1]:443`, `10.0.0.0/8:22`; without one, every port is open.
Addresses and ranges go into the ruleset as is, private and local ones too: what you list
is reachable, whatever its range, and `0.0.0.0/0` includes your host and LAN. Nothing
unlisted is: your host, LAN and other containers stay out of reach until you allowlist
them, or a domain you allowlist answers with their addresses.

A domain **covers its subdomains**, in both lists: `github.com` allowed also allows
`api.github.com` and `gist.github.com`; `github.com` denied takes all of them out. A denied
subdomain of an allowed domain gets no answer from the resolver: with `github.com` allowed
and `gist.github.com` denied, `github.com` and `www.github.com` still resolve. A denied
range covers the addresses and ranges inside it, and a denied address or range is rejected
whatever allows it: with `203.0.113.0/24` allowed and `203.0.113.5` denied, the rest of the
range stays reachable.

### Domains: the firewall is the resolver

Pandora never resolves the allowlist on the host. dnsmasq, in the firewall, is the agent's
only resolver (the agent's container reads the firewall's `/etc/resolv.conf`, which names
`127.0.0.1`):

- a name under an allowlisted domain goes to the upstream nameservers (the ones Docker gave
  the firewall); dnsmasq adds each address in the answer to the allowed sets, then answers.
  Whatever address a CDN hands out is the one allowed, so rotation breaks nothing;
- any other name has no upstream nameserver in dnsmasq's config: dnsmasq answers REFUSED,
  and no DNS query leaves with it.

Added addresses stay for the firewall's lifetime. This is how Cilium's DNS-based policies,
OpenWrt's dnsmasq `nftset` allowlists and Docker Sandboxes' resolver work.

### Loading and checking

1. Pandora writes the ruleset (`firewall.nft`) and dnsmasq's config (`dnsmasq.conf`) to its
   state dir, creates the firewall container, and copies them in.
2. At **every** start, the firewall's entrypoint refuses a namespace that already has
   rules. It saves the nameservers Docker wrote to `/etc/resolv.conf` (the upstream, in
   `/etc/pandora/upstream.conf`), points `/etc/resolv.conf` at dnsmasq, and gives dnsmasq
   one upstream entry per allowlisted domain. It starts dnsmasq, then loads the ruleset with
   the upstream nameservers in one atomic `nft -f`. A stopped container's namespace loses
   its rules, so a plain `docker start` reloads them too.
3. Pandora waits for the table, then checks the loaded ruleset: only Pandora's table, each
   chain hooked and dropping by default, DNS sets equal to the upstream nameservers, and
   `resolv.conf` naming only dnsmasq. Any mismatch stops the firewall, and no agent starts.

Rules added later in other tables can only restrict traffic (a drop is final across base
chains). Only the firewall holds `NET_ADMIN`.

### Failing closed

The firewall runs dnsmasq and the blocked-packet log reader. If either dies, the container
stops, and the agent's namespace keeps only loopback: no network, rather than an unfiltered
one. A restarted firewall doesn't reconnect a running agent: `pandora start`, `up` or the
agent command restart the agent too.

## Limits

- **IP filtering**: a domain on a shared CDN opens every other site on the same addresses,
  once the agent has looked the domain up.
- **All ports for domains**: an allowed domain's addresses are open on every port. An address
  or range is too, unless its entry names a port.
- **DNS carries data out to allowlisted domains**: queries for names under an allowlisted
  domain reach its nameservers (`<data>.example.com`). Other names never leave.
- **Upstream nameservers change only at a start**: if the host's DNS changes (a VPN, another
  network), run `pandora restart`.
- **Allowed domains accept anything** the agent sends them: see
  [security.md](security.md#what-pandora-does-not-protect-against).
- **Allowed domains choose their addresses**: an allowlisted domain whose DNS answers with a
  private address (your LAN, your host) opens that address. Allowlist only domains whose DNS
  you trust: not names anyone can point anywhere (`nip.io`-style, dynamic DNS).
- **Build steps** in `.pandora/Dockerfile` run with the build's network, not the firewall.
- **The denylist removes entries, not addresses**: a denied domain stays reachable through
  any address it shares with an allowed domain (a shared CDN), such as a denied subdomain
  served from its allowed parent's addresses. A denied address or range, by contrast, is
  rejected whatever resolves to it.

## Alternatives' solutions

Full comparison of the projects surveyed: [alternatives.md](alternatives.md).

- **Claude Code's reference devcontainer** loads iptables and ipset rules at container
  start with `init-firewall.sh`, run through `sudo` by the agent's user. The container holds
  `NET_ADMIN` and `NET_RAW`. It resolves the allowed domains once (rotated addresses are
  blocked until a restart), fetches GitHub's ranges from `api.github.com/meta`, keeps
  Docker's DNS rules and flushes the rest. Its safety rests
  on the script taking no input the agent controls, and on no other route to root.
- **Docker Sandboxes (`sbx`)** run the agent in a microVM behind an egress proxy that filters
  by hostname and can inject API credentials, so the agent never holds the real key.
- **Anthropic `sandbox-runtime`** routes traffic through a proxy with a domain allowlist and
  confines the process with the OS sandbox (bubblewrap on Linux, Seatbelt on macOS).

- **Cilium** (`toFQDNs` policies) and **OpenWrt** (dnsmasq `nftset`) allow the addresses
  their resolver answered for a domain, as Pandora does.

A hostname-filtering proxy also avoids the shared-CDN limit, by matching each connection's
TLS server name or HTTP host; Pandora filters by IP address, filled from its resolver.
