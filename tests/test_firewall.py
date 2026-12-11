"""Tests for the firewall's pure parts: allowlist composition, ruleset and dnsmasq config
text, checks of what it loaded."""

import dataclasses
import json
from pathlib import Path

import pytest

from pandora import Error, agents, docker, firewall, images
from pandora.project import Project, project_key

def test_base_allowlist_is_empty():
    assert firewall.base_allowlist() == ()


def test_compose_unions_agents_then_config_without_duplicates():
    agy = dataclasses.replace(
        agents.load("agy"), allowlist=("a.example.com", "b.example.com")
    )
    composed = firewall.compose(("github.com", "b.example.com", "1.2.3.4"), [agy])
    assert composed == ("a.example.com", "b.example.com", "github.com", "1.2.3.4")


def test_compose_denylist_wins_over_every_source():
    agy = dataclasses.replace(
        agents.load("agy"), allowlist=("a.example.com", "b.example.com")
    )
    composed = firewall.compose(
        ("github.com", "1.2.3.4"),
        [agy],
        denylist=("b.example.com", "1.2.3.4", "unused.example.com"),
    )
    assert composed == ("a.example.com", "github.com", "!1.2.3.4")


def test_compose_denied_domain_takes_out_its_subdomains_too():
    composed = firewall.compose(
        ("github.com", "api.github.com", "notgithub.com", "pypi.org"), [],
        denylist=("github.com",),
    )
    assert composed == ("notgithub.com", "pypi.org")


def test_compose_denied_subdomain_of_an_allowed_domain_is_carved_out():
    # github.com stays (and its other subdomains); docs.github.com gets no answer
    composed = firewall.compose(
        ("github.com", "docs.github.com", "pypi.org"), [],
        denylist=("docs.github.com", "x.pypi.org.example"),
    )
    assert composed == ("github.com", "pypi.org", "!docs.github.com")


def test_compose_denied_address_is_not_a_domain_suffix():
    composed = firewall.compose(("1.2.3.4", "github.com"), [], denylist=("3.4",))
    assert composed == ("1.2.3.4", "github.com")


def test_compose_denied_range_takes_out_the_addresses_and_ranges_it_covers():
    composed = firewall.compose(
        ("10.1.2.3", "10.1.0.0/16", "10.0.0.0/7", "2001:db8::1", "github.com"), [],
        denylist=("10.0.0.0/8",),
    )
    # 10.0.0.0/7 only partly denied: kept, the ruleset rejects the denied part
    assert composed == ("10.0.0.0/7", "2001:db8::1", "github.com", "!10.0.0.0/8")


def test_compose_denied_address_or_range_takes_out_its_port_entries():
    composed = firewall.compose(
        ("1.2.3.4:443", "10.1.2.3:22", "10.0.0.0/7:80", "5.6.7.8:443"), [],
        denylist=("1.2.3.4", "10.0.0.0/8"),
    )
    assert composed == ("10.0.0.0/7:80", "5.6.7.8:443", "!1.2.3.4", "!10.0.0.0/8")


def test_compose_carves_out_every_denied_address():
    # the ruleset rejects them, also when an allowed domain resolves to one
    composed = firewall.compose(
        ("203.0.113.0/24", "github.com"), [], denylist=("203.0.113.5", "198.51.100.7"),
    )
    assert composed == (
        "203.0.113.0/24", "github.com", "!203.0.113.5", "!198.51.100.7"
    )


def test_split_leaves_out_carve_outs():
    assert firewall.split(["github.com", "!docs.github.com", "1.2.3.4", "!5.6.7.8"]) == (
        ("github.com",), ("1.2.3.4",)
    )
    assert firewall.carve_outs(["github.com", "!docs.github.com", "!5.6.7.8"]) == (
        ("docs.github.com",), ("5.6.7.8",)
    )


def test_compose_includes_shipped_agent_allowlist():
    agy = agents.load("agy")
    assert firewall.compose((), [agy]) == agy.allowlist


def test_split_domains_and_addresses():
    assert firewall.split(
        ("github.com", "1.2.3.4", "2001:db8::1", "x.example.com", "10.0.0.0/8",
         "1.2.3.4:443", "[2001:db8::1]:80")
    ) == (
        ("github.com", "x.example.com"),
        ("1.2.3.4", "2001:db8::1", "10.0.0.0/8", "1.2.3.4:443", "[2001:db8::1]:80"),
    )  # fmt: skip


def ruleset() -> str:
    return firewall.ruleset(
        ["140.82.121.4", "2001:db8::1", "140.82.121.3", "140.82.121.4"]
    )


