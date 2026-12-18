"""Tests for port forwarding: the exec argv, a round trip through a stand-in exec, a host
port in use, and failed connections logged."""

import contextlib
import socket
import time

from pandora import forward
from pandora.config import Port


def free_port() -> int:
    """A loopback TCP port that is free at the time of the call."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(pred, timeout=5.0):
    """Poll `pred` until it is true or `timeout` seconds pass; whether it came true."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def echo_argv(firewall: str, port: int) -> list[str]:
    """Stands in for the exec argv: `cat` echoes the connection back."""
    return ["cat"]


def roundtrip(port: int, data: bytes) -> bytes:
    """Send `data` to the loopback `port`, close the sending side; all that comes back."""
    with socket.create_connection(("127.0.0.1", port), timeout=5) as c:
        c.sendall(data)
        c.shutdown(socket.SHUT_WR)
        return b"".join(iter(lambda: c.recv(4096), b""))


def test_exec_argv_connects_on_loopback_as_nobody():
    argv = forward.exec_argv("pandora-x-fw", 3000)
    assert argv[:6] == ["docker", "exec", "-i", "--user", "nobody", "pandora-x-fw"]
    assert argv[6:8] == ["sh", "-c"]
    assert "TCP4:127.0.0.1:3000" in argv[8] and "TCP6:[::1]:3000" in argv[8]


def test_forwards_a_connection_through_the_exec():
    port, lines = free_port(), []
    with forward.forwarding(
        "fw", [Port("127.0.0.1", port, 80)], log=lines.append, argv=echo_argv
    ):
        assert wait_for(lambda: lines)
        assert roundtrip(port, b"hello") == b"hello"
    assert lines[0] == f"forwarding listen=127.0.0.1:{port} target=80"


def test_passes_the_agents_port_to_the_exec():
    port, seen = free_port(), []

    def argv(firewall, container):
        seen.append((firewall, container))
        return ["cat"]

    with forward.forwarding(
        "fw", [Port("127.0.0.1", port, 8080)], log=lambda _: None, argv=argv
    ):
        assert wait_for(lambda: _connects(port))
        roundtrip(port, b"x")
    assert ("fw", 8080) in seen


def test_no_ports_starts_nothing():
    lines: list[str] = []
    with forward.forwarding("fw", [], log=lines.append):
        pass
    assert lines == []


def test_host_port_in_use_is_retried_until_free():
    taken = socket.create_server(("127.0.0.1", 0))
    port, lines = taken.getsockname()[1], []
    with forward.forwarding(
        "fw", [Port("127.0.0.1", port, 80)], log=lines.append, argv=echo_argv,
        retry=0.05,
    ):  # fmt: skip
        assert wait_for(lambda: lines)
        assert lines[0].startswith(f"bind_failed listen=127.0.0.1:{port} error=")
        time.sleep(0.2)
        assert len(lines) == 1  # logged once, not per retry
        taken.close()
        assert wait_for(lambda: len(lines) == 2)
        assert roundtrip(port, b"after") == b"after"
    assert lines[1] == f"forwarding listen=127.0.0.1:{port} target=80"


def test_failed_connection_logs_the_exec_error():
    port, lines = free_port(), []

    def failing(firewall, container):
        return ["sh", "-c", "echo 'Connection refused' >&2; exit 1"]

    with forward.forwarding(
        "fw", [Port("127.0.0.1", port, 80)], log=lines.append, argv=failing
    ):
        assert wait_for(lambda: lines)
        with contextlib.suppress(ConnectionResetError):  # closed with "x" unread
            roundtrip(port, b"x")
        assert wait_for(lambda: len(lines) == 2)
    assert lines[1] == f'connect_failed listen=127.0.0.1:{port} target=80 error="Connection refused"'


def test_stops_open_connections_at_the_end():
    port = free_port()
    with forward.forwarding(
        "fw", [Port("127.0.0.1", port, 80)], log=lambda _: None,
        argv=lambda f, p: ["sleep", "60"], stop_grace_period=0.1,
    ):  # fmt: skip
        assert wait_for(lambda: _connects(port))
        c = socket.create_connection(("127.0.0.1", port), timeout=5)
        time.sleep(0.2)  # the child started
    start = time.monotonic()
    assert c.recv(1) == b""  # the child was stopped: the connection closed
    assert time.monotonic() - start < 2
    c.close()
    assert not _connects(port)  # the listener is gone


def _connects(port: int) -> bool:
    """Whether something listens on the loopback `port`."""
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
    except OSError:
        return False
    return True
