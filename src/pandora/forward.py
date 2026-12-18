"""Port forwarding: while a session runs, the host's `ports` reach the agent's ports.

Pandora listens on each entry's host address and port; each connection runs `docker exec`
into the firewall, whose socat connects to the agent's port on loopback inside the shared
network namespace (127.0.0.1, else ::1). The ruleset's input chain stays loopback and
replies only: nothing reaches the namespace from outside.
"""

import socket
import subprocess
import threading
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager

from pandora import activity, config
from pandora.config import Port
from pandora.session import ACCEPT_POLL, Children

RETRY = 1.0  # seconds between binds of a host port in use
CONNECT_USER = "nobody"  # socat's user in the firewall: no capabilities

Argv = Callable[[str, int], list[str]]  # (firewall container, agent's port) -> argv


def exec_argv(firewall: str, port: int) -> list[str]:
    """`docker exec` piping stdin/stdout to the agent's port, on IPv4 loopback, else IPv6."""
    connect = f"socat - TCP4:127.0.0.1:{port} || exec socat - TCP6:[::1]:{port}"
    return [
        "docker",
        "exec",
        "-i",
        "--user",
        CONNECT_USER,
        firewall,
        "sh",
        "-c",
        connect,
    ]


@contextmanager
def forwarding(
    firewall: str,
    ports: Iterable[Port],
    *,
    log: Callable[[str], None],
    max_connections: int = config.MAX_CONNECTIONS,
    stop_grace_period: float = config.STOP_GRACE_PERIOD,
    argv: Argv = exec_argv,
    retry: float = RETRY,
) -> Generator[None]:
    """Forward ports into firewall's namespace until the block exits; log gets one line per
    bind, bind error and failed connection.

    A host port in use (another session's, another program's) is retried every retry
    seconds, so a later session takes it over when the first ends. max_connections caps
    the open connections across all ports."""
    ports = tuple(ports)
    if not ports:
        yield
        return
    stopped = threading.Event()
    children = Children()
    slots = threading.BoundedSemaphore(max_connections)  # shared by every port
    forwards = [
        _Forward(p, firewall, argv, retry, log, stopped, children, slots) for p in ports
    ]
    threads = [threading.Thread(target=f.run, daemon=True) for f in forwards]
    for t in threads:
        t.start()
    try:
        yield
    finally:
        stopped.set()
        for t in threads:
            t.join()
        children.stop(stop_grace_period)


class _Forward:
    """One port: its listener and the connections it accepts."""

    def __init__(
        self,
        port: Port,
        firewall: str,
        argv: Argv,
        retry: float,
        log: Callable[[str], None],
        stopped: threading.Event,
        children: Children,
        slots: threading.BoundedSemaphore,
    ):
        self.port, self.firewall, self.argv, self.retry = port, firewall, argv, retry
        self.log, self.stopped, self.children, self.slots = (
            log,
            stopped,
            children,
            slots,
        )
        host = f"[{port.address}]" if ":" in port.address else port.address
        self.name = f"{host}:{port.host}"

    def run(self) -> None:
        listener = self._bind()
        if listener is None:
            return
        with listener:
            self.log(
                f"forwarding {activity.format_fields(listen=self.name, target=self.port.container)}"
            )
            self._accept_loop(listener)

    def _bind(self) -> socket.socket | None:
        """The listening socket, binding again every retry seconds; None once stopped."""
        last = ""
        while not self.stopped.is_set():
            family = socket.AF_INET6 if ":" in self.port.address else socket.AF_INET
            try:
                return socket.create_server(
                    (self.port.address, self.port.host), family=family
                )
            except OSError as e:
                if e.strerror != last:  # once per error, not per retry
                    last = e.strerror or str(e)
                    self.log(
                        f"bind_failed {activity.format_fields(listen=self.name, error=last, retrying='true')}"
                    )
            self.stopped.wait(self.retry)
        return None

    def _accept_loop(self, listener: socket.socket) -> None:
        listener.settimeout(ACCEPT_POLL)
        while not self.stopped.is_set():
            if not self.slots.acquire(timeout=ACCEPT_POLL):
                continue
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                self.slots.release()
                continue
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        try:
            with conn:
                conn.setblocking(True)  # the child gets the fd itself
                done = self.children.run(
                    self.argv(self.firewall, self.port.container),
                    stdin=conn, stdout=conn, stderr=subprocess.PIPE, text=True,
                )  # fmt: skip
            if done is not None and done.returncode != 0:
                last = (done.stderr or "").strip().splitlines()[-1:] or ["no output"]
                self.log(
                    f"connect_failed {activity.format_fields(listen=self.name, target=self.port.container, error=last[0])}"
                )
        except OSError as e:
            self.log(f"error {activity.format_fields(listen=self.name, error=str(e))}")
        finally:
            self.slots.release()
