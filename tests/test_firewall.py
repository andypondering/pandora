"""Tests for the firewall's pure parts: allowlist composition, ruleset and dnsmasq config
text, checks of what it loaded."""

import dataclasses
import json
import re
import subprocess
from pathlib import Path

import pytest

from pandora import Error, activity, agents, containers, docker, firewall, images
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


def test_compose_marks_private_dns_domains_last():
    composed = firewall.compose(
        ("github.com",), [], denylist=("docs.github.com",), private_dns=("corp.example.com",)
    )
    assert composed == ("github.com", "!docs.github.com", "~corp.example.com")


def test_compose_denied_domain_takes_out_its_subdomains_too():
    composed = firewall.compose(
        ("github.com", "api.github.com", "notgithub.com", "pypi.org"),
        [],
        denylist=("github.com",),
    )
    assert composed == ("notgithub.com", "pypi.org")


def test_compose_denied_subdomain_of_an_allowed_domain_is_carved_out():
    # github.com stays (and its other subdomains); docs.github.com gets no answer
    composed = firewall.compose(
        ("github.com", "docs.github.com", "pypi.org"),
        [],
        denylist=("docs.github.com", "x.pypi.org.example"),
    )
    assert composed == ("github.com", "pypi.org", "!docs.github.com")


def test_compose_denied_address_is_not_a_domain_suffix():
    composed = firewall.compose(("1.2.3.4", "github.com"), [], denylist=("3.4",))
    assert composed == ("1.2.3.4", "github.com")


def test_compose_denied_range_takes_out_the_addresses_and_ranges_it_covers():
    composed = firewall.compose(
        ("10.1.2.3", "10.1.0.0/16", "10.0.0.0/7", "2001:db8::1", "github.com"),
        [],
        denylist=("10.0.0.0/8",),
    )
    # 10.0.0.0/7 only partly denied: kept, the ruleset rejects the denied part
    assert composed == ("10.0.0.0/7", "2001:db8::1", "github.com", "!10.0.0.0/8")


def test_compose_denied_address_or_range_takes_out_its_port_entries():
    composed = firewall.compose(
        ("1.2.3.4:443", "10.1.2.3:22", "10.0.0.0/7:80", "5.6.7.8:443"),
        [],
        denylist=("1.2.3.4", "10.0.0.0/8"),
    )
    assert composed == ("10.0.0.0/7:80", "5.6.7.8:443", "!1.2.3.4", "!10.0.0.0/8")


def test_compose_carves_out_every_denied_address():
    # the ruleset rejects them, also when an allowed domain resolves to one
    composed = firewall.compose(
        ("203.0.113.0/24", "github.com"),
        [],
        denylist=("203.0.113.5", "198.51.100.7"),
    )
    assert composed == ("203.0.113.0/24", "github.com", "!203.0.113.5", "!198.51.100.7")


def test_compose_denied_host_gateway_takes_out_its_port_entries():
    composed = firewall.compose(
        ("host-gateway", "host-gateway:11434", "1.2.3.4"),
        [],
        denylist=("host-gateway",),
    )
    assert composed == ("1.2.3.4",)


