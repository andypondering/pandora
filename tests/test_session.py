"""Tests for the session proxy: socket, requests, upload-pack limits, the coalesced fetch."""

import os
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path

import pytest

from pandora import activity, session
from pandora.clone import REPOS_FILE
from pandora.project import Project

# Plays pandora-origin in the clone: one request line, then stdin/stdout over the socket.
RELAY = r"""import os, socket, sys, threading
s = socket.socket(socket.AF_UNIX)
os.chdir(os.path.dirname(sys.argv[1]))
s.connect(os.path.basename(sys.argv[1]))
s.sendall(b"upload-pack proj\n")
def up():
    while data := os.read(0, 65536):
        s.sendall(data)
    s.shutdown(socket.SHUT_WR)
threading.Thread(target=up, daemon=True).start()
while data := s.recv(65536):
    os.write(1, data)
"""


def git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    """Run git in `cwd` with a committer identity set, so commits work without a config."""
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd, check=check, capture_output=True, text=True,
    )  # fmt: skip


def wait_for(predicate, seconds: float = 10) -> bool:
    """Poll `predicate` until it is true or `seconds` pass; whether it came true."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def project(tmp_path, monkeypatch) -> Project:
    """A host repo (main, tag v1, a stash) whose state dir path is longer than sun_path."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    host = tmp_path / "proj"
    host.mkdir()
    git(host, "init", "-q", "-b", "main")
    git(host, "commit", "-q", "--allow-empty", "-m", "one")
    git(host, "tag", "v1")
    (host / "f").write_text("secret\n")
    git(host, "add", "f")
    git(host, "stash", "-q")
    state_dir = tmp_path / ("s" * 120) / "key"
    return Project(main_worktree=host, here=host, key="key", state_dir=state_dir)


def connect(path: Path) -> socket.socket:
    """Connect to the Unix socket at `path` from its dir: the full path is longer than
    sun_path holds. 10 s timeout."""
    s = socket.socket(socket.AF_UNIX)
    cwd = os.open(".", os.O_RDONLY)
    try:
        os.chdir(path.parent)
        s.connect(path.name)
    finally:
        os.fchdir(cwd)
        os.close(cwd)
    s.settimeout(10)
    return s


def clone(tmp_path: Path, sock: Path) -> Path:
    """The agent's clone, its origin served through sock by the relay."""
    relay = tmp_path / "relay.py"
    relay.write_text(RELAY)
    agent = tmp_path / "agent"
    agent.mkdir()
    git(agent, "init", "-q", "-b", "main")
    git(agent, "remote", "add", "origin", "/pandora/origin")
    git(
        agent,
        "config",
        "remote.origin.uploadpack",
        f"{sys.executable} {relay} {sock} #",
    )
    return agent


def test_read_request_stops_at_the_newline():
    a, b = socket.socketpair()
    with a, b:
        a.sendall(b"upload-pack\nPACK")
        assert session.read_request(b) == "upload-pack"
        assert b.recv(4) == b"PACK"  # left for git


@pytest.mark.parametrize("sent", [b"", b"x" * 100])
def test_read_request_empty_on_eof_or_overlong(sent):
    a, b = socket.socketpair()
    with a, b:
        a.sendall(sent)
        a.shutdown(socket.SHUT_WR)
        assert session.read_request(b) == ""


def test_socket_modes_and_removal(project):
    with session.serving(project) as sock:
        assert sock == project.state_dir / "origin" / f"{os.getpid()}.sock"
        assert len(bytes(sock)) > 108  # bound relative to its dir
        assert stat.S_ISSOCK(sock.stat().st_mode)
        assert stat.S_IMODE(sock.stat().st_mode) == 0o600
        assert stat.S_IMODE(sock.parent.stat().st_mode) == 0o700
    assert not sock.exists()


def test_stale_sockets_removed_live_kept(project):
    d = project.state_dir / "origin"
    d.mkdir(parents=True)
    dead = subprocess.Popen(["true"])
    dead.wait()
    (d / f"{dead.pid}.sock").touch()
    (d / f"{os.getppid()}.sock").touch()  # a live process: another session
    with session.serving(project):
        assert not (d / f"{dead.pid}.sock").exists()
        assert (d / f"{os.getppid()}.sock").exists()


