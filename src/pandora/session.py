"""The session proxy: while `pandora AGENT` runs, it serves the agent's `origin` on a unix
socket in <state dir>/origin/, which the agent container sees at /run/pandora/.

One request line per connection, from the image's `pandora-origin`, naming the clone by
its path under /workspaces (DEST); the project's recorded repos map it to a host repo:
- `upload-pack DEST`: the agent's fetch from the host repo; branches and tags only, protocol v0.
- `published DEST`: the agent pushed to its outbox; fetch the clone's remote (`pandora` for
  the primary) in the host repo, into its `<remote>/*`.
An unknown DEST is logged and closed; anything else, including pandora-origin's empty
liveness probe, just closes.
"""

import os
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager, suppress
from pathlib import Path

from pandora import HOST_GIT, Error, activity, clone, config
from pandora.project import Project, Repo, make_state_dir

SOCKET_DIR = "origin"  # in the state dir; mounted at /run/pandora/
REQUEST_MAX = 4096  # bytes of the request line
ACCEPT_POLL = 0.1  # seconds between checks for the session's end
# Only branches and tags: not the stash, other remotes' refs, notes or anything else.
HIDE_REFS = ("refs/", "!refs/heads/", "!refs/tags/")
# Pinned off: the user's global config could turn them on, serving hidden refs' objects.
ALLOW_SHA1 = ("allowTipSHA1InWant", "allowReachableSHA1InWant", "allowAnySHA1InWant")
EVENTS = {"upload-pack": "agent fetch", "published": "agent push"}  # activity log names


def socket_dir(project: Project) -> Path:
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
) -> Generator[Path]:
    """Serve the agent's origin on <state dir>/origin/<pid>.sock until the block exits.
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
    hide = (a for ref in HIDE_REFS for a in ("-c", f"uploadpack.hideRefs={ref}"))
    deny = (a for key in ALLOW_SHA1 for a in ("-c", f"uploadpack.{key}=false"))
    return [*HOST_GIT, *hide, *deny, "upload-pack", "--strict", git_dir]


def upload_pack_env(environ: Mapping[str, str]) -> dict[str, str]:
    # WARN: with v2, upload-pack serves any object by SHA, hidden refs' too; v0 refuses.
    return {k: v for k, v in environ.items() if k != "GIT_PROTOCOL"}


class Fetcher:
    """Runs fetch on trigger(), in a thread; triggers during a run coalesce into one more."""

    def __init__(self, fetch: Callable[[], None]):
        self._fetch = fetch
        self._lock = threading.Lock()
        self._running = False
        self._queued = False

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._running

    def trigger(self) -> None:
        with self._lock:
            if self._running:
                self._queued = True
                return
            self._running = True
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while True:
            with suppress(Exception):  # a failed fetch must not wedge the worker
                self._fetch()
            with self._lock:
                if not self._queued:
                    self._running = False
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
        try:
            self.serve(conn)
        finally:
            self.slots.release()

    def serve(self, conn: socket.socket) -> None:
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

    def repo(self, dest: str, event: str) -> Repo | None:
        """The recorded repo cloned at dest (read per request: `up` may add one); None,
        logged, if there is none."""
        try:
            repos = clone.load_repos(self.project)
        except Error as e:
            self.log(event, str(e))
            return None
        repo = next((r for r in repos if r.dest == dest), None)
        if repo is None:
            self.log(event, f"unknown repo {dest!r}")
        return repo

    def log(self, event: str, message: str) -> None:
        """activity.write, whose failure (a config broken mid-session) is dropped: in a
        handler thread it would print a traceback over the agent's view."""
        with suppress(Error, OSError):
            activity.write(self.project, event, message)

    def fetcher(self, repo: Repo) -> Fetcher:
        with self._lock:
            if repo not in self._fetchers:
                self._fetchers[repo] = Fetcher(lambda: self.fetch_published(repo))
            return self._fetchers[repo]

    def upload_pack(self, conn: socket.socket, repo: Repo) -> None:
        event = f"agent fetch [{repo.dest}]"
        try:
            # upload-pack --strict takes the git dir, not a work tree
            git_dir = clone.host_git(
                repo.host, "rev-parse", "--path-format=absolute", "--git-common-dir"
            )
        except Error as e:
            self.log(event, f"failed: {e}")
            return
        r = subprocess.run(
            upload_pack_argv(git_dir),
            stdin=conn.fileno(), stdout=conn.fileno(), stderr=subprocess.PIPE,
            env=upload_pack_env(os.environ), check=False,
        )  # fmt: skip
        if r.returncode:
            error = r.stderr.decode(errors="replace").strip()
            self.log(event, f"failed: {error}")
        else:
            self.log(event, "served")

    def fetch_published(self, repo: Repo) -> None:
        # --no-write-fetch-head: a `git pull` of the user's may be reading it
        # fsck: objects crafted against git's parsers stay out of the user's repo
        argv = [*HOST_GIT, "-C", str(repo.host), "-c", "transfer.fsckObjects=true"]
        # not -q: hides it. --no-tags: agent tags stay out, whatever the remote's tagOpt
        argv += ["fetch", "--porcelain", "--no-write-fetch-head", "--no-tags"]
        argv.append(repo.remote)
        event = f"agent push [{repo.dest}]"
        try:
            r = subprocess.run(
                argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                check=False,
            )  # fmt: skip
        except OSError as e:
            self.log(event, f"fetch failed: {e}")
            return
        if r.returncode:
            self.log(event, f"fetch failed: {r.stderr.strip()}")
            return
        for update in fetched_updates(r.stdout) or ["nothing new"]:
            self.log(event, f"fetched {repo.remote}: {update}")


def fetched_updates(porcelain: str) -> list[str]:
    """`git fetch --porcelain` output as `<ref> <old>..<new>` lines."""
    # each line: a one-character flag (maybe a space), old, new, ref
    fields = (ln[2:].split(" ", 2) for ln in porcelain.splitlines() if ln)
    return [f"{ref} {old}..{new}" for old, new, ref in fields]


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