def test_ruleset_is_one_inet_table():
    text = ruleset()
    assert text.startswith("table inet pandora {\n")
    assert text.endswith("}\n")
    assert text.count("table ") == 1


def test_ruleset_sets_hold_sorted_unique_addresses():
    text = ruleset()
    assert "type ipv4_addr\n\t\telements = { 140.82.121.3, 140.82.121.4 }\n" in text
    assert "type ipv6_addr\n\t\telements = { 2001:db8::1 }\n" in text


def test_ruleset_empty_sets_have_no_elements():
    text = firewall.ruleset([])
    assert "elements" not in text
    assert "set allowed_v4 {" in text and "set allowed_v6 {" in text


def test_ruleset_ranges_go_to_their_own_interval_sets():
    # dnsmasq adds single addresses to allowed_v4/v6: no interval flag there
    text = firewall.ruleset(["10.0.0.0/8", "1.2.3.4", "2001:db8::/32"])
    assert "\tset allowed_v4 {\n\t\ttype ipv4_addr\n\t\telements = { 1.2.3.4 }\n\t}\n" in text
    assert (
        "\tset allowed_nets_v4 {\n\t\ttype ipv4_addr\n\t\tflags interval\n"
        "\t\telements = { 10.0.0.0/8 }\n\t}\n"
    ) in text
    assert "\tset allowed_v6 {\n\t\ttype ipv6_addr\n\t}\n" in text
    assert (
        "\tset allowed_nets_v6 {\n\t\ttype ipv6_addr\n\t\tflags interval\n"
        "\t\telements = { 2001:db8::/32 }\n\t}\n"
    ) in text


def test_ruleset_port_entries_go_to_their_own_sets():
    text = firewall.ruleset(
        ["10.0.0.0/8:22", "1.2.3.4:443", "1.2.3.4:80", "[2001:db8::1]:11434"]
    )
    assert (
        "\tset allowed_ports_v4 {\n\t\ttype ipv4_addr . inet_service\n\t\tflags interval\n"
        "\t\telements = { 1.2.3.4 . 80, 1.2.3.4 . 443, 10.0.0.0/8 . 22 }\n\t}\n"
    ) in text
    assert (
        "\tset allowed_ports_v6 {\n\t\ttype ipv6_addr . inet_service\n\t\tflags interval\n"
        "\t\telements = { 2001:db8::1 . 11434 }\n\t}\n"
    ) in text
    assert "\tset allowed_v4 {\n\t\ttype ipv4_addr\n\t}\n" in text  # no port-less entry


def test_ruleset_denied_addresses_and_ranges_in_interval_sets():
    text = firewall.ruleset([], denied=["203.0.113.5", "198.51.100.0/24", "2001:db8::1"])
    assert (
        "\tset denied_v4 {\n\t\ttype ipv4_addr\n\t\tflags interval\n"
        "\t\telements = { 198.51.100.0/24, 203.0.113.5 }\n\t}\n"
    ) in text
    assert (
        "\tset denied_v6 {\n\t\ttype ipv6_addr\n\t\tflags interval\n"
        "\t\telements = { 2001:db8::1 }\n\t}\n"
    ) in text


def test_ruleset_leaves_the_dns_sets_to_the_entrypoint():
    # the firewall's entrypoint adds its resolv.conf's nameservers at every start
    text = ruleset()
    assert "\tset dns_v4 {\n\t\ttype ipv4_addr\n\t}\n" in text
    assert "\tset dns_v6 {\n\t\ttype ipv6_addr\n\t}\n" in text


def output_rules(text: str) -> list[str]:
    body = text.split("chain output {\n", 1)[1].split("\t}\n", 1)[0]
    return [line.strip() for line in body.splitlines()]


def test_ruleset_output_chain_order():
    reject = "reject with icmpx type admin-prohibited"
    assert output_rules(ruleset()) == [
        "type filter hook output priority filter; policy drop;",
        'oif "lo" accept',
        "ct state established,related accept",
        # upstream DNS for the firewall's dnsmasq (root) only: the agent resolves through it
        "meta skuid 0 ip daddr @dns_v4 udp dport 53 accept",
        "meta skuid 0 ip daddr @dns_v4 tcp dport 53 accept",
        "meta skuid 0 ip6 daddr @dns_v6 udp dport 53 accept",
        "meta skuid 0 ip6 daddr @dns_v6 tcp dport 53 accept",
        # denied before the allowed sets: deny wins, also over dnsmasq's answers
        f"ip daddr @denied_v4 {reject}",
        f"ip6 daddr @denied_v6 {reject}",
        "ip daddr @allowed_v4 accept",
        "ip6 daddr @allowed_v6 accept",
        "ip daddr @allowed_nets_v4 accept",
        "ip6 daddr @allowed_nets_v6 accept",
        "meta l4proto { tcp, udp } ip daddr . th dport @allowed_ports_v4 accept",
        "meta l4proto { tcp, udp } ip6 daddr . th dport @allowed_ports_v6 accept",
        f'log group {firewall.LOG_GROUP} prefix "pandora blocked: "',
        reject,
    ]


