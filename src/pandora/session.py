"""The session proxy: while `pandora AGENT` runs, it serves the agent's `origin` on a unix
socket in <state dir>/origin/, which the agent container sees at /run/pandora/.

Contract with the image's `pandora-origin`: one request line per connection, naming the
clone by its path under /workspaces (DEST), which the project's recorded repos map to a
host repo. `upload-pack DEST` serves the agent's fetch from the host repo; `published
DEST` says the agent pushed to its outbox, and the host repo fetches it.
"""

import os
import signal
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from pandora import HOST_GIT, Error, activity, clone, config
from pandora.project import Project, Repo, make_state_dir

SOCKET_DIR = "origin"  # in the state dir; mounted at /run/pandora/
REQUEST_MAX = 4096  # bytes of the request line
ACCEPT_POLL = 0.1  # seconds between checks for the session's end
# Only branches and tags: not the stash, other remotes' refs, notes or anything else.
HIDE_REFS = ("refs/", "!refs/heads/", "!refs/tags/")
# Pinned off: the user's global config could turn them on, serving hidden refs' objects.
ALLOW_SHA1 = ("allowTipSHA1InWant", "allowReachableSHA1InWant", "allowAnySHA1InWant")
EVENTS = {"upload-pack": "agent_fetch", "published": "agent_push"}  # activity log names


def socket_dir(project: Project) -> Path:
    """The dir of project's session sockets, in its state dir; may not exist yet."""
    return project.state_dir / SOCKET_DIR


def make_socket_dir(project: Project) -> Path:
    """The socket dir, made 0700 if missing: the agent container's bind source."""
    d = socket_dir(project)
    make_state_dir(project.state_dir)
    d.mkdir(mode=0o700, exist_ok=True)
    d.chmod(0o700)
    return d


@contextmanager
def serving(
    project: Project,
    *,
    request_timeout: float = config.REQUEST_TIMEOUT,
    max_connections: int = config.MAX_CONNECTIONS,
    push_fetch_timeout: float = config.PUSH_FETCH_TIMEOUT,
    stop_grace_period: float = config.STOP_GRACE_PERIOD,
    say: Callable[[str], None] = lambda _: None,
) -> Generator[Path]:
    """Serve the agent's origin on <state dir>/origin/<pid>.sock until the block exits.
    At the exit, open connections and upload-packs stop at once; a push's fetch gets
    push_fetch_timeout to finish, and say tells the user the exit waits on it.
    WARN: binds via chdir, process-wide: enter before starting other threads."""
    d = make_socket_dir(project)
    _remove_stale(d)
    path = d / f"{os.getpid()}.sock"
    listener = _bind(path)
    server = _Server(project, listener, request_timeout, max_connections)
    thread = threading.Thread(target=server.accept_loop, daemon=True)
    thread.start()
    try:
        yield path
    finally:
        server.stopped.set()
        thread.join()
        listener.close()
        path.unlink(missing_ok=True)
        server.stop(push_fetch_timeout, stop_grace_period, say)


def read_request(conn: socket.socket, timeout: float | None = None) -> str:
    """The connection's first line, read a byte at a time (what follows is git's); "" on
    EOF or an overlong line. timeout: for the whole line; past it, TimeoutError."""
    end = None if timeout is None else time.monotonic() + timeout
    line = b""
    while len(line) <= REQUEST_MAX:
        if end is not None:
            left = end - time.monotonic()
            if left <= 0:
                raise TimeoutError("request line too slow")
            conn.settimeout(left)
        c = conn.recv(1)
        if not c:
            return ""
        if c == b"\n":
            return line.decode("ascii", "replace")
        line += c
    return ""


def upload_pack_argv(git_dir: str) -> list[str]:
    """The host's `git upload-pack` for git_dir, serving branches and tags only."""
    hide = (a for ref in HIDE_REFS for a in ("-c", f"uploadpack.hideRefs={ref}"))
    deny = (a for key in ALLOW_SHA1 for a in ("-c", f"uploadpack.{key}=false"))
    return [*HOST_GIT, *hide, *deny, "upload-pack", "--strict", git_dir]


def upload_pack_env(environ: Mapping[str, str]) -> dict[str, str]:
    """environ for upload-pack, pinned to protocol v0."""
    # WARN: with v2, upload-pack serves any object by SHA, hidden refs' too; v0 refuses.
    return {k: v for k, v in environ.items() if k != "GIT_PROTOCOL"}