def test_split_leaves_out_carve_outs():
    assert firewall.split(
        ["github.com", "!docs.github.com", "1.2.3.4", "!5.6.7.8"]
    ) == (("github.com",), ("1.2.3.4",))
    assert firewall.carve_outs(["github.com", "!docs.github.com", "!5.6.7.8"]) == (
        ("docs.github.com",),
        ("5.6.7.8",),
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


def test_split_puts_host_gateway_with_the_addresses():
    assert firewall.split(("github.com", "host-gateway", "host-gateway:11434")) == (
        ("github.com",),
        ("host-gateway", "host-gateway:11434"),
    )


def ruleset() -> str:
    """The ruleset for a few IPv4 and IPv6 addresses, one listed twice."""
    return firewall.ruleset(
        ["140.82.121.4", "2001:db8::1", "140.82.121.3", "140.82.121.4"]
    )


def test_ruleset_is_one_inet_table():
    text = ruleset()
    assert text.startswith("table inet pandora {\n")
    assert text.endswith("}\n")
    assert text.count("table ") == 1


def test_ruleset_sets_hold_sorted_unique_addresses():
    # listed addresses go to the interval sets: the resolved sets hold dnsmasq's answers only
    text = ruleset()
    assert (
        "\tset allowed_nets_v4 {\n\t\ttype ipv4_addr\n\t\tflags interval\n"
        "\t\telements = { 140.82.121.3, 140.82.121.4 }\n\t}\n"
    ) in text
    assert (
        "\tset allowed_nets_v6 {\n\t\ttype ipv6_addr\n\t\tflags interval\n"
        "\t\telements = { 2001:db8::1 }\n\t}\n"
    ) in text
    assert "\tset resolved_v4 {\n\t\ttype ipv4_addr\n\t}\n" in text
    assert "\tset resolved_v6 {\n\t\ttype ipv6_addr\n\t}\n" in text


def test_ruleset_empty_sets_have_no_elements():
    text = firewall.ruleset([])
    assert "elements" not in text
    assert "set resolved_v4 {" in text and "set resolved_v6 {" in text


def test_ruleset_ranges_go_to_their_own_interval_sets():
    # dnsmasq adds single addresses to resolved_v4/v6: no interval flag there
    text = firewall.ruleset(["10.0.0.0/8", "1.2.3.4", "2001:db8::/32"])
    assert (
        "\tset allowed_nets_v4 {\n\t\ttype ipv4_addr\n\t\tflags interval\n"
        "\t\telements = { 1.2.3.4, 10.0.0.0/8 }\n\t}\n"
    ) in text
    assert "\tset resolved_v6 {\n\t\ttype ipv6_addr\n\t}\n" in text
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
    assert (
        "\tset allowed_nets_v4 {\n\t\ttype ipv4_addr\n\t\tflags interval\n\t}\n" in text
    )


def test_ruleset_denied_addresses_and_ranges_in_interval_sets():
    text = firewall.ruleset(
        [], denied=["203.0.113.5", "198.51.100.0/24", "2001:db8::1"]
    )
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


def test_ruleset_leaves_the_host_sets_to_the_entrypoint():
    # the entrypoint adds host.docker.internal's addresses (from /etc/hosts) at every start
    text = firewall.ruleset(["host-gateway:11434", "host-gateway:8000"])
    assert "\tset host_v4 {\n\t\ttype ipv4_addr\n\t}\n" in text
    assert "\tset host_v6 {\n\t\ttype ipv6_addr\n\t}\n" in text
    assert (
        "\tset host_ports {\n\t\ttype inet_service\n\t\telements = { 8000, 11434 }\n\t}\n"
    ) in text
    assert "\tset host_v4 {" in ruleset()  # always: the entrypoint fills it


def output_rules(text: str) -> list[str]:
    """The output chain's lines in ruleset `text`, stripped."""
    body = text.split("chain output {\n", 1)[1].split("\t}\n", 1)[0]
    return [line.strip() for line in body.splitlines()]


REJECT = "reject with icmpx type admin-prohibited"
DENIED_RULES = [
    f"ip daddr @denied_v4 log group {firewall.LOG_GROUPS['denied']} {REJECT}",
    f"ip6 daddr @denied_v6 log group {firewall.LOG_GROUPS['denied']} {REJECT}",
]


def allow_rules(match: str) -> list[str]:
    return [
        f"meta skuid != 0 {match} ct state new log group {firewall.LOG_GROUPS['allowed']}",
        f"{match} accept",
    ]


DNS_AND_DENIED = [
    "ct state established,related accept",
    # upstream DNS for the firewall's dnsmasq (root) only: the agent resolves through it
    "meta skuid 0 ip daddr @dns_v4 udp dport 53 accept",
    "meta skuid 0 ip daddr @dns_v4 tcp dport 53 accept",
    "meta skuid 0 ip6 daddr @dns_v6 udp dport 53 accept",
    "meta skuid 0 ip6 daddr @dns_v6 tcp dport 53 accept",
    # denied before the allowed sets: deny wins, also over dnsmasq's answers
    *DENIED_RULES,
    # listed entries before the resolved sets: a listed address wins over the hostname check
    *allow_rules("ip daddr @allowed_nets_v4"),
    *allow_rules("ip6 daddr @allowed_nets_v6"),
    *allow_rules("meta l4proto { tcp, udp } ip daddr . th dport @allowed_ports_v4"),
    *allow_rules("meta l4proto { tcp, udp } ip6 daddr . th dport @allowed_ports_v6"),
]
LOG_AND_REJECT = [f"log group {firewall.LOG_GROUPS['blocked']}", REJECT]


def test_ruleset_output_chain_order():
    assert output_rules(ruleset()) == [
        "type filter hook output priority filter; policy drop;",
        'oif "lo" accept',
        *DNS_AND_DENIED,
        *allow_rules("ip daddr @resolved_v4"),
        *allow_rules("ip6 daddr @resolved_v6"),
        *LOG_AND_REJECT,
    ]


HOST_PORTS = [
    *allow_rules("meta l4proto { tcp, udp } ip daddr @host_v4 th dport @host_ports"),
    *allow_rules("meta l4proto { tcp, udp } ip6 daddr @host_v6 th dport @host_ports"),
]
HOST_ALL = [*allow_rules("ip daddr @host_v4"), *allow_rules("ip6 daddr @host_v6")]


@pytest.mark.parametrize(
    ("entries", "rules"),
    [
        (["host-gateway:11434"], HOST_PORTS),
        (["host-gateway"], HOST_ALL),
        (["host-gateway", "host-gateway:11434"], HOST_ALL + HOST_PORTS),
    ],
)
def test_ruleset_host_gateway_after_the_listed_entries(entries, rules):
    assert output_rules(firewall.ruleset(entries)) == [
        "type filter hook output priority filter; policy drop;",
        'oif "lo" accept',
        *DNS_AND_DENIED,
        *rules,
        *allow_rules("ip daddr @resolved_v4"),
        *allow_rules("ip6 daddr @resolved_v6"),
        *LOG_AND_REJECT,
    ]


def test_ruleset_hostname_check_leaves_the_host_to_its_address_rules():
    text = firewall.ruleset(["host-gateway", "host-gateway:80"], check_hostnames=True)
    body = text.split("chain nat_output {\n", 1)[1].split("\t}\n", 1)[0]
    rules = [line.strip() for line in body.splitlines()]
    i = rules.index("meta l4proto tcp ip6 daddr . th dport @allowed_ports_v6 return")
    assert rules[i + 1 : i + 5] == [
        "ip daddr @host_v4 return",
        "ip6 daddr @host_v6 return",
        "meta l4proto tcp ip daddr @host_v4 th dport @host_ports return",
        "meta l4proto tcp ip6 daddr @host_v6 th dport @host_ports return",
    ]


def test_ruleset_without_the_hostname_check_has_no_nat_chain():
    assert "nat" not in ruleset()


def test_ruleset_hostname_check_output_chain_order():
    text = firewall.ruleset(["1.2.3.4"], check_hostnames=True)
    assert output_rules(text) == [
        "type filter hook output priority filter; policy drop;",
        'oif "lo" accept',
        # redirected to the relay: oif is still the original route's device, not lo
        "ct status dnat ip daddr 127.0.0.1 tcp dport { 15080, 15443 } accept",
        "ct status dnat ip6 daddr ::1 tcp dport { 15080, 15443 } accept",
        *DNS_AND_DENIED,
        # QUIC: no name to check
        f"ip daddr @resolved_v4 udp dport 443 {REJECT}",
        f"ip6 daddr @resolved_v6 udp dport 443 {REJECT}",
        *allow_rules("ip daddr @resolved_v4"),
        *allow_rules("ip6 daddr @resolved_v6"),
        *LOG_AND_REJECT,
    ]


def test_ruleset_hostname_check_redirects_resolved_web_traffic_to_the_relay():
    text = firewall.ruleset(["1.2.3.4"], check_hostnames=True)
    body = text.split("chain nat_output {\n", 1)[1].split("\t}\n", 1)[0]
    assert [line.strip() for line in body.splitlines()] == [
        "type nat hook output priority dstnat; policy accept;",
        "meta skuid 0 return",  # dnsmasq and the relay go out as themselves
        # denied and listed entries: not checked by name (rejected / allowed by address)
        "ip daddr @denied_v4 return",
        "ip6 daddr @denied_v6 return",
        "ip daddr @allowed_nets_v4 return",
        "ip6 daddr @allowed_nets_v6 return",
        "meta l4proto tcp ip daddr . th dport @allowed_ports_v4 return",
        "meta l4proto tcp ip6 daddr . th dport @allowed_ports_v6 return",
        "ip daddr @resolved_v4 tcp dport 443 redirect to :15443",
        "ip daddr @resolved_v4 tcp dport 80 redirect to :15080",
        "ip6 daddr @resolved_v6 tcp dport 443 redirect to :15443",
        "ip6 daddr @resolved_v6 tcp dport 80 redirect to :15080",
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

# `nft -j list ruleset` objects: its leading metainfo, and a table that isn't Pandora's.
META = {"metainfo": {"version": "1.0.9", "release_name": "x", "json_schema_version": 1}}
OTHER = [
    {"table": {"family": "ip", "name": "filter", "handle": 1}},
    {"chain": {"family": "ip", "table": "filter", "name": "OUTPUT", "handle": 1,
               "type": "filter", "hook": "output", "prio": 0, "policy": "accept"}},
]  # fmt: skip


def dns_set(name: str, elems: list[str]) -> dict:
    """The `nft -j` object of Pandora's DNS set `name` (dns_v4 or dns_v6) holding `elems`."""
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
    """Pandora's table as `nft -j` lists it: the DNS sets (v4, v6), `chains` with `policy`,
    and one output rule."""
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
    """A whole `nft -j list ruleset` output holding `objs`."""
    return {"nftables": [META, *objs]}


NS = ("10.2.0.1", "fd00::53")  # the firewall's resolv.conf


def test_loaded_is_pandora_table_with_the_nameservers():
    firewall.check_loaded(listing(*pandora_table()), NS)


def test_loaded_accepts_nameservers_of_one_family():
    firewall.check_loaded(listing(*pandora_table(dns=(["10.2.0.1"], []))), NS[:1])


NAT = {"chain": {"family": "inet", "table": "pandora", "name": "nat_output", "handle": 2,
                 "type": "nat", "hook": "output", "prio": -100, "policy": "accept"}}  # fmt: skip


def test_loaded_with_the_hostname_check_needs_its_nat_chain():
    firewall.check_loaded(listing(*pandora_table(), NAT), NS, check_hostnames=True)
    with pytest.raises(Error, match="missing chain nat_output"):
        firewall.check_loaded(listing(*pandora_table()), NS, check_hostnames=True)


def test_loaded_refuses_a_nat_chain_that_is_not_nat():
    chain = {"chain": NAT["chain"] | {"type": "filter"}}
    with pytest.raises(Error, match="chain nat_output: type filter, hook output"):
        firewall.check_loaded(
            listing(*pandora_table(), chain), NS, check_hostnames=True
        )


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
        Error,
        match=r"DNS set dns_v4 holds 1\.1\.1\.1, /etc/pandora/upstream\.conf has 10",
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
        # no HTTPS/SVCB answers: clients get no ECH config and send a cleartext SNI
        "filter-rr=HTTPS,SVCB",
        # drop answers with private, loopback or link-local addresses
        "stop-dns-rebind",
        # any other name: NXDOMAIN, which log-queries logs (a name without a server gets
        # REFUSED, never logged); pandora-firewall dns-log keeps only those lines
        "local=/#/",
        "log-queries",
        "nftset=/github.com/4#inet#pandora#resolved_v4,6#inet#pandora#resolved_v6",
        "nftset=/pypi.org/4#inet#pandora#resolved_v4,6#inet#pandora#resolved_v6",
    ]


def test_dnsmasq_conf_gives_carve_outs_no_answer():
    # local= beats the allowed parent's server= line: the more specific domain wins
    conf = firewall.dnsmasq_conf(["github.com"], ["docs.github.com"])
    assert conf.endswith(
        "nftset=/github.com/4#inet#pandora#resolved_v4,6#inet#pandora#resolved_v6\n"
        "local=/docs.github.com/\n"
    )


def test_dnsmasq_conf_lets_private_dns_domains_answer_private_addresses():
    conf = firewall.dnsmasq_conf(["corp.example.com"], private=["corp.example.com"])
    assert conf.endswith("rebind-domain-ok=/corp.example.com/\n")


def test_split_and_carve_outs_skip_private_dns_entries():
    entries = ["github.com", "!docs.github.com", "~corp.example.com"]
    assert firewall.split(entries) == (("github.com",), ())
    assert firewall.carve_outs(entries) == (("docs.github.com",), ())
    assert firewall.private_dns(entries) == ("corp.example.com",)


def test_dnsmasq_conf_without_domains_answers_nothing():
    conf = firewall.dnsmasq_conf([])
    assert "no-resolv\n" in conf and "nftset=" not in conf


# the relay: HAProxy checks each 80/443 connection's name and dials it itself


def test_relay_conf_allows_each_domain_and_its_subdomains():
    conf = firewall.relay_conf(["github.com", "pypi.org"])
    for fetch in ("req.ssl_sni,lower", "hdr(host),host_only,lower"):
        assert f"  acl allowed {fetch} -m str github.com pypi.org\n" in conf
        # .github.com: a suffix after a dot, so github.com.evil.org does not match
        assert f"  acl allowed {fetch} -m end .github.com .pypi.org\n" in conf


def test_relay_conf_splits_a_long_allowlist_under_haproxys_word_limit():
    domains = [f"d{i}.example.com" for i in range(150)]
    conf = firewall.relay_conf(domains)
    acls = [line.split() for line in conf.splitlines() if "acl allowed" in line]
    assert all(len(words) <= 64 for words in acls)  # HAProxy's MAX_LINE_ARGS
    for fetch in ("req.ssl_sni,lower", "hdr(host),host_only,lower"):
        for match, patterns in (("str", domains), ("end", ["." + d for d in domains])):
            lines = [w for w in acls if w[2] == fetch and w[4] == match]
            assert [p for w in lines for p in w[5:]] == patterns


def test_relay_conf_without_domains_allows_nothing():
    conf = firewall.relay_conf([])
    assert conf.count("  acl allowed always_false\n") == 2
    assert "-m str" not in conf and "-m end" not in conf


def test_relay_conf_refuses_tls_without_a_name_and_names_not_allowed():
    conf = firewall.relay_conf(["github.com"])
    tls = conf.split("frontend tls\n", 1)[1].split("\nbackend", 1)[0]
    assert "  tcp-request content reject unless { req.ssl_hello_type 1 }\n" in tls
    assert "  tcp-request content reject unless allowed\n" in tls
    http = conf.split("frontend http\n", 1)[1].split("\nbackend", 1)[0]
    assert "  http-request deny deny_status 403 unless allowed\n" in http


def test_relay_conf_dials_the_name_through_dnsmasq_not_the_agents_address():
    conf = firewall.relay_conf(["github.com"])
    assert "  nameserver dnsmasq 127.0.0.1:53\n" in conf
    assert (
        "  tcp-request content do-resolve(txn.dst,dnsmasq,ipv4) req.ssl_sni,lower\n"
        in conf
    )
    assert "  tcp-request content set-dst var(txn.dst)\n" in conf
    assert (
        "  http-request do-resolve(txn.dst,dnsmasq,ipv4) hdr(host),host_only,lower\n"
        in conf
    )
    assert "  http-request set-dst var(txn.dst)\n" in conf
    # no answer (a name dnsmasq refuses, such as a carved-out one): refused
    assert "  tcp-request content reject unless { var(txn.dst) -m found }\n" in conf
    assert (
        "  http-request deny deny_status 502 unless { var(txn.dst) -m found }\n" in conf
    )
    # 0.0.0.0: the address set-dst gave
    assert "  server out 0.0.0.0:443\n" in conf and "  server out 0.0.0.0:80\n" in conf


def test_relay_conf_listens_on_v6_loopback_only_when_the_netns_has_one():
    conf = firewall.relay_conf(["github.com"])
    for port in (firewall.RELAY_TLS_PORT, firewall.RELAY_HTTP_PORT):
        assert (
            f"  bind 127.0.0.1:{port}\n"
            f".if defined({firewall.RELAY_V6_VAR})\n"
            f"  bind [::1]:{port}\n"
            ".endif\n"
        ) in conf


def test_relay_conf_logs_allowed_and_blocked_connections():
    conf = firewall.relay_conf(["github.com"])
    assert "option dontlog-normal" not in conf
    assert "option tcplog" not in conf and "option httplog" not in conf
    tls = conf.split("frontend tls\n", 1)[1].split("\nbackend", 1)[0]
    assert (
        '  log-format "%[date,utime(%Y-%m-%d)] %[date,utime(%H:%M:%S)] relay: '
        '%[var(sess.verdict)] proto=tls host=%[var(sess.name)] bytes=%B state=%ts"\n'
    ) in tls
    assert tls.index("set-var(sess.name) str(-)") < tls.index("reject unless allowed")
    assert tls.index("set-var(sess.verdict) str(blocked)") < tls.index("set-var(sess.verdict) str(allowed)")
    http = conf.split("frontend http\n", 1)[1].split("\nbackend", 1)[0]
    assert (
        '  log-format "%[date,utime(%Y-%m-%d)] %[date,utime(%H:%M:%S)] relay: '
        '%[var(txn.verdict)] proto=http host=%[var(txn.name)] status=%ST bytes=%B"\n'
    ) in http
    assert http.index("set-var(txn.name) str(-)") < http.index("deny deny_status 403")
    assert http.index("set-var(txn.verdict) str(blocked)") < http.index("set-var(txn.verdict) str(allowed)")


@pytest.mark.parametrize("domain", ["a/b.com", "a.com\n  acl x always_true", "#", ""])
def test_relay_conf_refuses_what_is_not_a_domain(domain):
    with pytest.raises(Error, match="not a domain name"):
        firewall.relay_conf([domain])


@pytest.mark.parametrize("domain", ["a/b.com", "a.com\nserver=/#/1.1.1.1", "#", ""])
def test_dnsmasq_conf_refuses_what_is_not_a_domain(domain):
    with pytest.raises(Error, match="not a domain name"):
        firewall.dnsmasq_conf([domain])
    with pytest.raises(Error, match="not a domain name"):
        firewall.dnsmasq_conf([], [domain])
    with pytest.raises(Error, match="not a domain name"):
        firewall.dnsmasq_conf([], private=[domain])


def test_resolver_is_the_local_dnsmasq():
    firewall.check_resolver("# written by pandora-firewall\nnameserver 127.0.0.1\n")


@pytest.mark.parametrize(
    "text", ["nameserver 10.2.0.1\n", "nameserver 127.0.0.1\nnameserver 10.2.0.1\n"]
)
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
    """A project at a fixed host path; nothing is created on disk."""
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
        "--label", "pandora.check-hostnames=true",
        # the agent shares the firewall's /etc/hosts: it reaches the host by this name
        "--add-host", "host.docker.internal:host-gateway",
    ]  # fmt: skip
    # the allowlist as composed, not its addresses: a CDN's rotation forces no recreate
    hashed = docker.config_hash([*argv, "pandora-fw:1"], "sha256:1", "github.com")
    got = firewall.create_argv(
        p, "pandora-fw:1", "sha256:1", ["github.com"], check_hostnames=True
    )
    assert got == [
        *argv, "--label", f"pandora.config-hash={hashed}", "pandora-fw:1",
    ]  # fmt: skip
    inst = Project(p.main_worktree, p.here, "k-codex", p.state_dir, instance="codex")
    inst_argv = firewall.create_argv(
        inst, "pandora-fw:1", "sha256:1", ["github.com"], check_hostnames=True
    )
    assert "pandora.instance=codex" in inst_argv


