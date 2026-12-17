# Report: filtering an agent's egress by hostname

Pandora's firewall allows the agent to reach the domains you allowlist, and nothing else
([firewall.md](firewall.md)). Firewalls work on addresses, allowlists name domains, and
every simple way to map one onto the other leaves a gap. This report covers the gaps, how
other sandboxes close them, and why Pandora's firewall ended up with a resolver and a
hostname relay. The findings apply to any egress allowlist for an agent.

## Threat

An agent running without permission prompts can be steered by anything it reads, and it
holds your code. The allowlist is what stops it from sending that code anywhere: the
firewall must allow exactly the listed sites, and keep allowing them while a session runs.

## Findings

1. **Resolving once breaks sites behind a CDN.** The common approach, used by Claude
   Code's reference dev container firewall, resolves each allowed domain when the rules
   load and allows the addresses it got. CDNs and load balancers answer from other
   addresses later, and the agent is refused mid-session. Seen while building Pandora:
   github.com moved to an address outside the set, and learn.microsoft.com, served by
   Akamai, answered from an address that wasn't there at load time.
2. **Re-resolving on a timer doesn't fix it.** The firewall's lookup and the client's can
   get different answers from the same CDN, so the client may still use an address the
   firewall never saw.
3. **Vendor-published ranges cover one vendor.** GitHub publishes its ranges
   (`api.github.com/meta`), most sites don't, and GitHub's list misses names it serves from
   another CDN (`raw.githubusercontent.com`, on Fastly).
4. **An address doesn't name a site.** Even with the right addresses, a CDN address
   serves thousands of sites. Allowing one domain on it allows the rest:
   `curl --resolve other.example:443:<allowed address> https://other.example` passes an
   address-only firewall. nftables and iptables can't see hostnames; reading the TLS
   server name from packets in the ruleset is fragile (it sits at varying offsets, and a
   ClientHello can span segments), and no surveyed tool does it.
5. **The resolver is an exit too.** A resolver that looks up any name lets the agent send
   data out as queries (`<data>.attacker.example`).

## Pandora's design

### The firewall is the resolver

dnsmasq, in the firewall container, is the agent's only resolver. Names under an
allowlisted domain go to the upstream nameservers, and dnsmasq adds each address in the
answer to the allowed nftables sets (its `nftset` option) before the agent gets it. Any
other name gets no answer upstream: dnsmasq refuses it, and no query leaves.

This fixes findings 1 and 2: the address allowed is the one the agent itself received.
It fixes 5 for unlisted domains. Cilium's DNS-based policies (`toFQDNs`), OpenWrt's
dnsmasq `nftset` allowlists and Docker Sandboxes' resolver work this way.

Choices made along the way:

- **A domain covers its subdomains**, as dnsmasq matches them. Most teams that allow a
  site want its subdomains too; exact names would need a different resolver.
- **No expiry.** Added addresses stay for the firewall's lifetime. Cilium follows DNS TTLs
  (and caps the addresses per name); for sessions of a few hours, timeouts add moving parts
  and gain nothing, since established connections stay open either way.
- **Nothing is resolved on the host.** A domain that doesn't resolve no longer stops the
  firewall from starting; the agent gets the error when it looks the name up.

### A relay checks the name

The resolver leaves finding 4: an allowed address still serves every site on it. Closing
it needs a process that reads the name from each connection. Three designs exist:

| | Transparent relay | Explicit proxy (`HTTP_PROXY`, SOCKS) | TLS-terminating proxy |
|---|---|---|---|
| Other sites on an allowed address | closed | closed | closed |
| Domain fronting (TLS server name differs from the `Host` inside) | open | open | closed, with a host match |
| Shared-content names (`raw.githubusercontent.com`) | open | open | only with path rules |
| Tools that ignore proxy settings | work | blocked, or need a transparent path too | as explicit |
| Certificate in the agent's trust store; pinning breaks | no | no | yes |

Pandora uses a transparent relay: nftables redirects the agent's TCP to ports 80 and 443
of resolver-answered addresses to HAProxy in the firewall. HAProxy reads the TLS server
name (SNI) on 443 and the HTTP `Host` on 80, without decrypting. An allowlisted name is
resolved through dnsmasq and dialled; any other name, or none, is refused.
`firewall.check_hostnames` turns it off.

Why each choice:

- **Transparent, not an explicit proxy.** An explicit proxy needs proxy settings in every
  tool the agent runs, and tools that ignore them break. A relay needs no settings.
- **No TLS termination.** It would close domain fronting, but it means a certificate
  authority in the agent's container and breaks certificate pinning and mutual TLS. It
  makes sense only together with request-level features, such as injecting credentials so
  the agent never holds them.
- **Dial the name, not the address the agent chose.** A relay that connects to the
  original destination lets the agent pair an allowed name with another allowed name's
  address. Dialling the name binds every connection to an address answered for that name.
- **Names on 80 and 443 only.** Other ports keep the address check: SSH to github.com:22
  has no name to read, and blocking other ports would break git over SSH.
