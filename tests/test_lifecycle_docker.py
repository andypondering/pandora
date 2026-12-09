"""Docker tests for `up` and `down`: real images, firewall, agent container, clone and helper.

Docker tests are slow: `uv run pytest -m docker` to run these.
The project image is the default base image with no agents.
"""

import dataclasses
import os
import subprocess
from pathlib import Path

import pytest

from pandora import containers, docker, images
from pandora.config import MachineConfig
from pandora.project import Project, locate

pytestmark = pytest.mark.docker

ROOT = Path(__file__).resolve().parent.parent  # holds the git-remote-pandora wrapper
CONFIG = MachineConfig(allowlist=("github.com",), git_name="a", git_email="a@a")


def sh(*args: str, cwd: Path | None = None, check: bool = True) -> str:
    r = subprocess.run(args, cwd=cwd, check=check, capture_output=True, text=True)
    return r.stdout.strip()


def git(cwd: Path, *args: str) -> str:
    return sh("git", "-c", "user.name=t", "-c", "user.email=t@t", *args, cwd=cwd)


@pytest.fixture
def project(tmp_path, monkeypatch, default_base):
    """A host repo with a `.pandora/Dockerfile` (no agents); its containers, volumes and
    images removed after."""
    monkeypatch.setenv("PATH", f"{ROOT}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    host = tmp_path / "proj"
    (host / ".pandora").mkdir(parents=True)
    (host / ".pandora" / "Dockerfile").write_text(
        images.project_dockerfile(images.DEFAULT_TAG, [])
    )
    git(host, "init", "-q", "-b", "main")
    git(host, "commit", "-q", "--allow-empty", "-m", "one")
    p = locate(host)
    yield p
    docker.remove(p.container)
    docker.remove(p.firewall)
    names = sh("docker", "volume", "ls", "-q", "--filter",
               f"label={docker.PROJECT_LABEL}={p.main_worktree}").split()  # fmt: skip
    if names:
        sh("docker", "volume", "rm", *names, check=False)
    sh("docker", "rmi", p.uid_image, p.image, check=False)


def up(p: Project, *, cfg=CONFIG, recreate=False, answer=True):
    asked: list[str] = []
    said: list[str] = []

    def ask(question):
        asked.append(question)
        return answer

    containers.up(p, cfg, recreate=recreate, ask=ask, say=said.append)
    return asked, said


def down(p: Project, *, volumes=False) -> list[str]:
    asked: list[str] = []

    def ask(question):
        asked.append(question)
        return True

    containers.down(p, volumes=volumes, ask=ask, say=lambda s: None)
    return asked


def in_clone(p: Project, *args: str) -> str:
    return sh("docker", "exec", "-u", "agent", p.container,
              "git", "-C", p.workspace, *args)  # fmt: skip


def agent_commit(p: Project, msg: str) -> None:
    in_clone(p, "commit", "-q", "--allow-empty", "-m", msg)  # identity from gitconfig


def running(container: str) -> bool:
    out = sh("docker", "inspect", "-f", "{{.State.Running}}", container, check=False)
    return out == "true"


def interfaces(container: str) -> set[str]:
    return set(sh("docker", "exec", container, "ls", "/sys/class/net").split())


def test_up_seeds_a_clone_the_host_fetches_and_a_second_up_keeps_it(project):
    p = project
    up(p)
    assert in_clone(p, "rev-parse", "origin/main") == git(
        p.main_worktree, "rev-parse", "main"
    )
    agent_commit(p, "agent")
    git(p.main_worktree, "fetch", "-q", "pandora")
    assert git(p.main_worktree, "log", "-1", "--format=%s", "pandora/main") == "agent"

    asked, said = up(p)
    assert said == []  # first: it shows what changed
    assert asked == []
    assert in_clone(p, "log", "-1", "--format=%s") == "agent"  # not reseeded


def test_up_detects_a_config_change_and_recreates_on_yes(project):
    p = project
    up(p)
    changed = dataclasses.replace(CONFIG, env={"PANDORA_TEST": "1"})
    asked, said = up(p, cfg=changed, answer=False)
    assert len(asked) == 1 and "  + PANDORA_TEST=1" in said
    env = sh("docker", "exec", p.container, "env")
    assert "PANDORA_TEST" not in env

    up(p, cfg=changed)
    assert "PANDORA_TEST=1" in sh("docker", "exec", p.container, "env").split()


def test_up_starts_stopped_containers_and_keeps_the_clone(project):
    p = project
    up(p)
    agent_commit(p, "agent")
    sh("docker", "stop", "-t", "1", p.container, p.firewall)
    up(p)
    assert running(p.firewall) and running(p.container)
    assert "eth0" in interfaces(p.container)
    assert in_clone(p, "log", "-1", "--format=%s") == "agent"


def test_up_recovers_a_killed_firewall(project):
    p = project
    up(p)
    sh("docker", "kill", p.firewall)
    sh("docker", "wait", p.firewall)
    assert "eth0" not in interfaces(p.container)  # the agent is cut off, not open
    _, said = up(p)
    assert said == ["start firewall", "restart agent"]
    assert "eth0" in interfaces(p.container)


def test_down_keeps_volumes_and_down_volumes_removes_them(project):
    p = project
    up(p)
    agent_commit(p, "agent")
    assert down(p) == []
    assert docker.inspect_container(p.container) is None
    assert docker.inspect_container(p.firewall) is None
    assert docker.inspect_volume(p.volume) is not None

    up(p)
    assert in_clone(p, "log", "-1", "--format=%s") == "agent"  # the same clone

    asked = down(p, volumes=True)
    assert len(asked) == 1 and p.volume in asked[0]
    assert docker.inspect_volume(p.volume) is None
