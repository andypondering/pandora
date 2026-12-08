"""Docker smoke tests for the `-uid` image: IDs, owners and devcontainers' skip rules.

Docker tests are slow: `uv run pytest -m docker` to run these.
A stand-in project image (alpine plus user `agent` at 1000, a user at 1500 and a group at
1600) serves until the real project image is implemented.
"""

import subprocess

import pytest

from pandora import Error, docker, images
from pandora.images import build_uid_image, uid_build_argv
from pandora.project import Project, project_key

pytestmark = pytest.mark.docker

STAND_IN = """\
FROM alpine
RUN adduser -D -u 1000 agent && mkdir /workspaces && chown agent:agent /workspaces \
    && touch /home/agent/f && chown agent:agent /home/agent/f \
    && adduser -D -u 1500 other && addgroup -g 1600 grp
USER agent
"""


def sh(*args: str) -> str:
    return subprocess.run(
        args, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def project(tmp_path):
    """A project whose image is the stand-in; its images and volume removed after."""
    path = tmp_path / "proj"
    key = project_key(path)
    p = Project(main_worktree=path, here=path, key=key, state_dir=tmp_path / key)
    subprocess.run(
        ["docker", "build", "-q", "-t", p.image, "-"],
        input=STAND_IN, check=True, capture_output=True, text=True,
    )  # fmt: skip
    yield p
    subprocess.run(
        ["docker", "volume", "rm", p.volume], check=False, capture_output=True
    )
    subprocess.run(
        ["docker", "rmi", p.uid_image, p.image], check=False, capture_output=True
    )


def build(p: Project, ids: tuple[int, int]) -> None:
    argv = uid_build_argv(p, ids)
    assert argv
    docker.build(argv, images.uid_dockerfile())


def run(p: Project, *cmd: str, volume: bool = False) -> str:
    mount = ["-v", f"{p.volume}:/workspaces"] if volume else []
    return sh("docker", "run", "--rm", *mount, p.uid_image, *cmd)


def test_ids_and_owners_change(project):
    build(project, (1001, 1002))
    assert run(project, "id", "-u", "-n") == "agent"
    assert run(project, "sh", "-c", "id -u; id -g") == "1001\n1002"
    owners = run(
        project, "stat", "-c", "%u:%g", "/home/agent", "/home/agent/f", "/workspaces"
    )
    assert owners.split() == ["1001:1002"] * 3


def test_new_volume_takes_the_new_owner(project):
    build(project, (1001, 1002))
    assert (
        run(project, "stat", "-c", "%u:%g", "/workspaces", volume=True) == "1001:1002"
    )


def test_taken_uid_changes_nothing(project):
    build(project, (1500, 1001))
    assert run(project, "sh", "-c", "id -u; id -g") == "1000\n1000"


def test_taken_gid_keeps_old_gid(project):
    build(project, (1001, 1600))
    assert run(project, "sh", "-c", "id -u; id -g") == "1001\n1000"


def test_build_uid_image_uses_host_ids(project, monkeypatch):
    monkeypatch.setattr(images, "host_ids", lambda: (1001, 1001))
    assert build_uid_image(project) == project.uid_image
    assert run(project, "id", "-u") == "1001"


def test_missing_agent_fails_the_build(project):
    # NOTE: BuildKit keeps FROM images in its cache, not the image list: build, don't tag
    subprocess.run(
        ["docker", "build", "-q", "-t", project.image, "-"],
        input="FROM debian:13-slim\n", check=True, capture_output=True, text=True,
    )  # fmt: skip
    with pytest.raises(Error, match="no user agent"):
        build(project, (1001, 1001))
