"""Docker behaviour tests for the firewall: what the agent's network namespace can reach."""

import json
import socket
import subprocess
import time

import pytest

from pandora import docker, firewall, forward, images
from pandora.config import Port
from pandora.project import Project, project_key

pytestmark = pytest.mark.docker


def sh(
    *args: str, check: bool = True, input: str | None = None
) -> subprocess.CompletedProcess:
    return subprocess.run(
        args, check=check, capture_output=True, text=True, input=input
    )


def make_project(tmp_path) -> Project:
    """A project in tmp; nothing is created on disk."""
    path = tmp_path / "proj"
    key = project_key(path)
    return Project(main_worktree=path, here=path, key=key, state_dir=tmp_path / key)


# The tests probe from this test-only image (nc, dig, ip, nft, curl, openssl), joined to
# the firewall's netns as the agent is: the firewall image carries no probe tools.
PROBE_IMAGE = "pandora-test-probe"
PROBE_DOCKERFILE = """FROM debian:13-slim
RUN apt-get update && apt-get install -y --no-install-recommends \\
    netcat-openbsd dnsutils iproute2 nftables curl ca-certificates openssl \\
    && rm -rf /var/lib/apt/lists/*
"""


@pytest.fixture(scope="session")
def fw_image() -> str:
    """Build the probe image and the firewall image, once per run; the firewall's tag."""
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


# nip.io's DNS answers <address>.nip.io with that address: anyone's name for a private one
PRIVATE_NAME, PRIVATE_IP = "10.1.2.3.nip.io", "10.1.2.3"


@pytest.fixture
def fw_nip(tmp_path, fw_image):
    """As fw, allowing nip.io."""
    yield from started(tmp_path, fw_image, ["nip.io"], [])


@pytest.fixture
def fw_nip_private(tmp_path, fw_image):
    """As fw_nip, with nip.io in private_dns."""
    yield from started(tmp_path, fw_image, ["nip.io"], [], private_dns=("nip.io",))


@pytest.fixture
def fw_relay(tmp_path, fw_image):
    """As fw with the hostname check, also allowing githubusercontent.com and cloudflare.com
    (an HTTPS record upstream)."""
    allow = ["github.com", "githubusercontent.com", "cloudflare.com"]
    yield from started(
        tmp_path, fw_image, allow, ["docs.github.com"], check_hostnames=True
    )


def started(
    tmp_path,
    fw_image,
    allowlist: list[str],
    denylist: list[str],
    check_hostnames: bool = False,
    private_dns: tuple[str, ...] = (),
):
    """Start a firewall with these lists and a probe in the agent's place, hardened as the
    agent is; yield the project; remove both after. Fixtures `yield from` it."""
    p = make_project(tmp_path)
    entries = firewall.compose(allowlist, [], denylist=denylist, private_dns=private_dns)
    image_id = docker.image_id(fw_image)
    firewall.start(p, entries, fw_image, image_id, check_hostnames=check_hostnames)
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
    """Whether a TCP connection from `container` to host:port opens within 3 s."""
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
    """dig +short for `name` in `container`, at its resolver or `server`; one 3 s try."""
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


def test_blocked_lookups_are_logged_with_the_name(fw):
    lookup(fw.container, "github.com")
    lookup(fw.container, "example.com")  # not allowlisted
    lookup(fw.container, "docs.github.com")  # carved out of github.com
    want = [
        "dns: allowed host=github.com",
        "dns: blocked host=example.com",
        "dns: blocked host=docs.github.com",
    ]
    for _ in range(50):  # dnsmasq's stderr reaches docker logs a moment later
        log = docker.output(fw.firewall)
        if all(w in log for w in want):
            break
        time.sleep(0.1)
    assert all(log.count(w) == 1 for w in want), log  # a lookup's queries: one line
    assert "blocked host=github.com" not in log and "query[" not in log, log