def test_create_argv_log_opts_come_before_the_image_outside_the_hash():
    def argv(log_opts):
        return firewall.create_argv(
            project(), "pandora-fw:1", "sha256:1", [], check_hostnames=True,
            log_opts=log_opts,
        )  # fmt: skip

    opts = firewall.log_opts(100, 2)
    assert argv(opts)[-len(opts) - 1 : -1] == opts
    assert containers.split_hash(argv(opts))[1] == containers.split_hash(argv([]))[1]


@pytest.mark.parametrize(
    "size, files, opts",
    [
        (20, 5, ["--log-driver", "local", "--log-opt", "max-size=20",
                 "--log-opt", "max-file=5"]),
        (20, 1, ["--log-driver", "local", "--log-opt", "max-size=20",
                 "--log-opt", "max-file=1", "--log-opt", "compress=false"]),
        (None, 5, ["--log-driver", "json-file"]),
    ],
)  # fmt: skip
def test_log_opts(size, files, opts):
    assert firewall.log_opts(size, files) == opts


@pytest.mark.parametrize("exists", [True, False])
def test_remove_saves_the_log_first(monkeypatch, exists):
    p = project()
    events = []
    monkeypatch.setattr(docker, "inspect_container", lambda c: {} if exists else None)
    monkeypatch.setattr(
        docker, "output", lambda c: events.append(("output", c)) or "a\n"
    )
    monkeypatch.setattr(
        activity, "save_firewall", lambda p, out: events.append(("save", out))
    )
    monkeypatch.setattr(docker, "remove", lambda c: events.append(("remove", c)))
    firewall.remove(p)
    saved = [("output", p.firewall), ("save", "a\n")] if exists else []
    assert events == [*saved, ("remove", p.firewall)]


