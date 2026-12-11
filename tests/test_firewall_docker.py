"""Docker behaviour tests for the firewall: what the agent's network namespace can reach.

Docker tests are slow: `uv run pytest -m docker` to run these.
"""

import json
import subprocess
import time

import pytest

from pandora import docker, firewall, images
from pandora.project import Project, project_key

pytestmark = pytest.mark.docker


def sh(
    *args: str, check: bool = True, input: str | None = None
) -> subprocess.CompletedProcess:
    return subprocess.run(
        args, check=check, capture_output=True, text=True, input=input
    )


def make_project(tmp_path) -> Project:
    path = tmp_path / "proj"
    key = project_key(path)
    return Project(main_worktree=path, here=path, key=key, state_dir=tmp_path / key)


# test-only, so the firewall image carries no probe tools
PROBE_IMAGE = "pandora-test-probe"
PROBE_DOCKERFILE = """FROM debian:13-slim
RUN apt-get update && apt-get install -y --no-install-recommends \\
    netcat-openbsd dnsutils iproute2 nftables && rm -rf /var/lib/apt/lists/*
"""


@pytest.fixture(scope="session")
def fw_image() -> str:
    sh("docker", "build", "-q", "-t", PROBE_IMAGE, "-", input=PROBE_DOCKERFILE)
    return images.build_firewall()  # --pull: fetches debian:13-slim


@pytest.fixture
def fw(tmp_path, fw_image):
    """A started firewall allowing github.com but docs.github.com, with a probe joined to its
    netns (as the agent's, at p.container, not root either); both removed after."""
    yield from started(tmp_path, fw_image, ["github.com"], ["docs.github.com"])


@pytest.fixture
def fw_ranges(tmp_path, fw_image):
    """As fw, allowing a range and a domain that resolves to a denied address."""
    allow, deny = ["1.0.0.0/24", "one.one.one.one"], ["1.1.1.1"]
    yield from started(tmp_path, fw_image, allow, deny)


def started(tmp_path, fw_image, allowlist: list[str], denylist: list[str]):
    p = make_project(tmp_path)
    entries = firewall.compose(allowlist, [], denylist=denylist)
    firewall.start(p, entries, fw_image, docker.image_id(fw_image))
    sh("docker", "run", "-d", "--name", p.container, f"--network=container:{p.firewall}",
       "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", "1000:1000",
       PROBE_IMAGE, "sleep", "infinity")  # fmt: skip
    yield p
    docker.remove(p.container)
    docker.remove(p.firewall)


# a public address no test allowlists: blocked by the rules (a name that isn't allowlisted
# fails earlier, at its lookup, and sends no packet)
OTHER_IP = "1.1.1.1"


def reaches(container: str, host: str, port: int) -> bool:
    return sh("docker", "exec", container, "nc", "-z", "-w", "3", host, str(port),
              check=False).returncode == 0  # fmt: skip


def test_allowlisted_domain_reachable(fw):
    assert reaches(fw.container, "github.com", 443)


@pytest.mark.parametrize("port", [443, 22])
def test_other_address_blocked(fw, port):
    assert not reaches(fw.container, OTHER_IP, port)


def test_allowlisted_subdomain_reachable(fw):
    assert reaches(fw.container, "api.github.com", 443)


def lookup(container: str, name: str, server: str = "") -> subprocess.CompletedProcess:
    at = [f"@{server}"] if server else []
    return sh("docker", "exec", container, "dig", "+short", "+tries=1", "+time=3", *at,
              name, check=False)  # fmt: skip


def test_dns_answers_only_allowlisted_domains(fw):
    assert lookup(fw.container, "github.com").stdout.strip()
    assert not lookup(fw.container, "example.com").stdout.strip()  # no upstream for it


def test_dns_answers_no_denied_subdomain_of_an_allowed_domain(fw):
    assert not lookup(fw.container, "docs.github.com").stdout.strip()
    assert not lookup(fw.container, "x.docs.github.com").stdout.strip()
    assert lookup(fw.container, "www.github.com").stdout.strip()


def test_agent_resolves_only_through_the_firewall(fw):
    upstream = sh("docker", "exec", fw.firewall, "cat", firewall.UPSTREAM).stdout
    for server in firewall.nameservers(upstream):
        assert lookup(fw.container, "github.com", server).returncode != 0
    assert not reaches(fw.container, "1.1.1.1", 53)


def allowed_v4(fw) -> set[str]:
    listing = json.loads(sh("docker", "exec", fw.firewall, "nft", "-j", "list", "set",
                            "inet", "pandora", "allowed_v4").stdout)  # fmt: skip
    return {str(e) for o in listing["nftables"] if "set" in o for e in o["set"].get("elem", [])}


def test_the_agents_answers_are_allowed(fw):
    # a CDN's rotation: whatever address the agent gets is the one allowed
    answers = set(lookup(fw.container, "github.com").stdout.split())
    assert answers and answers <= allowed_v4(fw)


