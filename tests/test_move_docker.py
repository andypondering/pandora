"""Docker test for `pandora repair` after a host mv: real volumes, images and helper."""

import os
import subprocess
from pathlib import Path

import pytest

from pandora import clone
from pandora.cli import main
from pandora.docker import PROJECT_LABEL
from pandora.images import DEFAULT_TAG, build_uid_image, project_dockerfile, run_image
from pandora.project import Repo, locate

pytestmark = pytest.mark.docker

ROOT = Path(__file__).resolve().parent.parent  # holds the git-remote-pandora wrapper


def sh(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(
        args, cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def git(cwd: Path, *args: str) -> str:
    """Run git in `cwd` with a committer identity set, so commits work without a config."""
    return sh("git", "-c", "user.name=t", "-c", "user.email=t@t", *args, cwd=cwd)


def in_volume(volume: str, image: str, script: str) -> str:
    """Run the sh `script` as agent in `image`, with `volume` at /workspaces."""
    return sh("docker", "run", "--rm", "-u", "agent", "--entrypoint", "sh",
              "-v", f"{volume}:/workspaces", image, "-c", script)  # fmt: skip


@pytest.fixture
def moved(tmp_path, monkeypatch, default_base):
    """A project with a clone and an agent volume, its repo then moved by hand; the old
    and new project; all docker objects removed after."""
    monkeypatch.setenv("PATH", f"{ROOT}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    (tmp_path / "test.gitconfig").touch()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "test.gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    host = tmp_path / "proj"
    host.mkdir()
    git(host, "init", "-q", "-b", "main")
    git(host, "commit", "-q", "--allow-empty", "-m", "one")
    (host / ".pandora").mkdir()
    (host / ".pandora" / "Dockerfile").write_text(project_dockerfile(DEFAULT_TAG, []))
    old = locate(host)
    label = f"{PROJECT_LABEL}={old.main_worktree}"
    subprocess.run(["docker", "build", "-q", "-t", old.image, "-"],
                   input=project_dockerfile(DEFAULT_TAG, []), check=True,
                   capture_output=True, text=True)  # fmt: skip
    build_uid_image(old)
    agent_volume = f"pandora-{old.key}-fake-config"
    for v in (old.volume, agent_volume):
        sh("docker", "volume", "create", "--label", label, v)
    image = run_image(old)
    in_volume(
        old.volume,
        image,
        "git init -q /workspaces/proj && "
        "git -C /workspaces/proj config remote.origin.url /pandora/origin/proj",
    )
    in_volume(agent_volume, image, "echo session > /workspaces/s.json")
    clone.save_repos(old, (Repo(old.main_worktree, "proj", "pandora"),))
    git(host, "remote", "add", "pandora", f"pandora::{old.key}")
    new_path = tmp_path / "app"
    host.rename(new_path)
    new = locate(new_path)
    monkeypatch.chdir(new_path)
    yield old, new, image
    for p in (old, new):
        names = sh("docker", "volume", "ls", "-q", "--filter",
                   f"label={PROJECT_LABEL}={p.main_worktree}").split()  # fmt: skip
        subprocess.run(
            ["docker", "volume", "rm", *names], check=False, capture_output=True
        )
        subprocess.run(["docker", "rmi", p.uid_image, p.image], check=False,
                       capture_output=True)  # fmt: skip


def test_repair_carries_the_volumes_and_moves_the_clone(moved):
    old, new, _ = moved
    assert main(["repair"]) == 0
    image = run_image(new)
    assert subprocess.run(["docker", "image", "inspect", old.image],
                          check=False, capture_output=True).returncode == 1  # fmt: skip
    assert subprocess.run(["docker", "volume", "inspect", old.volume],
                          check=False, capture_output=True).returncode == 1  # fmt: skip
    got = in_volume(new.volume, image, "stat -c %U /workspaces/app/.git; "
                    "git -C /workspaces/app config remote.origin.url")  # fmt: skip
    assert got.split() == ["agent", "/pandora/origin/app"]
    got = in_volume(f"pandora-{new.key}-fake-config", image,
                    "stat -c %U /workspaces/s.json; cat /workspaces/s.json")  # fmt: skip
    assert got.split() == ["agent", "session"]
    assert (
        git(new.main_worktree, "config", "remote.pandora.url") == f"pandora::{new.key}"
    )
    assert clone.load_repos(new)[0] == Repo(new.main_worktree, "app", "pandora")
    assert not old.state_dir.exists()


def test_repair_then_dest_keeps_the_old_path(moved):
    _, new, _ = moved
    assert main(["repair"]) == 0
    (new.main_worktree / ".pandora" / "config.toml").write_text('dest = "proj"\n')
    assert main(["repair"]) == 0
    got = in_volume(new.volume, run_image(new),
                    "ls /workspaces; git -C /workspaces/proj config remote.origin.url")  # fmt: skip
    assert got.split() == ["proj", "/pandora/origin/proj"]


def test_repair_builds_the_image_old_no_longer_has(moved):
    old, new, _ = moved
    subprocess.run(["docker", "rmi", old.uid_image, old.image], check=False,
                   capture_output=True)  # fmt: skip
    assert main(["repair"]) == 0  # builds new's image: the copy and the clone move run it
    got = in_volume(new.volume, run_image(new), "git -C /workspaces/app config remote.origin.url")
    assert got == "/pandora/origin/app"