- **QUIC is rejected** to resolver-answered addresses: there is no TCP stream to relay,
  and clients fall back to TCP.
- **No Encrypted Client Hello.** dnsmasq drops HTTPS and SVCB records, which carry the ECH
  keys, so clients send the server name in clear. A ClientHello without a server name is
  refused.
- **On by default**, with a switch to turn it off for the clients it breaks (TLS without a
  server name, other protocols on 80 and 443, QUIC-only clients).

### Relay software

HAProxy does both ports in one daemon and one config: TCP mode with `req.ssl_sni` on 443,
HTTP mode on 80, and in both, `do-resolve` through dnsmasq and `set-dst` to dial the name.
Others considered:

- **nginx**: its stream module reads SNI, but port 80 needs its HTTP module as a second
  full reverse proxy.
- **Squid**: an intercepting `https_port` wants a certificate even when it decrypts
  nothing, connects to the original destination, and is the largest.
- **sniproxy**: deprecated by its author in 2023.

## Pitfalls found while building it

Each of these was hit on a real host:

- **A domain match that isn't one.** HAProxy's `-m dom` matches `github.com` inside
  `github.com.evil.example`. Pandora generates, per entry, an exact match and a suffix
  match on `.github.com`.
- **`oif "lo"` misses redirected packets.** In nftables' output hook, `oif` is the device
  of the packet's original route; the redirect's reroute to loopback doesn't change it. The
  rule that lets redirected packets reach the relay matches the redirect instead:
  `ct status dnat ip daddr 127.0.0.1 tcp dport { ... } accept`.
- **The relay can't drop privileges** without `CAP_SETUID`/`CAP_SETGID`, which the
  firewall container doesn't hold. HAProxy runs as root there, as dnsmasq does; the
  redirect skips uid 0's own traffic, and the agent never runs as root.
- **dnsmasq's catch-all didn't block** while dnsmasq had default upstream servers:
  `address=/#/` without an address left other names going to them. Pandora runs dnsmasq
  with `no-resolv` and writes one upstream line per allowed domain, so other names have no
  server; its `local=/#/` then answers them NXDOMAIN, which dnsmasq logs (a name without a
  server gets REFUSED, never logged).
- **Docker rewrites `/etc/resolv.conf` at every container start**, despite its "will not
  change" header. The firewall saves the upstream nameservers and points the file at
  dnsmasq on every start, not only the first. A container joined with `--network
  container:` reads the firewall's file and refuses `--dns`.

## What stays open

- **Domain fronting**: a CDN that routes by the `Host` inside TLS lets the agent name an
  allowed domain in the server name and reach another site. Large CDNs mostly refuse a
  mismatch; some don't.
- **Shared-content names**: the relay checks names, not content. Allowing
  `raw.githubusercontent.com`, `github.io` or a cloud storage domain allows everyone's
  content there.
- **Other ports, by address**: on ports other than 80 and 443, a domain on a shared
  address opens the other sites there.
- **Queries to allowed domains**: `<data>.example.com` still reaches `example.com`'s
  nameservers.

Every surveyed transparent relay lists the same gaps. The current list is in
[firewall.md](firewall.md#limits).

## Alternatives' solutions

Full comparison of the projects surveyed: [alternatives.md](alternatives.md).

| Tool | Approach |
|---|---|
| Claude Code's reference dev container | Resolves allowed domains once, adds GitHub's published ranges; address only. |
| Cilium (`toFQDNs`, `serverNames`) | Its DNS proxy turns answers into allowed addresses, following TTLs; an SNI check in its Envoy proxy, without decrypting. |
| sandwall | Resolver-filled sets plus a transparent relay on 80/443 that connects to the original destination; rejects QUIC, suppresses HTTPS/SVCB records. |
| agent-sandbox (abox) | Transparent relay that dials the name, also offered as an explicit proxy; refuses names resolving to private ranges. |
| E2B, Vercel Sandbox | SNI on 443 (E2B also `Host` on 80); other ports by address range. Vercel terminates TLS only for domains with transform rules. |
| Docker Sandboxes (`sbx`) | Resolver answers allowed names only; a proxy matches SNI and `Host`, and can inject credentials. Documents the shared-address gap for undecrypted traffic. |
| Anthropic `sandbox-runtime` | Explicit HTTP and SOCKS5 proxies; resolves and checks the address itself; optional TLS termination with a host match. |
| AWS Network Firewall | Domain lists match SNI and `Host`; optionally also requires the address to have been resolved for that name. |

## Sources

[dnsmasq man page](https://thekelleys.org.uk/dnsmasq/docs/dnsmasq-man.html),
[HAProxy 3.0 configuration manual](https://docs.haproxy.org/3.0/configuration.html),
[Claude Code's reference firewall](https://github.com/anthropics/claude-code/blob/main/.devcontainer/init-firewall.sh),
[sandbox-runtime](https://github.com/anthropic-experimental/sandbox-runtime).