def test_create_argv_hash_changes_with_the_allowlist_and_the_check():
    def argv(allowlist, check=True):
        return firewall.create_argv(
            project(), "pandora-fw:1", "sha256:1", allowlist, check_hostnames=check
        )

    assert argv(["github.com"]) != argv(["github.com", "pypi.org"])
    assert argv(["github.com"]) != argv(["github.com"], check=False)


def test_entrypoint_loads_the_copied_ruleset_then_logs_its_log_group():
    d = images.data_dir() / "images" / "firewall"
    assert 'ENTRYPOINT ["pandora-firewall"]' in (d / "Dockerfile").read_text()
    script = (d / "pandora-firewall").read_text()
    assert firewall.RULES in script
    assert firewall.DNSMASQ_CONF in script and firewall.UPSTREAM in script
    assert firewall.SERVERS in script
    groups = ",".join(str(g) for g in firewall.LOG_GROUPS.values())
    assert f"nflog:{groups}" in script
    assert "packet-log" in script
    tcpdump_line = next(ln for ln in script.splitlines() if ln.startswith("tcpdump "))
    assert " -e " in f" {tcpdump_line} "
    assert "blocked.log" not in script  # the log is the container's output
    assert "haproxy" in (d / "Dockerfile").read_text()
    assert firewall.RELAY_CONF in script and firewall.RELAY_V6_VAR in script
    for port in (firewall.RELAY_TLS_PORT, firewall.RELAY_HTTP_PORT):
        assert f"tcp {port} 0A" in script  # waits for the relay's listeners