def test_agent_resolves_only_through_the_firewall(fw):
    upstream = sh("docker", "exec", fw.firewall, "cat", firewall.UPSTREAM).stdout
    for server in firewall.nameservers(upstream):
        assert lookup(fw.container, "github.com", server).returncode != 0
    assert not reaches(fw.container, "1.1.1.1", 53)


def resolved_v4(fw) -> set[str]:
    """The firewall's resolved_v4 set: the IPv4 addresses dnsmasq added from its answers."""
    listing = json.loads(sh("docker", "exec", fw.firewall, "nft", "-j", "list", "set",
                            "inet", "pandora", "resolved_v4").stdout)  # fmt: skip
    return {
        str(e)
        for o in listing["nftables"]
        if "set" in o
        for e in o["set"].get("elem", [])
    }


def test_the_agents_answers_are_allowed(fw):
    # a CDN's rotation: whatever address the agent gets is the one allowed
    answers = set(lookup(fw.container, "github.com").stdout.split())
    assert answers and answers <= resolved_v4(fw)


def test_allowlisted_range_reachable(fw_ranges):
    assert reaches(fw_ranges.container, "1.0.0.1", 443)
    for _ in range(50):
        log = docker.output(fw_ranges.firewall)
        if "packet: allowed " in log and "> 1.0.0.1.443: tcp" in log:
            break
        time.sleep(0.1)
    assert "packet: allowed " in log and "> 1.0.0.1.443: tcp" in log


def test_denied_address_blocked_though_an_allowed_domain_resolves_to_it(fw_ranges):
    assert "1.1.1.1" in lookup(fw_ranges.container, "one.one.one.one").stdout.split()
    assert not reaches(fw_ranges.container, "1.1.1.1", 443)
    for _ in range(50):
        log = docker.output(fw_ranges.firewall)
        if "packet: denied " in log and "> 1.1.1.1.443: tcp" in log:
            break
        time.sleep(0.1)
    assert "packet: denied " in log and "> 1.1.1.1.443: tcp" in log


def test_private_answer_of_an_allowed_domain_is_dropped(fw_nip):
    assert not lookup(fw_nip.container, PRIVATE_NAME).stdout.strip()
    assert PRIVATE_IP not in resolved_v4(fw_nip)
    line = f'dns: warn msg="possible DNS-rebind attack detected: {PRIVATE_NAME}"'
    for _ in range(50):  # dnsmasq's stderr reaches docker logs a moment later
        if line in docker.output(fw_nip.firewall):
            break
        time.sleep(0.1)
    assert line in docker.output(fw_nip.firewall)


def test_private_dns_domain_answers_private_addresses(fw_nip_private):
    assert lookup(fw_nip_private.container, PRIVATE_NAME).stdout.split() == [PRIVATE_IP]
    assert PRIVATE_IP in resolved_v4(fw_nip_private)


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


HOST_PORTS = (18480, 18481)  # the host listener's; unlikely to be in use on the host


@pytest.fixture
def host_listener(tmp_path, fw_image):
    """A listener on the Docker host's network (all addresses), on HOST_PORTS."""
    name = f"pandora-test-host-listener-{tmp_path.name}"
    a, b = HOST_PORTS
    sh("docker", "run", "-d", "--name", name, "--network", "host", PROBE_IMAGE,
       "sh", "-c", f"nc -lk {b} & exec nc -lk {a}")  # fmt: skip
    yield
    docker.remove(name)


@pytest.fixture
def fw_host(tmp_path, fw_image, host_listener):
    """As fw, allowing the host's first listener port only."""
    yield from started(tmp_path, fw_image, [f"host-gateway:{HOST_PORTS[0]}"], [])


def host_address(container: str) -> str:
    """The IPv4 address firewall.HOST_NAME resolves to in `container`."""
    out = sh("docker", "exec", container, "getent", "ahostsv4", firewall.HOST_NAME)
    return out.stdout.split()[0]