def test_ruleset_input_and_forward_chains():
    text = ruleset()
    assert (
        "\tchain input {\n"
        "\t\ttype filter hook input priority filter; policy drop;\n"
        '\t\tiif "lo" accept\n'
        "\t\tct state established,related accept\n"
        "\t}\n"
    ) in text
    assert (
        "\tchain forward {\n"
        "\t\ttype filter hook forward priority filter; policy drop;\n"
        "\t}\n"
    ) in text


# `nft -j list ruleset` checks

META = {"metainfo": {"version": "1.0.9", "release_name": "x", "json_schema_version": 1}}
OTHER = [
    {"table": {"family": "ip", "name": "filter", "handle": 1}},
    {"chain": {"family": "ip", "table": "filter", "name": "OUTPUT", "handle": 1,
               "type": "filter", "hook": "output", "prio": 0, "policy": "accept"}},
]  # fmt: skip


def dns_set(name: str, elems: list[str]) -> dict:
    kind = "ipv4_addr" if name == "dns_v4" else "ipv6_addr"
    body = {
        "family": "inet",
        "name": name,
        "table": "pandora",
        "type": kind,
        "handle": 3,
    }
    return {
        "set": body | ({"elem": elems} if elems else {})
    }  # nft -j omits an empty elem


def pandora_table(
    policy: str = "drop",
    chains=("output", "input", "forward"),
    dns=(["10.2.0.1"], ["fd00::53"]),
) -> list[dict]:
    objs: list[dict] = [{"table": {"family": "inet", "name": "pandora", "handle": 9}}]
    objs += [dns_set("dns_v4", dns[0]), dns_set("dns_v6", dns[1])]
    for name in chains:
        objs.append({"chain": {"family": "inet", "table": "pandora", "name": name,
                               "handle": 1, "type": "filter", "hook": name, "prio": 0,
                               "policy": policy}})  # fmt: skip
    objs.append({"rule": {"family": "inet", "table": "pandora", "chain": "output",
                          "handle": 5, "expr": []}})  # fmt: skip
    return objs


def listing(*objs: dict) -> dict:
    return {"nftables": [META, *objs]}


NS = ("10.2.0.1", "fd00::53")  # the firewall's resolv.conf


def test_loaded_is_pandora_table_with_the_nameservers():
    firewall.check_loaded(listing(*pandora_table()), NS)


def test_loaded_accepts_nameservers_of_one_family():
    firewall.check_loaded(listing(*pandora_table(dns=(["10.2.0.1"], []))), NS[:1])


def test_loaded_refuses_other_tables():
    with pytest.raises(Error, match="other tables"):
        firewall.check_loaded(listing(*OTHER, *pandora_table()), NS)


def test_loaded_refuses_missing_pandora_table():
    with pytest.raises(Error, match="missing chain output"):
        firewall.check_loaded(listing(), NS)


def test_loaded_refuses_missing_chain():
    with pytest.raises(Error, match="missing chain forward"):
        firewall.check_loaded(listing(*pandora_table(chains=("output", "input"))), NS)


def test_loaded_refuses_accept_policy():
    with pytest.raises(Error, match="chain output: hook output, policy accept"):
        firewall.check_loaded(listing(*pandora_table(policy="accept")), NS)


def test_loaded_refuses_dns_other_than_the_nameservers():
    with pytest.raises(
        Error, match=r"DNS set dns_v4 holds 1\.1\.1\.1, /etc/pandora/upstream\.conf has 10"
    ):
        firewall.check_loaded(
            listing(*pandora_table(dns=(["1.1.1.1"], ["fd00::53"]))), NS
        )


# dnsmasq: the agent's resolver