@pytest.mark.parametrize(
    "request_", [b"", b"bogus\n", b"receive-pack proj\n", b"upload-pack\n"]
)
def test_other_requests_close(project, request_):
    with session.serving(project) as sock, connect(sock) as c:
        c.sendall(request_)
        c.shutdown(socket.SHUT_WR)
        assert c.recv(1) == b""


@pytest.mark.parametrize(
    ("request_", "event"), [("upload-pack", "agent_fetch"), ("published", "agent_push")]
)
def test_unknown_repo_closes_and_is_logged(project, request_, event):
    with session.serving(project) as sock, connect(sock) as c:
        c.sendall(f"{request_} other\n".encode())
        c.shutdown(socket.SHUT_WR)
        assert c.recv(1) == b""
        assert wait_for(lambda: logged(project) == [f"{event}: unknown_repo repo=other"])


def test_a_log_write_failure_stays_in_the_handler(project, monkeypatch):
    # a thread's traceback would print over the agent's fullscreen view
    errors = []
    monkeypatch.setattr(threading, "excepthook", errors.append)
    with session.serving(project) as sock:
        config = project.main_worktree / ".pandora" / "config.toml"
        config.parent.mkdir()
        config.write_text("broken = [\n")  # the activity log can't find its dir
        with connect(sock) as c:
            c.sendall(b"upload-pack other\n")
            c.shutdown(socket.SHUT_WR)
            assert c.recv(1) == b""
        assert not wait_for(lambda: errors, seconds=1)


def test_silent_request_times_out_and_closes(project):
    with (
        session.serving(project, request_timeout=0.1) as sock,
        connect(sock) as c,
    ):
        assert c.recv(1) == b""  # nothing sent, write side left open


def test_a_dripped_request_times_out_as_a_whole(project):
    with (
        session.serving(project, request_timeout=0.3) as sock,
        connect(sock) as c,
    ):
        start = time.monotonic()
        with suppress(OSError):  # closed under the drip
            while time.monotonic() - start < 5:
                c.sendall(b"u")
                time.sleep(0.05)
        assert time.monotonic() - start < 2


def test_connections_past_the_limit_wait_for_a_free_one(project):
    with session.serving(project, request_timeout=30, max_connections=1) as sock:
        first, second = connect(sock), connect(sock)
        second.sendall(b"nope\n")  # served at once, if it were accepted
        second.settimeout(0.3)
        with pytest.raises(TimeoutError):
            second.recv(1)
        first.close()  # its slot frees
        second.settimeout(10)
        assert second.recv(1) == b""
        second.close()


def test_malformed_repo_list_closes_and_is_logged(project):
    project.state_dir.mkdir(parents=True)
    (project.state_dir / REPOS_FILE).write_text("{")
    with session.serving(project) as sock, connect(sock) as c:
        c.sendall(b"upload-pack proj\n")
        c.shutdown(socket.SHUT_WR)
        assert c.recv(1) == b""
        assert wait_for(lambda: "not a Pandora repo list" in "".join(logged(project)))


def test_upload_pack_of_a_gone_host_repo_closes_and_is_logged(project):
    shutil.rmtree(project.main_worktree / ".git")
    with session.serving(project) as sock, connect(sock) as c:
        c.sendall(b"upload-pack proj\n")
        c.shutdown(socket.SHUT_WR)
        assert c.recv(1) == b""
        failed = 'agent_fetch: failed repo=proj error="git rev-parse '
        assert wait_for(lambda: any(m.startswith(failed) for m in logged(project)))


def test_upload_pack_serves_branches_and_tags(project, tmp_path):
    with session.serving(project) as sock:
        agent = clone(tmp_path, sock)
        refs = git(agent, "ls-remote", "origin").stdout.split()[1::2]
        git(agent, "pull", "-q", "origin", "main")
    assert refs == ["HEAD", "refs/heads/main", "refs/tags/v1"]  # no stash
    assert git(agent, "log", "--format=%s").stdout.strip() == "one"
    assert logged(project) == ["agent_fetch: served repo=proj"] * 2


