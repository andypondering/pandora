"""The firewall's pure parts: what it allows, its nftables ruleset, and checks of what nft lists.

The allowlist is pandora's base list (empty), each installed agent's and the merged config's.
The ruleset is one `table inet pandora` loaded atomically in the firewall container: output allows
loopback, replies, DNS to the firewall's nameservers and the allowed addresses, rejects private
ranges (even allowlisted ones) and logs then rejects the rest; input and forward drop.
check_start/check_loaded verify `nft -j list ruleset` before and after loading it.
start() runs the firewall container and loads the ruleset into it from the host.
Host lookups: domains resolve once, on the host, when the firewall loads.
"""

import ipaddress
import json
import socket
from collections.abc import Iterable
from importlib.resources import files
from typing import Any

from pandora import Error, docker
from pandora.agents import Agent, parse_allowlist
from pandora.project import Project

TABLE = "pandora"
LOG_GROUP = 1  # nflog group the firewall's blocked-packet reader listens on
BLOCKED_LOG = "/var/log/pandora/blocked.log"  # in the firewall container; its Dockerfile writes it
CHAINS = ("output", "input", "forward")  # each hooks the netfilter hook of its name
PRIVATE_V4 = (
    "10.0.0.0/8",
    "100.64.0.0/10",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.168.0.0/16",
)
PRIVATE_V6 = ("fc00::/7", "fe80::/10")
REJECT = "reject with icmpx type admin-prohibited"


def base_allowlist() -> tuple[str, ...]:
    return parse_allowlist(
        (files("pandora") / "data" / "firewall" / "allowlist").read_text()
    )


def compose(
    config_allowlist: Iterable[str], installed: Iterable[Agent]
) -> tuple[str, ...]:
    """The firewall's allowlist: base, then each installed agent's, then the config's."""
    entries = [*base_allowlist()]
    for agent in installed:
        entries += agent.allowlist
    entries += config_allowlist
    return tuple(dict.fromkeys(entries))


