"""The firewall container: its entries, the files it loads (nftables ruleset, dnsmasq and
relay configs), its create, start and reload, and the checks of what it loaded.

The agent's container joins the firewall's network namespace: everything the agent sends
meets the ruleset made here, and domains never resolve on the host, only through the
firewall's dnsmasq, the agent's only resolver.
"""

import ipaddress
import json
import re
import time
from collections.abc import Iterable, Sequence
from importlib.resources import files
from pathlib import Path
from typing import Any

from pandora import Error, activity, docker
from pandora.agents import Agent, parse_allowlist
from pandora.project import Project, make_state_dir

TABLE = "pandora"
# nflog groups the firewall's packet logger listens on; tcpdump ignores NFLOG prefix
# TLVs, so the verdict is encoded in the group id and read from tcpdump -e's resource ID
LOG_GROUPS = {"blocked": 1, "denied": 2, "allowed": 3}
# in the firewall container; its entrypoint loads it at every start (a stopped netns
# loses its rules)
RULES = "/etc/pandora/firewall.nft"
DNSMASQ_CONF = "/etc/pandora/dnsmasq.conf"  # copied in at create, as RULES
# the nameservers Docker gave the container, saved by the entrypoint at each start before it
# points /etc/resolv.conf (which the agent's container reads too) at dnsmasq
UPSTREAM = "/etc/pandora/upstream.conf"
# dnsmasq's `server=/<domain>/<upstream>` lines, written by the entrypoint at each start
SERVERS = "/etc/pandora/servers.conf"
RESOLVER = "127.0.0.1"  # dnsmasq, on the netns' loopback
RELAY_CONF = "/etc/pandora/haproxy.cfg"  # copied in at create, as RULES
RELAY_TLS_PORT, RELAY_HTTP_PORT = 15443, 15080  # on the netns' loopback
# the firewall's label: whether its ruleset has the hostname check, for start_checked
CHECK_LABEL = "pandora.check-hostnames"
# in the firewall, from its last reload: the config hash and check_hostnames it applied,
# which its labels (fixed at create) no longer say
APPLIED = "/etc/pandora/applied.json"
# set by the entrypoint when the netns has ::1 (Docker turns IPv6 off unless the network
# has it, and HAProxy fails to bind a missing address)
RELAY_V6_VAR = "PANDORA_V6"
LOAD_POLLS, LOAD_POLL_SECONDS = 100, 0.05  # wait for the entrypoint to load the ruleset
CHAINS = ("output", "input", "forward")  # each hooks the netfilter hook of its name
REJECT = "reject with icmpx type admin-prohibited"
# the allowlist entry for the Docker host (Docker's --add-host keyword), and the name the
# agent dials it by; the entrypoint fills the host sets from this name's line in the
# firewall's /etc/hosts (which the agent shares), the address Docker gives it
HOST_GATEWAY, HOST_NAME = "host-gateway", "host.docker.internal"


def base_allowlist() -> tuple[str, ...]:
    """The entries every firewall allows, from the package's firewall/allowlist file."""
    return parse_allowlist(
        (files("pandora") / "data" / "firewall" / "allowlist").read_text()
    )


def compose(
    config_allowlist: Iterable[str],
    installed: Iterable[Agent],
    denylist: Iterable[str] = (),
    private_dns: Iterable[str] = (),
) -> tuple[str, ...]:
    """The firewall's entries: base, then each installed agent's, then the config's,
    less the denylist, then a CARVE_OUT entry per denied subdomain of an allowed domain and
    per denied address or range, then a PRIVATE_DNS entry per private_dns domain. A denied
    domain covers its subdomains, as an allowed one does; a denied range covers the
    addresses and ranges inside it."""
    entries = [*base_allowlist()]
    for agent in installed:
        entries += agent.allowlist
    entries += config_allowlist
    denied = tuple(dict.fromkeys(denylist))
    kept = [e for e in dict.fromkeys(entries) if not any(_covers(d, e) for d in denied)]
    # a denied domain needs a carve-out only under a kept domain; a denied address or range
    # always: the ruleset rejects it, whatever name resolves to it
    carved = [d for d in denied if is_net(d) or any(_covers(k, d) for k in kept)]
    private = (PRIVATE_DNS + d for d in dict.fromkeys(private_dns))
    return (*kept, *(CARVE_OUT + d for d in carved), *private)


# marks a denied name under an allowed domain (dnsmasq answers it nothing) or a denied
# address or range (the ruleset rejects it)
CARVE_OUT = "!"
# marks a domain whose answers may hold private addresses (dnsmasq's rebind check skips it)
PRIVATE_DNS = "~"
MARKS = (CARVE_OUT, PRIVATE_DNS)