def test_upload_pack_refuses_a_hidden_sha_even_asked_for_v2(
    project, tmp_path, monkeypatch
):
    monkeypatch.setenv("GIT_PROTOCOL", "version=2")  # the proxy must drop it
    stash = git(project.main_worktree, "rev-parse", "refs/stash").stdout.strip()
    with session.serving(project) as sock:
        agent = clone(tmp_path, sock)
        r = git(agent, "fetch", "origin", stash, check=False)
    assert r.returncode != 0
    assert git(agent, "cat-file", "-e", stash, check=False).returncode != 0


@pytest.mark.parametrize(
    "allow", ["allowTipSHA1InWant", "allowReachableSHA1InWant", "allowAnySHA1InWant"]
)
def test_upload_pack_refuses_a_hidden_sha_whatever_the_users_config(
    project, tmp_path, monkeypatch, allow
):
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text(f"[uploadpack]\n\t{allow} = true\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    stash = git(project.main_worktree, "rev-parse", "refs/stash").stdout.strip()
    with session.serving(project) as sock:
        agent = clone(tmp_path, sock)
        r = git(agent, "fetch", "origin", stash, check=False)
    assert r.returncode != 0
    assert git(agent, "cat-file", "-e", stash, check=False).returncode != 0


def test_published_fetches_into_pandora_refs(project, tmp_path):
    host = project.main_worktree
    pushed = tmp_path / "clone"  # stands in for the clone behind the pandora remote
    git(tmp_path, "clone", "-q", str(host), str(pushed))
    git(pushed, "commit", "-q", "--allow-empty", "-m", "agent work")
    git(host, "remote", "add", "pandora", str(pushed))
    git(host, "config", "remote.pandora.fetch", "+refs/heads/*:refs/remotes/pandora/*")
    head = git(pushed, "rev-parse", "HEAD").stdout.strip()

    def fetched() -> bool:
        r = git(host, "rev-parse", "-q", "--verify", "pandora/main", check=False)
        return r.stdout.strip() == head

    with session.serving(project) as sock:
        with connect(sock) as c:
            c.sendall(b"published proj\n")
        assert wait_for(fetched)
        update = (
            f"agent_push: fetched repo=proj remote=pandora "
            f"ref=refs/remotes/pandora/main old={'0' * 40} new={head}"
        )
        assert wait_for(lambda: update in logged(project))
    assert not (host / ".git" / "FETCH_HEAD").exists()


def test_published_fetches_no_tags_without_the_remotes_tag_opt(project, tmp_path):
    """--no-tags on the command line: a remote missing tagOpt still keeps agent tags out."""
    host = project.main_worktree
    pushed = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(host), str(pushed))
    git(pushed, "commit", "-q", "--allow-empty", "-m", "agent work")
    git(pushed, "tag", "agent-tag")
    git(host, "remote", "add", "pandora", str(pushed))
    git(host, "config", "remote.pandora.fetch", "+refs/heads/*:refs/remotes/pandora/*")
    with session.serving(project) as sock:
        with connect(sock) as c:
            c.sendall(b"published proj\n")
        assert wait_for(lambda: any("remote=pandora ref=" in m for m in logged(project)))
    assert git(host, "tag", "-l", "agent-tag").stdout == ""