def test_host_gateway_port_reachable_by_the_hosts_name(fw_host):
    assert reaches(fw_host.container, firewall.HOST_NAME, HOST_PORTS[0])
    assert not reaches(fw_host.container, firewall.HOST_NAME, HOST_PORTS[1])


def test_host_name_resolves_though_the_host_is_not_allowlisted(fw, host_listener):
    # the agent learns the name is blocked (logged), not unknown
    assert host_address(fw.container)
    assert not reaches(fw.container, firewall.HOST_NAME, HOST_PORTS[0])


def test_blocked_packets_are_logged(fw):
    reaches(fw.container, OTHER_IP, 443)
    for _ in range(50):  # the log reader writes a moment after the reject
        log = docker.output(fw.firewall)
        if "packet: blocked " in log and f"> {OTHER_IP}.443: tcp" in log:
            break
        time.sleep(0.1)
    assert "packet: blocked " in log and f"> {OTHER_IP}.443: tcp" in log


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

    # the entrypoint loads the table once dnsmasq and the relay listen
    for _ in range(50):
        listing = json.loads(
            sh("docker", "exec", fw.firewall, "nft", "-j", "list", "ruleset").stdout
        )
        if len(listing["nftables"]) > 1:  # more than the metainfo
            break
        time.sleep(0.1)
    # Docker rewrote resolv.conf at this start: the entrypoint saved it and named dnsmasq again
    firewall.check_loaded(listing, firewall.nameservers(cat(firewall.UPSTREAM)))
    firewall.check_resolver(cat("/etc/resolv.conf"))
    assert reaches(fw.container, "github.com", 443)
    assert not reaches(fw.container, OTHER_IP, 443)


def test_firewall_without_its_ruleset_exits(tmp_path, fw_image):
    p = make_project(tmp_path)
    image_id = docker.image_id(fw_image)
    sh(*firewall.create_argv(p, fw_image, image_id, [], check_hostnames=False))
    try:
        sh("docker", "start", p.firewall)
        sh("docker", "wait", p.firewall)
        assert f"no {firewall.RULES}" in docker.logs(p.firewall)
    finally:
        docker.remove(p.firewall)


@pytest.mark.parametrize("process", ["tcpdump", "dnsmasq", "haproxy"])
def test_log_reader_or_resolver_death_stops_the_firewall(fw, process):
    kill = f'for p in /proc/[0-9]*; do grep -qx {process} "$p/comm" && kill "${{p#/proc/}}"; done'
    # no pkill in debian slim; the exec dies with the container (137)
    sh("docker", "exec", fw.firewall, "bash", "-c", kill, check=False)
    sh("docker", "wait", fw.firewall)
    state = sh(
        "docker", "inspect", "-f", "{{.State.Running}}", fw.firewall
    ).stdout.strip()
    assert state == "false"


# The hostname check (the relay). GitHub Pages serves every *.github.io site from the
# addresses of pages.github.com, which github.com's allowlisting resolves: a co-tenant.
PAGES_SITE = "octocat.github.io"


def address(container: str, name: str) -> str:
    """name's address, resolved as the agent does: dnsmasq adds it to the resolved sets."""
    answers = lookup(container, name).stdout.split()  # a CNAME comes first
    assert answers, f"no address for {name}"
    return answers[-1]


def curl(container: str, *args: str) -> subprocess.CompletedProcess:
    """curl args in container; stdout: the HTTP status (000 when none)."""
    return sh("docker", "exec", container, "curl", "-sS", "-m", "10", "-o", "/dev/null",
              "-w", "%{http_code}", *args, check=False)  # fmt: skip


def https_as(container: str, name: str, ip: str) -> subprocess.CompletedProcess:
    """https://name with the agent choosing ip: TLS server name name, sent to ip."""
    return curl(container, "--resolve", f"{name}:443:{ip}", f"https://{name}")