def dns_log(text: str) -> str:
    """The entrypoint's dns-log mode on dnsmasq's text, run here (bash only)."""
    script = images.data_dir() / "images" / "firewall" / "pandora-firewall"
    r = subprocess.run(["bash", str(script), "dns-log"], input=text,
                       capture_output=True, text=True, check=True)  # fmt: skip
    return r.stdout


_DNS_STAMP = r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d "  # activity merges by it


def test_dns_log_names_each_blocked_lookup_once_with_its_type():
    out = dns_log(
        "dnsmasq[7]: query[A] example.com from 127.0.0.1\n"
        "dnsmasq[7]: config example.com is NXDOMAIN\n"
        "dnsmasq[7]: query[AAAA] example.com from 127.0.0.1\n"
        "dnsmasq[7]: config example.com is NXDOMAIN\n"
        "dnsmasq[7]: query[PTR] 4.3.2.1.in-addr.arpa from 127.0.0.1\n"
        "dnsmasq[7]: config 4.3.2.1.in-addr.arpa is NXDOMAIN\n"
    )
    lines = out.splitlines()
    assert len(lines) == 2, out
    assert re.fullmatch(_DNS_STAMP + r"dns: blocked host=example\.com qtype=A", lines[0])
    assert re.fullmatch(_DNS_STAMP + r"dns: blocked host=4\.3\.2\.1\.in-addr\.arpa qtype=PTR", lines[1])


def test_dns_log_logs_allowed_lookups_and_warnings_and_drops_noise():
    out = dns_log(
        "dnsmasq[7]: started, version 2.91 cachesize 150\n"
        "dnsmasq[7]: compile time options: IPv6 GNU-getopt\n"
        "dnsmasq[7]: reading /etc/pandora/servers.conf\n"
        "dnsmasq[7]: using nameserver 192.168.65.7#53\n"
        "dnsmasq[7]: query[A] github.com from 127.0.0.1\n"
        "dnsmasq[7]: forwarded github.com to 192.168.65.7\n"
        "dnsmasq[7]: nftset add inet#pandora#resolved_v4 github.com 140.82.121.4\n"
        "dnsmasq[7]: reply github.com is 140.82.121.4\n"
        "dnsmasq[7]: query[A] github.com from 127.0.0.1\n"
        "dnsmasq[7]: cached github.com is 140.82.121.4\n"
        "dnsmasq[7]: query[A] api.github.com from 127.0.0.1\n"
        "dnsmasq[7]: cached api.github.com is 140.82.121.4\n"
        "dnsmasq[7]: possible DNS-rebind attack detected: x.nip.io\n"
    )
    lines = out.splitlines()
    assert len(lines) == 3, out
    assert re.fullmatch(_DNS_STAMP + r"dns: allowed host=github\.com qtype=A", lines[0])
    assert re.fullmatch(_DNS_STAMP + r"dns: allowed host=api\.github\.com qtype=A", lines[1])
    assert re.fullmatch(
        _DNS_STAMP + r'dns: warn msg="possible DNS-rebind attack detected: x\.nip\.io"',
        lines[2],
    )