def test_published_refuses_malformed_objects(project, tmp_path):
    host = project.main_worktree
    pushed = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(host), str(pushed))
    tree = git(pushed, "rev-parse", "HEAD^{tree}").stdout.strip()
    bad = f"tree {tree}\nauthor A a.at.a 0 +0000\ncommitter A <a@a> 0 +0000\n\nbad\n"
    commit = subprocess.run(
        ["git", "hash-object", "-t", "commit", "-w", "--literally", "--stdin"],
        cwd=pushed, input=bad, check=True, capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip
    git(pushed, "update-ref", "refs/heads/main", commit)
    git(host, "remote", "add", "pandora", str(pushed))
    git(host, "config", "remote.pandora.fetch", "+refs/heads/*:refs/remotes/pandora/*")
    with session.serving(project) as sock:
        with connect(sock) as c:
            c.sendall(b"published proj\n")
        failed = "agent_push: fetch_failed repo=proj remote=pandora "
        assert wait_for(lambda: any(m.startswith(failed) for m in logged(project)))
    assert git(host, "cat-file", "-e", commit, check=False).returncode != 0


def running(marker: str) -> bool:
    """Whether a process whose command line holds marker is running."""
    ps = subprocess.run(["ps", "-A", "-o", "args="], capture_output=True, text=True)
    return any(marker in ln and "ps -A" not in ln for ln in ps.stdout.splitlines())


def test_session_end_closes_a_connection_still_sending_its_request(project):
    with session.serving(project, request_timeout=30) as sock:
        c = connect(sock)
        start = time.monotonic()
    with c:
        assert c.recv(1) == b""
    assert time.monotonic() - start < 2


def test_session_end_stops_a_running_upload_pack(project):
    said = []
    with session.serving(project, say=said.append) as sock:
        c = connect(sock)
        c.sendall(b"upload-pack proj\n")
        assert c.recv(4)  # the ref advertisement: upload-pack now waits for wants
        start = time.monotonic()
    with c:
        with suppress(OSError):
            while c.recv(65536):
                pass
    assert time.monotonic() - start < 2
    assert said == []  # only a push's fetch is waited for
    assert not running(f"upload-pack --strict {project.main_worktree}")
    assert wait_for(
        lambda: "agent_fetch: stopped repo=proj reason=session_end" in logged(project)
    )


def slow_pandora_remote(project: Project, tmp_path: Path, uploadpack: str) -> str:
    """A pandora remote with an agent commit, fetched through uploadpack; the commit."""
    host = project.main_worktree
    pushed = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(host), str(pushed))
    git(pushed, "commit", "-q", "--allow-empty", "-m", "agent work")
    git(host, "remote", "add", "pandora", str(pushed))
    git(host, "config", "remote.pandora.fetch", "+refs/heads/*:refs/remotes/pandora/*")
    git(host, "config", "remote.pandora.uploadpack", uploadpack)
    return git(pushed, "rev-parse", "HEAD").stdout.strip()


def test_session_end_lets_a_push_fetch_finish(project, tmp_path):
    head = slow_pandora_remote(project, tmp_path, "sleep 1.25 && git-upload-pack")
    said = []
    with session.serving(project, push_fetch_timeout=10, say=said.append) as sock:
        with connect(sock) as c:
            c.sendall(b"published proj\n")
        assert wait_for(lambda: running("sleep 1.25"))
    host = project.main_worktree
    assert git(host, "rev-parse", "pandora/main").stdout.strip() == head
    assert any("remote=pandora ref=" in m for m in logged(project))
    assert said == [
        "fetching the agent's push, up to 10 s (session.git_push_fetch_timeout)"
    ]


@pytest.mark.parametrize("trap", ["", "trap '' TERM; "], ids=["term", "kill"])
def test_session_end_stops_a_push_fetch_past_its_timeout(project, tmp_path, trap):
    # the shell's ignored TERM is inherited by sleep: only the SIGKILL ends it
    slow_pandora_remote(project, tmp_path, f"{trap}sleep 29.75 && git-upload-pack")
    with session.serving(project, push_fetch_timeout=1, stop_grace_period=1) as sock:
        with connect(sock) as c:
            c.sendall(b"published proj\n")
        assert wait_for(lambda: running("sleep 29.75"))
        start = time.monotonic()
    assert time.monotonic() - start < 4
    assert not running("sleep 29.75")  # the whole process group, not just git
    stopped = "agent_push: fetch_stopped repo=proj remote=pandora reason=session_end"
    assert wait_for(lambda: stopped in logged(project))


def logged(project: Project) -> list[str]:
    """The activity log's messages, timestamps cut."""
    return [ln[20:] for ln in activity.read(activity.log_dir(project))]


def test_published_failure_goes_to_the_activity_log(project):
    with session.serving(project) as sock:  # no pandora remote: the fetch fails
        with connect(sock) as c:
            c.sendall(b"published proj\n")
        failed = "agent_push: fetch_failed repo=proj remote=pandora "
        assert wait_for(lambda: any(m.startswith(failed) for m in logged(project)))


def test_fetcher_coalesces_triggers_during_a_run():
    started, release = threading.Semaphore(0), threading.Event()
    runs = []

    def fetch():
        runs.append(1)
        started.release()
        release.wait()

    f = session.Fetcher(fetch)
    f.trigger()
    assert started.acquire(timeout=5)
    for _ in range(3):
        f.trigger()  # one queued run covers all three
    release.set()
    assert started.acquire(timeout=5)
    assert wait_for(lambda: not f.busy)
    assert len(runs) == 2