@pytest.mark.parametrize(
    "url, want", [("https://github.com", "200"), ("http://github.com", "301"),
                  ("https://raw.githubusercontent.com", "301")]
)  # fmt: skip
def test_relay_passes_allowlisted_names(fw_relay, url, want):
    assert curl(fw_relay.container, url).stdout == want
    for _ in range(50):
        log = docker.output(fw_relay.firewall)
        if "relay: allowed " in log:
            break
        time.sleep(0.1)
    assert "relay: allowed " in log
    # HAProxy's uid-0 upstream socket is not double-logged by packet: allowed
    assert not any("packet: allowed " in ln and ".443:" in ln for ln in log.splitlines())


@pytest.mark.parametrize("name", [PAGES_SITE, "github.com.example.org"])
def test_relay_refuses_other_server_names_on_an_allowed_address(fw_relay, name):
    # github.com.example.org: a suffix that ends with github.com but no .github.com
    ip = address(fw_relay.container, "pages.github.com")
    assert https_as(fw_relay.container, name, ip).returncode != 0


def test_relay_refuses_other_hosts_on_an_allowed_address(fw_relay):
    ip = address(fw_relay.container, "pages.github.com")
    r = curl(fw_relay.container, "-H", f"Host: {PAGES_SITE}", f"http://{ip}/")
    assert r.stdout == "403"


def test_relay_dials_the_name_not_the_agents_address(fw_relay):
    # an allowed address of another domain's CDN: on its own, it serves no github.com
    ip = address(fw_relay.container, "raw.githubusercontent.com")
    assert https_as(fw_relay.container, "github.com", ip).stdout == "200"


def test_relay_refuses_tls_without_a_server_name(fw_relay):
    ip = address(fw_relay.container, "github.com")
    r = sh("docker", "exec", fw_relay.container, "openssl", "s_client", "-connect",
           f"{ip}:443", "-noservername", input="", check=False)  # fmt: skip
    assert "BEGIN CERTIFICATE" not in r.stdout


def test_relay_refuses_a_carved_subdomain(fw_relay):
    # dnsmasq answers nothing for it, so the relay's own lookup fails
    ip = address(fw_relay.container, "github.com")
    assert https_as(fw_relay.container, "docs.github.com", ip).returncode != 0
    r = curl(fw_relay.container, "-H", "Host: docs.github.com", f"http://{ip}/")
    assert r.stdout == "502"


def test_relay_refusals_are_logged_with_the_name(fw_relay):
    ip = address(fw_relay.container, "github.com")
    https_as(fw_relay.container, PAGES_SITE, ip)
    curl(fw_relay.container, "-H", "Host: example.github.io", f"http://{ip}/")
    want = [
        f"relay: blocked proto=tls host={PAGES_SITE}",
        "relay: blocked proto=http host=example.github.io status=403",
    ]
    for _ in range(50):  # HAProxy logs when the connection ends
        log = docker.output(fw_relay.firewall)
        lines = [ln for ln in log.splitlines() if " relay: " in ln]
        if all(any(w in ln for ln in lines) for w in want):
            break
        time.sleep(0.1)
    assert all(any(w in ln for ln in lines) for w in want), log


def test_relay_leaves_other_ports_to_the_address_rules(fw_relay):
    assert reaches(fw_relay.container, "github.com", 22)
    assert not reaches(fw_relay.container, OTHER_IP, 443)


def test_https_records_are_filtered(fw_relay):
    # no ECH config: a client sends its server name in clear, for the relay
    # A still answers
    assert lookup(fw_relay.container, "cloudflare.com").stdout.strip()
    https = sh("docker", "exec", fw_relay.container, "dig", "+short", "+tries=1",
               "+time=3", "cloudflare.com", "HTTPS", check=False)  # fmt: skip
    assert https.returncode == 0 and not https.stdout.strip()


def udp_443(container: str, ip: str) -> str:
    """dig's output for a query to ip's UDP 443, as QUIC's first packet goes: an ICMP
    reject fails fast ("unreachable"), a packet let out times out (nothing answers)."""
    r = sh("docker", "exec", container, "dig", "+tries=1", "+time=2", "-p", "443",
           f"@{ip}", "github.com", check=False)  # fmt: skip
    return r.stdout + r.stderr