def test_dns_log_names_a_blocked_name_again_after_another():
    out = dns_log(
        "dnsmasq[7]: query[A] a.example from 127.0.0.1\n"
        "dnsmasq[7]: config a.example is NXDOMAIN\n"
        "dnsmasq[7]: query[A] b.example from 127.0.0.1\n"
        "dnsmasq[7]: config b.example is NXDOMAIN\n"
        "dnsmasq[7]: query[A] a.example from 127.0.0.1\n"
        "dnsmasq[7]: config a.example is NXDOMAIN\n"
    )
    assert [ln.split("dns: blocked ")[1] for ln in out.splitlines()] == [
        "host=a.example qtype=A",
        "host=b.example qtype=A",
        "host=a.example qtype=A",
    ]


def test_dns_log_separates_blocked_and_allowed_dedup_caches():
    out = dns_log(
        "dnsmasq[7]: query[A] a.example from 127.0.0.1\n"
        "dnsmasq[7]: config a.example is NXDOMAIN\n"
        "dnsmasq[7]: query[A] a.example from 127.0.0.1\n"
        "dnsmasq[7]: forwarded a.example to 192.168.65.7\n"
    )
    assert [ln[20:] for ln in out.splitlines()] == [
        "dns: blocked host=a.example qtype=A",
        "dns: allowed host=a.example qtype=A",
    ]


def packet_log(text: str) -> str:
    """The entrypoint's packet-log mode on tcpdump's `-e -q -tttt` text, run here."""
    script = images.data_dir() / "images" / "firewall" / "pandora-firewall"
    r = subprocess.run(["bash", str(script), "packet-log"], input=text,
                       capture_output=True, text=True, check=True)  # fmt: skip
    return r.stdout


def test_packet_log_maps_resource_id_to_verdict_and_passes_other_lines():
    out = packet_log(
        "tcpdump: verbose output suppressed, use -v[v]... for full protocol decode\n"
        "listening on nflog:1,2,3, link-type NFLOG (Linux netfilter log messages), snapshot length 262144 bytes\n"
        "2026-12-18 13:55:30.719798 version 0, resource ID 1, IPv4, length 60: IP 172.17.0.44.54528 > 1.1.1.1.443: tcp 0\n"
        "2026-12-18 13:55:12.096347 version 0, resource ID 2, IPv6, length 80: IP6 fd00::2.47140 > 2001:db8::1.443: tcp 0\n"
        "2026-12-18 13:55:01.728343 version 0, resource ID 3, IPv4, length 60: IP 172.17.0.44.35170 > 1.0.0.1.443: tcp 0\n"
    )
    lines = out.splitlines()
    assert lines == [
        "tcpdump: verbose output suppressed, use -v[v]... for full protocol decode",
        "listening on nflog:1,2,3, link-type NFLOG (Linux netfilter log messages), snapshot length 262144 bytes",
        "2026-12-18 13:55:30.719798 packet: blocked IP 172.17.0.44.54528 > 1.1.1.1.443: tcp 0",
        "2026-12-18 13:55:12.096347 packet: denied IP6 fd00::2.47140 > 2001:db8::1.443: tcp 0",
        "2026-12-18 13:55:01.728343 packet: allowed IP 172.17.0.44.35170 > 1.0.0.1.443: tcp 0",
    ]
    assert activity.parse_record("firewall", lines[2]) == {
        "timestamp": "2026-12-18 13:55:30.719798",
        "source": "firewall",
        "component": "packet",
        "event": "blocked",
        "verdict": "blocked",
        "src": "172.17.0.44",
        "dst": "1.1.1.1",
        "port": 443,
        "target": "1.1.1.1:443",
        "proto": "tcp",
    }
    assert activity.parse_record("firewall", lines[3]) == {
        "timestamp": "2026-12-18 13:55:12.096347",
        "source": "firewall",
        "component": "packet",
        "event": "denied",
        "verdict": "denied",
        "src": "fd00::2",
        "dst": "2001:db8::1",
        "port": 443,
        "target": "[2001:db8::1]:443",
        "proto": "tcp",
    }
    assert activity.parse_record("firewall", lines[4]) == {
        "timestamp": "2026-12-18 13:55:01.728343",
        "source": "firewall",
        "component": "packet",
        "event": "allowed",
        "verdict": "allowed",
        "src": "172.17.0.44",
        "dst": "1.0.0.1",
        "port": 443,
        "target": "1.0.0.1:443",
        "proto": "tcp",
    }


