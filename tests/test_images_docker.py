"""Docker smoke tests for the `-uid` image: IDs, owners and devcontainers' skip rules."""

import subprocess

import pytest

from pandora import Error, docker, images
from pandora.images import build_uid_image, uid_build_argv
from pandora.project import Project, project_key

pytestmark = pytest.mark.docker

# Stands in for a project image: a file owned by agent, and a taken uid (1500) and gid
# (1600) for host IDs to clash with: the cases devcontainers' rules handle.
STAND_IN = f"""\
FROM {images.DEFAULT_TAG}
RUN touch /home/agent/f && chown agent:agent /home/agent/f \
    && useradd -u 1500 other && groupadd -g 1600 grp
"""


def sh(*args: str) -> str:
    return subprocess.run(
        args, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def project(tmp_path, default_base):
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
    """Build p's `-uid` image for the host (uid, gid) `ids`; fails if no build is due."""
    argv = uid_build_argv(p, ids)
    assert argv
    docker.build("-uid image", argv, images.uid_dockerfile())


def run(p: Project, *cmd: str, volume: bool = False) -> str:
    """Run `cmd` in p's `-uid` image, with p's clone volume at /workspaces if `volume`."""
    mount = ["-v", f"{p.volume}:/workspaces"] if volume else []
    return sh("docker", "run", "--rm", *mount, p.uid_image, *cmd)


def test_ids_and_owners_change(project):
    build(project, (1001, 1002))
    assert run(project, "id", "-u", "-n") == "agent"
    assert run(project, "bash", "-c", "id -u; id -g") == "1001\n1002"
    owners = run(
        project, "stat", "-c", "%u:%g", "/home/agent", "/home/agent/f", "/workspaces"
    )
    assert owners.split() == ["1001:1002"] * 3


def test_new_volume_takes_the_new_owner(project):
    build(project, (1001, 1002))
    assert (
        run(project, "stat", "-c", "%u:%g", "/workspaces", volume=True) == "1001:1002"
    )


def test_outbox_is_writable_by_the_new_agent(project):
    build(project, (1001, 1002))
    assert run(project, "stat", "-c", "%u:%g", "/var/lib/pandora/outbox") == "1001:1002"
    run(project, "mkdir", "/var/lib/pandora/outbox/test.git")


def test_taken_uid_changes_nothing(project):
    build(project, (1500, 1001))
    assert run(project, "bash", "-c", "id -u; id -g") == "1000\n1000"


def test_taken_gid_keeps_old_gid(project):
    build(project, (1001, 1600))
    assert run(project, "bash", "-c", "id -u; id -g") == "1001\n1000"


def test_build_uid_image_uses_host_ids(project, monkeypatch):
    monkeypatch.setattr(images, "host_ids", lambda: (1001, 1001))
    assert build_uid_image(project) == project.uid_image
    assert run(project, "id", "-u") == "1001"


def test_missing_agent_fails_the_build(project, capfd):
    # NOTE: BuildKit keeps FROM images in its cache, not the image list: build, don't tag
    subprocess.run(
        ["docker", "build", "-q", "-t", project.image, "-"],
        input="FROM debian:13-slim\n", check=True, capture_output=True, text=True,
    )  # fmt: skip
    with pytest.raises(Error, match="-uid image"):
        build(project, (1001, 1001))
    assert "no user agent" in capfd.readouterr().err  # the failing step's output