def test_dnsmasq_conf_forwards_and_adds_only_allowlisted_domains():
    conf = firewall.dnsmasq_conf(["github.com", "pypi.org"])
    lines = [line for line in conf.splitlines() if line and not line.startswith("#")]
    assert lines == [
        "listen-address=127.0.0.1",
        "bind-interfaces",
        "no-hosts",
        # upstream servers per domain only, written by the entrypoint: no default upstream
        "no-resolv",
        f"servers-file={firewall.SERVERS}",
        "user=root",
        "group",
        "pid-file",
        "log-facility=-",
        "nftset=/github.com/4#inet#pandora#allowed_v4,6#inet#pandora#allowed_v6",
        "nftset=/pypi.org/4#inet#pandora#allowed_v4,6#inet#pandora#allowed_v6",
    ]


def test_dnsmasq_conf_gives_carve_outs_no_answer():
    # local= beats the allowed parent's server= line: the more specific domain wins
    conf = firewall.dnsmasq_conf(["github.com"], ["docs.github.com"])
    assert conf.endswith(
        "nftset=/github.com/4#inet#pandora#allowed_v4,6#inet#pandora#allowed_v6\n"
        "local=/docs.github.com/\n"
    )


def test_dnsmasq_conf_without_domains_answers_nothing():
    conf = firewall.dnsmasq_conf([])
    assert "no-resolv\n" in conf and "nftset=" not in conf


@pytest.mark.parametrize("domain", ["a/b.com", "a.com\nserver=/#/1.1.1.1", "#", ""])
def test_dnsmasq_conf_refuses_what_is_not_a_domain(domain):
    with pytest.raises(Error, match="not a domain name"):
        firewall.dnsmasq_conf([domain])
    with pytest.raises(Error, match="not a domain name"):
        firewall.dnsmasq_conf([], [domain])


def test_resolver_is_the_local_dnsmasq():
    firewall.check_resolver("# written by pandora-firewall\nnameserver 127.0.0.1\n")


@pytest.mark.parametrize("text", ["nameserver 10.2.0.1\n", "nameserver 127.0.0.1\nnameserver 10.2.0.1\n"])
def test_resolver_refuses_another_nameserver(text):
    with pytest.raises(Error, match="resolv.conf"):
        firewall.check_resolver(text)


def test_nameservers_from_resolv_conf():
    text = (
        "# Generated by Docker Engine.\n"
        "nameserver 192.168.65.7\n"
        "search lan\n"
        "  nameserver   fd00::53  \n"
        "options ndots:0\n"
        "#nameserver 9.9.9.9\n"
    )
    assert firewall.nameservers(text) == ("192.168.65.7", "fd00::53")


@pytest.mark.parametrize("text", ["", "search lan\n", "nameserver not-an-ip\n"])
def test_nameservers_refuses_none_or_malformed(text):
    with pytest.raises(Error, match="resolv.conf"):
        firewall.nameservers(text)


# The firewall container: run argv, load sequence (docker faked)


def project() -> Project:
    path = Path("/home/u/code/proj")
    key = project_key(path)
    return Project(main_worktree=path, here=path, key=key, state_dir=Path("/s") / key)


def test_create_argv():
    p = project()
    argv = [
        "docker", "create", "--name", p.firewall,
        "--label", f"pandora.project={p.main_worktree}",
        "--label", "pandora.role=firewall",
        "--cap-drop", "ALL", "--cap-add", "NET_ADMIN", "--cap-add", "NET_BIND_SERVICE",
        "--security-opt", "no-new-privileges", "--init",
    ]  # fmt: skip
    # the allowlist as composed, not its addresses: a CDN's rotation forces no recreate
    hashed = docker.config_hash([*argv, "pandora-fw:1"], "sha256:1", "github.com")
    assert firewall.create_argv(p, "pandora-fw:1", "sha256:1", ["github.com"]) == [
        *argv, "--label", f"pandora.config-hash={hashed}", "pandora-fw:1",
    ]  # fmt: skip


def test_create_argv_hash_changes_with_the_allowlist():
    def argv(allowlist):
        return firewall.create_argv(project(), "pandora-fw:1", "sha256:1", allowlist)

    assert argv(["github.com"]) != argv(["github.com", "pypi.org"])


def test_entrypoint_loads_the_copied_ruleset_then_logs_its_log_group():
    d = images.data_dir() / "images" / "firewall"
    assert 'ENTRYPOINT ["pandora-firewall"]' in (d / "Dockerfile").read_text()
    script = (d / "pandora-firewall").read_text()
    assert firewall.RULES in script
    assert firewall.DNSMASQ_CONF in script and firewall.UPSTREAM in script
    assert firewall.SERVERS in script
    assert f"nflog:{firewall.LOG_GROUP}" in script
    assert firewall.BLOCKED_LOG in script