def test_relay_rejects_quic_to_resolved_addresses(fw_relay):
    out = udp_443(fw_relay.container, address(fw_relay.container, "github.com"))
    assert "unreachable" in out


def test_without_the_check_quic_and_other_server_names_pass(fw):
    ip = address(fw.container, "pages.github.com")
    assert https_as(fw.container, PAGES_SITE, ip).stdout in ("200", "301")
    assert "unreachable" not in udp_443(fw.container, ip)


def test_a_restarted_firewall_keeps_and_checks_the_hostname_check(fw_relay):
    # start_checked reads the check from the firewall's label: the nat chain must load
    sh("docker", "stop", "-t", "1", fw_relay.container, fw_relay.firewall)
    firewall.start_checked(fw_relay)
    sh("docker", "start", fw_relay.container)
    ip = address(fw_relay.container, "pages.github.com")
    assert https_as(fw_relay.container, PAGES_SITE, ip).returncode != 0


# The reload: the agent keeps the firewall's netns while the firewall's config changes


def reload(p: Project, fw_image: str, allowlist, denylist=(), check_hostnames=False):
    """firewall.reload of p's firewall with these lists."""
    entries = firewall.compose(allowlist, [], denylist=denylist)
    firewall.reload(p, entries, docker.image_id(fw_image),
                    check_hostnames=check_hostnames, config_hash="test")  # fmt: skip


def started_at(container: str) -> str:
    """When `container` last started, as docker inspect reports it."""
    return sh("docker", "inspect", "-f", "{{.State.StartedAt}}", container).stdout


def test_reload_applies_a_new_allowlist_and_keeps_both_containers(fw, fw_image):
    before = started_at(fw.container), started_at(fw.firewall)
    assert not lookup(fw.container, "example.com").stdout.strip()
    reload(fw, fw_image, ["github.com", "example.com"], ["docs.github.com"])
    assert reaches(fw.container, "example.com", 443)
    assert reaches(fw.container, "github.com", 443)
    assert not lookup(fw.container, "docs.github.com").stdout.strip()
    assert not reaches(fw.container, OTHER_IP, 443)
    assert (started_at(fw.container), started_at(fw.firewall)) == before
    assert "firewall: reloaded" in docker.output(fw.firewall)
    assert firewall.applied(fw.firewall) == {
        "config_hash": "test",
        "check_hostnames": False,
    }


def test_reload_takes_out_what_the_allowlist_no_longer_has(fw, fw_image):
    ip = address(fw.container, "github.com")
    reload(fw, fw_image, ["example.com"])
    assert not lookup(fw.container, "github.com").stdout.strip()
    assert not reaches(fw.container, ip, 443)  # the resolved sets start empty
    assert reaches(fw.container, "example.com", 443)


def test_reload_turns_the_hostname_check_on_and_a_restart_keeps_it(fw, fw_image):
    ip = address(fw.container, "pages.github.com")
    assert https_as(fw.container, PAGES_SITE, ip).stdout in ("200", "301")
    reload(fw, fw_image, ["github.com"], check_hostnames=True)
    ip = address(fw.container, "pages.github.com")
    assert https_as(fw.container, PAGES_SITE, ip).returncode != 0
    assert curl(fw.container, "https://github.com").stdout == "200"
    # start_checked takes the check from the reload, not the label (false): the nat chain
    sh("docker", "stop", "-t", "1", fw.container, fw.firewall)
    firewall.start_checked(fw)
    sh("docker", "start", fw.container)
    ip = address(fw.container, "pages.github.com")
    assert https_as(fw.container, PAGES_SITE, ip).returncode != 0


