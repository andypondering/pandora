# The firewall

The agent container has no network of its own. It joins the network namespace of a
separate firewall container, whose nftables rules allow loopback, DNS to the resolver and
the allowlisted addresses, and reject the rest.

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

**See what was blocked.**

```sh
pandora blocked          # the whole log
pandora blocked -n 20    # its last 20 lines
pandora blocked -f       # follow it
```

Each line is a rejected packet's destination address and port. Map an address back to a
domain with `dig -x` or your tools' error output, then allowlist the domain.

**A domain stopped working.** CDNs rotate addresses; the firewall keeps the ones resolved
when it was created. `pandora restart` and `pandora start` keep them. Recreate to resolve
again:

```sh
pandora up --recreate
```

This recreates the agent container too (the clone and the agents' sign-ins stay, in their
volumes).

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
  Debian with `nftables` and `tcpdump`). Nothing in it comes from your project.
- The agent container joins with `--network container:<firewall>`, `--cap-drop ALL` and
  `--security-opt no-new-privileges`. With no `NET_ADMIN` it cannot change a rule; with no
  `NET_RAW` it cannot send raw packets; with `no-new-privileges` and no `sudo` in the base
  images, nothing in it can raise privileges.

### The ruleset

Pandora builds one `table inet pandora` (IPv4 and IPv6 together):

- **output**, policy drop:
  - accept loopback and replies (`established,related`);
  - accept DNS (port 53, UDP and TCP) to the nameservers in the firewall's
    `/etc/resolv.conf` only;
  - reject private and local ranges: `10.0.0.0/8`, `100.64.0.0/10`, `169.254.0.0/16`,
    `172.16.0.0/12`, `192.168.0.0/16`, `fc00::/7`, `fe80::/10`. This blocks your host, your
    LAN and other containers. It comes before the allowlist, so an allowlisted private
    address stays rejected;
  - accept the allowlisted addresses, on any port;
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

Entries are domain names or single IP addresses. Pandora resolves every domain **on the
host**, once, when it creates the firewall, and loads the addresses into the ruleset. A
domain that doesn't resolve stops `up`.

### Loading and checking

1. Pandora writes the ruleset to its state dir (`firewall.nft`), creates the firewall
   container, and copies the file in.
2. At **every** start, the firewall's entrypoint refuses a namespace that already has rules,
   then loads the ruleset with this start's nameservers in one atomic `nft -f`. A stopped
   container's namespace loses its rules, so a plain `docker start` reloads them too.
3. Pandora waits for the table, then checks the loaded ruleset: only Pandora's table, each
   chain hooked and dropping by default, and DNS sets equal to the nameservers in
   `resolv.conf`. Any mismatch stops the firewall, and no agent starts.

Rules added later in other tables can only restrict traffic (a drop is final across base
chains). Only the firewall holds `NET_ADMIN`.

### Failing closed

The firewall's main process is the blocked-packet log reader. If it dies, the container
stops, and the agent's namespace keeps only loopback: no network, rather than an unfiltered
one. A restarted firewall doesn't reconnect a running agent: `pandora start`, `up` or the
agent command restart the agent too, after asking if agent sessions are running.

## Limits

- **IP filtering**: a domain on a shared CDN opens every other site on the same addresses.
- **Resolved once**: addresses that rotate after the firewall's creation are blocked until
  `up --recreate`.
- **All ports**: an allowlisted address is open on every port.
- **DNS is open** to the resolver, so data can leave in DNS queries.
- **Allowed domains accept anything** the agent sends them: see
  [security.md](security.md#what-pandora-does-not-protect-against).
- **No CIDR ranges** in the allowlist, and no way to allow a private address (a LAN host, a
  local model server).
- **Build steps** in `.pandora/Dockerfile` run with the build's network, not the firewall.
- **The denylist removes entries, not addresses**: a denied domain stays reachable through
  any address it shares with an allowed domain (a shared CDN). It matches exact entries:
  denying `example.com` leaves `api.example.com`.

## Alternatives' solutions

Full comparison of the projects surveyed: [alternatives.md](alternatives.md).

- **Claude Code's reference devcontainer** loads iptables and ipset rules at container
  start with `init-firewall.sh`, run through `sudo` by the agent's user. The container holds
  `NET_ADMIN` and `NET_RAW`. It resolves the allowed domains once, fetches GitHub's ranges
  from `api.github.com/meta`, keeps Docker's DNS rules and flushes the rest. Its safety rests
  on the script taking no input the agent controls, and on no other route to root.
- **Docker Sandboxes (`sbx`)** run the agent in a microVM behind an egress proxy that filters
  by hostname and can inject API credentials, so the agent never holds the real key.
- **Anthropic `sandbox-runtime`** routes traffic through a proxy with a domain allowlist and
  confines the process with the OS sandbox (bubblewrap on Linux, Seatbelt on macOS).

A hostname-filtering proxy avoids two limits of IP filtering (shared CDN addresses,
addresses that rotate); Pandora filters by IP address, as the reference devcontainer does.
