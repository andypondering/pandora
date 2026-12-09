"""Docker behaviour tests for the firewall: what the agent's network namespace can reach.

Docker tests are slow: `uv run pytest -m docker` to run these. They build `pandora-fw:1`
(pulling debian:13-slim), start a firewall allowing github.com, and probe from a container
joined to its netns with no capabilities (as the agent's). The probe image is test-only,
so the firewall image carries no probe tools.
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


PROBE_IMAGE = "pandora-test-probe"
PROBE_DOCKERFILE = """FROM debian:13-slim
RUN apt-get update && apt-get install -y --no-install-recommends \\
    netcat-openbsd dnsutils iproute2 nftables && rm -rf /var/lib/apt/lists/*
"""


@pytest.fixture(scope="session")
def fw_image() -> str:
    sh("docker", "build", "-q", "-t", PROBE_IMAGE, "-", input=PROBE_DOCKERFILE)
    return images.build_firewall()


@pytest.fixture
def fw(tmp_path, fw_image):
    """A started firewall allowing github.com, with a probe joined to its netns (as the
    agent's, at p.container); both removed after."""
    p = make_project(tmp_path)
    firewall.start(p, ["github.com"], fw_image, docker.image_id(fw_image))
    sh("docker", "run", "-d", "--name", p.container, f"--network=container:{p.firewall}",
       "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
       PROBE_IMAGE, "sleep", "infinity")  # fmt: skip
    yield p
    docker.remove(p.container)
    docker.remove(p.firewall)


def reaches(container: str, host: str, port: int) -> bool:
    return sh("docker", "exec", container, "nc", "-z", "-w", "3", host, str(port),
              check=False).returncode == 0  # fmt: skip


def test_allowlisted_domain_reachable(fw):
    assert reaches(fw.container, "github.com", 443)


@pytest.mark.parametrize("port", [443, 22])
def test_other_domain_blocked(fw, port):
    assert not reaches(fw.container, "example.com", port)


def test_dns_only_to_the_resolver(fw):
    assert sh("docker", "exec", fw.container, "nslookup", "example.com").returncode == 0
    assert not reaches(fw.container, "1.1.1.1", 53)


def test_host_network_blocked(fw):
    route = sh("docker", "exec", fw.container, "ip", "route").stdout
    gateway = route.split("default via ", 1)[1].split()[0]
    assert not reaches(fw.container, gateway, 22)


def test_blocked_packets_are_logged(fw):
    reaches(fw.container, "example.com", 443)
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
    assert not reaches(fw.container, "example.com", 443)


def test_entrypoint_refuses_a_ruleset_that_is_not_empty(fw):
    # run it again: Pandora's table is already loaded
    r = sh("docker", "exec", fw.firewall, "pandora-firewall", check=False)
    assert r.returncode != 0 and "not empty" in r.stderr


def test_plain_docker_start_reloads_the_rules(fw):
    # a stopped netns loses its rules: the entrypoint must load them again
    sh("docker", "stop", "-t", "1", fw.container, fw.firewall)
    sh("docker", "start", fw.firewall)
    sh("docker", "start", fw.container)
    resolv_conf = sh("docker", "exec", fw.firewall, "cat", "/etc/resolv.conf").stdout
    listing = json.loads(
        sh("docker", "exec", fw.firewall, "nft", "-j", "list", "ruleset").stdout
    )
    firewall.check_loaded(listing, firewall.nameservers(resolv_conf))
    assert reaches(fw.container, "github.com", 443)
    assert not reaches(fw.container, "example.com", 443)


def test_firewall_without_its_ruleset_exits(tmp_path, fw_image):
    p = make_project(tmp_path)
    sh(*firewall.create_argv(p, fw_image, docker.image_id(fw_image), []))
    try:
        sh("docker", "start", p.firewall)
        sh("docker", "wait", p.firewall)
        assert f"no {firewall.RULES}" in docker.logs(p.firewall)
    finally:
        docker.remove(p.firewall)


def test_log_reader_death_stops_the_firewall(fw):
    kill = 'for p in /proc/[0-9]*; do grep -qx tcpdump "$p/comm" && kill "${p#/proc/}"; done'
    # no pkill in debian slim; the exec dies with the container (137)
    sh("docker", "exec", fw.firewall, "sh", "-c", kill, check=False)
    sh("docker", "wait", fw.firewall)
    state = sh(
        "docker", "inspect", "-f", "{{.State.Running}}", fw.firewall
    ).stdout.strip()
    assert state == "false"
