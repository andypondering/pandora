"""pandora's images: the base images and the `-uid` image (project and firewall builds TBD).

Base images `pandora:1-debian` (= `pandora:1`) and `pandora:1-arch`
build from the package's `data/` dir.

The `-uid` image is the project image with user `agent` at the host's UID/GID.
It is skipped when the IDs already match the base images' or the host user is root;
then the project image runs as-is.
"""

import os
from importlib.resources import files
from pathlib import Path

from pandora import Error, docker
from pandora.project import Project

BASE_IDS = (1000, 1000)  # agent's UID/GID in the base images
BASE_TAGS = {"debian": "pandora:1-debian", "arch": "pandora:1-arch"}
DEFAULT_VARIANT, DEFAULT_TAG = "debian", "pandora:1"


def data_dir() -> Path:
    """The package data: the base images' build context."""
    return Path(str(files("pandora") / "data"))


def base_build_argv(variant: str) -> list[str]:
    """`docker build` of a base image; --pull so a rebuild gets the distro's updates."""
    if variant not in BASE_TAGS:
        raise Error(
            f"unknown base image variant {variant!r} (known: {', '.join(BASE_TAGS)})"
        )
    data = data_dir()
    tags = [DEFAULT_TAG] if variant == DEFAULT_VARIANT else []
    tags.append(BASE_TAGS[variant])
    return [
        "docker", "build", "--pull", "-q", *(a for t in tags for a in ("-t", t)),
        "-f", str(data / "images" / variant / "Dockerfile"), str(data),
    ]  # fmt: skip


def build_base(variant: str) -> str:
    """Build a base image; return its explicit tag."""
    docker.build(base_build_argv(variant))
    return BASE_TAGS[variant]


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
    return (data_dir() / "images" / "uid.Dockerfile").read_text()
