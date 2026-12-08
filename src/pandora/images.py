"""pandora's images: the `-uid` image so far (base, project and firewall builds TBD).

The `-uid` image is the project image with user `agent` at the host's UID/GID.
It is skipped when the IDs already match the base images' or the host user is root;
then the project image runs as-is.
"""

import os
from importlib.resources import files

from pandora import docker
from pandora.project import Project

BASE_IDS = (1000, 1000)  # agent's UID/GID in the base images


def host_ids() -> tuple[int, int]:
    return os.getuid(), os.getgid()


def run_image(project: Project, ids: tuple[int, int] | None = None) -> str:
    """The image the agent and helper containers run: the `-uid` image when one is needed."""
    return project.uid_image if _needs_uid_image(ids or host_ids()) else project.image


def uid_build_argv(project: Project, ids: tuple[int, int]) -> list[str] | None:
    """`docker build` of the `-uid` image (Dockerfile on stdin), or None when not needed."""
    if not _needs_uid_image(ids):
        return None
    uid, gid = ids
    return [
        "docker", "build", "-q", "-t", project.uid_image,
        "--build-arg", f"BASE_IMAGE={project.image}",
        "--build-arg", f"NEW_UID={uid}",
        "--build-arg", f"NEW_GID={gid}",
        "-",
    ]  # fmt: skip


def build_uid_image(project: Project) -> str:
    """Build the `-uid` image when needed (layer cache makes a rebuild cheap); return run_image."""
    argv = uid_build_argv(project, host_ids())
    if argv:
        docker.build(argv, uid_dockerfile())
    return run_image(project)


def _needs_uid_image(ids: tuple[int, int]) -> bool:
    return ids[0] != 0 and ids != BASE_IDS  # root: no change, as devcontainers


def uid_dockerfile() -> str:
    return (files("pandora") / "data" / "images" / "uid.Dockerfile").read_text()