def _covers(entry: str, name: str) -> bool:
    """Whether an allow- or denylist entry covers name: itself, a subdomain of a domain, or
    an address or range inside a range; an entry with no port covers name's every port."""
    if entry == name:
        return True
    if entry == HOST_GATEWAY:
        return split_port(name)[0] == HOST_GATEWAY
    entry, name = split_port(entry)[0], split_port(name)[0]
    if is_net(entry) and is_net(name):
        inner, outer = ipaddress.ip_network(name), ipaddress.ip_network(entry)
        return (
            inner.version == outer.version
            and inner.prefixlen >= outer.prefixlen
            and inner.supernet(new_prefix=outer.prefixlen) == outer
        )  # subnet_of, which the type checker refuses on a v4|v6 union
    return not is_net(entry) and not is_net(name) and name.endswith("." + entry)


def split_port(entry: str) -> tuple[str, int | None]:
    """(address or range, port) of an `ADDR:PORT` or `[V6]:PORT` entry; (entry, None) for
    one with no port. Neither part is checked."""
    m = _PORTED.fullmatch(entry)
    if not m:
        return entry, None
    return m["v6"] or m["v4"], int(m["port"])


def with_port(net: str, port: int) -> str:
    """The entry for net (an address or range) at port; split_port's inverse."""
    return f"[{net}]:{port}" if ":" in net else f"{net}:{port}"


# a bare IPv6 address has colons of its own: with a port it goes in brackets
_PORTED = re.compile(r"(?:\[(?P<v6>[^]]+)\]|(?P<v4>[^:[\]]+)):(?P<port>\d+)")


