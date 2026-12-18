# Filtering an agent's egress by hostname

Packet firewalls filter IP addresses, whereas an agent's egress allowlist names domains.
Every simple mapping between domains and IP rules leaves either broken sessions or an open
exfiltration path. This article covers why static address filtering fails, what closing
the gaps takes using Pandora's firewall ([firewall.md](firewall.md)) as a concrete case
study, and the residual limits any hostname filter leaves behind.

## Why address-only and static-resolution firewalls fail

1. **Resolving once at start breaks CDN-backed sites.** The common dev-container pattern—used
   by [Claude Code's reference firewall](https://github.com/anthropics/claude-code/blob/main/.devcontainer/init-firewall.sh)—resolves
   each allowed domain when rules load and permits those IPs. CDNs and load balancers
   rotate answers quickly, so the agent is refused mid-session when it resolves a fresh
   address.
2. **Re-resolving on a timer still races.** Periodic host or container lookups can receive
   a different answer from the CDN than the agent's own lookup, leaving the agent hitting an
   IP the ruleset never saw.
3. **Vendor-published IP ranges don't scale.** A few providers publish IP lists (such as
   `api.github.com/meta`), yet most do not, and even GitHub serves subdomains such as
   `raw.githubusercontent.com` from third-party CDN ranges not covered by its list.
4. **An IP address does not identify a site.** Shared CDN addresses serve thousands of
   unrelated domains. Allowing `github.com`'s CDN IP lets any connection to that IP reach
   every other site hosted there (`curl --resolve other.example:443:<allowed-ip>
   https://other.example`). Inspecting TLS Server Name Indication (SNI) directly in packet
   rules is brittle because the field sits at variable offsets and a `ClientHello` can span
   TCP segments.
5. **Unfiltered DNS is an egress channel.** A resolver that forwards lookups for unlisted
   domains lets an agent exfiltrate data encoded in DNS queries
   (`<data>.attacker.example`).

## Making the firewall the resolver

Putting the DNS resolver inside the firewall and coupling resolution to the packet rules
closes CDN rotation and unlisted-domain DNS tunnelling together:

- Queries for allowlisted domains go upstream, and the firewall adds each returned IP
  address to its allowed set **before** returning the DNS answer to the agent. The agent
  always receives an address that is already permitted.
- Queries for any unlisted domain receive a local failure (`NXDOMAIN`) and never leave the
  firewall.

Cilium's DNS-based policies (`toFQDNs`), OpenWrt's `dnsmasq` `nftset` rules and Docker
Sandboxes' resolver all use this pattern.

In Pandora, `dnsmasq` inside the firewall container acts as the agent's sole resolver and
populates nftables sets before answering. Three policy choices shape how it behaves:

- **Domains include subdomains**, matching `dnsmasq` semantics.
- **No address expiry**: resolved addresses remain allowed for the firewall's lifetime
  (whereas systems like Cilium expire entries by DNS TTL).
- **Lazy resolution**: nothing is resolved on the host before start, so an unresolvable
  allowlist entry fails at lookup time rather than blocking startup.

## Checking hostnames at the connection layer

A resolver-driven IP allowlist still leaves shared addresses open to other sites hosted on
the same CDN IP. Closing that requires a layer-7 process that inspects the hostname on each
connection. Three architectures exist:

| | Transparent relay | Explicit proxy (`HTTP_PROXY`, SOCKS) | TLS-terminating proxy |
|---|---|---|---|
| Other sites on an allowed address | closed | closed | closed |
| Domain fronting (TLS SNI differs from inner `Host`) | open | open | closed, with a `Host` match |
| Shared-content hosts (`raw.githubusercontent.com`) | open | open | only with path rules |
| Tools that ignore proxy settings | work | blocked, or need a transparent fallback | same as explicit |
| CA in the agent's trust store; pinning breaks | no | no | yes |

Pandora runs a transparent relay (HAProxy) inside the firewall container for TCP ports 80
and 443 to resolver-answered addresses:

