"""Tests for the firewall's pure parts: allowlist composition, ruleset text, ruleset checks."""

import dataclasses
import json
import socket
from pathlib import Path

import pytest

from pandora import Error, agents, firewall, images
from pandora.project import Project, project_key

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


# The firewall container: run argv, load sequence (docker faked)


def project() -> Project:
    path = Path("/home/u/code/proj")
    key = project_key(path)
    return Project(main_worktree=path, here=path, key=key, state_dir=Path("/s") / key)


def test_run_argv():
    p = project()
    assert firewall.run_argv(p, "pandora-fw:1") == [
        "docker", "run", "-d", "--name", p.firewall,
        "--label", f"pandora.project={p.main_worktree}",
        "--label", "pandora.role=firewall",
        "--cap-drop", "ALL", "--cap-add", "NET_ADMIN",
        "--security-opt", "no-new-privileges", "--init",
        "pandora-fw:1",
    ]  # fmt: skip


def test_dockerfile_logs_the_ruleset_log_group_to_the_blocked_log():
    text = (images.data_dir() / "images" / "firewall" / "Dockerfile").read_text()
    assert f"nflog:{firewall.LOG_GROUP}" in text
    assert firewall.BLOCKED_LOG in text


class FakeDocker:
    """Stands in for pandora.docker: records calls; nft lists empty, then our table."""

    def __init__(self, monkeypatch, fail_load: bool = False):
        self.calls: list[tuple] = []
        self.loaded = ""
        self.fail_load = fail_load
        for name in ("run", "exec_in", "remove"):
            monkeypatch.setattr(firewall.docker, name, getattr(self, name))

    def run(self, argv):
        self.calls.append(("run", argv[-1]))
        return "id"

    def remove(self, container):
        self.calls.append(("remove", container))

    def exec_in(self, container, argv, *, user="agent", stdin=None):
        assert user == "root"
        self.calls.append(("exec", " ".join(argv)))
        if argv[:2] == ["nft", "-f"]:
            if self.fail_load:
                raise Error("nft: syntax error")
            self.loaded = stdin
            return ""
        if argv[:2] == ["nft", "-j"]:
            return json.dumps(listing(*(pandora_table() if self.loaded else [])))
        if argv == ["cat", "/etc/resolv.conf"]:
            return "nameserver 10.2.0.1\n"
        raise AssertionError(argv)


def test_start_resolves_then_loads_and_checks(monkeypatch, fake_dns):
    fake = FakeDocker(monkeypatch)
    firewall.start(project(), ["api.github.com"], "pandora-fw:1")
    assert fake.calls == [
        ("run", "pandora-fw:1"),
        ("exec", "nft -j list ruleset"),
        ("exec", "cat /etc/resolv.conf"),
        ("exec", "nft -f -"),
        ("exec", "nft -j list ruleset"),
    ]
    assert fake.loaded == firewall.ruleset(["140.82.121.6"], ["10.2.0.1"])


def test_start_resolves_before_creating_the_container(monkeypatch, fake_dns):
    fake = FakeDocker(monkeypatch)
    with pytest.raises(Error, match="cannot resolve"):
        firewall.start(project(), ["nope.example.com"], "pandora-fw:1")
    assert fake.calls == []


def test_start_removes_the_firewall_when_loading_fails(monkeypatch, fake_dns):
    fake = FakeDocker(monkeypatch, fail_load=True)
    p = project()
    with pytest.raises(Error, match="syntax error"):
        firewall.start(p, [], "pandora-fw:1")
    assert fake.calls[-1] == ("remove", p.firewall)