class FakeDocker:
    """Stands in for pandora.docker: records calls; once started, nft lists Pandora's table."""

    def __init__(
        self, monkeypatch, exits: bool = False, nat: bool = False, label: str = "false"
    ):
        self.calls: list[str] = []
        self.nat = nat  # the loaded table has the hostname check's nat chain
        self.label = label  # the container's check_hostnames label (None: none)
        self.started = False
        self.exits = exits  # the entrypoint fails: the container is not running
        for name in (
            "run",
            "exec_in",
            "remove",
            "inspect_container",
            "logs",
            "output",
            "read_file",
        ):
            monkeypatch.setattr(firewall.docker, name, getattr(self, name))
        monkeypatch.setattr(
            activity, "save_firewall", lambda p, out: self.calls.append(f"save {out}")
        )

    def run(self, argv):
        self.calls.append(" ".join(argv))
        self.started |= argv[1] == "start"
        return ""

    def remove(self, container):
        self.calls.append(f"remove {container}")

    def inspect_container(self, name):
        labels = {} if self.label is None else {firewall.CHECK_LABEL: self.label}
        return {
            "State": {"Running": self.started and not self.exits},
            "Config": {"Labels": labels},
        }

    def logs(self, container):
        return "pandora-firewall: no nameserver in /etc/resolv.conf"

    def output(self, container):
        return "the log\n"

    def read_file(self, container, path):
        return None  # no reload yet: no applied.json

    def exec_in(self, container, argv, *, user="agent", stdin=None):
        assert user == "root" and self.started
        self.calls.append("exec " + " ".join(argv))
        if argv == ["nft", "-j", "list", "ruleset"]:
            table = pandora_table(dns=(["10.2.0.1"], []))
            return json.dumps(listing(*table, *([NAT] if self.nat else [])))
        if argv == ["cat", firewall.UPSTREAM]:
            return "nameserver 10.2.0.1\n"
        if argv == ["cat", "/etc/resolv.conf"]:
            return "nameserver 127.0.0.1\n"
        raise AssertionError(argv)


def project_in(tmp_path) -> Project:
    """project() with its state dir in tmp_path."""
    return dataclasses.replace(project(), state_dir=tmp_path / "state")


# The calls checking the loaded firewall, in order.
CHECKS = ["exec nft -j list ruleset", f"exec cat {firewall.UPSTREAM}",
          "exec cat /etc/resolv.conf"]  # fmt: skip


def test_start_creates_copies_the_rules_and_resolver_config_in_starts_and_checks(
    monkeypatch, tmp_path
):
    fake = FakeDocker(monkeypatch)
    p = project_in(tmp_path)
    allowlist = [
        "api.github.com",
        "1.2.3.4",
        "10.0.0.0/8",
        "!x.api.github.com",
        "!5.6.7.8",
    ]
    firewall.start(p, allowlist, "pandora-fw:1", "sha256:1", check_hostnames=False)
    rules = p.state_dir / "firewall.nft"
    conf = p.state_dir / "dnsmasq.conf"
    relay = p.state_dir / "haproxy.cfg"
    # no lookups on the host: the address entries go in the ruleset, domains to dnsmasq
    assert rules.read_text() == firewall.ruleset(["1.2.3.4", "10.0.0.0/8"], ["5.6.7.8"])
    assert conf.read_text() == firewall.dnsmasq_conf(
        ["api.github.com"], ["x.api.github.com"]
    )
    # the relay runs with the check off too: only the ruleset's redirects differ
    assert relay.read_text() == firewall.relay_conf(["api.github.com"])
    assert fake.calls == [
        " ".join(
            firewall.create_argv(
                p, "pandora-fw:1", "sha256:1", allowlist, check_hostnames=False
            )
        ),
        f"docker cp {rules} {p.firewall}:{firewall.RULES}",
        f"docker cp {conf} {p.firewall}:{firewall.DNSMASQ_CONF}",
        f"docker cp {relay} {p.firewall}:{firewall.RELAY_CONF}",
        f"docker start {p.firewall}",
        *CHECKS,
    ]


def test_start_with_the_hostname_check_loads_and_checks_the_redirects(
    monkeypatch, tmp_path
):
    p = project_in(tmp_path)
    FakeDocker(monkeypatch, nat=True)
    firewall.start(p, ["github.com"], "pandora-fw:1", "sha256:1", check_hostnames=True)
    rules = (p.state_dir / "firewall.nft").read_text()
    assert rules == firewall.ruleset([], [], check_hostnames=True)
    FakeDocker(monkeypatch)  # loads without the nat chain: refused, removed
    with pytest.raises(Error, match="missing chain nat_output"):
        firewall.start(
            p, ["github.com"], "pandora-fw:1", "sha256:1", check_hostnames=True
        )


def test_start_checks_the_domains_before_creating_the_container(monkeypatch, tmp_path):
    fake = FakeDocker(monkeypatch)
    with pytest.raises(Error, match="not a domain name"):
        p = project_in(tmp_path)
        firewall.start(p, ["a/b"], "pandora-fw:1", "sha256:1", check_hostnames=True)
    assert fake.calls == []


def test_start_removes_a_firewall_that_exits(monkeypatch, tmp_path):
    fake = FakeDocker(monkeypatch, exits=True)
    p = project_in(tmp_path)
    with pytest.raises(
        Error, match="the firewall exited: pandora-firewall: no nameserver"
    ):
        firewall.start(p, [], "pandora-fw:1", "sha256:1", check_hostnames=True)
    assert fake.calls[-2:] == ["save the log\n", f"remove {p.firewall}"]


def test_start_checked_starts_an_existing_firewall_and_checks_it(monkeypatch):
    fake = FakeDocker(monkeypatch)
    p = project()
    firewall.start_checked(p)
    assert fake.calls == [f"docker start {p.firewall}", *CHECKS]


@pytest.mark.parametrize("label", ["false", None])  # None: made before the check
def test_start_checked_takes_the_check_from_the_firewalls_label(monkeypatch, label):
    p = project()
    FakeDocker(monkeypatch, label=label)
    firewall.start_checked(p)  # no nat chain needed
    FakeDocker(monkeypatch, label="true")
    with pytest.raises(Error, match="missing chain nat_output"):
        firewall.start_checked(p)
    FakeDocker(monkeypatch, label="true", nat=True)
    firewall.start_checked(p)


def test_start_checked_stops_a_failing_firewall_and_keeps_it(monkeypatch):
    fake = FakeDocker(monkeypatch)
    monkeypatch.setattr(
        firewall, "check_loaded", lambda *a: (_ for _ in ()).throw(Error("bad rules"))
    )
    p = project()
    with pytest.raises(Error, match="bad rules"):
        firewall.start_checked(p)
    assert fake.calls[-1] == f"docker stop {p.firewall}"