- **Transparent over explicit proxy**: tools inside the container need no proxy
  environment variables, and programs that ignore `HTTP_PROXY` cannot accidentally bypass
  the relay or break.
- **No TLS termination**: the relay reads the TLS `SNI` on port 443 and the HTTP `Host`
  header on port 80 without decrypting traffic. No custom certificate authority is added
  to the agent's trust store, so certificate pinning and mutual TLS continue to work. TLS
  termination is mainly justified when paired with request-level credential injection so
  the agent never holds raw API keys.
- **Dial the inspected name, not the client's destination IP**: after matching the
  hostname against the allowlist, the relay resolves that hostname through the firewall's
  resolver and dials the result. Relying on the packet's original destination IP would let
  an agent send an allowed `SNI` to a different allowed service's IP.
- **TCP 80 and 443 only**: non-web protocols such as SSH (`github.com:22`) carry no
  inspected hostname and remain filtered by resolved IP address.
- **Reject QUIC and strip Encrypted Client Hello (ECH)**: UDP port 443 to resolved
  addresses is rejected so HTTP/3 clients fall back to TCP, and the resolver strips
  `HTTPS` and `SVCB` records carrying ECH keys so clients send `SNI` in cleartext.
  Connections with no `SNI` are refused.
- **Opt-out switch**: [`firewall.check_hostnames = false`](../reference/config.md#firewallcheck_hostnames)
  disables the relay for clients using non-HTTP/TLS protocols on 80/443, TLS without SNI,
  or QUIC-only transports.

## Residual limits

Even with a resolver-coupled firewall and transparent hostname relay, four limits stay open
across any comparable design:

- **Domain fronting**: if a CDN routes requests by the encrypted inner HTTP `Host` rather
  than TLS `SNI`, an agent can present an allowed `SNI` to reach another tenant on that
  CDN (most large CDNs now reject mismatched `Host`/`SNI`, though some do not).
- **Shared-content hosts**: inspecting hostnames does not inspect paths or content.
  Allowing `raw.githubusercontent.com`, `github.io` or a public storage bucket opens
  every tenant's content hosted under that domain.
- **Other ports remain address-filtered**: outside 80 and 443, any site co-hosted on an
  allowed domain's IP is reachable.
- **DNS tunnelling under allowed domains**: queries under an allowlisted domain still reach
  that domain's authoritative nameservers.

For Pandora's complete security boundaries and limits, see
[security.md](security.md#what-pandora-does-not-protect-against).

## How other systems approach hostname filtering

| System | Mechanism |
|---|---|
| Claude Code reference devcontainer | Resolves allowed domains once at start and adds GitHub's published IP ranges; address-only filtering. |
| Cilium (`toFQDNs`, `serverNames`) | DNS proxy adds resolved IPs to rules with TTL expiry; Envoy inspects `SNI` without decrypting. |
| `sandwall` | Resolver-populated sets with a transparent 80/443 relay to the original destination; drops QUIC and `HTTPS`/`SVCB` records. |
| `agent-sandbox` (`abox`) | Transparent relay (or optional explicit proxy) that resolves and dials the inspected hostname; blocks private IP answers. |
| E2B, Vercel Sandbox | Inspects `SNI` on 443 (E2B also `Host` on 80); other ports by IP range. Vercel terminates TLS only when transform rules apply. |
| Docker Sandboxes (`sbx`) | Allowlist-only resolver paired with a proxy matching `SNI` and `Host`, capable of credential injection; documents the shared-address limit when undecrypted. |
| Anthropic `sandbox-runtime` | Explicit HTTP and SOCKS5 proxies with proxy-side resolution and optional TLS termination for `Host` matching. |
| AWS Network Firewall | Matches `SNI` and `Host` against domain lists, optionally requiring the destination IP to match a prior DNS answer for that domain. |

For how network isolation fits into the broader comparison of coding-agent sandboxes, see
[alternatives.md](alternatives.md).