def split(entries: Iterable[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(domains, addresses and ranges) of the firewall's entries, each in order, the
    host-gateway entries with the addresses; no carve-outs."""
    return _split(e for e in entries if not e.startswith(MARKS))


def carve_outs(entries: Iterable[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(domains, addresses and ranges) of the firewall's carve-out entries, each in order."""
    return _split(e.removeprefix(CARVE_OUT) for e in entries if e.startswith(CARVE_OUT))


def private_dns(entries: Iterable[str]) -> tuple[str, ...]:
    """The domains of the firewall's private_dns entries, in order."""
    return tuple(
        e.removeprefix(PRIVATE_DNS) for e in entries if e.startswith(PRIVATE_DNS)
    )


def _split(entries: Iterable[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    domains: list[str] = []
    nets: list[str] = []
    for e in entries:
        (nets if is_net(e) or is_host(e) else domains).append(e)
    return tuple(domains), tuple(nets)


def dnsmasq_conf(
    domains: Iterable[str], carved: Iterable[str] = (), private: Iterable[str] = ()
) -> str:
    """dnsmasq's config: add the domains' (and subdomains') answers to the resolved sets
    before the agent gets them, so a CDN's rotated addresses keep working. Their upstream
    servers come from SERVERS; any other name, and each carved name, gets NXDOMAIN. An
    answer with a private address is dropped whole, unless its domain is under private."""
    sets = f"4#inet#{TABLE}#resolved_v4,6#inet#{TABLE}#resolved_v6"
    lines = [
        "# Pandora's firewall: the agent's resolver; pandora-firewall runs it",
        f"listen-address={RESOLVER}",
        "bind-interfaces",
        "no-hosts",
        # no default upstream (not address=/#/): unlisted names hit local=/#/
        "no-resolv",
        f"servers-file={SERVERS}",
        # stay root, in root's group: no SETUID/SETGID caps to drop with (dnsmasq would go
        # to group dip by default); the DNS accept rule matches uid 0
        "user=root",
        "group",  # no argument: no group change
        "pid-file",  # no argument: no PID file
        "log-facility=-",  # stderr: docker logs
        # no ECH configs for clients: they send the server name in clear, for the relay
        "filter-rr=HTTPS,SVCB",
        # private, loopback, link-local, CG-NAT and test-net answers: dropped (and logged)
        # before they reach the sets, so a domain's DNS can't open the LAN or the host
        "stop-dns-rebind",
        # any other name: NXDOMAIN, which log-queries logs (no server would give REFUSED,
        # never logged); dns-log formats blocked and allowed lookups
        # not log-queries=only_failed: Debian 13's dnsmasq (2.91) predates it
        "local=/#/",
        "log-queries",
    ]
    for domain in domains:
        _check_domain(domain)  # the config's syntax uses / and #
        # the entrypoint reads the domains from these lines
        lines.append(f"nftset=/{domain}/{sets}")
    for name in carved:
        _check_domain(name)
        # local only (no-hosts: NXDOMAIN); dnsmasq takes the most specific domain's servers,
        # so this beats the allowed parent's server= line in SERVERS
        lines.append(f"local=/{name}/")
    for domain in private:
        _check_domain(domain)
        lines.append(f"rebind-domain-ok=/{domain}/")
    return "".join(f"{line}\n" for line in lines)


_DOMAIN = re.compile(r"[a-z0-9_-]+(\.[a-z0-9_-]+)*")


def _check_domain(name: str) -> None:
    """Refuse a name that could break out of dnsmasq's or HAProxy's config syntax."""
    if not _DOMAIN.fullmatch(name):
        raise Error(f"firewall: {name!r} is not a domain name")


def relay_conf(domains: Iterable[str]) -> str:
    """HAProxy's config: on 443 the TLS server name, on 80 the HTTP Host, must be an
    allowlisted domain or a subdomain of one; the relay then dials that name, resolved
    through dnsmasq, never the address the agent chose, so a shared CDN address opens no
    other site. With the hostname check, the ruleset sends the agent's TCP 80/443 to a
    resolved address here."""
    # HAProxy: 80/443 in one daemon with DNS re-resolve (not nginx: two proxies;
    # Squid: wants a cert and dials original dst; sniproxy: deprecated)
    domains = list(domains)
    for domain in domains:
        _check_domain(domain)  # the config's syntax uses spaces and newlines

    def acls(fetch: str) -> list[str]:
        if not domains:
            return ["acl allowed always_false"]  # an acl with no pattern is refused
        # not -m dom: HAProxy's dom matches any dot-delimited substring (github.com in github.com.evil.example)
        matches = {"str": domains, "end": ["." + d for d in domains]}
        # HAProxy refuses a line of over 64 words; lines of one acl name OR together
        return [
            f"acl allowed {fetch} -m {match} {' '.join(patterns[i : i + 50])}"
            for match, patterns in matches.items()
            for i in range(0, len(patterns), 50)
        ]

    def binds(port: int) -> list[str]:
        return [f"bind 127.0.0.1:{port}", f".if defined({RELAY_V6_VAR})",
                f"bind [::1]:{port}", ".endif"]  # fmt: skip

    sni, host = "req.ssl_sni,lower", "hdr(host),host_only,lower"
    sections = {
        "global": ["log stdout format raw local0 info"],
        "defaults": [
            "log global",
            "timeout connect 10s",
            "timeout client 1h",  # idle limits: long streams (model APIs, git) stay up
            "timeout server 1h",
            "timeout tunnel 1h",
        ],
        "resolvers dnsmasq": [f"nameserver dnsmasq {RESOLVER}:53", "hold valid 10s"],
        "frontend tls": [
            "mode tcp",
            # utime parts split without spaces so HAProxy's log-format parser keeps them whole
            'log-format "%[date,utime(%Y-%m-%d)] %[date,utime(%H:%M:%S)] relay: '
            '%[var(sess.verdict)] proto=tls host=%[var(sess.name)] bytes=%B state=%ts"',
            *binds(RELAY_TLS_PORT),
            "tcp-request connection set-var(sess.verdict) str(blocked)",
            "tcp-request connection set-var(sess.name) str(-)",
            "tcp-request inspect-delay 5s",
            *acls(sni),
            "tcp-request content reject unless { req.ssl_hello_type 1 }",
            f"tcp-request content set-var(sess.name) {sni} if {{ req.ssl_sni -m found }}",
            "tcp-request content reject unless allowed",  # also: no server name
            f"tcp-request content do-resolve(txn.dst,dnsmasq,ipv4) {sni}",
            "tcp-request content reject unless { var(txn.dst) -m found }",
            "tcp-request content set-var(sess.verdict) str(allowed)",
            "tcp-request content set-dst var(txn.dst)",
            "default_backend tls",
        ],
        "backend tls": ["mode tcp", "server out 0.0.0.0:443"],  # 0.0.0.0: set-dst's
        "frontend http": [
            "mode http",
            'log-format "%[date,utime(%Y-%m-%d)] %[date,utime(%H:%M:%S)] relay: '
            '%[var(txn.verdict)] proto=http host=%[var(txn.name)] status=%ST bytes=%B"',
            *binds(RELAY_HTTP_PORT),
            "http-request set-var(txn.verdict) str(blocked)",
            "http-request set-var(txn.name) str(-)",
            f"http-request set-var(txn.name) {host} if {{ hdr(host),host_only,length gt 0 }}",
            *acls(host),
            "http-request deny deny_status 403 unless allowed",
            f"http-request do-resolve(txn.dst,dnsmasq,ipv4) {host}",
            "http-request deny deny_status 502 unless { var(txn.dst) -m found }",
            "http-request set-var(txn.verdict) str(allowed)",
            "http-request set-dst var(txn.dst)",
            "default_backend http",
        ],
        # http-reuse never: server connections stay private to a client.
        # not option http-server-close: HAProxy 3.0 reuses a server connection only when its
        # hash matches, and the hash holds the destination address (0.0.0.0 has none of its
        # own; backend.c connect_server), so a kept-alive client that switches Host reaches
        # each Host's own address, with or without http-reuse never (host-tested, 3.0.11)
        "backend http": ["mode http", "http-reuse never", "server out 0.0.0.0:80"],
    }
    lines = ["# Pandora's firewall: the hostname relay; pandora-firewall runs it"]
    for name, body in sections.items():
        lines.append(name)
        lines += [b if b.startswith(".") else f"  {b}" for b in body]
    return "".join(f"{line}\n" for line in lines)


def check_resolver(resolv_conf: str) -> None:
    """Refuse resolv_conf (the firewall's, which the agent shares) unless it names only
    dnsmasq."""
    found = nameservers(resolv_conf)
    if found != (RESOLVER,):
        raise Error(
            f"loading the firewall: resolv.conf names {', '.join(found)}, not {RESOLVER}"
        )


def nameservers(resolv_conf: str) -> tuple[str, ...]:
    """The nameservers of a resolv.conf."""
    found: list[str] = []
    for line in resolv_conf.splitlines():
        words = line.split()
        if words[:1] != ["nameserver"] or len(words) < 2:
            continue
        if not _is_ip(words[1]):
            raise Error(f"resolv.conf: nameserver {words[1]!r} is not an IP address")
        found.append(words[1])
    if not found:
        raise Error("resolv.conf: no nameserver")
    return tuple(found)


def ruleset(
    addresses: Iterable[str], denied: Iterable[str] = (), check_hostnames: bool = False
) -> str:
    """The nftables ruleset allowing addresses (the allowlist's addresses and ranges;
    dnsmasq adds its answers to the resolved sets) less denied (addresses and ranges);
    upstream DNS, for dnsmasq only, goes to the sets dns_v4/dns_v6, which the entrypoint
    fills from UPSTREAM in the same transaction. check_hostnames sends the agent's TCP
    80/443 to resolved addresses through the relay and rejects QUIC to them. The host's
    sets host_v4/host_v6 are the entrypoint's to fill, as the DNS sets."""
    # WARN: netfilter never sees AF_PACKET (raw) sockets: with NET_RAW, root in the agent's
    # container could send around this ruleset; that container has --cap-drop ALL
    plain, ported, host_ports = [], [], []
    host_all = False
    for a in addresses:
        port = split_port(a)[1]
        if is_host(a):
            host_all |= port is None
            host_ports += [] if port is None else [port]
            continue
        (plain if port is None else ported).append(a)
    nets_v4, nets_v6 = _nets_by_version(plain)
    ports_v4, ports_v6 = _ported_by_version(ported)
    denied_v4, denied_v6 = _nets_by_version(denied)
    replies = "ct state established,related accept"
    relay_ports = f"{{ {RELAY_HTTP_PORT}, {RELAY_TLS_PORT} }}"
    output = [
        _base("output"),
        'oif "lo" accept',
        *(
            [
                # redirected to the relay: oif is still the original route's device
                f"ct status dnat ip daddr 127.0.0.1 tcp dport {relay_ports} accept",
                f"ct status dnat ip6 daddr ::1 tcp dport {relay_ports} accept",
            ]
            if check_hostnames
            else []
        ),
        replies,
        *(
            # uid 0: dnsmasq; the agent never runs as root, so it cannot bypass dnsmasq
            f"meta skuid 0 {family} daddr @dns_{version} {proto} dport 53 accept"
            for family, version in (("ip", "v4"), ("ip6", "v6"))
            for proto in ("udp", "tcp")
        ),
        # denied before the allowed sets: deny wins, also over dnsmasq's answers
        f"ip daddr @denied_v4 log group {LOG_GROUPS['denied']} {REJECT}",
        f"ip6 daddr @denied_v6 log group {LOG_GROUPS['denied']} {REJECT}",
        # listed entries before the resolved sets: a listed address wins over the hostname check
        *_allow("ip daddr @allowed_nets_v4"),
        *_allow("ip6 daddr @allowed_nets_v6"),
        # th: the transport header's port, for either protocol
        *_allow("meta l4proto { tcp, udp } ip daddr . th dport @allowed_ports_v4"),
        *_allow("meta l4proto { tcp, udp } ip6 daddr . th dport @allowed_ports_v6"),
        *(
            rule
            for match in _host_matches(
                host_all, bool(host_ports), "meta l4proto { tcp, udp }"
            )
            for rule in _allow(match)
        ),
        *(
            [  # QUIC: its server name can't be checked; clients fall back to TCP.
                # Unlogged: the fallback makes it routine noise.
                f"ip daddr @resolved_v4 udp dport 443 {REJECT}",
                f"ip6 daddr @resolved_v6 udp dport 443 {REJECT}",
            ]
            if check_hostnames
            else []
        ),
        *_allow("ip daddr @resolved_v4"),  # dnsmasq adds single addresses: no interval flag
        *_allow("ip6 daddr @resolved_v6"),
        f"log group {LOG_GROUPS['blocked']}",
        REJECT,
    ]
    input_ = [_base("input"), 'iif "lo" accept', replies]
    return "".join(
        [
            f"table inet {TABLE} {{\n",
            _set("resolved_v4", "ipv4_addr", []),
            _set("resolved_v6", "ipv6_addr", []),
            _set("allowed_nets_v4", "ipv4_addr", nets_v4, interval=True),
            _set("allowed_nets_v6", "ipv6_addr", nets_v6, interval=True),
            _set(
                "allowed_ports_v4", "ipv4_addr . inet_service", ports_v4, interval=True
            ),
            _set(
                "allowed_ports_v6", "ipv6_addr . inet_service", ports_v6, interval=True
            ),
            _set("denied_v4", "ipv4_addr", denied_v4, interval=True),
            _set("denied_v6", "ipv6_addr", denied_v6, interval=True),
            _set("dns_v4", "ipv4_addr", []),
            _set("dns_v6", "ipv6_addr", []),
            _set("host_v4", "ipv4_addr", []),
            _set("host_v6", "ipv6_addr", []),
            _set(
                "host_ports", "inet_service", [str(p) for p in sorted(set(host_ports))]
            ),
            _chain("output", output),
            _chain("input", input_),
            # policy drop: nothing in the netns should route, and an output-only filter
            # misses routed traffic
            _chain("forward", [_base("forward")]),
            *(
                [_chain("nat_output", _nat_output(host_all, bool(host_ports)))]
                if check_hostnames
                else []
            ),
            "}\n",
        ]
    )


def _allow(match: str) -> list[str]:
    """Log new non-root connections matching `match`, then accept all matching traffic.
    meta skuid != 0 avoids double-logging HAProxy's own upstream sockets alongside relay."""
    return [
        f"meta skuid != 0 {match} ct state new log group {LOG_GROUPS['allowed']}",
        f"{match} accept",
    ]


def _host_matches(every_port: bool, ports: bool, l4: str) -> list[str]:
    """The host's rule matches: every port, or the ports in host_ports."""
    matches = []
    for family, version in (("ip", "v4"), ("ip6", "v6")):
        if every_port:
            matches.append(f"{family} daddr @host_{version}")
    for family, version in (("ip", "v4"), ("ip6", "v6")):
        if ports:
            matches.append(f"{l4} {family} daddr @host_{version} th dport @host_ports")
    return matches


def _nat_output(host_all: bool = False, host_ports: bool = False) -> list[str]:
    """The hostname check's redirects: the agent's TCP 80/443 to a resolved address goes to
    the relay; denied and listed entries keep their address rules."""
    rules = [
        "type nat hook output priority dstnat; policy accept;",
        "meta skuid 0 return",  # dnsmasq and the relay go out as themselves
    ]
    for family, version in (("ip", "v4"), ("ip6", "v6")):
        rules.append(f"{family} daddr @denied_{version} return")
    for family, version in (("ip", "v4"), ("ip6", "v6")):
        rules.append(f"{family} daddr @allowed_nets_{version} return")
    for family, version in (("ip", "v4"), ("ip6", "v6")):
        rules.append(
            f"meta l4proto tcp {family} daddr . th dport @allowed_ports_{version} return"
        )
    rules += [
        f"{m} return" for m in _host_matches(host_all, host_ports, "meta l4proto tcp")
    ]
    for family, version in (("ip", "v4"), ("ip6", "v6")):
        rules += [
            f"{family} daddr @resolved_{version} tcp dport 443 redirect to :{RELAY_TLS_PORT}",
            f"{family} daddr @resolved_{version} tcp dport 80 redirect to :{RELAY_HTTP_PORT}",
        ]
    return rules


def create_argv(
    project: Project,
    image: str,
    image_id: str,
    allowlist: Iterable[str],
    *,
    check_hostnames: bool,
    log_opts: Sequence[str] = (),
) -> list[str]:
    """`docker create` of the firewall container on Docker's default bridge; only it has
    NET_ADMIN. Its config hash covers allowlist (composed) as well as image_id."""
    argv = [
        "docker", "create", "--name", project.firewall,
        "--label", f"{docker.PROJECT_LABEL}={project.main_worktree}",
        *docker.instance_label(project.instance),
        *docker.worktree_label(project.config_root, project.main_worktree),
        "--label", "pandora.role=firewall",
        # no NET_RAW: the firewall works without it (verified)
        "--cap-drop", "ALL", "--cap-add", "NET_ADMIN", "--cap-add", "NET_BIND_SERVICE",
        "--security-opt", "no-new-privileges", "--init",
        "--label", f"{CHECK_LABEL}={str(check_hostnames).lower()}",
        # the agent shares the firewall's /etc/hosts; added whether or not the host is
        # allowlisted, so a blocked connection is logged, not an unknown name
        "--add-host", f"{HOST_NAME}:host-gateway",
    ]  # fmt: skip
    # the entries: they give the ruleset and dnsmasq's config
    hashed = docker.hash_label([*argv, image], image_id, *allowlist)
    # log_opts outside the hash: a new log size waits for the next create
    return [*argv, *hashed, *log_opts, image]


def log_opts(max_size: int | None, max_file: int) -> list[str]:
    """Docker's log driver for the firewall's output (its log), sized as activity.log."""
    if max_size is None:  # local can't be unlimited; json-file without max-size is
        return ["--log-driver", "json-file"]
    opts = ["--log-driver", "local", "--log-opt", f"max-size={max_size}",
            "--log-opt", f"max-file={max_file}"]  # fmt: skip
    if max_file == 1:  # the local driver refuses compression without rotated files
        opts += ["--log-opt", "compress=false"]
    return opts


def remove(project: Project) -> None:
    """Remove the firewall, its log (output) saved to the host's firewall.log first."""
    if docker.inspect_container(project.firewall) is not None:
        save_log(project)
    docker.remove(project.firewall)


def save_log(project: Project) -> None:
    """Append the firewall's output (its log) to the host's firewall.log; call it before
    each removal. A `docker rm` outside Pandora loses what was not saved."""
    # not a writable bind mount for the log: rootful Docker without DAC_OVERRIDE/CHOWN
    # needs an o+w dir and leaves root-owned files, and tcpdump would get write access on
    # the host; not the journald or syslog drivers: not on every host
    activity.save_firewall(project, docker.output(project.firewall))


def start(
    project: Project,
    allowlist: Iterable[str],
    image: str,
    image_id: str,
    *,
    check_hostnames: bool,
    log_opts: Sequence[str] = (),
) -> None:
    """Create the firewall with the ruleset for allowlist (composed), start it and check
    what it loaded; on any failure, remove it."""
    allowlist = list(allowlist)
    files = _write_files(project, allowlist, check_hostnames)  # before the container
    argv = create_argv(
        project, image, image_id, allowlist,
        check_hostnames=check_hostnames, log_opts=log_opts,
    )  # fmt: skip
    docker.run(argv)
    try:
        # copied into the container, which loads them at every start, not loaded once from
        # outside: a stopped netns loses its rules, and a plain `docker start` of both
        # stopped containers gives the agent eth0 and an empty ruleset (found by test)
        for dest, src in files.items():
            docker.run(["docker", "cp", str(src), f"{project.firewall}:{dest}"])
        _start_and_check(project, check_hostnames)
    except Error:
        remove(project)  # its log says why it failed
        raise


def reload(
    project: Project,
    allowlist: Iterable[str],
    image_id: str,
    *,
    check_hostnames: bool,
    config_hash: str,
) -> None:
    """Apply allowlist (composed) to the running firewall, which keeps its netns and so the
    agent: its entrypoint checks all new files before it applies any. Records config_hash."""
    data = docker.inspect_container(project.firewall)
    if data is None:
        raise Error("no firewall: `pandora up` creates it")
    if not data["State"]["Running"]:
        raise Error("the firewall is not running: `pandora up` applies the config")
    if data.get("Image") != image_id:  # an older entrypoint may have no reload
        raise Error("the firewall image changed: `pandora up` recreates the firewall")
    files = _write_files(project, list(allowlist), check_hostnames)
    for dest, src in files.items():
        docker.run(["docker", "cp", str(src), f"{project.firewall}:{dest}.new"])
    try:
        docker.exec_in(project.firewall, ["pandora-firewall", "reload"], user="root",
                       what="the firewall's reload")  # fmt: skip
    except Error:
        state = docker.inspect_container(project.firewall)
        if state and state["State"]["Running"]:
            raise  # refused: the entrypoint's message says why
        logs = docker.logs(project.firewall)
        raise Error(f"the firewall stopped during the reload: {logs}") from None
    _check(project, _list_ruleset(project.firewall), check_hostnames)
    record = project.state_dir / APPLIED.rsplit("/", 1)[1]
    applied = {"config_hash": config_hash, "check_hostnames": check_hostnames}
    record.write_text(json.dumps(applied) + "\n")
    docker.run(["docker", "cp", str(record), f"{project.firewall}:{APPLIED}"])


def applied(container: str) -> dict[str, Any] | None:
    """What the firewall's last reload applied (see APPLIED); None before any reload."""
    text = docker.read_file(container, APPLIED)
    return None if text is None else json.loads(text)


def _write_files(
    project: Project, allowlist: list[str], check_hostnames: bool
) -> dict[str, Path]:
    """Write the firewall's files for allowlist to the state dir: {path in it: file}."""
    domains, addresses = split(allowlist)
    carved, denied = carve_outs(allowlist)
    texts = {
        RULES: ruleset(addresses, denied, check_hostnames),
        DNSMASQ_CONF: dnsmasq_conf(domains, carved, private_dns(allowlist)),
        # runs with the check off too: one entrypoint path
        RELAY_CONF: relay_conf(domains),
    }
    make_state_dir(project.state_dir)
    files = {}
    for dest, text in texts.items():
        files[dest] = project.state_dir / dest.rsplit("/", 1)[1]
        files[dest].write_text(text)
    return files


def start_checked(project: Project) -> None:
    """Start the existing firewall (its entrypoint loads the ruleset copied in at create or
    by the last reload) and check what it loaded, as its last reload or else its label says
    it was made; on failure, stop it: no agent may join an unchecked netns."""
    data = docker.inspect_container(project.firewall) or {}
    labels = data.get("Config", {}).get("Labels") or {}
    last = applied(project.firewall)
    check = last["check_hostnames"] if last else labels.get(CHECK_LABEL) == "true"
    try:
        _start_and_check(project, check)
    except Error:
        docker.run(["docker", "stop", project.firewall])
        raise


def _start_and_check(project: Project, check_hostnames: bool) -> None:
    # no behaviour probes (connections that must pass or fail) here: a failed probe has no
    # obvious next step; the docker tests cover behaviour
    docker.run(["docker", "start", project.firewall])
    _check(project, _wait_loaded(project.firewall), check_hostnames)


def _check(project: Project, listing: dict[str, Any], check_hostnames: bool) -> None:
    def cat(path: str) -> str:
        return docker.exec_in(project.firewall, ["cat", path], user="root")

    check_loaded(listing, nameservers(cat(UPSTREAM)), check_hostnames)
    check_resolver(cat("/etc/resolv.conf"))


def _wait_loaded(container: str) -> dict[str, Any]:
    """The ruleset listing once the entrypoint has loaded Pandora's table (atomically)."""
    for _ in range(LOAD_POLLS):
        state = docker.inspect_container(container)
        if not (state and state["State"]["Running"]):
            raise Error(f"the firewall exited: {docker.logs(container)}")
        listing = _list_ruleset(container)
        if any(_table_of(o) == ("inet", TABLE) for o in _objects(listing)):
            return listing
        time.sleep(LOAD_POLL_SECONDS)
    raise Error("the firewall did not load its ruleset in time")


def _list_ruleset(container: str) -> dict[str, Any]:
    return json.loads(
        docker.exec_in(container, ["nft", "-j", "list", "ruleset"], user="root")
    )


def check_loaded(
    listing: dict[str, Any], nameservers: Iterable[str], check_hostnames: bool = False
) -> None:
    """listing must hold only Pandora's table: base chains that drop by default, DNS sets
    holding exactly the (upstream) nameservers, and with check_hostnames the relay's nat
    chain (it loads with its redirects, atomically)."""
    # not save/restore of Docker's rules around Pandora's, as Claude Code's reference script
    # (init-firewall.sh) does: the firewall is on Docker's default bridge, which adds no
    # embedded-DNS rules, so Pandora's table must be alone; any other table could loosen it
    # (a nat chain ahead of Pandora's skips the relay).
    # Scope: tables, base chains' hooks and policies, DNS sets, the nat chain; not each rule
    # or the static sets. The listing comes from the image's own nft, so a tampered image
    # fakes it anyway; expected rules would come from the same ruleset(), so a generator bug
    # matches itself (the docker tests' behaviour checks catch those); nft's JSON varies
    # across versions. Enough because only the firewall has NET_ADMIN (the agent's nested
    # user namespaces don't own this netns), nft -f loads atomically, and an extra base chain
    # can't widen (a drop is final per hook).
    objects = _objects(listing)
    if any(_table_of(o) != ("inet", TABLE) for o in objects):
        raise Error("loading the firewall: the netns has other tables")
    chains = {c["name"]: c for o in objects if (c := o.get("chain"))}
    for name in CHAINS:
        chain = chains.get(name)
        if chain is None:
            raise Error(f"loading the firewall: missing chain {name}")
        if chain.get("hook") != name or chain.get("policy") != "drop":
            raise Error(
                f"loading the firewall: chain {name}: "
                f"hook {chain.get('hook')}, policy {chain.get('policy')}"
            )
    if check_hostnames:
        _check_nat_chain(chains.get("nat_output"))
    sets = {b["name"]: b.get("elem", []) for o in objects if (b := o.get("set"))}
    for name, want in zip(("dns_v4", "dns_v6"), _by_version(nameservers), strict=True):
        have = sorted(str(e) for e in sets.get(name, []))
        if have != want:
            raise Error(
                f"loading the firewall: DNS set {name} holds {', '.join(have) or 'nothing'}, "
                f"{UPSTREAM} has {', '.join(want) or 'nothing'}"
            )


def _check_nat_chain(nat: dict[str, Any] | None) -> None:
    if nat is None:
        raise Error("loading the firewall: missing chain nat_output")
    if (nat.get("type"), nat.get("hook")) != ("nat", "output"):
        raise Error(
            f"loading the firewall: chain nat_output: "
            f"type {nat.get('type')}, hook {nat.get('hook')}"
        )


def _objects(listing: dict[str, Any]) -> list[dict[str, Any]]:
    return [o for o in listing.get("nftables", []) if "metainfo" not in o]


def _table_of(obj: dict[str, Any]) -> tuple[str, str]:
    kind, body = next(iter(obj.items()))
    table = body["name"] if kind == "table" else body.get("table", "")
    return body.get("family", ""), table


def _is_ip(entry: str) -> bool:
    try:
        ipaddress.ip_address(entry)
    except ValueError:
        return False
    return True


def is_host(entry: str) -> bool:
    """Whether entry is host-gateway, with or without a port."""
    return split_port(entry)[0] == HOST_GATEWAY


def is_net(entry: str) -> bool:
    """Whether entry is an address or range, with or without a port (not a domain)."""
    try:
        ipaddress.ip_network(split_port(entry)[0])
    except ValueError:
        return False
    return True


def _nets_by_version(nets: Iterable[str]) -> tuple[list[str], list[str]]:
    """(v4, v6) of addresses and ranges, sorted, unique; a lone address stays bare."""
    found = sorted(
        {ipaddress.ip_network(n) for n in nets}, key=lambda n: (n.version, n)
    )
    text = [(n.version, _net_text(n)) for n in found]
    return [t for v, t in text if v == 4], [t for v, t in text if v == 6]


def _ported_by_version(entries: Iterable[str]) -> tuple[list[str], list[str]]:
    """(v4, v6) nft elements `net . port` of port entries, sorted, unique."""
    found = sorted(
        {(ipaddress.ip_network(net), port) for net, port in map(split_port, entries)},
        key=lambda np: (np[0].version, np[0], np[1]),
    )
    text = [(n.version, f"{_net_text(n)} . {p}") for n, p in found]
    return [t for v, t in text if v == 4], [t for v, t in text if v == 6]


def _net_text(net: ipaddress.IPv4Network | ipaddress.IPv6Network) -> str:
    """A range as nft takes it; a lone address bare."""
    return str(net.network_address if net.prefixlen == net.max_prefixlen else net)


def _by_version(addresses: Iterable[str]) -> tuple[list[str], list[str]]:
    ips = sorted(
        {ipaddress.ip_address(a) for a in addresses}, key=lambda a: (a.version, a)
    )
    v4 = [str(a) for a in ips if a.version == 4]
    return v4, [str(a) for a in ips if a.version == 6]


def _set(name: str, kind: str, elements: list[str], interval: bool = False) -> str:
    lines = [f"type {kind}"]
    if interval:  # holds ranges
        lines.append("flags interval")
    if elements:  # nft refuses an empty `elements = { }`
        lines.append(f"elements = {{ {', '.join(elements)} }}")
    return f"\tset {name} {{\n" + "".join(f"\t\t{line}\n" for line in lines) + "\t}\n"


def _base(hook: str) -> str:
    return f"type filter hook {hook} priority filter; policy drop;"


def _chain(name: str, rules: list[str]) -> str:
    return f"\tchain {name} {{\n" + "".join(f"\t\t{r}\n" for r in rules) + "\t}\n"
