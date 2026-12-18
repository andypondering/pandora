"""Tests for clone mode with real git and a stand-in docker: remote, seeding, helper routes,
the agent's fetch and push against origin during a session."""

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from pandora import Error, activity, session
from pandora.clone import REPOS_FILE, add_remote, ensure_outbox, primary, save_repos, seed
from pandora.project import Project, RepoEntry, locate, resolve_repos

ROOT = Path(__file__).resolve().parent.parent  # holds the git-remote-pandora wrapper

# Plays the container: exec and run run locally, with /workspaces and /var/lib/pandora mapped
# to temp dirs; inspect answers from a JSON state file (set_state). Logs each subcommand.
FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, sys
state = json.load(open(os.environ["FAKE_DOCKER_STATE"]))
args = sys.argv[1:]
with open(os.environ["FAKE_DOCKER_LOG"], "a") as log:
    log.write(" ".join(args[:1]) + "\n")
if args[:2] == ["inspect", "--type"]:
    c = state.get("container")
    if not c:
        sys.exit(1)
    labels = {"pandora.project": c["label"]}
    if c.get("instance"):
        labels["pandora.instance"] = c["instance"]
    print(json.dumps([{"State": {"Running": c["running"]}, "Config": {"Labels": labels}}]))
    sys.exit(0)
if args[:2] == ["volume", "inspect"]:
    v = state.get("volume")
    if not v:
        sys.exit(1)
    vlabels = {"pandora.project": v["label"]}
    if v.get("instance"):
        vlabels["pandora.instance"] = v["instance"]
    print(json.dumps([{"Labels": vlabels}]))
    sys.exit(0)
if args[0] == "exec":
    i = 1
    while args[i].startswith("-"):
        i += 2 if args[i] == "-u" else 1
    cmd = args[i + 1:]
elif args[0] == "run":
    cmd = [args[args.index("--entrypoint") + 1], args[-1]]
else:
    sys.exit(f"fake docker: unexpected {args}")
for real, temp in (("/workspaces", state["ws"]), ("/var/lib/pandora", state["lib"])):
    cmd = [a.replace(real, temp, 1) if a.startswith(real) else a for a in cmd]