class FakeReload(FakeDocker):
    """FakeDocker with a running firewall made from image, and the files read back from it."""

    def __init__(self, monkeypatch, *, running=True, image="sha256:1", applied=None):
        super().__init__(monkeypatch)
        self.started = running
        self.image = image
        self.applied = applied  # applied.json's text in the firewall (None: missing)

    def inspect_container(self, name):
        return super().inspect_container(name) | {"Image": self.image}

    def read_file(self, container, path):
        assert path == firewall.APPLIED
        return self.applied

    def exec_in(self, container, argv, *, user="agent", stdin=None, what=None):
        if argv == ["pandora-firewall", "reload"]:
            assert user == "root"
            self.calls.append("exec pandora-firewall reload")
            return ""
        return super().exec_in(container, argv, user=user, stdin=stdin)


def reload(p, allowlist=("github.com",), check=False):
    """firewall.reload of p's firewall with `allowlist`, the hostname check `check`."""
    firewall.reload(
        p, list(allowlist), "sha256:1", check_hostnames=check, config_hash="h1"
    )


def test_reload_copies_new_files_in_has_the_entrypoint_apply_them_and_checks(
    monkeypatch, tmp_path
):
    fake = FakeReload(monkeypatch)
    p = project_in(tmp_path)
    reload(p, ["api.github.com", "1.2.3.4", "!x.api.github.com"])
    s = p.state_dir
    assert (s / "firewall.nft").read_text() == firewall.ruleset(["1.2.3.4"])
    assert (s / "dnsmasq.conf").read_text() == firewall.dnsmasq_conf(
        ["api.github.com"], ["x.api.github.com"]
    )
    assert (s / "haproxy.cfg").read_text() == firewall.relay_conf(["api.github.com"])
    applied = json.loads((s / "applied.json").read_text())
    assert applied == {"config_hash": "h1", "check_hostnames": False}
    assert fake.calls == [
        f"docker cp {s / 'firewall.nft'} {p.firewall}:{firewall.RULES}.new",
        f"docker cp {s / 'dnsmasq.conf'} {p.firewall}:{firewall.DNSMASQ_CONF}.new",
        f"docker cp {s / 'haproxy.cfg'} {p.firewall}:{firewall.RELAY_CONF}.new",
        "exec pandora-firewall reload",
        *CHECKS,
        f"docker cp {s / 'applied.json'} {p.firewall}:{firewall.APPLIED}",
    ]


def test_reload_names_the_firewalls_log_when_it_stopped(monkeypatch, tmp_path):
    fake = FakeReload(monkeypatch)

    def exec_in(container, argv, *, user="agent", stdin=None, what=None):
        fake.started = False  # the entrypoint failed: the container stopped
        raise Error("in fw: the firewall's reload failed: ")

    monkeypatch.setattr(firewall.docker, "exec_in", exec_in)
    with pytest.raises(
        Error, match="the firewall stopped during the reload: pandora-fire"
    ):
        reload(project_in(tmp_path))


def test_reload_refused_by_a_running_firewall_records_nothing(monkeypatch, tmp_path):
    FakeReload(monkeypatch)

    def exec_in(container, argv, *, user="agent", stdin=None, what=None):
        raise Error("in fw: the firewall's reload failed: bad ruleset")

    monkeypatch.setattr(firewall.docker, "exec_in", exec_in)
    p = project_in(tmp_path)
    with pytest.raises(Error, match="reload failed: bad ruleset"):
        reload(p)
    assert not (p.state_dir / "applied.json").exists()


def test_reload_with_the_hostname_check_checks_its_nat_chain(monkeypatch, tmp_path):
    p = project_in(tmp_path)
    fake = FakeReload(monkeypatch)
    with pytest.raises(Error, match="missing chain nat_output"):
        reload(p, check=True)
    assert not any(firewall.APPLIED in c for c in fake.calls)  # not recorded
    fake.nat = True
    reload(p, check=True)


@pytest.mark.parametrize(
    ("running", "image", "message"),
    [
        (False, "sha256:1", "the firewall is not running: `pandora up` applies"),
        (True, "sha256:0", "the firewall image changed: `pandora up` recreates"),
    ],
)
def test_reload_refuses_a_stopped_firewall_or_one_of_another_image(
    monkeypatch, tmp_path, running, image, message
):
    fake = FakeReload(monkeypatch, running=running, image=image)
    with pytest.raises(Error, match=message):
        reload(project_in(tmp_path))
    assert fake.calls == []


def test_reload_refuses_a_missing_firewall(monkeypatch, tmp_path):
    FakeReload(monkeypatch)
    monkeypatch.setattr(firewall.docker, "inspect_container", lambda name: None)
    with pytest.raises(Error, match="no firewall: `pandora up` creates"):
        reload(project_in(tmp_path))


def test_applied_reads_the_firewalls_record_or_none(monkeypatch):
    FakeReload(monkeypatch, applied='{"config_hash": "h1", "check_hostnames": true}\n')
    assert firewall.applied("fw") == {"config_hash": "h1", "check_hostnames": True}
    FakeReload(monkeypatch)
    assert firewall.applied("fw") is None


def test_start_checked_takes_the_check_from_the_last_reload_over_the_label(monkeypatch):
    p = project()
    fake = FakeReload(monkeypatch, running=False, applied='{"check_hostnames": true}')
    with pytest.raises(Error, match="missing chain nat_output"):
        firewall.start_checked(p)  # label false; the reload turned the check on
    fake.nat = True
    firewall.start_checked(p)


def test_entrypoint_fills_the_host_sets_from_etc_hosts():
    script = (
        images.data_dir() / "images" / "firewall" / "pandora-firewall"
    ).read_text()
    assert firewall.HOST_NAME in script and "/etc/hosts" in script
    assert "add element inet pandora host_v4" in script
    assert "add element inet pandora host_v6" in script


def test_entrypoint_has_a_reload_the_running_entrypoint_applies():
    script = (
        images.data_dir() / "images" / "firewall" / "pandora-firewall"
    ).read_text()
    assert '"${1:-}" = reload' in script and "trap " in script and " HUP" in script