def test_allowlisted_range_reachable(fw_ranges):
    assert reaches(fw_ranges.container, "1.0.0.1", 443)


def test_denied_address_blocked_though_an_allowed_domain_resolves_to_it(fw_ranges):
    assert "1.1.1.1" in lookup(fw_ranges.container, "one.one.one.one").stdout.split()
    assert not reaches(fw_ranges.container, "1.1.1.1", 443)


def test_host_network_blocked(fw):
    route = sh("docker", "exec", fw.container, "ip", "route").stdout
    gateway = route.split("default via ", 1)[1].split()[0]
    assert not reaches(fw.container, gateway, 22)


@pytest.fixture
def listener(tmp_path, fw_image):
    """A container on Docker's default bridge listening on ports 8080 and 8081; yields its
    (private) address."""
    name = f"pandora-test-listener-{tmp_path.name}"
    sh("docker", "run", "-d", "--name", name, PROBE_IMAGE,
       "sh", "-c", "nc -lk 8081 & exec nc -lk 8080")  # fmt: skip
    data = json.loads(sh("docker", "inspect", name).stdout)[0]
    yield data["NetworkSettings"]["Networks"]["bridge"]["IPAddress"]
    docker.remove(name)


def test_unlisted_container_blocked(fw, listener):
    assert not reaches(fw.container, listener, 8080)


@pytest.fixture
def fw_private(tmp_path, fw_image, listener):
    """As fw, allowing only the listener's private address."""
    yield from started(tmp_path, fw_image, [listener], [])


def test_allowlisted_private_address_reachable(fw_private, listener):
    assert reaches(fw_private.container, listener, 8080)
    assert reaches(fw_private.container, listener, 8081)


@pytest.fixture
def fw_port(tmp_path, fw_image, listener):
    """As fw, allowing only port 8080 of the listener."""
    yield from started(tmp_path, fw_image, [f"{listener}:8080"], [])


def test_allowlisted_port_only(fw_port, listener):
    assert reaches(fw_port.container, listener, 8080)
    assert not reaches(fw_port.container, listener, 8081)


def test_blocked_packets_are_logged(fw):
    reaches(fw.container, OTHER_IP, 443)
    for _ in range(50):  # the log reader writes a moment after the reject
        log = sh("docker", "exec", fw.firewall, "cat", firewall.BLOCKED_LOG).stdout
        if ".443: Flags [S]" in log:
            break
        time.sleep(0.1)
    assert ".443: Flags [S]" in log


def test_agent_cannot_change_the_rules(fw):
    # the probe has nft: only permissions stop it
    r = sh("docker", "exec", fw.container, "nft", "flush", "ruleset", check=False)
    assert r.returncode != 0 and "Operation not permitted" in r.stderr
    assert not reaches(fw.container, OTHER_IP, 443)


def test_entrypoint_refuses_a_ruleset_that_is_not_empty(fw):
    # run it again: Pandora's table is already loaded
    r = sh("docker", "exec", fw.firewall, "pandora-firewall", check=False)
    assert r.returncode != 0 and "not empty" in r.stderr


def test_plain_docker_start_reloads_the_rules(fw):
    # a stopped netns loses its rules: the entrypoint must load them again
    sh("docker", "stop", "-t", "1", fw.container, fw.firewall)
    sh("docker", "start", fw.firewall)
    sh("docker", "start", fw.container)
    def cat(path: str) -> str:
        return sh("docker", "exec", fw.firewall, "cat", path).stdout

    listing = json.loads(
        sh("docker", "exec", fw.firewall, "nft", "-j", "list", "ruleset").stdout
    )
    # Docker rewrote resolv.conf at this start: the entrypoint saved it and named dnsmasq again
    firewall.check_loaded(listing, firewall.nameservers(cat(firewall.UPSTREAM)))
    firewall.check_resolver(cat("/etc/resolv.conf"))
    assert reaches(fw.container, "github.com", 443)
    assert not reaches(fw.container, OTHER_IP, 443)


def test_firewall_without_its_ruleset_exits(tmp_path, fw_image):
    p = make_project(tmp_path)
    sh(*firewall.create_argv(p, fw_image, docker.image_id(fw_image), []))
    try:
        sh("docker", "start", p.firewall)
        sh("docker", "wait", p.firewall)
        assert f"no {firewall.RULES}" in docker.logs(p.firewall)
    finally:
        docker.remove(p.firewall)


@pytest.mark.parametrize("process", ["tcpdump", "dnsmasq"])
def test_log_reader_or_resolver_death_stops_the_firewall(fw, process):
    kill = f'for p in /proc/[0-9]*; do grep -qx {process} "$p/comm" && kill "${{p#/proc/}}"; done'
    # no pkill in debian slim; the exec dies with the container (137)
    sh("docker", "exec", fw.firewall, "bash", "-c", kill, check=False)
    sh("docker", "wait", fw.firewall)
    state = sh(
        "docker", "inspect", "-f", "{{.State.Running}}", fw.firewall
    ).stdout.strip()
    assert state == "false"