def split(entries: Iterable[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(domains, IP addresses) of allowlist entries, each in order."""
    domains: list[str] = []
    ips: list[str] = []
    for e in entries:
        (ips if _is_ip(e) else domains).append(e)
    return tuple(domains), tuple(ips)


def allowed_addresses(entries: Iterable[str]) -> tuple[str, ...]:
    """The allowlist's IP addresses, then its domains' resolved ones."""
    domains, ips = split(entries)
    return tuple(dict.fromkeys(ips + resolve(domains)))


def resolve(domains: Iterable[str]) -> tuple[str, ...]:
    """Every IPv4 and IPv6 address of each domain; refuses one that does not resolve."""
    found: list[str] = []
    for domain in domains:
        try:
            infos = socket.getaddrinfo(domain, None, proto=socket.IPPROTO_TCP)
        except (socket.gaierror, UnicodeError) as e:
            raise Error(f"firewall: cannot resolve {domain}: {e}") from e
        found += (str(info[4][0]) for info in infos)
    return tuple(dict.fromkeys(found))


def nameservers(resolv_conf: str) -> tuple[str, ...]:
    """The nameservers of a resolv.conf (the firewall's), the only DNS the agent may reach."""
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


def ruleset(addresses: Iterable[str], nameservers: Iterable[str]) -> str:
    """The nftables ruleset allowing addresses (resolved allowlist) and DNS to nameservers."""
    nameservers = list(nameservers)
    if not nameservers:
        raise Error("no nameserver to allow DNS to")
    v4, v6 = _by_version(addresses)
    replies = "ct state established,related accept"
    output = [
        _base("output"),
        'oif "lo" accept',
        replies,
        *(
            f"{_family(ns)} daddr {ns} {proto} dport 53 accept"
            for ns in nameservers
            for proto in ("udp", "tcp")
        ),
        # before the allowed sets: an allowlisted private address stays rejected (TODO)
        f"ip daddr {{ {', '.join(PRIVATE_V4)} }} {REJECT}",
        f"ip6 daddr {{ {', '.join(PRIVATE_V6)} }} {REJECT}",
        "ip daddr @allowed_v4 accept",
        "ip6 daddr @allowed_v6 accept",
        f'log group {LOG_GROUP} prefix "pandora blocked: "',
        REJECT,
    ]
    input_ = [_base("input"), 'iif "lo" accept', replies]
    return "".join(
        [
            f"table inet {TABLE} {{\n",
            _set("allowed_v4", "ipv4_addr", v4),
            _set("allowed_v6", "ipv6_addr", v6),
            _chain("output", output),
            _chain("input", input_),
            _chain("forward", [_base("forward")]),  # nothing in the netns should route
            "}\n",
        ]
    )


def run_argv(project: Project, image: str) -> list[str]:
    """`docker run` of the firewall container on Docker's default bridge; only it has NET_ADMIN."""
    return [
        "docker", "run", "-d", "--name", project.firewall,
        "--label", f"{docker.PROJECT_LABEL}={project.main_worktree}",
        "--label", "pandora.role=firewall",
        "--cap-drop", "ALL", "--cap-add", "NET_ADMIN",
        "--security-opt", "no-new-privileges", "--init",
        image,
    ]  # fmt: skip


def start(project: Project, allowlist: Iterable[str], image: str) -> None:
    """Run the firewall container and load the ruleset for allowlist (composed); on any
    failure, remove the container."""
    addresses = allowed_addresses(
        allowlist
    )  # before the container: nothing to clean up
    docker.run(run_argv(project, image))
    try:
        load(project.firewall, addresses)
    except Error:
        docker.remove(project.firewall)
        raise


def load(container: str, addresses: Iterable[str]) -> None:
    """Load the ruleset into the running firewall container, checking nft's ruleset before
    and after."""
    before = _list_ruleset(container)
    check_start(before)
    resolv_conf = docker.exec_in(container, ["cat", "/etc/resolv.conf"], user="root")
    text = ruleset(addresses, nameservers(resolv_conf))
    docker.exec_in(container, ["nft", "-f", "-"], user="root", stdin=text)
    check_loaded(before, _list_ruleset(container))


def _list_ruleset(container: str) -> dict[str, Any]:
    return json.loads(
        docker.exec_in(container, ["nft", "-j", "list", "ruleset"], user="root")
    )


def check_start(listing: dict[str, Any]) -> None:
    """Refuse a firewall whose netns already has rules: pandora's must be the only ones."""
    if _objects(listing):
        raise Error(
            "the firewall container's ruleset is not empty before loading pandora's"
        )


def check_loaded(start: dict[str, Any], after: dict[str, Any]) -> None:
    """after must be start plus pandora's table, whose base chains drop by default."""
    ours = [o for o in _objects(after) if _table_of(o) == ("inet", TABLE)]
    others = [o for o in _objects(after) if _table_of(o) != ("inet", TABLE)]
    if others != _objects(start):
        raise Error("loading the firewall: other tables changed")
    chains = {c["name"]: c for o in ours if (c := o.get("chain"))}
    for name in CHAINS:
        chain = chains.get(name)
        if chain is None:
            raise Error(f"loading the firewall: missing chain {name}")
        if chain.get("hook") != name or chain.get("policy") != "drop":
            raise Error(
                f"loading the firewall: chain {name}: "
                f"hook {chain.get('hook')}, policy {chain.get('policy')}"
            )


def _objects(listing: dict[str, Any]) -> list[dict[str, Any]]:
    return [o for o in listing.get("nftables", []) if "metainfo" not in o]


def _table_of(obj: dict[str, Any]) -> tuple[str, str]:
    kind, body = next(iter(obj.items()))
    return body.get("family", ""), body["name"] if kind == "table" else body.get(
        "table", ""
    )


def _is_ip(entry: str) -> bool:
    try:
        ipaddress.ip_address(entry)
    except ValueError:
        return False
    return True


def _by_version(addresses: Iterable[str]) -> tuple[list[str], list[str]]:
    ips = sorted(
        {ipaddress.ip_address(a) for a in addresses}, key=lambda a: (a.version, a)
    )
    return [str(a) for a in ips if a.version == 4], [
        str(a) for a in ips if a.version == 6
    ]


def _family(address: str) -> str:
    return "ip" if ipaddress.ip_address(address).version == 4 else "ip6"


def _set(name: str, kind: str, elements: list[str]) -> str:
    lines = [f"type {kind}"]
    if elements:  # nft refuses an empty `elements = { }`
        lines.append(f"elements = {{ {', '.join(elements)} }}")
    return f"\tset {name} {{\n" + "".join(f"\t\t{line}\n" for line in lines) + "\t}\n"


def _base(hook: str) -> str:
    return f"type filter hook {hook} priority filter; policy drop;"


def _chain(name: str, rules: list[str]) -> str:
    return f"\tchain {name} {{\n" + "".join(f"\t\t{r}\n" for r in rules) + "\t}\n"