class FakeDocker:
    """Stands in for pandora.docker: records calls; once started, nft lists our table."""

    def __init__(self, monkeypatch, exits: bool = False):
        self.calls: list[str] = []
        self.started = False
        self.exits = exits  # the entrypoint fails: the container is not running
        for name in ("run", "exec_in", "remove", "inspect_container", "logs"):
            monkeypatch.setattr(firewall.docker, name, getattr(self, name))

    def run(self, argv):
        self.calls.append(" ".join(argv))
        self.started |= argv[1] == "start"
        return ""

    def remove(self, container):
        self.calls.append(f"remove {container}")

    def inspect_container(self, name):
        return {"State": {"Running": self.started and not self.exits}}

    def logs(self, container):
        return "pandora-firewall: no nameserver in /etc/resolv.conf"

    def exec_in(self, container, argv, *, user="agent", stdin=None):
        assert user == "root" and self.started
        self.calls.append("exec " + " ".join(argv))
        if argv == ["nft", "-j", "list", "ruleset"]:
            return json.dumps(listing(*pandora_table(dns=(["10.2.0.1"], []))))
        if argv == ["cat", firewall.UPSTREAM]:
            return "nameserver 10.2.0.1\n"
        if argv == ["cat", "/etc/resolv.conf"]:
            return "nameserver 127.0.0.1\n"
        raise AssertionError(argv)


def project_in(tmp_path) -> Project:
    return dataclasses.replace(project(), state_dir=tmp_path / "state")


CHECKS = ["exec nft -j list ruleset", f"exec cat {firewall.UPSTREAM}",
          "exec cat /etc/resolv.conf"]  # fmt: skip


def test_start_creates_copies_the_rules_and_resolver_config_in_starts_and_checks(
    monkeypatch, tmp_path
):
    fake = FakeDocker(monkeypatch)
    p = project_in(tmp_path)
    allowlist = ["api.github.com", "1.2.3.4", "10.0.0.0/8", "!x.api.github.com", "!5.6.7.8"]
    firewall.start(p, allowlist, "pandora-fw:1", "sha256:1")
    rules = p.state_dir / "firewall.nft"
    conf = p.state_dir / "dnsmasq.conf"
    # no lookups on the host: the address entries go in the ruleset, domains to dnsmasq
    assert rules.read_text() == firewall.ruleset(["1.2.3.4", "10.0.0.0/8"], ["5.6.7.8"])
    assert conf.read_text() == firewall.dnsmasq_conf(
        ["api.github.com"], ["x.api.github.com"]
    )
    assert fake.calls == [
        " ".join(firewall.create_argv(p, "pandora-fw:1", "sha256:1", allowlist)),
        f"docker cp {rules} {p.firewall}:{firewall.RULES}",
        f"docker cp {conf} {p.firewall}:{firewall.DNSMASQ_CONF}",
        f"docker start {p.firewall}",
        *CHECKS,
    ]


def test_start_checks_the_domains_before_creating_the_container(monkeypatch, tmp_path):
    fake = FakeDocker(monkeypatch)
    with pytest.raises(Error, match="not a domain name"):
        firewall.start(project_in(tmp_path), ["a/b"], "pandora-fw:1", "sha256:1")
    assert fake.calls == []


def test_start_removes_a_firewall_that_exits(monkeypatch, tmp_path):
    fake = FakeDocker(monkeypatch, exits=True)
    p = project_in(tmp_path)
    with pytest.raises(
        Error, match="the firewall exited: pandora-firewall: no nameserver"
    ):
        firewall.start(p, [], "pandora-fw:1", "sha256:1")
    assert fake.calls[-1] == f"remove {p.firewall}"


def test_start_checked_starts_an_existing_firewall_and_checks_it(monkeypatch):
    fake = FakeDocker(monkeypatch)
    p = project()
    firewall.start_checked(p)
    assert fake.calls == [f"docker start {p.firewall}", *CHECKS]


def test_start_checked_stops_a_failing_firewall_and_keeps_it(monkeypatch):
    fake = FakeDocker(monkeypatch)
    monkeypatch.setattr(
        firewall, "check_loaded", lambda *a: (_ for _ in ()).throw(Error("bad rules"))
    )
    p = project()
    with pytest.raises(Error, match="bad rules"):
        firewall.start_checked(p)
    assert fake.calls[-1] == f"docker stop {p.firewall}"