class Children:
    """Child processes, each in its own process group; stop() ends them and refuses more."""

    def __init__(self):
        self._lock = threading.Lock()
        self._procs: set[subprocess.Popen] = set()
        self.stopped = False

    def run(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess | None:
        """subprocess.run's result; None if stop() refused or ended it. Raises OSError."""
        with self._lock:
            if self.stopped:
                return None
            # its own group: stop() reaches its children too (git's remote helper, docker)
            p = subprocess.Popen(argv, start_new_session=True, **kwargs)
            self._procs.add(p)
        try:
            out, err = p.communicate()
        finally:
            with self._lock:
                self._procs.discard(p)
        if self.stopped and p.returncode < 0:
            return None
        return subprocess.CompletedProcess(argv, p.returncode, out, err)

    def stop(self, grace: float) -> None:
        """SIGTERM each group, SIGKILL what is left after grace seconds."""
        with self._lock:
            self.stopped = True
            procs = list(self._procs)
        for p in procs:
            _signal_group(p, signal.SIGTERM)
        end = time.monotonic() + grace
        for p in procs:
            try:
                p.wait(max(0, end - time.monotonic()))
            except subprocess.TimeoutExpired:
                pass
            _signal_group(p, signal.SIGKILL)  # the leader may be gone, its group not
            p.wait()


def _signal_group(p: subprocess.Popen, sig: int) -> None:
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(p.pid, sig)


class Fetcher:
    """Runs fetch on trigger(), in a thread; triggers during a run coalesce into one more."""

    def __init__(self, fetch: Callable[[], None]):
        self._fetch = fetch
        self._idle = threading.Condition()
        self._running = False
        self._queued = False

    @property
    def busy(self) -> bool:
        """Whether a fetch is running."""
        with self._idle:
            return self._running

    def wait_idle(self, timeout: float) -> bool:
        """Wait for the run and any queued one to end; False past timeout."""
        with self._idle:
            return self._idle.wait_for(lambda: not self._running, max(0, timeout))

    def trigger(self) -> None:
        """Start a fetch, or queue one if a fetch is running."""
        with self._idle:
            if self._running:
                self._queued = True
                return
            self._running = True
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while True:
            with suppress(Exception):  # a failed fetch must not wedge the worker
                self._fetch()
            with self._idle:
                if not self._queued:
                    self._running = False
                    self._idle.notify_all()
                    return
                self._queued = False


class _Server:
    def __init__(
        self,
        project: Project,
        listener: socket.socket,
        request_timeout: float,
        max_connections: int,
    ):
        self.project = project
        self.listener = listener
        self.request_timeout = request_timeout
        # a slot per connection; at the limit, new ones wait in the listen queue
        self.slots = threading.BoundedSemaphore(max_connections)
        self.stopped = threading.Event()
        self._fetchers: dict[Repo, Fetcher] = {}  # one per repo: coalesced per repo
        self._lock = threading.Lock()
        self._conns: set[socket.socket] = set()
        self.packs, self.fetches = Children(), Children()  # upload-packs, push fetches

    def stop(
        self, push_fetch_timeout: float, grace: float, say: Callable[[str], None]
    ) -> None:
        """End the session's work: connections and upload-packs at once; push fetches
        after push_fetch_timeout. Call once accept_loop has returned."""
        with self._lock:
            conns, fetchers = list(self._conns), list(self._fetchers.values())
        for conn in conns:  # also ends reads of a request line and upload-pack's I/O
            with suppress(OSError):
                conn.shutdown(socket.SHUT_RDWR)
        self.packs.stop(grace)
        if any(f.busy for f in fetchers):
            say(
                f"fetching the agent's push, up to {push_fetch_timeout:g} s"
                " (session.git_push_fetch_timeout)"
            )
        end = time.monotonic() + push_fetch_timeout
        for f in fetchers:
            f.wait_idle(end - time.monotonic())
        self.fetches.stop(grace)
        for f in fetchers:  # a stopped fetch logs it: wait for that, briefly
            f.wait_idle(grace)

    def accept_loop(self) -> None:
        self.listener.settimeout(ACCEPT_POLL)
        while not self.stopped.is_set():
            if not self.slots.acquire(timeout=ACCEPT_POLL):
                continue
            try:
                conn, _ = self.listener.accept()
            except TimeoutError:
                self.slots.release()
                continue
            threading.Thread(target=self.handle, args=(conn,), daemon=True).start()

    def handle(self, conn: socket.socket) -> None:
        with self._lock:
            self._conns.add(conn)
        try:
            self.serve(conn)
        finally:
            with self._lock:
                self._conns.discard(conn)
            self.slots.release()

    def serve(self, conn: socket.socket) -> None:
        """Answer conn's request, then close it. An unknown DEST is logged; anything
        else unknown, including pandora-origin's empty liveness probe, just closes."""
        with conn:
            try:
                request = read_request(conn, self.request_timeout)
            except OSError:  # TimeoutError included
                return
            conn.setblocking(True)  # upload-pack gets the fd itself
            verb, _, dest = request.partition(" ")
            event = EVENTS.get(verb)
            if event is None or not dest:
                return
            repo = self.repo(dest, event)
            if repo is None:
                return
            if verb == "upload-pack":
                self.upload_pack(conn, repo)
            else:
                self.fetcher(repo).trigger()

    def repo(self, dest: str, source: str) -> Repo | None:
        """The recorded repo cloned at dest (read per request: `up` may add one); None,
        logged, if there is none."""
        try:
            repos = clone.load_repos(self.project)
        except Error as e:
            self.log_event(source, "failed", repo=dest, error=str(e))
            return None
        repo = next((r for r in repos if r.dest == dest), None)
        if repo is None:
            self.log_event(source, "unknown_repo", repo=dest)
        return repo

    def log_event(self, source: str, event: str, **fields: object) -> None:
        """activity.write_event, whose failure (a config broken mid-session) is dropped:
        in a handler thread it would print a traceback over the agent's view."""
        with suppress(Error, OSError):
            activity.write_event(self.project, source, event, **fields)

    def fetcher(self, repo: Repo) -> Fetcher:
        with self._lock:
            if repo not in self._fetchers:
                self._fetchers[repo] = Fetcher(lambda: self.fetch_published(repo))
            return self._fetchers[repo]

    def upload_pack(self, conn: socket.socket, repo: Repo) -> None:
        source = "agent_fetch"
        try:
            # upload-pack --strict takes the git dir, not a work tree
            git_dir = clone.host_git(
                repo.host, "rev-parse", "--path-format=absolute", "--git-common-dir"
            )
        except Error as e:
            self.log_event(source, "failed", repo=repo.dest, error=str(e))
            return
        r = self.packs.run(
            upload_pack_argv(git_dir),
            stdin=conn.fileno(), stdout=conn.fileno(), stderr=subprocess.PIPE,
            env=upload_pack_env(os.environ),
        )  # fmt: skip
        if r is None:
            self.log_event(source, "stopped", repo=repo.dest, reason="session_end")
        elif r.returncode:
            error = r.stderr.decode(errors="replace").strip()
            self.log_event(
                source, "failed", repo=repo.dest, exit=r.returncode, error=error
            )
        else:
            self.log_event(source, "served", repo=repo.dest)

    def fetch_published(self, repo: Repo) -> None:
        """Fetch the agent's push in the host repo, from the clone's remote (`pandora`
        for the primary) into its `<remote>/*`; logs the updated refs."""
        # --no-write-fetch-head: a `git pull` of the user's may be reading it
        # fsck: objects crafted against git's parsers stay out of the user's repo
        argv = [*HOST_GIT, "-C", str(repo.host), "-c", "transfer.fsckObjects=true"]
        # not -q: hides it. --no-tags: agent tags stay out, whatever the remote's tagOpt
        argv += ["fetch", "--porcelain", "--no-write-fetch-head", "--no-tags"]
        argv.append(repo.remote)
        source = "agent_push"
        try:
            r = self.fetches.run(
                argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True,
            )  # fmt: skip
        except OSError as e:
            self.log_event(
                source, "fetch_failed", repo=repo.dest, remote=repo.remote, error=str(e)
            )
            return
        if r is None:  # the push stays in the outbox
            self.log_event(
                source, "fetch_stopped", repo=repo.dest, remote=repo.remote,
                reason="session_end",
            )  # fmt: skip
            return
        if r.returncode:
            self.log_event(
                source, "fetch_failed", repo=repo.dest, remote=repo.remote,
                exit=r.returncode, error=r.stderr.strip(),
            )  # fmt: skip
            return
        updates = fetched_updates(r.stdout)
        if not updates:
            self.log_event(
                source, "fetched", repo=repo.dest, remote=repo.remote,
                status="nothing_new",
            )  # fmt: skip
            return
        for ref, old, new in updates:
            self.log_event(
                source, "fetched", repo=repo.dest, remote=repo.remote,
                ref=ref, old=old, new=new,
            )  # fmt: skip


def fetched_updates(porcelain: str) -> list[tuple[str, str, str]]:
    """`git fetch --porcelain` output as `(ref, old, new)` tuples."""
    # each line: a one-character flag (maybe a space), old, new, ref
    fields = (ln[2:].split(" ", 2) for ln in porcelain.splitlines() if ln)
    return [(ref, old, new) for old, new, ref in fields]


def _remove_stale(d: Path) -> None:
    """Remove the sockets of sessions whose process is gone."""
    for sock in d.glob("*.sock"):
        if not sock.stem.isdigit() or not _alive(int(sock.stem)):
            sock.unlink(missing_ok=True)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # another user's process
        return True
    return True


def _bind(path: Path) -> socket.socket:
    """A listening socket at path, mode 0600. Bound relative to its dir: sun_path holds 108
    bytes, and the state dir's path can be longer."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    cwd = os.open(".", os.O_RDONLY)
    try:
        os.chdir(path.parent)
        path.unlink(missing_ok=True)
        s.bind(path.name)
    finally:
        os.fchdir(cwd)
        os.close(cwd)
    path.chmod(0o600)  # the dir is 0700 already: no window for others
    s.listen()
    return s
