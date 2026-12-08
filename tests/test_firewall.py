"""Tests for the firewall's pure parts: allowlist composition, ruleset text, ruleset checks."""

import dataclasses
import socket

import pytest

from pandora import Error, agents, firewall

PRIVATE_V4 = "10.0.0.0/8, 100.64.0.0/10, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16"


def test_base_allowlist_is_empty():
    assert firewall.base_allowlist() == ()


def test_compose_unions_agents_then_config_without_duplicates():
    agy = dataclasses.replace(
        agents.load("agy"), allowlist=("a.example.com", "b.example.com")
    )
    composed = firewall.compose(("github.com", "b.example.com", "1.2.3.4"), [agy])
    assert composed == ("a.example.com", "b.example.com", "github.com", "1.2.3.4")


def test_compose_includes_shipped_agent_allowlist():
    agy = agents.load("agy")
    assert firewall.compose((), [agy]) == agy.allowlist


def test_split_domains_and_ips():
    assert firewall.split(
        ("github.com", "1.2.3.4", "2001:db8::1", "x.example.com")
    ) == (
        ("github.com", "x.example.com"),
        ("1.2.3.4", "2001:db8::1"),
    )


def ruleset() -> str:
    return firewall.ruleset(
        ["140.82.121.4", "2001:db8::1", "140.82.121.3", "140.82.121.4"],
        ["192.168.65.7", "fd00::53"],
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
    text = firewall.ruleset([], ["192.168.65.7"])
    assert "elements" not in text
    assert "set allowed_v4 {" in text and "set allowed_v6 {" in text


def output_rules(text: str) -> list[str]:
    body = text.split("chain output {\n", 1)[1].split("\t}\n", 1)[0]
    return [line.strip() for line in body.splitlines()]


def test_ruleset_output_chain_order():
    reject = "reject with icmpx type admin-prohibited"
    assert output_rules(ruleset()) == [
        "type filter hook output priority filter; policy drop;",
        'oif "lo" accept',
        "ct state established,related accept",
        "ip daddr 192.168.65.7 udp dport 53 accept",
        "ip daddr 192.168.65.7 tcp dport 53 accept",
        "ip6 daddr fd00::53 udp dport 53 accept",
        "ip6 daddr fd00::53 tcp dport 53 accept",
        # private ranges before the allowed sets: an allowlisted private IP stays rejected
        f"ip daddr {{ {PRIVATE_V4} }} {reject}",
        f"ip6 daddr {{ fc00::/7, fe80::/10 }} {reject}",
        "ip daddr @allowed_v4 accept",
        "ip6 daddr @allowed_v6 accept",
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


def test_ruleset_refuses_no_nameserver():
    with pytest.raises(Error, match="no nameserver"):
        firewall.ruleset(["1.2.3.4"], [])


# `nft -j list ruleset` checks

META = {"metainfo": {"version": "1.0.9", "release_name": "x", "json_schema_version": 1}}
OTHER = [
    {"table": {"family": "ip", "name": "filter", "handle": 1}},
    {"chain": {"family": "ip", "table": "filter", "name": "OUTPUT", "handle": 1,
               "type": "filter", "hook": "output", "prio": 0, "policy": "accept"}},
]  # fmt: skip


def pandora_table(
    policy: str = "drop", chains=("output", "input", "forward")
) -> list[dict]:
    objs: list[dict] = [{"table": {"family": "inet", "name": "pandora", "handle": 9}}]
    for name in chains:
        objs.append({"chain": {"family": "inet", "table": "pandora", "name": name,
                               "handle": 1, "type": "filter", "hook": name, "prio": 0,
                               "policy": policy}})  # fmt: skip
    objs.append({"rule": {"family": "inet", "table": "pandora", "chain": "output",
                          "handle": 5, "expr": []}})  # fmt: skip
    return objs


def listing(*objs: dict) -> dict:
    return {"nftables": [META, *objs]}


def test_start_empty_is_accepted():
    firewall.check_start(listing())


def test_start_with_rules_is_refused():
    with pytest.raises(Error, match="not empty"):
        firewall.check_start(listing(*OTHER))


def test_loaded_is_start_plus_pandora_table():
    firewall.check_loaded(listing(*OTHER), listing(*OTHER, *pandora_table()))


def test_loaded_refuses_changed_other_tables():
    with pytest.raises(Error, match="other tables changed"):
        firewall.check_loaded(listing(*OTHER), listing(*OTHER[:1], *pandora_table()))


def test_loaded_refuses_missing_pandora_table():
    with pytest.raises(Error, match="missing chain output"):
        firewall.check_loaded(listing(), listing())


def test_loaded_refuses_missing_chain():
    with pytest.raises(Error, match="missing chain forward"):
        firewall.check_loaded(
            listing(), listing(*pandora_table(chains=("output", "input")))
        )


def test_loaded_refuses_accept_policy():
    with pytest.raises(Error, match="chain output: hook output, policy accept"):
        firewall.check_loaded(listing(), listing(*pandora_table(policy="accept")))


# Host lookups

ADDRS = {
    # getaddrinfo may repeat an address (per socket type or source): resolve() dedups it
    "github.com": ["140.82.121.4", "140.82.121.4", "2606:50c0:8000::153"],
    "api.github.com": ["140.82.121.6"],
}


@pytest.fixture
def fake_dns(monkeypatch) -> list[str]:
    """getaddrinfo answering from ADDRS; records the names looked up."""
    asked: list[str] = []

    def getaddrinfo(host, port, *a, **kw):
        asked.append(host)
        if host not in ADDRS:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "",
                 (ip, 0)) for ip in ADDRS[host]]  # fmt: skip

    monkeypatch.setattr(firewall.socket, "getaddrinfo", getaddrinfo)
    return asked


def test_resolve_gives_unique_addresses_of_both_families(fake_dns):
    assert firewall.resolve(["github.com", "api.github.com"]) == (
        "140.82.121.4", "2606:50c0:8000::153", "140.82.121.6",
    )  # fmt: skip


def test_resolve_refuses_unresolvable_domain(fake_dns):
    with pytest.raises(Error, match="cannot resolve nope.example.com"):
        firewall.resolve(["github.com", "nope.example.com"])


def test_allowed_addresses_resolves_only_domains(fake_dns):
    assert firewall.allowed_addresses(["1.2.3.4", "api.github.com", "2001:db8::1"]) == (
        "1.2.3.4", "2001:db8::1", "140.82.121.6",
    )  # fmt: skip
    assert fake_dns == ["api.github.com"]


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
