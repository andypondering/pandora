"""pandora's images: the base images, the project Dockerfile, the `-uid` and firewall images.

Base images `pandora:1-debian` (= `pandora:1`) and `pandora:1-arch`
build from the package's `data/` dir.

The project Dockerfile (`.pandora/Dockerfile`, written once, then the team's) has one
ARG/RUN pair per known agent, commented out unless chosen. The version ARG's value
(default `latest`) reaches the agent's installer as written, and Docker's cache
keeps that layer until the value or a layer above it changes.
The project image `pandora-<key>` builds from `.pandora/` (no --pull: the base is local).

The `-uid` image is the project image with user `agent` at the host's UID/GID.
It is skipped when the IDs already match the base images' or the host user is root;
then the project image runs as-is.
"""

import os
from collections.abc import Iterable
from importlib.resources import files
from pathlib import Path

from pandora import Error, agents, docker
from pandora.project import Project

BASE_IDS = (1000, 1000)  # agent's UID/GID in the base images
BASE_TAGS = {"debian": "pandora:1-debian", "arch": "pandora:1-arch"}
DEFAULT_VARIANT, DEFAULT_TAG = "debian", "pandora:1"
FIREWALL_TAG = "pandora-fw:1"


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
        "docker", "build", "--pull", *(a for t in tags for a in ("-t", t)),
        "-f", str(data / "images" / variant / "Dockerfile"), str(data),
    ]  # fmt: skip


def build_base(variant: str) -> str:
    """Build a base image; return its explicit tag."""
    docker.build(base_build_argv(variant))
    return BASE_TAGS[variant]


def project_dockerfile(base_image: str, enabled: Iterable[str]) -> str:
    """The project Dockerfile `init` writes: FROM base_image, the enabled agents uncommented."""
    enabled = set(enabled)
    for name in enabled:
        agents.load(name)  # refuses an unknown agent
    template = (data_dir() / "project" / "Dockerfile").read_text()
    blocks = "".join(_agent_block(n, n in enabled) for n in agents.names())
    return template.format(base_image=base_image, agents=blocks)


def _agent_block(name: str, enabled: bool) -> str:
    arg = _version_arg(name)
    lines = [f"ARG {arg}=latest", f'RUN pandora-install-agent {name} "${arg}"']
    prefix = "" if enabled else "# "
    return "".join(f"{prefix}{line}\n" for line in lines)


def _version_arg(name: str) -> str:
    return f"PANDORA_AGENT_{name.upper().replace('-', '_')}_VERSION"


def project_build_argv(project: Project) -> list[str]:
    """`docker build` of the project image from the main worktree's `.pandora/`."""
    ctx = project.main_worktree / ".pandora"
    dockerfile = ctx / "Dockerfile"
    if not dockerfile.is_file():
        raise Error(f"no {dockerfile}")
    return [
        "docker", "build", "-t", project.image,
        "--label", f"{docker.PROJECT_LABEL}={project.main_worktree}",
        "-f", str(dockerfile), str(ctx),
    ]  # fmt: skip


def build_project(project: Project) -> str:
    """Build the project image, then the `-uid` image when needed; return the image to run."""
    docker.build(project_build_argv(project))
    return build_uid_image(project)


def firewall_build_argv() -> list[str]:
    """`docker build` of the firewall image (Dockerfile on stdin); --pull for Debian's updates."""
    return ["docker", "build", "--pull", "-t", FIREWALL_TAG, "-"]


def build_firewall() -> str:
    docker.build(
        firewall_build_argv(),
        (data_dir() / "images" / "firewall" / "Dockerfile").read_text(),
    )
    return FIREWALL_TAG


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
        "docker", "build", "-t", project.uid_image,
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