# The real container gets none of the host's git env (GIT_DIR would point at the host repo).
env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
os.execvpe(cmd[0], cmd, env)
"""


def git(cwd: Path, *args: str) -> str:
    """Run git in `cwd` with a committer identity set, so commits work without a config."""
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd, check=True, capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A host repo `proj` (main + feat, tag v1), its fake container state, and PATH set up."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(0o755)
    monkeypatch.setenv(
        "PATH", f"{bin_dir}{os.pathsep}{ROOT}{os.pathsep}{os.environ['PATH']}"
    )
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.setenv("FAKE_DOCKER_LOG", str(tmp_path / "docker.log"))
    monkeypatch.setenv("FAKE_DOCKER_STATE", str(tmp_path / "state.json"))

    host = tmp_path / "proj"
    host.mkdir()
    git(host, "init", "-q", "-b", "main")
    git(host, "commit", "-q", "--allow-empty", "-m", "one")
    git(host, "tag", "v1")
    git(host, "branch", "feat")
    git(host, "commit", "-q", "--allow-empty", "-m", "two")
    ws = tmp_path / "volume"
    ws.mkdir()
    set_state(tmp_path, ws, running=True, label=str(host))
    return host, ws


def set_state(
    tmp_path: Path,
    ws: Path,
    running: bool | None,
    label: str | None,
    instance: str | None = None,
) -> None:
    """Set what the fake docker reports: the container's running state and the label of
    container and volume. running None: no container; label None: no volume."""
    container = (
        None if running is None else {"running": running, "label": label, "instance": instance}
    )
    volume = None if label is None else {"label": label, "instance": instance}
    lib = str(tmp_path / "lib")  # the container's /var/lib/pandora
    state = {"ws": str(ws), "lib": lib, "container": container, "volume": volume}
    (tmp_path / "state.json").write_text(json.dumps(state))


def docker_log(tmp_path: Path) -> list[str]:
    """The docker subcommands run so far, in order."""
    return (tmp_path / "docker.log").read_text().split()


def seeded(host: Path) -> tuple[Project, Path]:
    """Seed host's clone as up does: the project and the clone's temp dir."""
    p = locate(host)
    add_remote(p, primary(p))
    ensure_outbox(p, p.dest)
    seed(p, primary(p))
    return p, Path(os.environ["FAKE_DOCKER_STATE"]).parent / "volume" / "proj"


# --- the host's `pandora` remote ---


def test_add_remote_writes_settings_once(env):
    host, _ = env
    p = locate(host)
    add_remote(p, primary(p))
    add_remote(p, primary(p))  # already there: no change
    assert git(host, "config", "--get-all", "remote.pandora.push").splitlines() == [
        "+refs/heads/*:refs/remotes/origin/*",
        "+refs/tags/*:refs/tags/*",
    ]
    assert git(host, "config", "remote.pandora.url") == f"pandora::{p.key}"


def test_add_remote_turns_on_object_checks_unless_set(env):
    host, _ = env
    p = locate(host)
    add_remote(p, primary(p))
    assert git(host, "config", "fetch.fsckObjects") == "true"
    git(host, "config", "--unset", "fetch.fsckObjects")
    git(host, "remote", "remove", "pandora")
    git(host, "config", "fetch.fsckObjects", "false")  # the user's own choice stays
    add_remote(p, primary(p))
    assert git(host, "config", "fetch.fsckObjects") == "false"


def test_add_remote_refuses_another_pandora_remote(env):
    host, _ = env
    git(host, "remote", "add", "pandora", "https://example.com/fork.git")
    with pytest.raises(Error, match="already"):
        add_remote(locate(host), primary(locate(host)))


def test_add_remote_refuses_without_helper_on_path(env, monkeypatch):
    host, _ = env
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    with pytest.raises(Error, match="git-remote-pandora"):
        add_remote(locate(host), primary(locate(host)))


# --- seeding: the clone looks as if the agent had cloned the host repo ---


def test_seed_matches_git_clone(env):
    host, _ = env
    _, clone = seeded(host)
    assert git(clone, "for-each-ref", "--format=%(refname)").splitlines() == [
        "refs/heads/main",
        "refs/remotes/origin/HEAD",
        "refs/remotes/origin/feat",
        "refs/remotes/origin/main",
        "refs/tags/v1",
    ]
    assert (
        git(clone, "symbolic-ref", "refs/remotes/origin/HEAD")
        == "refs/remotes/origin/main"
    )
    assert git(clone, "rev-parse", "--abbrev-ref", "main@{upstream}") == "origin/main"
    assert git(clone, "rev-parse", "HEAD") == git(host, "rev-parse", "main")
    assert git(clone, "status", "--porcelain") == ""


def test_seed_from_linked_worktree_uses_main_worktree_head(env, tmp_path):
    host, _ = env
    git(host, "worktree", "add", "-q", str(tmp_path / "wt"), "feat")
    p = locate(tmp_path / "wt")
    add_remote(p, primary(p))
    seed(p, primary(p))
    assert git(tmp_path / "volume" / "proj", "branch", "--show-current") == "main"


def test_seed_with_worktree_uses_its_head(env, tmp_path):
    host, _ = env
    git(host, "worktree", "add", "-q", str(tmp_path / "wt"), "feat")
    p = locate(tmp_path / "wt", worktree=True)
    add_remote(p, primary(p))
    seed(p, primary(p))
    clone = tmp_path / "volume" / "proj"
    assert git(clone, "branch", "--show-current") == "feat"
    assert git(clone, "rev-parse", "HEAD") == git(host, "rev-parse", "feat")


def test_seed_detached_head(env):
    host, _ = env
    git(host, "checkout", "-q", "--detach", "feat")
    _, clone = seeded(host)
    assert git(clone, "rev-parse", "HEAD") == git(host, "rev-parse", "feat")
    assert git(clone, "branch", "--show-current") == ""
    assert "refs/remotes/origin/HEAD" not in git(
        clone, "for-each-ref", "--format=%(refname)"
    )


def test_seed_refuses_empty_repo(env, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    git(empty, "init", "-q")
    p = locate(empty)
    add_remote(p, primary(p))
    with pytest.raises(Error, match="commit"):
        seed(p, primary(p))


def test_seed_points_origin_at_the_session_and_the_outbox(env, tmp_path):
    host, _ = env
    _, clone = seeded(host)
    assert git(clone, "config", "remote.origin.url") == "/pandora/origin/proj"
    assert (
        git(clone, "config", "remote.origin.uploadpack") == "pandora-origin upload-pack"
    )
    # /var/lib/pandora/outbox/proj.git in the container
    outbox = tmp_path / "lib" / "outbox" / "proj.git"
    assert git(clone, "config", "remote.origin.pushurl") == str(outbox)


def test_ensure_outbox_makes_a_bare_repo_with_its_hook_again(env, tmp_path):
    host, _ = env
    p = locate(host)
    outbox = tmp_path / "lib" / "outbox" / "proj.git"
    for _ in range(2):  # every up: idempotent
        ensure_outbox(p, p.dest)
        assert git(outbox, "rev-parse", "--is-bare-repository") == "true"
        hook = outbox / "hooks" / "post-receive"
        assert hook.read_text() == "#!/bin/sh\nexec pandora-origin published\n"
        assert os.access(hook, os.X_OK)


# --- the agent's git workflow against origin, during a session ---

# Plays the image's pandora-origin: DEST from origin's URL or the outbox's dir, the newest
# socket in $FAKE_RUN_PANDORA, one request line, then stdin/stdout over it.
FAKE_ORIGIN = r"""#!/usr/bin/env python3
import glob, os, socket, sys, threading
if sys.argv[1] == "upload-pack":
    dest = sys.argv[2].removeprefix("/pandora/origin/")