def test_reload_keeps_open_connections(tmp_path, fw_image):
    sink = f"pandora-test-sink-{tmp_path.name}"
    # it keeps running after the connection closes, for the check below
    sh("docker", "run", "-d", "--name", sink, PROBE_IMAGE,
       "sh", "-c", "nc -l 9000 >/tmp/got; sleep infinity")  # fmt: skip
    gen = None
    try:
        data = json.loads(sh("docker", "inspect", sink).stdout)[0]
        ip = data["NetworkSettings"]["Networks"]["bridge"]["IPAddress"]
        gen = started(tmp_path, fw_image, [ip], [])
        p = next(gen)
        # the agent's connection: opened before the reload, written to after it
        script = (f"exec 3<>/dev/tcp/{ip}/9000; touch /tmp/open; "
                  "while [ ! -e /tmp/go ]; do sleep 0.1; done; "
                  "echo after >&3 && touch /tmp/sent")  # fmt: skip
        sh("docker", "exec", "-d", p.container, "bash", "-c", script)
        wait_for(lambda: sh("docker", "exec", p.container, "test", "-e", "/tmp/open",
                            check=False).returncode == 0)  # fmt: skip
        reload(p, fw_image, [])  # the sink's address: no longer allowed
        sh("docker", "exec", p.container, "touch", "/tmp/go")
        wait_for(lambda: sh("docker", "exec", p.container, "test", "-e", "/tmp/sent",
                            check=False).returncode == 0)  # fmt: skip
        for _ in range(50):
            got = sh("docker", "exec", sink, "cat", "/tmp/got", check=False)
            if "after" in got.stdout:
                break
            time.sleep(0.1)
        assert "after" in got.stdout, (got.stdout, got.stderr)
    finally:
        if gen:
            next(gen, None)  # removes the firewall and the probe
        docker.remove(sink)


def wait_for(condition, tries: int = 50) -> None:
    """Poll `condition` every 0.1 s, `tries` times; fail the test if it never holds."""
    for _ in range(tries):
        if condition():
            return
        time.sleep(0.1)
    raise AssertionError("timed out")


def test_reload_refuses_a_bad_config_and_keeps_the_running_one(fw):
    for path in (firewall.RULES, firewall.DNSMASQ_CONF, firewall.RELAY_CONF):
        sh("docker", "exec", fw.firewall, "cp", path, f"{path}.new")
    sh(
        "docker",
        "exec",
        fw.firewall,
        "sh",
        "-c",
        f"echo nonsense >>{firewall.RULES}.new",
    )
    r = sh("docker", "exec", fw.firewall, "pandora-firewall", "reload", check=False)
    assert r.returncode != 0 and "does not load" in r.stderr
    assert reaches(fw.container, "github.com", 443)
    assert not reaches(fw.container, OTHER_IP, 443)
    # the next reload starts from no new files
    r = sh("docker", "exec", fw.firewall, "ls", f"{firewall.RULES}.new", check=False)
    assert r.returncode != 0


def test_a_relay_death_after_a_reload_still_stops_the_firewall(fw, fw_image):
    reload(fw, fw_image, ["github.com"])
    test_log_reader_or_resolver_death_stops_the_firewall(fw, "haproxy")


@pytest.mark.parametrize("address", ["127.0.0.1", "::1"])
def test_ports_reach_the_agents_loopback_server(fw, address):
    """A server on the agent's loopback only (a dev server's default) answers through
    `ports`; the ruleset's input chain stays loopback and replies only."""
    sh("docker", "exec", "-d", fw.container,
       "sh", "-c", f"echo hi | nc -N -l {address} 8000")  # fmt: skip
    time.sleep(0.5)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        host_port = s.getsockname()[1]
    lines: list[str] = []
    with forward.forwarding(
        fw.firewall, [Port("127.0.0.1", host_port, 8000)], log=lines.append
    ):
        end = time.monotonic() + 5
        while not lines and time.monotonic() < end:
            time.sleep(0.05)
        with socket.create_connection(("127.0.0.1", host_port), timeout=10) as c:
            c.shutdown(socket.SHUT_WR)
            got = b"".join(iter(lambda: c.recv(4096), b""))
    assert got == b"hi\n", lines
