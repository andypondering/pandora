"""Docker smoke tests for clone mode: the real helper against a real container and volume.

They run a real project image: the default base image with no agents.
"""

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from pandora import activity, session
from pandora.cli import main
from pandora.clone import add_remote, ensure_outbox, primary, save_repos, seed, workspace
from pandora.docker import PROJECT_LABEL
from pandora.images import DEFAULT_TAG, build_uid_image, project_dockerfile, run_image
from pandora.project import Project, RepoEntry, locate, resolve_repos

pytestmark = pytest.mark.docker

ROOT = Path(__file__).resolve().parent.parent  # holds the git-remote-pandora wrapper


def sh(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(
        args, cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def git(cwd: Path, *args: str) -> str:
    """Run git in `cwd` with a committer identity set, so commits work without a config."""
    return sh("git", "-c", "user.name=t", "-c", "user.email=t@t", *args, cwd=cwd)


@pytest.fixture(scope="session")
def project_image(default_base) -> str:
    """A project image with no agents, as `init` writes it; tagged per test project."""
    tag = "pandora-test-clone-project"
    subprocess.run(
        ["docker", "build", "-q", "-t", tag, "-"],
        input=project_dockerfile(DEFAULT_TAG, []), check=True, capture_output=True, text=True,
    )  # fmt: skip
    return tag


@pytest.fixture
def project(tmp_path, monkeypatch, project_image):
    """A host repo with its volume, image tag and running agent container; removed after."""
    monkeypatch.setenv("PATH", f"{ROOT}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    # Host git in these tests must not depend on the user's global or system config.
    (tmp_path / "test.gitconfig").touch()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "test.gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    host = tmp_path / "proj"
    host.mkdir()
    git(host, "init", "-q", "-b", "main")
    git(host, "commit", "-q", "--allow-empty", "-m", "one")
    p = locate(host)
    label = f"{PROJECT_LABEL}={p.main_worktree}"
    sh("docker", "tag", project_image, p.image)
    build_uid_image(p)  # the helper's throwaway container runs the -uid image if any
    sh("docker", "volume", "create", "--label", label, p.volume)
    start(p, label)
    yield p
    subprocess.run(
        ["docker", "rm", "-f", p.container], check=False, capture_output=True
    )
    subprocess.run(
        ["docker", "volume", "rm", p.volume], check=False, capture_output=True
    )
    subprocess.run(
        ["docker", "rmi", p.uid_image, p.image], check=False, capture_output=True
    )


def start(p: Project, label: str) -> None:
    """Run p's agent container, no firewall: clone volume and session socket dir mounted."""
    sh(
        "docker", "run", "-d", "--name", p.container, "--label", label,
        "-u", "agent", "-v", f"{p.volume}:/workspaces",
        "-v", f"{session.make_socket_dir(p)}:/run/pandora:ro",
        "--entrypoint", "sleep", run_image(p), "infinity",
    )  # fmt: skip


def seeded(p: Project) -> None:
    """Seed p's clone from the host repo, with the host's `pandora` remote and the outbox."""
    add_remote(p, primary(p))
    ensure_outbox(p, p.dest)
    seed(p, primary(p))


def in_clone(p: Project, *args: str) -> str:
    """Run git `args` as agent in p's clone, in the running container."""
    return sh(
        "docker", "exec", "-u", "agent", p.container, "git", "-C", workspace(p), *args
    )


def agent_commit(p: Project, msg: str) -> None:
    """An empty commit `msg` in p's clone, made as the agent."""
    in_clone(p, "-c", "user.name=a", "-c", "user.email=a@a", "commit", "-q", "--allow-empty", "-m", msg)  # fmt: skip


def test_seed_fetch_and_push_through_running_container(project):
    p = project
    seeded(p)
    assert in_clone(p, "branch", "--show-current") == "main"
    assert in_clone(p, "rev-parse", "origin/main") == git(
        p.main_worktree, "rev-parse", "main"
    )

    agent_commit(p, "agent")
    git(p.main_worktree, "fetch", "-q", "pandora")
    assert git(p.main_worktree, "log", "-1", "--format=%s", "pandora/main") == "agent"

    git(p.main_worktree, "commit", "-q", "--allow-empty", "-m", "host")
    git(p.main_worktree, "push", "-q", "pandora")
    assert in_clone(p, "log", "-1", "--format=%s", "origin/main") == "host"


def test_fetch_and_push_with_agent_stopped(project):
    p = project
    seeded(p)
    agent_commit(p, "agent")
    sh("docker", "stop", "-t", "0", p.container)

    git(p.main_worktree, "fetch", "-q", "pandora")
    assert git(p.main_worktree, "log", "-1", "--format=%s", "pandora/main") == "agent"
    git(p.main_worktree, "commit", "-q", "--allow-empty", "-m", "host")
    git(p.main_worktree, "push", "-q", "pandora")

    sh("docker", "start", p.container)
    assert in_clone(p, "log", "-1", "--format=%s", "origin/main") == "host"


def test_clone_is_owned_by_agent(project):
    p = project
    seeded(p)
    owners = sh(
        "docker", "exec", p.container, "stat", "-c", "%U",
        "/workspaces", workspace(p), f"{workspace(p)}/.git/HEAD",
    )  # fmt: skip
    assert set(owners.split()) == {"agent"}


def test_agent_origin_without_a_session(project):
    """No `pandora AGENT` running: fetch names the way out, push lands with a warning."""
    p = project
    seeded(p)
    argv = ["docker", "exec", "-u", "agent", p.container, "git", "-C", workspace(p)]
    fetch = subprocess.run(
        [*argv, "fetch", "origin"], capture_output=True, text=True, check=False
    )
    assert fetch.returncode != 0
    assert "ask them to run `git push pandora`" in fetch.stderr
    agent_commit(p, "agent")
    push = subprocess.run(
        [*argv, "push", "origin", "HEAD:refs/heads/topic"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert push.returncode == 0, push.stderr
    assert "warning: no `pandora` session" in push.stderr
    outbox = sh(
        "docker", "exec", "-u", "agent", p.container,
        "git", "-C", "/var/lib/pandora/outbox/proj.git", "rev-parse", "topic",
    )  # fmt: skip
    assert outbox == in_clone(p, "rev-parse", "HEAD")


def test_helper_refuses_container_of_another_project(project, tmp_path):
    p = project
    seeded(p)
    sh("docker", "rm", "-f", p.container)
    start(p, f"{PROJECT_LABEL}=/elsewhere")
    r = subprocess.run(
        ["git", "fetch", "pandora"],
        cwd=p.main_worktree, check=False, capture_output=True, text=True,
    )  # fmt: skip
    assert r.returncode != 0 and "belongs to /elsewhere" in r.stderr


def test_volume_label_is_what_docker_reports(project):
    data = json.loads(sh("docker", "volume", "inspect", project.volume))[0]
    assert data["Labels"][PROJECT_LABEL] == str(project.main_worktree)


def test_agent_fetches_and_pushes_origin_during_a_session(project):
    """pandora-origin names the clone; the session serves it and fetches its pushes."""
    p = project
    seeded(p)
    git(p.main_worktree, "commit", "-q", "--allow-empty", "-m", "host")
    agent_commit(p, "agent")
    with session.serving(p):
        in_clone(p, "fetch", "-q", "origin")
        assert in_clone(p, "log", "-1", "--format=%s", "origin/main") == "host"
        in_clone(p, "switch", "-q", "-c", "topic")  # Pandora fetches the clone's branches
        push = subprocess.run(
            ["docker", "exec", "-u", "agent", p.container, "git", "-C", workspace(p),
             "push", "-u", "origin", "HEAD"],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        assert push.returncode == 0, push.stderr
        sha = in_clone(p, "rev-parse", "HEAD")
        for _ in range(600):  # 60 s: the fetch runs the helper and a docker exec
            r = subprocess.run(
                ["git", "rev-parse", "-q", "--verify", "pandora/topic"],
                cwd=p.main_worktree, capture_output=True, text=True, check=False,
            )  # fmt: skip
            if r.stdout.strip() == sha:
                break
            time.sleep(0.1)
        log = activity.read(activity.log_dir(p))
        assert r.stdout.strip() == sha, f"push: {push.stderr}\nactivity log: {log}"


def test_pandora_exec_serves_origin(project, monkeypatch, tmp_path):
    p = project
    seeded(p)
    git(p.main_worktree, "commit", "-q", "--allow-empty", "-m", "host")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("PANDORA_SYSTEM_CONFIG_DIR", str(tmp_path / "system"))
    monkeypatch.chdir(p.main_worktree)
    assert main(["exec", "git", "fetch", "-q", "origin"]) == 0
    assert in_clone(p, "log", "-1", "--format=%s", "origin/main") == "host"


def test_several_repos_nested_and_beside_push_to_their_hosts(project, tmp_path):
    """A nested and a sibling repo: each seeded at its dest, each push reaches its host."""
    p = project
    hosts = {"proj/frontend": p.main_worktree / "frontend", "backend": tmp_path / "backend"}
    for host in hosts.values():
        host.mkdir()
        git(host, "init", "-q", "-b", "main")
        git(host, "commit", "-q", "--allow-empty", "-m", host.name)
    entries = [RepoEntry(h, None, Path("c")) for h in hosts.values()]
    repos = resolve_repos(p, entries)
    save_repos(p, repos)
    for repo in repos:
        add_remote(p, repo)
        ensure_outbox(p, repo.dest)
    for repo in repos:
        seed(p, repo)
    with session.serving(p):
        for dest, host in hosts.items():
            ws = f"/workspaces/{dest}"
            assert sh("docker", "exec", "-u", "agent", p.container,
                      "git", "-C", ws, "log", "-1", "--format=%s") == host.name  # fmt: skip
            sh("docker", "exec", "-u", "agent", p.container, "git", "-C", ws,
               "-c", "user.name=a", "-c", "user.email=a@a",
               "commit", "-q", "--allow-empty", "-m", "agent")  # fmt: skip
            sh("docker", "exec", "-u", "agent", p.container, "git", "-C", ws,
               "push", "-q", "origin", "main")  # fmt: skip
            for _ in range(600):
                r = subprocess.run(
                    ["git", "log", "-1", "--format=%s", "pandora-proj/main"],
                    cwd=host, capture_output=True, text=True, check=False,
                )  # fmt: skip
                if r.stdout.strip() == "agent":
                    break
                time.sleep(0.1)
            assert r.stdout.strip() == "agent", activity.read(activity.log_dir(p))