else:  # the outbox's hook, run in the outbox
    dest = os.path.relpath(os.getcwd(), os.environ["FAKE_OUTBOX_DIR"]).removesuffix(".git")
socks = glob.glob(os.environ["FAKE_RUN_PANDORA"] + "/*.sock")
sock = max(socks, key=os.path.getmtime)
s = socket.socket(socket.AF_UNIX)
os.chdir(os.path.dirname(sock))
s.connect(os.path.basename(sock))
s.sendall(f"{sys.argv[1]} {dest}\n".encode())
if sys.argv[1] == "published":
    sys.exit(0)
def up():
    while data := os.read(0, 65536):
        s.sendall(data)
    s.shutdown(socket.SHUT_WR)
threading.Thread(target=up, daemon=True).start()
while data := s.recv(65536):
    os.write(1, data)
"""


@pytest.fixture
def agent_env(env, tmp_path, monkeypatch):
    """env, seeded, with its state dir in tmp_path and pandora-origin's stand-in on PATH:
    (host, project, the agent's clone)."""
    host, _ = env
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    # The agent's git reads only Pandora's gitconfig: a user's global core.hooksPath would
    # skip the outbox's post-receive. Host git (HOST_GIT) overrides hooksPath anyway.
    (tmp_path / "agent.gitconfig").touch()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "agent.gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    origin = tmp_path / "bin" / "pandora-origin"
    origin.write_text(FAKE_ORIGIN)
    origin.chmod(0o755)
    p, clone = seeded(host)
    monkeypatch.setenv("FAKE_RUN_PANDORA", str(session.socket_dir(p)))
    monkeypatch.setenv("FAKE_OUTBOX_DIR", str(tmp_path / "lib" / "outbox"))
    return host, p, clone


def wait_for_ref(host: Path, ref: str, sha: str) -> bool:
    """Poll for up to 10 s until `ref` in host is at `sha`; whether it got there."""
    for _ in range(500):
        r = subprocess.run(
            ["git", "rev-parse", "-q", "--verify", ref],
            cwd=host, check=False, capture_output=True, text=True,
        )  # fmt: skip
        if r.stdout.strip() == sha:
            return True
        time.sleep(0.02)
    return False


def test_agent_pulls_the_users_latest(agent_env):
    host, p, clone = agent_env
    git(host, "commit", "-q", "--allow-empty", "-m", "latest")
    with session.serving(p):
        git(clone, "pull", "-q")
    assert git(clone, "log", "-1", "--format=%s") == "latest"


def test_agent_pushes_a_new_branch_with_upstream(agent_env):
    host, p, clone = agent_env
    git(clone, "switch", "-q", "-c", "topic/foo")
    git(clone, "commit", "-q", "--allow-empty", "-m", "agent work")
    sha = git(clone, "rev-parse", "HEAD")
    with session.serving(p):
        git(clone, "push", "-q", "-u", "origin", "HEAD")
        assert wait_for_ref(host, "refs/remotes/pandora/topic/foo", sha)
    assert git(clone, "rev-parse", "--abbrev-ref", "@{upstream}") == "origin/topic/foo"
    assert "FETCH_HEAD" not in os.listdir(host / ".git")


def test_agent_force_pushes_an_amend(agent_env):
    host, p, clone = agent_env
    git(clone, "switch", "-q", "-c", "topic/foo")
    git(clone, "commit", "-q", "--allow-empty", "-m", "first try")
    with session.serving(p):
        git(clone, "push", "-q", "-u", "origin", "HEAD")
        git(clone, "commit", "-q", "--amend", "--allow-empty", "-m", "second try")
        git(clone, "push", "-q", "--force")
        sha = git(clone, "rev-parse", "HEAD")
        assert wait_for_ref(host, "refs/remotes/pandora/topic/foo", sha)


# --- back and forth through the helper ---


def test_fetch_agent_work_through_running_container(env, tmp_path):
    host, _ = env
    _, clone = seeded(host)
    git(clone, "commit", "-q", "--allow-empty", "-m", "agent")
    (tmp_path / "docker.log").write_text("")
    git(host, "fetch", "-q", "pandora")
    assert git(host, "log", "-1", "--format=%s", "pandora/main") == "agent"
    assert "exec" in docker_log(tmp_path)
    assert last_logged(host) == "git_fetch: ended repo=proj remote=pandora exit=0"


def test_fetch_leaves_the_agents_tags_out(env):
    host, _ = env
    _, clone = seeded(host)
    git(clone, "commit", "-q", "--allow-empty", "-m", "agent")
    git(clone, "tag", "v2.0")
    git(host, "fetch", "-q", "pandora")
    assert git(host, "log", "-1", "--format=%s", "pandora/main") == "agent"
    assert git(host, "tag", "--list") == "v1"
    git(host, "fetch", "-q", "pandora", "tag", "v2.0")  # on purpose: git's own way
    assert git(host, "tag", "--list").split() == ["v1", "v2.0"]


def test_fetch_with_agent_stopped_uses_throwaway_container(env, tmp_path):
    host, ws = env
    _, clone = seeded(host)
    git(clone, "commit", "-q", "--allow-empty", "-m", "agent")
    set_state(tmp_path, ws, running=False, label=str(host))
    (tmp_path / "docker.log").write_text("")
    git(host, "fetch", "-q", "pandora")
    assert git(host, "log", "-1", "--format=%s", "pandora/main") == "agent"
    assert "run" in docker_log(tmp_path) and "exec" not in docker_log(tmp_path)


def test_push_refreshes_origin_only(env):
    host, _ = env
    _, clone = seeded(host)
    git(clone, "commit", "-q", "--allow-empty", "-m", "agent")
    agent_head = git(clone, "rev-parse", "main")
    git(host, "commit", "-q", "--allow-empty", "-m", "host")
    git(host, "push", "-q", "pandora")
    assert git(clone, "log", "-1", "--format=%s", "origin/main") == "host"
    assert git(clone, "rev-parse", "main") == agent_head
    assert last_logged(host) == "git_push: ended repo=proj remote=pandora exit=0"


def last_logged(host: Path) -> str | None:
    """The project's last activity log line without its timestamp; None if the log is empty."""
    lines = activity.read(activity.log_dir(locate(host)))
    return lines[-1][20:] if lines else None


def helper_fails(host: Path) -> str:
    """`git fetch pandora` in host, which must fail: its stderr."""
    r = subprocess.run(
        ["git", "fetch", "pandora"],
        check=False,
        cwd=host,
        capture_output=True,
        text=True,
    )
    assert r.returncode != 0
    return r.stderr


def test_helper_refuses_container_of_another_project(env, tmp_path):
    host, ws = env
    seeded(host)
    set_state(tmp_path, ws, running=True, label="/elsewhere")
    assert "belongs to /elsewhere" in helper_fails(host)


def test_helper_refuses_without_container_or_volume(env, tmp_path):
    host, ws = env
    seeded(host)
    set_state(tmp_path, ws, running=None, label=None)
    assert "no clone" in helper_fails(host)


def test_helper_refuses_a_stopped_container_with_another_projects_volume(env, tmp_path):
    host, ws = env
    p, _ = seeded(host)
    set_state(tmp_path, ws, running=False, label=str(p.main_worktree))
    state = json.loads((tmp_path / "state.json").read_text())
    state["volume"]["label"] = "/elsewhere"
    (tmp_path / "state.json").write_text(json.dumps(state))
    assert "volume pandora-" in (error := helper_fails(host)) and "/elsewhere" in error


def test_helper_refuses_another_projects_key(env, tmp_path):
    host, _ = env
    seeded(host)
    other = "pandora::other-" + "0" * 64
    git(host, "config", "remote.pandora.url", other)
    before = activity.read(activity.log_dir(locate(host)))
    assert "not this project's remote" in helper_fails(host)
    assert activity.read(activity.log_dir(locate(host))) == before


# --- several repos: one project, a clone each ---


@pytest.fixture
def multi(env, tmp_path, monkeypatch):
    """env's `proj` listing a sibling `backend` and a nested `proj/frontend`, cloned as up
    does: (project, {dest: Repo}, the volume)."""
    host, ws = env
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    git(host, "commit", "-q", "--allow-empty", "-m", "host")
    for path in (tmp_path / "backend", host / "frontend"):
        path.mkdir()
        git(path, "init", "-q", "-b", "main")
        git(path, "commit", "-q", "--allow-empty", "-m", path.name)
    p = locate(host)
    entries = [RepoEntry(tmp_path / "backend", None, Path("c")),
               RepoEntry(host / "frontend", None, Path("c"))]  # fmt: skip
    repos = resolve_repos(p, entries)
    save_repos(p, repos)
    for repo in repos:
        add_remote(p, repo)
        ensure_outbox(p, repo.dest)
    for repo in repos:  # parents first, as up orders them
        seed(p, repo)
    return p, {r.dest: r for r in repos}, ws


def test_each_repo_is_seeded_at_its_dest(multi):
    p, repos, ws = multi
    assert set(repos) == {"proj", "backend", "proj/frontend"}
    for dest, name in (("backend", "backend"), ("proj/frontend", "frontend")):
        clone = ws / dest
        assert git(clone, "log", "-1", "--format=%s", "origin/main") == name
        assert git(clone, "config", "remote.origin.url") == f"/pandora/origin/{dest}"
    # the nested clone sits in the primary's checkout, untracked there as on the host
    assert "frontend/" in git(ws / "proj", "status", "--porcelain")


def test_other_repos_get_a_remote_named_after_the_primary(multi):
    p, repos, _ = multi
    back = repos["backend"].host
    assert git(back, "config", "remote.pandora-proj.url") == f"pandora::{p.key}/backend"
    assert "pandora" not in git(back, "remote").split()


def test_fetch_and_push_another_repos_clone_through_the_helper(multi):
    p, repos, ws = multi
    back = repos["backend"].host
    git(ws / "backend", "commit", "-q", "--allow-empty", "-m", "agent")
    git(back, "fetch", "-q", "pandora-proj")
    assert git(back, "log", "-1", "--format=%s", "pandora-proj/main") == "agent"
    git(back, "commit", "-q", "--allow-empty", "-m", "host2")
    git(back, "push", "-q", "pandora-proj")
    assert git(ws / "backend", "log", "-1", "--format=%s", "origin/main") == "host2"
    assert last_logged(p.main_worktree) == "git_push: ended repo=backend remote=pandora-proj exit=0"


def fetch_fails(repo: Path, url: str) -> str:
    """Point repo's `pandora-proj` remote at `url` and fetch, which must fail: its stderr."""
    git(repo, "config", "remote.pandora-proj.url", url)
    r = subprocess.run(
        ["git", "fetch", "pandora-proj"],
        cwd=repo, check=False, capture_output=True, text=True,
    )  # fmt: skip
    assert r.returncode != 0
    return r.stderr


@pytest.mark.parametrize("dest", ["proj/frontend", "nope", "proj"])
def test_helper_refuses_a_dest_not_listed_for_this_repo(multi, dest):
    p, repos, _ = multi
    error = fetch_fails(repos["backend"].host, f"pandora::{p.key}/{dest}")
    assert "is not a remote of" in error


def test_helper_refuses_a_repo_the_project_does_not_list(multi, tmp_path):
    p, _, _ = multi
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    git(other, "remote", "add", "pandora-proj", "x")
    assert "is not a remote of" in fetch_fails(other, f"pandora::{p.key}/backend")


@pytest.mark.parametrize("key", ["..", "proj-" + "0" * 64])
def test_helper_refuses_another_key(multi, key):
    _, repos, _ = multi
    assert "is not a remote of" in fetch_fails(repos["backend"].host, f"pandora::{key}/backend")


def test_helper_refuses_a_key_whose_state_names_another_project(multi, tmp_path):
    p, repos, _ = multi
    key = "proj-" + "1" * 64
    shutil.copytree(p.state_dir, p.state_dir.parent / key)  # its repos are p's
    assert "is not a remote of" in fetch_fails(repos["backend"].host, f"pandora::{key}/backend")


def test_helper_refuses_through_a_malformed_repo_list(multi):
    p, repos, _ = multi
    (p.state_dir / REPOS_FILE).write_text("{")
    assert "is not a remote of" in fetch_fails(
        repos["backend"].host, f"pandora::{p.key}/backend"
    )


def test_agent_pushes_another_repo_through_the_session(multi, tmp_path, monkeypatch):
    p, repos, ws = multi
    (tmp_path / "agent.gitconfig").touch()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "agent.gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    origin = tmp_path / "bin" / "pandora-origin"
    origin.write_text(FAKE_ORIGIN)
    origin.chmod(0o755)
    monkeypatch.setenv("FAKE_RUN_PANDORA", str(session.socket_dir(p)))
    monkeypatch.setenv("FAKE_OUTBOX_DIR", str(tmp_path / "lib" / "outbox"))
    back, clone = repos["backend"].host, ws / "backend"
    git(back, "commit", "-q", "--allow-empty", "-m", "latest")
    git(clone, "switch", "-q", "-c", "topic")
    with session.serving(p):
        git(clone, "pull", "-q", "origin", "main")
        assert git(clone, "log", "-1", "--format=%s") == "latest"
        git(clone, "commit", "-q", "--allow-empty", "-m", "agent work")
        git(clone, "push", "-q", "-u", "origin", "HEAD")
        sha = git(clone, "rev-parse", "HEAD")
        assert wait_for_ref(back, "refs/remotes/pandora-proj/topic", sha)


def test_named_instance_seed_and_fetch_through_helper(env, tmp_path):
    host, ws = env
    set_state(tmp_path, ws, running=True, label=str(host), instance="codex")
    p = locate(host, instance="codex")
    repos = resolve_repos(p, [])
    save_repos(p, repos)
    add_remote(p, repos[0])
    ensure_outbox(p, repos[0].dest)
    seed(p, repos[0])

    clone = ws / "proj"
    git(clone, "checkout", "-q", "-b", "codex-branch")
    git(clone, "commit", "-q", "--allow-empty", "-m", "from codex")
    sha = git(clone, "rev-parse", "HEAD")

    git(host, "fetch", "-q", "pandora.codex")
    assert git(host, "rev-parse", "refs/remotes/pandora.codex/codex-branch") == sha
