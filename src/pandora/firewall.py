"""The firewall's pure parts: what it allows, its nftables ruleset, and checks of what nft lists.

The allowlist is Pandora's base list (empty), each installed agent's and the merged config's.
The ruleset is one `table inet pandora`: output allows loopback, replies, DNS to the
firewall's nameservers and the allowed addresses, rejects private ranges (even allowlisted
ones) and logs then rejects the rest; input and forward drop.
start() creates the firewall container, copies the ruleset in and starts it: its entrypoint
loads the ruleset at every container start (a stopped netns loses its rules), adding that
start's resolv.conf nameservers to the DNS sets in the same transaction. check_loaded then
verifies `nft -j list ruleset`. start_checked() restarts an existing one, with the same checks.
Host lookups: domains resolve once, on the host, when the firewall is created.
"""

import ipaddress
import json
import socket
import time
from collections.abc import Iterable
from importlib.resources import files
from typing import Any

from pandora import Error, docker
from pandora.agents import Agent, parse_allowlist
from pandora.project import Project

TABLE = "pandora"
LOG_GROUP = 1  # nflog group the firewall's blocked-packet reader listens on
BLOCKED_LOG = "/var/log/pandora/blocked.log"  # in the firewall container; its entrypoint writes it
RULES = (
    "/etc/pandora/firewall.nft"  # in the firewall container; its entrypoint loads it
)
LOAD_POLLS, LOAD_POLL_SECONDS = 100, 0.05  # wait for the entrypoint to load the ruleset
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


def ruleset(addresses: Iterable[str]) -> str:
    """The nftables ruleset allowing addresses (resolved allowlist); DNS goes to the sets
    dns_v4/dns_v6, which the firewall's entrypoint fills from its resolv.conf."""
    v4, v6 = _by_version(addresses)
    replies = "ct state established,related accept"
    output = [
        _base("output"),
        'oif "lo" accept',
        replies,
        *(
            f"{family} daddr @dns_{version} {proto} dport 53 accept"
            for family, version in (("ip", "v4"), ("ip6", "v6"))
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
            _set("dns_v4", "ipv4_addr", []),
            _set("dns_v6", "ipv6_addr", []),
            _chain("output", output),
            _chain("input", input_),
            _chain("forward", [_base("forward")]),  # nothing in the netns should route
            "}\n",
        ]
    )


def create_argv(
    project: Project, image: str, image_id: str, allowlist: Iterable[str]
) -> list[str]:
    """`docker create` of the firewall container on Docker's default bridge; only it has
    NET_ADMIN. Its config hash covers allowlist (composed) as well as image_id."""
    argv = [
        "docker", "create", "--name", project.firewall,
        "--label", f"{docker.PROJECT_LABEL}={project.main_worktree}",
        "--label", "pandora.role=firewall",
        "--cap-drop", "ALL", "--cap-add", "NET_ADMIN",
        "--security-opt", "no-new-privileges", "--init",
    ]  # fmt: skip
    # the entries, not their resolved addresses: a CDN's rotation must not force a recreate
    return [*argv, *docker.hash_label([*argv, image], image_id, *allowlist), image]


def start(
    project: Project, allowlist: Iterable[str], image: str, image_id: str
) -> None:
    """Create the firewall container from image (ID image_id) with the ruleset for allowlist
    (composed) in it, start it and check what its entrypoint loaded; on any failure, remove
    the container."""
    allowlist = list(allowlist)
    rules = project.state_dir / "firewall.nft"
    text = ruleset(
        allowed_addresses(allowlist)
    )  # before the container: nothing to clean up
    rules.parent.mkdir(parents=True, exist_ok=True)
    rules.write_text(text)
    docker.run(create_argv(project, image, image_id, allowlist))
    try:
        docker.run(["docker", "cp", str(rules), f"{project.firewall}:{RULES}"])
        _start_and_check(project)
    except Error:
        docker.remove(project.firewall)
        raise


def start_checked(project: Project) -> None:
    """Start the existing firewall (its entrypoint reloads the ruleset copied in at create)
    and check what it loaded; on failure, stop it: no agent may join an unchecked netns."""
    try:
        _start_and_check(project)
    except Error:
        docker.run(["docker", "stop", project.firewall])
        raise


def _start_and_check(project: Project) -> None:
    docker.run(["docker", "start", project.firewall])
    listing = _wait_loaded(project.firewall)
    resolv_conf = docker.exec_in(
        project.firewall, ["cat", "/etc/resolv.conf"], user="root"
    )
    check_loaded(listing, nameservers(resolv_conf))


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


def check_loaded(listing: dict[str, Any], nameservers: Iterable[str]) -> None:
    """listing must hold only Pandora's table: base chains that drop by default, and DNS sets
    holding exactly the nameservers."""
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
    sets = {b["name"]: b.get("elem", []) for o in objects if (b := o.get("set"))}
    for name, want in zip(("dns_v4", "dns_v6"), _by_version(nameservers), strict=True):
        have = sorted(str(e) for e in sets.get(name, []))
        if have != want:
            raise Error(
                f"loading the firewall: DNS set {name} holds {', '.join(have) or 'nothing'}, "
                f"resolv.conf has {', '.join(want) or 'nothing'}"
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


def _set(name: str, kind: str, elements: list[str]) -> str:
    lines = [f"type {kind}"]
    if elements:  # nft refuses an empty `elements = { }`
        lines.append(f"elements = {{ {', '.join(elements)} }}")
    return f"\tset {name} {{\n" + "".join(f"\t\t{line}\n" for line in lines) + "\t}\n"


def _base(hook: str) -> str:
    return f"type filter hook {hook} priority filter; policy drop;"


def _chain(name: str, rules: list[str]) -> str:
    return f"\tchain {name} {{\n" + "".join(f"\t\t{r}\n" for r in rules) + "\t}\n"
