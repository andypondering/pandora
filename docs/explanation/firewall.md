# The firewall

The agent container has no network of its own. It joins the network namespace of a
separate firewall container. Its dnsmasq is the agent's resolver and answers allowlisted
domains only; its nftables rules allow loopback and the addresses dnsmasq answered (plus
allowlisted IP addresses and ranges), and reject the rest. On ports 80 and 443 a relay
(HAProxy) also checks the name the agent asks for: the TLS server name or HTTP Host must be
allowlisted, so an address a CDN shares with other sites opens only the allowlisted ones.

## Quick ref: Common tasks

**Allow a domain.** Add it to the project's `.pandora/config.toml` (shared) or your
`.pandora/config.local.toml` / user config (yours only), then run `pandora fw reload`:
the firewall applies it, and the agent keeps running ([Reloading](#reloading)):

```toml
firewall.allowlist = ["github.com", "api.github.com", "registry.npmjs.org"]
```

**Take out a domain someone else allowed** (a project entry, an agent's own). Add it to your
`.pandora/config.local.toml` or user config, then run `pandora fw reload`:

```toml
firewall.denylist = ["registry.npmjs.org"]
```

**Turn the hostname check off**, for a tool that sends TLS without a server name, or
traffic other than HTTP and TLS, to an allowlisted domain on port 80 or 443. Set it in any
config file, then run `pandora fw reload`:

```toml
firewall.check_hostnames = false
```

Without the check, an allowlisted domain's addresses are open to every site on them
([Limits](#limits)).

**Allow a model server on your host or LAN.** On your Docker host, list `host-gateway`
and its port; the agent reaches it as `host.docker.internal`. On your LAN, list its address
and port. A server on the host must listen on the address `host-gateway` stands for, by
default `172.17.0.1`, not on `127.0.0.1` (Ollama: `OLLAMA_HOST=172.17.0.1:11434`); one on
your LAN, on its LAN address:

```toml
firewall.allowlist = ["host-gateway:11434", "192.168.1.50:8000"]
```

The agent's settings then name `http://host.docker.internal:11434`.

**Reach another container**, such as a database from your Compose stack. The firewall sits
on Docker's default bridge, and Docker keeps other networks apart from it, so publish the
container's port on the host (`ports: ["5432:5432"]`, not bound to `127.0.0.1`) and list
`host-gateway` with that port:

```toml
firewall.allowlist = ["host-gateway:5432"]
```

The agent then connects to `host.docker.internal:5432`.

**See what was blocked.**

```sh
pandora logs firewall        # the whole log; pandora fw logs is the same
pandora logs firewall -n 20  # its last 20 lines
pandora logs firewall -f     # follow it
pandora logs -f              # follow it and Pandora's activity log, merged
```

The log is the firewall container's output (`docker logs`), kept by Docker's `local` log
driver and sized by `log.max_size`/`log.max_file` ([config.md](../reference/config.md#logdir-logmax_size-logmax_file)).
It runs across starts and reloads (each start adds a `pandora-firewall: started` line). Before
Pandora removes the firewall (`up` recreating it, `down`), it saves that output to
`firewall.log` beside the activity log, so `pandora logs firewall` still shows it with the
firewall stopped or gone. A firewall removed with `docker rm` instead loses what wasn't saved.

Each line is a rejected packet's destination address and port. Map an address back to a
domain with `dig -x` or your tools' error output, then allowlist the domain. A domain that
isn't allowlisted fails earlier, at its lookup: the agent's tools report that the name
couldn't be resolved, and the log gets a line `pandora dns: blocked example.com (A)`, the
name and the record type asked for; allowlist that domain if the agent needs it. One line
per lookup: its repeats within 2 seconds are left out. Reverse lookups (`dig -x`, tools
naming a peer) show as `blocked 4.3.2.1.in-addr.arpa (PTR)`. A line starting `pandora relay:` is a
connection the hostname relay refused (HAProxy's log line). It ends with the name the agent
asked for, in braces: allowlist that domain if the agent needs it. Empty braces or `{-}`
mean it sent none. A line `pandora-firewall: reloaded` marks a `pandora fw reload`.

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

- The firewall runs on Docker's default bridge, from Pandora's own image (`ghcr.io/andypondering/pandora-fw:0.2.0`,
  Debian with `nftables`, `tcpdump`, `dnsmasq`, `haproxy` and `socat`), with `NET_ADMIN` and
  `NET_BIND_SERVICE` (dnsmasq listens on port 53). Nothing in it comes from your project.
- The agent container joins with `--network container:<firewall>`, `--cap-drop ALL` and
  `--security-opt no-new-privileges`. With no `NET_ADMIN` it cannot change a rule; with no
  `NET_RAW` it cannot send raw packets; with `no-new-privileges` and no `sudo` in the base
  images, nothing in it can raise privileges. With `nested_containers`, it gets `SETUID` and
  `SETGID` instead of `no-new-privileges`, and user namespaces: capabilities in a namespace
  it makes apply to that namespace's own network, never to the firewall's
  ([docker-in-docker.md](docker-in-docker.md)).

### The ruleset

Pandora builds one `table inet pandora` (IPv4 and IPv6 together):

- **output**, policy drop:
  - accept loopback and replies (`established,related`), and connections redirected to the
    relay (`ct status dnat` to its loopback ports: a redirect keeps the original outgoing
    interface, so `oif "lo"` doesn't match them);
  - accept DNS (port 53, UDP and TCP) to the upstream nameservers only, and only from root
    (uid 0): that is dnsmasq; the agent never runs as root, so it can only ask dnsmasq;
  - reject the denylist's addresses and ranges (the `denied_v4` and `denied_v6` sets). It
    comes before the allowlist, so a denied address stays rejected even inside an allowed
    range or in an allowed domain's DNS answer;
  - accept the allowlist's addresses and ranges (`allowed_nets_v4`, `allowed_nets_v6`), on
    any port;
  - accept TCP and UDP to the allowlist's entries with a port, on that port only
    (`allowed_ports_v4`, `allowed_ports_v6`: address or range, then port);
  - accept the host's addresses (`host_v4`, `host_v6`) with `host-gateway`: on any port,
    or on the ports in `host_ports`;
  - with the hostname check, reject UDP port 443 (QUIC) to dnsmasq's answers: the relay
    can't read its server name, and clients fall back to TCP;
  - accept dnsmasq's answers (`resolved_v4`, `resolved_v6`), on any port;
  - log, then reject everything else (`admin-prohibited`, so the agent's tools fail fast
    instead of timing out).
- **input**, policy drop: loopback and replies only. `ports` forwarding arrives on
  loopback, through `docker exec` ([dev-server.md](dev-server.md#how-forwarding-works)).
- **forward**, policy drop, no rules: nothing in the namespace routes.
- **nat_output**, with the hostname check only: the agent's TCP to dnsmasq's answers on
  port 443 goes to the relay at `127.0.0.1:15443`, on port 80 to `127.0.0.1:15080`
  (`[::1]` for IPv6). Root's traffic (dnsmasq, the relay), denied addresses, and the
  allowlist's own addresses, ranges, ports and host return first: a listed address keeps
  its address rules.

### The allowlist

The firewall's allowlist is the union of:

1. Pandora's base allowlist: empty;
2. each installed agent's own domains (claude: `api.anthropic.com`, `platform.claude.com`;
   codex: `chatgpt.com`, `auth.openai.com`, `api.openai.com`;
   agy: `cloudcode-pa.googleapis.com`, `oauth2.googleapis.com`, `www.googleapis.com`;
   copilot: `github.com`, `api.githubcopilot.com` and its per-plan
   `api.{individual,business,enterprise}.githubcopilot.com`;
   kimi: `auth.kimi.com`, `auth.kimi.ai`, `api.kimi.com`, `api.kimi.ai`;
   opencode: `models.opencode.ai`, its model list; pi: `pi.dev`, its model list; your model
   provider's are yours to allow: [agents/opencode.md](../reference/agents/opencode.md#choosing-a-provider),
   [agents/pi.md](../reference/agents/pi.md#choosing-a-provider);
   qwen: `auth.qwen.ai`, `chat.qwen.ai`, `api.qwen.ai`);
3. your config files' `firewall.allowlist` entries (system, user, project, local: see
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

Docker's `--add-host host.docker.internal:host-gateway` on the firewall writes the host's
address to its `/etc/hosts`, which the agent's container shares. Docker picks the address:
the default bridge's (`172.17.0.1`), or your daemon's `host-gateway-ips` setting
(Podman: `host_containers_internal_ip`). At every start the entrypoint adds the addresses of
that line to the ruleset's `host_v4` and `host_v6` sets; `host-gateway` allows them, with
its ports in `host_ports`. The name is there whether or not the host is allowlisted: a
connection to it is rejected and logged, not an unknown name. The entrypoint refuses an
allowlisted `host-gateway` without the line.

Both words are Docker's: `host-gateway` stands for the host's address in `--add-host`, and
`host.docker.internal` is the name Docker documents for it (Docker Desktop and Podman
answer it too). `localhost` is the agent's own container. A denied `host-gateway` takes
out every `host-gateway` entry.

### Domains: the firewall is the resolver

Pandora never resolves the allowlist on the host. dnsmasq, in the firewall, is the agent's
only resolver (the agent's container reads the firewall's `/etc/resolv.conf`, which names
`127.0.0.1`):

- a name under an allowlisted domain goes to the upstream nameservers (the ones Docker gave
  the firewall); dnsmasq adds each address in the answer to the allowed sets, then answers.
  Whatever address a CDN hands out is the one allowed, so rotation breaks nothing;
- an answer holding a private, loopback, link-local or CG-NAT address is dropped whole
  (dnsmasq's `stop-dns-rebind`): the agent gets no address and none is allowed. Domains in
  [`firewall.private_dns`](../reference/config.md#firewallprivate_dns) are exempt;
- any other name has no upstream nameserver in dnsmasq's config: dnsmasq answers NXDOMAIN
  (`local=/#/`, as DNS blocklists do), the log gets a `pandora dns: blocked` line, and no
  DNS query leaves with it.

Added addresses stay for the firewall's lifetime. This is how Cilium's DNS-based policies,
OpenWrt's dnsmasq `nftset` allowlists and Docker Sandboxes' resolver work.

### Hostnames: the relay

An address dnsmasq answered may serve many sites: a CDN's, GitHub Pages'. With
`firewall.check_hostnames` on (the default), the agent's TCP to such an address on port 80
or 443 goes to HAProxy in the firewall instead:

- on 443 it reads the TLS server name (SNI) from the client's first message, on 80 the
  HTTP `Host` header. TLS passes through undecrypted: no certificate for the agent to trust;
- the name must be an allowlisted domain or a subdomain of one. Any other name, or none, is
  refused: TLS connections are reset, HTTP requests get a 403;
- the relay resolves the name through dnsmasq and connects to that address, never to the
  one the agent chose. A denied subdomain gets no answer from dnsmasq, so the relay refuses
  it too (HTTP: 502).

dnsmasq drops HTTPS and SVCB records from every answer: they carry the keys for Encrypted
Client Hello, which hides the server name. Without them, clients send it in clear.

The check covers ports 80 and 443 to dnsmasq's answers. Other ports, and the addresses and
ranges you list, stay filtered by address. With the check off, the ruleset leaves out the
redirects and the QUIC reject; the relay still runs, unused.

Why a resolver and a relay, and the designs they were chosen over:
[hostname-filtering.md](hostname-filtering.md).

### Loading and checking

1. Pandora writes the ruleset (`firewall.nft`), dnsmasq's config (`dnsmasq.conf`) and the
   relay's (`haproxy.cfg`) to its state dir, creates the firewall container, and copies
   them in. A label on the container, `pandora.check-hostnames`, records whether the
   ruleset has the hostname check.
2. At **every** start, the firewall's entrypoint refuses a namespace that already has
   rules. It saves the nameservers Docker wrote to `/etc/resolv.conf` (the upstream, in
   `/etc/pandora/upstream.conf`), points `/etc/resolv.conf` at dnsmasq, and gives dnsmasq
   one upstream entry per allowlisted domain. It starts dnsmasq and the relay, waits until
   both listen, then loads the ruleset with the upstream nameservers and the host's
   addresses (from `/etc/hosts`) in one atomic `nft -f`. A stopped container's namespace loses its rules, so a plain `docker start`
   reloads them too.
3. Pandora waits for the table, then checks the loaded ruleset: only Pandora's table, each
   chain hooked and dropping by default, DNS sets equal to the upstream nameservers, the
   relay's nat chain when the label says so, and `resolv.conf` naming only dnsmasq. Any
   mismatch stops the firewall, and no agent starts.

Pandora checks the ruleset only when the firewall starts. A table added later can loosen
the rules, not only tighten them: a nat chain that runs before Pandora's, for one, can
keep connections from reaching the relay, which skips the hostname check. Only the firewall holds
`NET_ADMIN`, so only the firewall, or a root shell from `pandora exec --privileged`
([dev-env.md](../how-to/dev-env.md)), can add one.

### Reloading

`pandora fw reload` applies a changed allowlist, denylist, `firewall.check_hostnames` or
`firewall.private_dns` without recreating the firewall, so the agent keeps the network namespace and its sessions:

1. Pandora writes the three files to its state dir, as at create, and copies them into the
   firewall beside the current ones (`*.new`).
2. The firewall's entrypoint checks all three first (`nft -c`, `dnsmasq --test`,
   `haproxy -c`). One that fails leaves the running config as it was, and the reload
   reports the error.
3. It stops dnsmasq, replaces Pandora's table in one transaction (the resolved sets start
   empty), starts dnsmasq again, and starts a new relay that takes over the old one's ports.
   Lookups fail for that moment. It adds a `pandora-firewall: reloaded` line to the firewall's
   log.
4. Pandora checks the loaded ruleset as at a start, then records what the firewall applied
   (`/etc/pandora/applied.json` in it). `up`, `start` and a later reload read that record:
   the container's labels still describe its create.

**Open connections stay open**: the ruleset accepts established connections, and the old
relay finishes the connections it holds (idle ones close after an hour). Taking out a
domain or address stops new connections to it; one already open runs until it closes. To
cut every connection, recreate the firewall: `pandora up --recreate` (the agent container
is recreated too).

An agent process that kept an address from before the reload may be refused until it looks
the name up again: the resolved sets start empty.

### Failing closed

The firewall runs dnsmasq, the relay and the blocked-packet log reader. If any of them
dies, or a reload fails after its checks passed, the container stops, and the agent's namespace keeps only loopback: no network,
rather than an unfiltered one. A restarted firewall doesn't reconnect a running agent:
`pandora start`, `up` or the agent command restart the agent too.

## Limits

- **Shared-content names**: the relay checks names, not content. Allowing
  `raw.githubusercontent.com`, `github.io` or a cloud storage domain opens everyone's
  content there.
- **Domain fronting**: a CDN that routes by the `Host` inside TLS lets the agent name an
  allowlisted domain in the server name and reach another site on that CDN. Large CDNs
  mostly refuse a mismatch; some don't.
- **Other ports by address**: an allowed domain's addresses are open on every port, and
  only 80 and 443 are checked by name: on any other port, a domain on a shared address opens
  the other sites there. An address or range you list is open on every port too, unless
  its entry names a port.
- **What the hostname check breaks**: TLS without a server name, traffic other than HTTP
  and TLS on ports 80 and 443, and QUIC-only clients, to allowlisted domains. Turn the check
  off for them ([Quick ref](#quick-ref-common-tasks)).
- **With the hostname check off**: a domain on a shared CDN opens every other site on the
  same addresses, once the agent has looked the domain up.
- **DNS carries data out to allowlisted domains**: queries for names under an allowlisted
  domain reach its nameservers (`<data>.example.com`). Other names never leave.
- **Upstream nameservers change only at a start**: if the host's DNS changes (a VPN, another
  network), run `pandora restart`.
- **Allowed domains accept anything** the agent sends them: see
  [security.md](security.md#what-pandora-does-not-protect-against).
- **Allowed domains choose their public addresses**: an allowlisted domain's DNS opens
  whatever public address it answers with. Answers with a private, loopback, link-local or
  CG-NAT address are dropped whole, with a `possible DNS-rebind attack detected: <name>`
  line in the firewall log; a domain in `firewall.private_dns` may answer with them, so
  list only domains whose DNS you trust there, never names anyone can point anywhere
  (`nip.io`-style, dynamic DNS).
- **Build steps** in `.pandora/Dockerfile` run with the build's network, not the firewall.
- **The denylist removes entries, not addresses**: on ports other than 80 and 443, or with
  the hostname check off, a denied domain stays reachable through any address it shares
  with an allowed domain (a shared CDN), such as a denied subdomain served from its allowed
  parent's addresses. A denied address or range, by contrast, is rejected whatever resolves
  to it.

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

- **The host**: Docker Sandboxes allow it as `localhost:PORT` (their proxy runs on the
  host) and the agent dials `host.docker.internal`; Cilium's policies name it with the entity
  `host`; Claude Code's reference devcontainer allows the /24 around the default route's
  gateway, every port, always.

- **Name checks**: Docker Sandboxes match each connection's TLS server name or HTTP Host,
  as Pandora's relay does, and document the same domain-fronting gap. sandbox-runtime's
  proxies are explicit (HTTP, SOCKS5): each tool must be set to use them, where Pandora's
  relay needs no tool settings.
